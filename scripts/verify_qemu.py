#!/usr/bin/env python3
"""End-to-end QEMU verification script for Xu x86_64 Long Mode microkernel."""

import os
import re
import select
import subprocess
import sys
import tempfile
import threading
import time

CPU_FLAGS = "max"


class PipeEchoWorker:
    """Sandbox-safe named-FIFO loopback echo worker replacing SLIRP socketpair `-cmd:/bin/cat`."""

    def __init__(self, base_path: str):
        self.in_path = base_path + ".in"
        self.out_path = base_path + ".out"
        os.mkfifo(self.in_path, 0o600)
        os.mkfifo(self.out_path, 0o600)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self._thread.start()

    def _run(self):
        fd_r = -1
        fd_w = -1
        try:
            fd_w = os.open(self.in_path, os.O_RDWR)
            fd_r = os.open(self.out_path, os.O_RDWR)
            while not self._stop.is_set():
                rlist, _, _ = select.select([fd_r], [], [], 0.1)
                if not rlist:
                    continue
                data = os.read(fd_r, 4096)
                if not data:
                    break
                view = memoryview(data)
                written = 0
                while written < len(data):
                    written += os.write(fd_w, view[written:])
        except OSError:
            pass
        finally:
            if fd_r >= 0:
                try:
                    os.close(fd_r)
                except OSError:
                    pass
            if fd_w >= 0:
                try:
                    os.close(fd_w)
                except OSError:
                    pass

    def stop(self):
        self._stop.set()


class QemuSession:
    def __init__(
        self,
        kernel_path: str,
        disk_path: str,
        nvme_path: str,
        sata_path: str,
        hostshare_dir: str,
        pipe_base: str,
        timeout: float = 15.0,
    ):
        self.timeout = timeout
        self.echo_worker = PipeEchoWorker(pipe_base)
        self.proc = subprocess.Popen(
            [
                "qemu-system-x86_64",
                "-m",
                "128M",
                "-cpu",
                CPU_FLAGS,
                "-smp",
                "2",
                "-kernel",
                kernel_path,
                "-drive",
                f"file={disk_path},if=none,format=raw,id=hd0",
                "-device",
                "virtio-blk-pci,drive=hd0",
                "-drive",
                f"file={nvme_path},if=none,format=raw,id=nvme0",
                "-device",
                "nvme,serial=xuos0,drive=nvme0",
                "-drive",
                f"file={sata_path},if=none,format=raw,id=sata0",
                "-device",
                "ich9-ahci,id=ahci",
                "-device",
                "ide-hd,drive=sata0,bus=ahci.0",
                "-device",
                "virtio-rng-pci",
                "-device",
                "virtio-gpu-pci",
                "-device",
                "qemu-xhci,id=xhci",
                "-device",
                "usb-kbd,bus=xhci.0",
                "-fsdev",
                f"local,id=fsdev0,path={hostshare_dir},security_model=none",
                "-device",
                "virtio-9p-pci,fsdev=fsdev0,mount_tag=hostshare",
                "-chardev",
                f"pipe,id=tcpecho,path={pipe_base}",
                "-netdev",
                "user,id=n0,guestfwd=tcp:10.0.2.100:8080-chardev:tcpecho",
                "-device",
                "virtio-net-pci,netdev=n0",
                "-serial",
                "stdio",
                "-display",
                "none",
                "-no-reboot",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=0,
        )
        self.echo_worker.start()
        self.buf = ""
        self.full_log = ""

    def read_until(self, marker: str, timeout: float | None = None) -> str:
        deadline = time.monotonic() + (timeout if timeout is not None else self.timeout)
        fd = self.proc.stdout.fileno()
        while True:
            idx = self.buf.find(marker)
            if idx != -1:
                end = idx + len(marker)
                chunk = self.buf[:end]
                self.buf = self.buf[end:]
                return chunk

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(
                    f"Timed out waiting for {marker!r}.\n--- Captured output ---\n{self.full_log}"
                )

            rlist, _, _ = select.select([fd], [], [], min(0.1, remaining))
            if rlist:
                data = os.read(fd, 4096)
                if not data:
                    raise EOFError(
                        f"QEMU exited early while waiting for {marker!r}.\n--- Captured output ---\n{self.full_log}"
                    )
                text = data.decode("utf-8", errors="replace").replace("\r\n", "\n")
                self.buf += text
                self.full_log += text

    def send_cmd(self, cmd: str) -> str:
        assert self.proc.stdin is not None
        self.proc.stdin.write((cmd + "\n").encode("ascii"))
        self.proc.stdin.flush()
        return self.read_until("xu-os> ")

    def send_poweroff(self) -> int:
        assert self.proc.stdin is not None
        self.proc.stdin.write(b"poweroff\n")
        self.proc.stdin.flush()
        deadline = time.monotonic() + self.timeout
        fd = self.proc.stdout.fileno()
        while time.monotonic() < deadline:
            rlist, _, _ = select.select([fd], [], [], 0.1)
            if rlist:
                data = os.read(fd, 4096)
                if data:
                    self.full_log += data.decode("utf-8", errors="replace").replace("\r\n", "\n")
            rc = self.proc.poll()
            if rc is not None:
                return rc
        self.proc.kill()
        raise TimeoutError(f"QEMU did not exit after poweroff.\n--- Captured output ---\n{self.full_log}")

    def close(self):
        self.echo_worker.stop()
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()


def must_contain(text: str, needle: str, ctx: str):
    if needle not in text:
        raise AssertionError(f"[{ctx}] Expected {needle!r} in output:\n{text}")


def main() -> int:
    root_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    build_dir = os.path.join(root_dir, "build")
    kernel = os.path.join(build_dir, "os.elf")
    hello_elf = os.path.join(build_dir, "hello.elf")
    fault_elf = os.path.join(build_dir, "fault.elf")
    vfs_ipc_elf = os.path.join(build_dir, "vfs_ipc.elf")
    darwin_xnu_elf = os.path.join(build_dir, "darwin_xnu.elf")
    linux_app = os.path.join(build_dir, "linux_app")
    macos_app = os.path.join(build_dir, "macos_app")
    desktop_linux = os.path.join(build_dir, "desktop_linux")
    desktop_macos = os.path.join(build_dir, "desktop_macos")
    font_ttf = os.path.join(root_dir, "assets", "font.ttf")
    disk = os.path.join(build_dir, "disk.img")
    nvme_img = os.path.join(build_dir, "nvme.img")
    sata_img = os.path.join(build_dir, "sata.img")
    mkdisk = os.path.join(root_dir, "scripts", "mkdisk.py")
    mkfat32 = os.path.join(root_dir, "scripts", "mkfat32.py")
    mkext2 = os.path.join(root_dir, "scripts", "mkext2.py")
    for p in (
        kernel,
        hello_elf,
        fault_elf,
        vfs_ipc_elf,
        darwin_xnu_elf,
        linux_app,
        macos_app,
        desktop_linux,
        desktop_macos,
        font_ttf,
    ):
        if not os.path.exists(p):
            print(f"Required build artifact not found: {p}", file=sys.stderr)
            return 1

    subprocess.check_call(
        [
            sys.executable,
            mkdisk,
            disk,
            f"/bin/hello.elf={hello_elf}",
            f"/bin/fault.elf={fault_elf}",
            f"/bin/vfs_ipc.elf={vfs_ipc_elf}",
            f"/bin/darwin_xnu.elf={darwin_xnu_elf}",
            f"/bin/linux_app={linux_app}",
            f"/bin/macos_app={macos_app}",
            f"/bin/desktop_linux={desktop_linux}",
            f"/bin/desktop_macos={desktop_macos}",
            f"/etc/font.ttf={font_ttf}",
        ]
    )
    subprocess.check_call([sys.executable, mkfat32, nvme_img])
    subprocess.check_call([sys.executable, mkext2, sata_img])

    with tempfile.TemporaryDirectory(prefix="xuos_verify_") as tmp_rt:
        hostshare_dir = os.path.join(tmp_rt, "hostshare")
        os.makedirs(hostshare_dir, exist_ok=True)
        seed_file = os.path.join(hostshare_dir, "hello_host.txt")
        with open(seed_file, "wb") as sf:
            sf.write(b"XUOS-9P2000L-HOST-SEED!\n")
        pipe_base = os.path.join(tmp_rt, "tcpecho")

        sess = QemuSession(kernel, disk, nvme_img, sata_img, hostshare_dir, pipe_base, timeout=60.0)
        try:
            boot_out = sess.read_until("xu-os> ")
            must_contain(boot_out, "Xu OS Test Kernel (x86_64 Long Mode, Freestanding)", "boot")
            must_contain(boot_out, "[BOOT] IDT (48 vectors), PIC 8259A, PIT 1000 Hz initialized.", "boot")
            must_contain(boot_out, "[BOOT] PMM bitmap frame allocator initialized", "boot")
            must_contain(boot_out, "[BOOT] VMM 4-level paging active, CR3=0x", "boot")
            must_contain(boot_out, "[BOOT] GDT/TSS (64-bit) & SYSCALL/SYSRET MSRs configured.", "boot")
            must_contain(boot_out, "[BOOT] XNU 64-bit CommPage & Darwin hybrid layer ready.", "boot")
            must_contain(boot_out, "[BOOT] Framebuffer 1280x800x32 (Bochs VBE) & PS/2 input ready.", "boot")
            must_contain(boot_out, "[BOOT] VirtIO-Blk PCI driver ready (32768 sectors) [Modern 1.0 MMIO].", "boot")
            must_contain(boot_out, "[BOOT] XuFS mounted on VirtIO-Blk (10 files).", "boot")
            must_contain(boot_out, "[BOOT] Cooperative #core/task.switch_context test PASSED.", "boot")
            must_contain(boot_out, "[BOOT] Enabling interrupts and starting preemptive scheduler...", "boot")

            out_help = sess.send_cmd("help")
            must_contain(out_help, "Available commands:", "help")
            must_contain(out_help, "Show CPU, BootInfo, CR3, and IRQ stats", "help")
            for cmd_name in (
                "elftest",
                "pftest",
                "linuxtest",
                "mactest",
                "uitest",
                "hpettest",
                "pietest",
                "barriertest",
                "kwxtest",
                "smpschedtest",
                "msixtest",
                "nettest",
                "smaptest",
                "dhcptest",
                "fscrctest",
                "ipctest",
                "cowtest",
                "tcptest",
                "nvmetest",
                "isttest",
                "ucowtest",
                "ahcitest",
                "rngtest",
                "rtctest",
                "sigtest",
                "aslrtest",
                "vgputest",
                "xhcitest",
                "xsavetest",
                "umippkutest",
                "slabtest",
                "v9ptest",
                "usbhidtest",
                "upipetest",
                "sw_vers",
                "vm_stat",
                "ioreg",
                "sysctl",
                "machtest",
                "kqueuetest",
                "gcdtest",
                "commpagetest",
                "iokittest",
                "apfstest",
                "codesigntest",
                "sandboxtest",
                "vmcomptest",
                "launchdtest",
                "notifytest",
                "oslogtest",
                "launchctl",
                "log",
            ):
                must_contain(out_help, cmd_name, "help")

            out_self = sess.send_cmd("selftest")
            must_contain(out_self, "[PASS] 60/60", "selftest")
            must_contain(out_self, "[SELFTEST] ALL 60 CHECKS PASSED", "selftest")

            out_info = sess.send_cmd("info")
            must_contain(out_info, "CPU Vendor     :", "info")
            must_contain(out_info, "NXE=1", "info")
            must_contain(out_info, "CR3            : 0x", "info")
            must_contain(out_info, "PIT Ticks      :", "info")

            out_mem = sess.send_cmd("mem")
            must_contain(out_mem, "[PMM]", "mem")
            must_contain(out_mem, "[VMM]", "mem")
            must_contain(out_mem, "[HEAP]", "mem")

            out_ps1 = sess.send_cmd("ps")
            must_contain(out_ps1, "shell", "ps1")
            must_contain(out_ps1, "idle", "ps1")
            must_contain(out_ps1, "worker_a", "ps1")
            must_contain(out_ps1, "worker_b", "ps1")

            out_vm = sess.send_cmd("vmtest")
            must_contain(out_vm, "[VMM] PASS", "vmtest")

            out_heap = sess.send_cmd("heaptest")
            must_contain(out_heap, "[HEAP] PASS", "heaptest")

            out_user = sess.send_cmd("usertest")
            must_contain(out_user, "[RING3] Hello from CPL=3 via syscall/sysret!", "usertest")
            must_contain(out_user, "[USER] Ring3 exit=42 syscalls=4 rejected_kptr=1", "usertest")
            must_contain(out_user, "[USER] PASS", "usertest")

            out_blk = sess.send_cmd("blktest")
            must_contain(out_blk, "[BLK] VirtIO-PCI DMA RW OK sectors=32768 (16384 KiB)", "blktest")
            must_contain(out_blk, "[BLK] PASS", "blktest")

            out_ls = sess.send_cmd("ls")
            must_contain(out_ls, "/etc/motd", "ls")
            must_contain(out_ls, "/bin/hello.elf", "ls")
            must_contain(out_ls, "/bin/fault.elf", "ls")
            must_contain(out_ls, "/bin/vfs_ipc.elf", "ls")
            must_contain(out_ls, "/bin/darwin_xnu.elf", "ls")
            must_contain(out_ls, "/bin/linux_app", "ls")
            must_contain(out_ls, "/bin/macos_app", "ls")
            must_contain(out_ls, "/bin/desktop_linux", "ls")
            must_contain(out_ls, "/bin/desktop_macos", "ls")
            must_contain(out_ls, "/tmp/persist.txt", "ls")

            out_cat = sess.send_cmd("cat")
            must_contain(out_cat, "Welcome to Xu OS (XuFS on VirtIO-Blk)!", "cat")

            out_fs = sess.send_cmd("fstest")
            must_contain(out_fs, "[FS] PASS", "fstest")

            out_elf = sess.send_cmd("elftest")
            must_contain(out_elf, "[RING3-XU] Hello from pure-Xu ELF! data=4661 motd_bytes=39", "elftest")
            must_contain(out_elf, "[ELF] Pure-Xu Ring3 ELF64 W^X+NX OK exit=42", "elftest")
            must_contain(out_elf, "[ELF] PASS", "elftest")

            out_pf = sess.send_cmd("pftest")
            must_contain(out_pf, "[RING3-FAULT] Triggering intentional #PF on kernel addr...", "pftest")
            must_contain(out_pf, "[USER EXCEPTION] Contained Ring3 fault vec=14", "pftest")
            must_contain(out_pf, "[PF] Demand paging + Ring3 #PF containment OK", "pftest")
            must_contain(out_pf, "[PF] PASS", "pftest")

            out_lnx = sess.send_cmd("linuxtest")
            must_contain(out_lnx, "[GUEST-LINUX]", "linuxtest")
            must_contain(out_lnx, "[LINUX-APP] Unmodified Linux x86_64 ELF64 OK", "linuxtest")
            must_contain(out_lnx, "[LINUX] PASS", "linuxtest")

            out_mac = sess.send_cmd("mactest")
            must_contain(out_mac, "[GUEST-MACOS]", "mactest")
            must_contain(out_mac, "[MACOS-APP] Unmodified macOS x86_64 Mach-O OK", "mactest")
            must_contain(out_mac, "[MACOS] PASS", "mactest")

            out_ui = sess.send_cmd("uitest")
            must_contain(out_ui, "[UI-DESKTOP] ABI=linux", "uitest")
            must_contain(out_ui, "[UI-DESKTOP] ABI=macos", "uitest")
            must_contain(out_ui, "[UI-WIDGETS] Ring3 #ui/widgets Desktop (Linux ELF64 + macOS Mach-O) OK", "uitest")
            must_contain(out_ui, "[UI] PASS", "uitest")

            out_sub = sess.send_cmd("subtest")
            must_contain(out_sub, "[SUBSTRATE] extern_static+@weak+@naked+@interrupt+asm_ops+atomics+lapic_ver=", "subtest")
            must_contain(out_sub, "[SUBSTRATE] PASS", "subtest")

            out_smp = sess.send_cmd("smptest")
            must_contain(out_smp, "[SMP] ACPI MADT cpus=", "smptest")
            must_contain(out_smp, "lock=40000", "smptest")
            must_contain(out_smp, "ipi_cpu=1", "smptest")
            must_contain(out_smp, "lapic_timer=", "smptest")
            must_contain(out_smp, "[SMP] PASS", "smptest")

            out_lspci = sess.send_cmd("lspci")
            must_contain(out_lspci, "[PCI] PCIe/PCI devices", "lspci")
            must_contain(out_lspci, "vendor=0x1af4 device=0x1001", "lspci")

            out_pci = sess.send_cmd("pcitest")
            must_contain(out_pci, "virtio_blk=0x1af4:0x1001", "pcitest")
            must_contain(out_pci, "msix_entries=", "pcitest")
            must_contain(out_pci, "[PCI] PASS", "pcitest")

            out_tlb = sess.send_cmd("tlbtest")
            must_contain(out_tlb, "shootdown=OK", "tlbtest")
            must_contain(out_tlb, "ap_timer_ticks=", "tlbtest")
            must_contain(out_tlb, "[TLB-ACPI] PASS", "tlbtest")

            out_hpet = sess.send_cmd("hpettest")
            must_contain(out_hpet, "[SMP-HPET] period_fs=", "hpettest")
            must_contain(out_hpet, "ap_jobs=8 sum=3600 OK", "hpettest")
            must_contain(out_hpet, "[HPET-FPU] PASS", "hpettest")

            out_pie = sess.send_cmd("pietest")
            must_contain(out_pie, "[HARDENING] Linux Static-PIE (W^X+RELRO) + macOS __DATA_CONST (SG_READ_ONLY) + User TLS OK", "pietest")
            must_contain(out_pie, "[PIE-HARDENING] PASS", "pietest")

            out_bar = sess.send_cmd("barriertest")
            must_contain(out_bar, "[SMP-BARRIER] tsc_khz=", "barriertest")
            must_contain(out_bar, "rounds=1000 total_hits=2000 OK", "barriertest")
            must_contain(out_bar, "[BARRIER-TSC] PASS", "barriertest")

            out_kwx = sess.send_cmd("kwxtest")
            must_contain(out_kwx, "[HARDEN-KWX] cr0_wp=1 cr4_smep=1 text_rx=OK rodata_rnx=OK data_rwnx=OK", "kwxtest")
            must_contain(out_kwx, "[KWX] PASS", "kwxtest")

            out_smpsched = sess.send_cmd("smpschedtest")
            must_contain(out_smpsched, "[SMP-SCHED] cpus=2 tasks=4", "smpschedtest")
            must_contain(out_smpsched, "[SMP-SCHED] PASS", "smpschedtest")

            out_msix = sess.send_cmd("msixtest")
            must_contain(out_msix, "[MSIX] vec=0x50", "msixtest")
            must_contain(out_msix, "[MSIX] PASS", "msixtest")

            out_net = sess.send_cmd("nettest")
            must_contain(out_net, "[NET] virtio-net-pci mac=", "nettest")
            must_contain(out_net, "icmp_echo=OK", "nettest")
            must_contain(out_net, "[NET] PASS", "nettest")

            out_smap = sess.send_cmd("smaptest")
            must_contain(out_smap, "[SMAP] cr4_smap=1 fmask_ac=1 copy_user=OK kptr_reject=1 OK", "smaptest")
            must_contain(out_smap, "[SMAP] PASS", "smaptest")

            out_dhcp = sess.send_cmd("dhcptest")
            must_contain(out_dhcp, "[DHCP] lease=", "dhcptest")
            must_contain(out_dhcp, "gw=10.0.2.2", "dhcptest")
            must_contain(out_dhcp, "[DHCP] PASS", "dhcptest")

            out_fscrc = sess.send_cmd("fscrctest")
            must_contain(out_fscrc, "[FS-CRC] crc32c=0x", "fscrctest")
            must_contain(out_fscrc, "unlink=OK remount=OK", "fscrctest")
            must_contain(out_fscrc, "[FS-CRC] PASS", "fscrctest")

            out_ipc = sess.send_cmd("ipctest")
            must_contain(out_ipc, "[IPC] cpus=2 pipe_bytes=2048 msgs=256 sem_ops=256 checksum=OK", "ipctest")
            must_contain(out_ipc, "[IPC] PASS", "ipctest")

            out_cow = sess.send_cmd("cowtest")
            must_contain(out_cow, "[COW] refcnt=2->1 split=OK sole_upgrade=OK faults=2 OK", "cowtest")
            must_contain(out_cow, "[COW] PASS", "cowtest")

            out_tcp = sess.send_cmd("tcptest")
            must_contain(out_tcp, "[TCP] peer=10.0.2.100:8080 handshake=OK echo=22B fin=OK", "tcptest")
            must_contain(out_tcp, "[TCP] PASS", "tcptest")

            out_nvme = sess.send_cmd("nvmetest")
            must_contain(out_nvme, "[NVME-FAT32] blocks=4096 gpt=OK fat32=OK file=HELLO.TXT clusters=2 rw=OK", "nvmetest")
            must_contain(out_nvme, "[NVME-FAT32] PASS", "nvmetest")

            out_ist = sess.send_cmd("isttest")
            must_contain(out_ist, "[IST-GUARD] tss_ist1=0x", "isttest")
            must_contain(out_ist, "df_ist=1 nmi_ist=1 guard_page=OK", "isttest")
            must_contain(out_ist, "[IST-GUARD] PASS", "isttest")

            out_ucow = sess.send_cmd("ucowtest")
            must_contain(out_ucow, "[UCOW] mprotect=OK clone_refcnt=2->1 cow_split=OK isolated=OK reclaim=OK", "ucowtest")
            must_contain(out_ucow, "[UCOW] PASS", "ucowtest")

            out_ahci = sess.send_cmd("ahcitest")
            must_contain(out_ahci, "[AHCI-EXT2] port=0 sectors=2048 magic=0xEF53 file=hello.txt bytes=24 rw=OK", "ahcitest")
            must_contain(out_ahci, "[AHCI-EXT2] PASS", "ahcitest")

            out_rng = sess.send_cmd("rngtest")
            must_contain(out_rng, "[RNG] virtio-rng-pci samples=64B distinct=", "rngtest")
            must_contain(out_rng, "seeded=OK", "rngtest")
            must_contain(out_rng, "[RNG] PASS", "rngtest")

            out_rtc = sess.send_cmd("rtctest")
            must_contain(out_rtc, "[RTC] utc=", "rtctest")
            must_contain(out_rtc, "clock_realtime=OK", "rtctest")
            must_contain(out_rtc, "[RTC] PASS", "rtctest")

            out_sig = sess.send_cmd("sigtest")
            must_contain(out_sig, "[USIG] rt_sigaction=OK mask=OK siginfo=OK fpu=OK deliver=2 sigreturn=OK regs_preserved=OK", "sigtest")
            must_contain(out_sig, "[USIG] PASS", "sigtest")

            out_aslr = sess.send_cmd("aslrtest")
            must_contain(out_aslr, "[PIE-ASLR] bits=20 bias1=0x5555", "aslrtest")
            must_contain(out_aslr, "bias2=0x5555", "aslrtest")
            must_contain(out_aslr, "relro=OK wx=OK", "aslrtest")
            must_contain(out_aslr, "[ASLR] PASS", "aslrtest")

            out_vgpu = sess.send_cmd("vgputest")
            must_contain(out_vgpu, "[VGPU] virtio-gpu-pci display=", "vgputest")
            must_contain(out_vgpu, "res2d=64x64 flush=OK", "vgputest")
            must_contain(out_vgpu, "[VGPU] PASS", "vgputest")

            out_xhci = sess.send_cmd("xhcitest")
            must_contain(out_xhci, "[XHCI] ver=0x0100 ports=", "xhcitest")
            must_contain(out_xhci, "noop=OK slot=", "xhcitest")
            must_contain(out_xhci, "[XHCI] PASS", "xhcitest")

            out_xsave = sess.send_cmd("xsavetest")
            must_contain(out_xsave, "[XSAVE-AVX] cr4_osxsave=1 xcr0=0x7 area=832B ymm_hi128=OK ap_xcr0=0x7 OK", "xsavetest")
            must_contain(out_xsave, "[XSAVE-AVX] PASS", "xsavetest")

            out_umippku = sess.send_cmd("umippkutest")
            must_contain(out_umippku, "[UMIP-PKU] cr4_umip=1 fsgsbase=OK pke_pkru_pf=OK umip_gp=OK", "umippkutest")
            must_contain(out_umippku, "[UMIP-PKU] PASS", "umippkutest")

            out_slab = sess.send_cmd("slabtest")
            must_contain(out_slab, "[SLAB-BUDDY] buddy_orders=0..6 coalesce=OK slab_classes=8 dblfree_guard=OK seqlock_smp=512 waitq=OK", "slabtest")
            must_contain(out_slab, "[SLAB-BUDDY] PASS", "slabtest")

            out_v9p = sess.send_cmd("v9ptest")
            must_contain(out_v9p, "[V9P] tag=hostshare proto=9P2000.L read=24B write=16B qid=OK", "v9ptest")
            must_contain(out_v9p, "[V9P] PASS", "v9ptest")

            out_usbhid = sess.send_cmd("usbhidtest")
            must_contain(out_usbhid, "[USB-HID] port=", "usbhidtest")
            must_contain(out_usbhid, "vid=0x0627 pid=0x0001 class=3:1:1 cfg=1 OK", "usbhidtest")
            must_contain(out_usbhid, "[USB-HID] PASS", "usbhidtest")

            out_upipe = sess.send_cmd("upipetest")
            must_contain(out_upipe, "[UVFS-PIPE] uname=XuOS pipe_dup2=OK xufs_rw_seek=OK fstat=24B unlink=OK exit=0", "upipetest")
            must_contain(out_upipe, "[UVFS-PIPE] PASS", "upipetest")

            out_sw_vers = sess.send_cmd("sw_vers")
            must_contain(out_sw_vers, "ProductName:", "sw_vers")
            must_contain(out_sw_vers, "Darwin Kernel Version 24.0.0", "sw_vers")

            out_vm_stat = sess.send_cmd("vm_stat")
            must_contain(out_vm_stat, "Mach Virtual Memory Statistics:", "vm_stat")
            must_contain(out_vm_stat, "Pages stored in compressor (WKdm):", "vm_stat")
            must_contain(out_vm_stat, "CommPage shared RO VA:", "vm_stat")

            out_ioreg = sess.send_cmd("ioreg")
            must_contain(out_ioreg, "+-o MacPro7,1 <class IOPlatformExpertDevice", "ioreg")
            must_contain(out_ioreg, "VirtIOBlockStorage <class IOBlockStorageDriver", "ioreg")

            out_sysctl = sess.send_cmd("sysctl")
            must_contain(out_sysctl, "kern.ostype: Darwin", "sysctl")
            must_contain(out_sysctl, "hw.model: MacPro7,1", "sysctl")

            out_mach = sess.send_cmd("machtest")
            must_contain(out_mach, "[MACH] ports=R/S/SO rpc=OK ool_cow_4k=", "machtest")
            must_contain(out_mach, "cow_split=OK reclaim=OK", "machtest")
            must_contain(out_mach, "[MACH] PASS", "machtest")

            out_kq = sess.send_cmd("kqueuetest")
            must_contain(out_kq, "[KQUEUE] filters=READ/WRITE/TIMER/USER kevent64=OK oneshot=OK evts=", "kqueuetest")
            must_contain(out_kq, "[KQUEUE] PASS", "kqueuetest")

            out_gcd = sess.send_cmd("gcdtest")
            must_contain(out_gcd, "[GCD-QOS] cpus=2 qos=UI>IN>UT>BG serial_fifo=32 apply=64 sum=89440", "gcdtest")
            must_contain(out_gcd, "group_notify=OK", "gcdtest")
            must_contain(out_gcd, "[GCD-QOS] PASS", "gcdtest")

            out_cp = sess.send_cmd("commpagetest")
            must_contain(out_cp, "[COMMPAGE] va=0x7fffffe00000 ver=14 tsc_khz=", "commpagetest")
            must_contain(out_cp, "rdtsc_0syscall=OK ro_pf=OK sysctl=Darwin OK", "commpagetest")
            must_contain(out_cp, "[COMMPAGE] PASS", "commpagetest")

            out_iokit = sess.send_cmd("iokittest")
            must_contain(out_iokit, "[IOKIT] plane=IOService nodes=", "iokittest")
            must_contain(out_iokit, "dataq_wrap=24 OK", "iokittest")
            must_contain(out_iokit, "[IOKIT] PASS", "iokittest")

            out_apfs = sess.send_cmd("apfstest")
            must_contain(out_apfs, "[APFS] magic=NXSB/APSB fletcher64=OK xid=", "apfstest")
            must_contain(out_apfs, "snap_mount=OK", "apfstest")
            must_contain(out_apfs, "[APFS] PASS", "apfstest")

            out_cs = sess.send_cmd("codesigntest")
            must_contain(out_cs, "[CODESIGN] magic=0xfade0cc0/0xfade0c02 sha256=NIST_OK pages=2 cs_hard_kill=OK", "codesigntest")
            must_contain(out_cs, "[CODESIGN] PASS", "codesigntest")

            out_sbx = sess.send_cmd("sandboxtest")
            must_contain(out_sbx, "[SANDBOX] policy=Seatbelt profiles=3 tmp_w=ALLOW sys_w=EPERM pure_comp=OK", "sandboxtest")
            must_contain(out_sbx, "[SANDBOX] PASS", "sandboxtest")

            out_vmc = sess.send_cmd("vmcomptest")
            must_contain(out_vmc, "[VM-COMPRESS] algo=WKdm raw=16384B compressed=", "vmcomptest")
            must_contain(out_vmc, "pages=4 roundtrip=BIT_EXACT OK", "vmcomptest")
            must_contain(out_vmc, "[VM-COMPRESS] PASS", "vmcomptest")

            out_ld = sess.send_cmd("launchdtest")
            must_contain(out_ld, "[LAUNCHD] pid=1 bootstrap_svcs=7 windowserver=OK ondemand_activate=OK", "launchdtest")
            must_contain(out_ld, "[LAUNCHD] PASS", "launchdtest")

            out_ntf = sess.send_cmd("notifytest")
            must_contain(out_ntf, "[NOTIFY] shm_va=0x7fffffe00200 check_0syscall=OK state64=0xda2c0001 kqueue_push=OK", "notifytest")
            must_contain(out_ntf, "[NOTIFY] PASS", "notifytest")

            out_oslog = sess.send_cmd("oslogtest")
            must_contain(out_oslog, "[OSLOG-ULOCK] unfair_lock_smp=2500 owner_guard=OK qos_boost=9->33", "oslogtest")
            must_contain(out_oslog, "[OSLOG-ULOCK] PASS", "oslogtest")

            out_lctl = sess.send_cmd("launchctl")
            must_contain(out_lctl, "com.apple.WindowServer", "launchctl")

            out_log_cli = sess.send_cmd("log")
            must_contain(out_log_cli, "[com.apple.xnu]", "log")

            out_spawn = sess.send_cmd("spawn")
            must_contain(out_spawn, "[SCHED] Spawned dyn_worker tid=", "spawn")

            time.sleep(0.25)
            out_ps2 = sess.send_cmd("ps")
            must_contain(out_ps2, "dyn_worker", "ps2")
            m_dyn = re.search(r"dyn_worker=(\d+)", out_ps2)
            if not m_dyn or int(m_dyn.group(1)) <= 0:
                raise AssertionError(f"[ps2] Expected dyn_worker > 0, got:\n{out_ps2}")

            out_up1 = sess.send_cmd("uptime")
            m1 = re.search(r"PIT Ticks\s*:\s*(\d+)", out_info)
            m2 = re.search(r"Ticks=(\d+)", out_up1)
            if not m1 or not m2 or int(m2.group(1)) <= int(m1.group(1)):
                raise AssertionError(f"[uptime] Expected ticks to advance: {m1} -> {m2}")

            rc = sess.send_poweroff()
            if rc != 0:
                raise AssertionError(f"[poweroff] Expected QEMU exit code 0, got {rc}")

            with open(disk, "rb") as f:
                disk_after = f.read()
            if disk_after[512:536] != b"XU-OS-VIRTIO-BLK-DMA-OK!":
                raise AssertionError(
                    f"[disk] Expected VirtIO-Blk DMA write persisted at sector 1, got {disk_after[512:540]!r}"
                )

            persisted = subprocess.check_output([sys.executable, mkdisk, "--read", disk, "/tmp/persist.txt"])
            if persisted != b"XUFS-PERSIST-OK":
                raise AssertionError(f"[xufs] Expected /tmp/persist.txt == b'XUFS-PERSIST-OK', got {persisted!r}")

            guest_9p_out = os.path.join(hostshare_dir, "guest_out.txt")
            if not os.path.exists(guest_9p_out):
                raise AssertionError(f"[v9p] Expected {guest_9p_out} written by guest via 9P2000.L")
            with open(guest_9p_out, "rb") as gf:
                guest_9p_bytes = gf.read()
            if guest_9p_bytes != b"XUOS-9P-WRITE-OK":
                raise AssertionError(
                    f"[v9p] Expected guest_out.txt == b'XUOS-9P-WRITE-OK', got {guest_9p_bytes!r}"
                )

            print(sess.full_log)
            print(
                "VERIFICATION PASSED: All 60 kernel subsystems (incl. Apple XNU Mach IPC/OOL CoW, "
                "Darwin BSD kqueue/kevent64, Grand Central Dispatch 4-Band QoS & Dual-Core Workqueues, "
                "XNU 64-bit CommPage 0-Syscall RDTSC & Darwin sysctl, Apple IOKit IORegistry & IOSharedDataQueue, "
                "APFS Fletcher-64 & CoW Snapshots, Apple Code Signing SHA-256 & CS_KILL, Seatbelt MAC Sandbox, "
                "WKdm VM Page Compressor, launchd PID-1 Bootstrap, libnotify 0-Syscall CommPage, os_unfair_lock & os_log, "
                "XSAVE/XRSTOR 256-bit AVX/AVX2, CR4.UMIP+FSGSBASE+PKU/PKRU, "
                "Buddy+8-Class Slab+SMP SeqLock/WaitQueue, VirtIO-9P 9P2000.L, USB 3.0 xHCI HID Boot Keyboard, "
                "Ring 3 POSIX Pipe/dup2/uname/XuFS VFS, Kernel W^X+SMEP+SMAP, User mprotect+CoW #PF, Ring 3 POSIX Signals, "
                "PIE ASLR+Reloc, TSS IST1+Guard Page, Dual-Core SMP Scheduler & Pipe IPC, Real MSI-X IRQ, "
                "VirtIO-Net ARP/ICMP/DHCPv4/TCP, VirtIO-GPU 2D, PCIe NVMe+GPT+FAT32, PCIe SATA AHCI+ext2, "
                "VirtIO-PCI RNG, CMOS RTC, XuFS CRC32C/Unlink, Static-PIE RELRO, Mach-O __DATA_CONST, and User TLS) verified in QEMU!"
            )
            return 0
        finally:
            sess.close()


if __name__ == "__main__":
    sys.exit(main())
