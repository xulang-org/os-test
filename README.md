# Xu OS Test Kernel (`os-test`)

A freestanding x86_64 Long Mode microkernel written in **Xu (`--profile=freestanding --target=x64-none --no-sse`, Xu v0.15.0+)**, featuring 42 verified subsystems: Kernel `W^X` (4 KiB `.text`/`.rodata`/`.data`) + `CR0.WP` + `CR4.SMEP` + `CR4.SMAP` (`FMASK.AC` + `STAC`/`CLAC` safe user copy, `smaptest`) + TSS `IST1` (`#DF`/`#NMI`) & Guard Page (`isttest`) + Frame-Pointer Backtrace (`kwxtest`), physical page refcounting + kernel Copy-on-Write `#PF` (`cowtest`) + real `sys_mprotect` & cross-`CR3` Ring 3 CoW clone (`ucowtest`), Ring 3 POSIX signal delivery & recovery (`rt_sigaction`/`rt_sigprocmask`/pending queue/`SA_SIGINFO`/512B `FXSAVE` sigframe/`rt_sigreturn`, `sigtest`), Static-PIE (`ET_DYN` + strict W^X + Full RELRO + 20-bit randomized ASLR & `R_X86_64_RELATIVE`, `pietest`/`aslrtest`) & macOS `__DATA_CONST` (`SG_READ_ONLY`) Dual-ABI Ring 3 execution with per-process TLS (`FS_BASE`/`GS_BASE`), VirtIO 1.0 Modern PCI MMIO block storage with real MSI-X hardware interrupt delivery (`vec=0x50`, `msixtest`) and XuFS Castagnoli CRC32C / `truncate` / `unlink` reclamation (`fscrctest`), PCIe NVMe controller + GPT CRC32 + multi-cluster FAT32 reader (`nvmetest`), PCIe SATA AHCI controller + ext2 reader (`ahcitest`), `virtio-rng-pci` hardware entropy (`rngtest`), `virtio-gpu-pci` 2D scanout & flush (`vgputest`), PCIe USB xHCI controller (`xhcitest`), CMOS RTC UTC wall-clock (`CLOCK_REALTIME`, `rtctest`), `virtio-net-pci` Modern 1.0 driver with zero-heap Ethernet/ARP/IPv4/ICMP ping (`nettest`), live DHCPv4 client (`dhcptest`) and live TCPv4 client (`tcptest`), real dual-core SMP (`-smp 2`) with dual-core cooperative scheduler (`smpschedtest`), cross-core Kernel Pipe + Counting Semaphore IPC (`ipctest`), cross-core TLB Shootdown, HPET clock, HPET-calibrated TSC, dual-core sense-reversing SMP Barrier, `FXSAVE`/`FXRSTOR` FPU state, AP Job Queue, and autonomous AP periodic LAPIC timer, plus a `1280×800` `#ui/widgets` Ring 3 graphical desktop and QEMU `vmmouse` pointer integration.

## Features & Architecture

- **Boot & Trap Trampoline (`arch/x86_64/boot.S`, `linker.ld`)**:
  - Multiboot1 header -> 32-bit protected mode -> 64-bit Long Mode (`CR3`, `PAE`, `EFER.LME`, `GDT64`, SSE2), plus Bochs VBE (`1280×800×32` linear framebuffer) and QEMU `vmmouse` VMware backdoor helpers.
  - Directly linked via `x86_64-elf-ld` with Xu's freestanding relocatable ELF64 object (`xu build --emit-obj ... -o build/kernel_xu.o`) across `W^X` `PT_LOAD` segments (`R E`, `R  `, `RW `).
  - 48-vector exception/IRQ trampoline matching `#core/task.TrapFrame` (176 bytes), dispatching to `@export("xu_trap_handler")` and switching `RSP` on preemption before `iretq`.

- **Kernel Subsystems (`--profile=freestanding --target=x64-none`)**:
  - `main.xu`: Kernel entry, boot command-line dispatch (`-append ui` launches the graphical desktop directly), and `@panic_handler` freestanding panic hook.
  - `serial.xu`: COM1 (`0x3F8`) 16550 UART driver with IRQ4 RX ring buffer and `IrqSpinlock` protection.
  - `idt.xu`: 48-vector IDT (`#core/arch.IdtEntry`), TSS `IST1` (`#DF`/`#NMI`) stack routing + Guard Page (`isttest`), 8259A PIC remap (`32..47`), 8254 PIT 100 Hz timer, kernel & user `#PF` demand paging / CoW dispatch, Ring 3 exception containment, and PS/2 keyboard (`IRQ1`) + mouse (`IRQ12`) IRQ handlers.
  - `pmm.xu`: 4 KiB physical frame bitmap + refcount allocator (`0x00800000..128 MiB`) with `#core/sync.IrqSpinlock` RAII guards.
  - `vmm.xu`: 4-level x86_64 paging (`IA32_EFER.NXE` `W^X`/NX enforcement, per-process isolated `user_pml4` create/destroy, `CR3` switch, 2 MiB identity pages + 4 KiB dynamic page tables, `invlpg`, demand `#PF` mapping, Copy-on-Write split & sole-owner upgrade `cowtest`).
  - `heap.xu`: First-fit kernel heap (`kmalloc`/`kfree`) with 16-byte aligned payloads and bidirectional block coalescing.
  - `sched.xu`: Preemptive round-robin scheduler (50 ms quantum, sleep/wake queue, dynamic task spawn/exit) + cooperative `#core/task.switch_context`.
  - `user.xu`, `userprog/*.xu`: 64-bit GDT/TSS (`rsp0` + dedicated `ist1`), `SYSCALL`/`SYSRET` MSRs (`swapgs`), per-process Ring 3 TLS (`MSR_IA32_FS_BASE`/`GS_BASE`), `#core/elf` Static-PIE (`ET_DYN` + `R_X86_64_RELATIVE` + strict `W^X` + Full `PT_GNU_RELRO`) ELF64 loader + Mach-O 64-bit (`__DATA_CONST` `SG_READ_ONLY` + `_clock_gettime` GOT bind) loader with `NX` & per-process `CR3` isolation, Dual-ABI syscall translation (Linux x86_64 ELF64 + macOS x86_64 Mach-O), coalescing Ring 3 `mmap` arena with demand paging, VFD virtual files (`/dev/fb0`, `/dev/vmmouse`, `/etc/font.ttf`, `/proc/xufs`, `/proc/app_out`, `/proc/cmd`), and nested Ring 3 child execution (`user_exec_subapp`).
  - `blk.xu`, `fs.xu`, `pci.xu`, `nvme.xu`, `ahci.xu`, `rng.xu`, `rtc.xu`, `vgpu.xu`, `xhci.xu`, `net.xu`: Real `#core/virtio.VirtioPciBlkDriver` (VirtIO 1.0 Modern PCI MMIO Capabilities + Legacy I/O fallback) + real PCI MSI-X vector `0x50` hardware IRQ delivery (`msixtest`), `#core/pci` recursive bridge enumeration/capability & 64-bit BAR inspection (`lspci`, `pcitest`), PCIe NVMe controller driver + GPT CRC32 + multi-cluster FAT32 reader (`nvmetest`), PCIe SATA AHCI controller + ext2 reader (`ahcitest`), `virtio-rng-pci` hardware entropy + CSPRNG seeding (`rngtest`), `virtio-gpu-pci` 2D scanout & flush (`vgputest`), PCIe USB xHCI controller Command/Event Ring + root port scan (`xhcitest`), CMOS RTC UTC wall-clock & `CLOCK_REALTIME` (`rtctest`), persistent `XuFS` filesystem on VirtIO-Blk (`build/disk.img`) with CRC32C integrity, `truncate`, and `unlink` sector reclamation (`fscrctest`), and `virtio-net-pci` Modern 1.0 Ethernet/ARP/IPv4/ICMP ping (`nettest`) + live DHCPv4 client (`dhcptest`) + live TCPv4 client (`tcptest`) against QEMU SLIRP.
  - `substrate.xu`, `smp.xu`, `ipc.xu`: Low-level OS primitives (`@weak`, `@naked`, `@interrupt`, register-operand inline `asm`, atomics) and dual-core SMP bring-up via `#core/acpi` MADT/FADT/HPET, IOAPIC, INIT-SIPI-SIPI AP trampoline (`@noreturn`), per-CPU `MSR_IA32_GS_BASE`, `TicketLock` 8-slot AP Job Queue, dual-core 4-task cooperative scheduler (`smpschedtest`), cross-core zero-heap Kernel Pipe + Counting Semaphore IPC (`ipctest`), LAPIC Fixed IPI (`0x82`), AP autonomous periodic LAPIC Timer (`0x83`), cross-core TLB Shootdown IPI (`0x84`, `tlbtest`), HPET clock & `FXSAVE`/`FXRSTOR` (`hpettest`), and dual-core sense-reversing SMP Barrier + HPET-calibrated TSC (`barriertest`).
  - `fb.xu`, `font.xu`, `input.xu`, `gui.xu`: `1280×800×32` diff-only double-buffered framebuffer with cursor overlay, QEMU `vmmouse` 1:1 absolute pointer, lossless PS/2 draining, and interactive `1280×800` kernel shell desktop.
  - `shell.xu`: Interactive UART shell (`help`, `info`, `mem`, `ps`, `uptime`, `vmtest`, `heaptest`, `usertest`, `blktest`, `ls`, `cat`, `fstest`, `elftest`, `pftest`, `linuxtest`, `mactest`, `uitest`, `subtest`, `smptest`, `lspci`, `pcitest`, `tlbtest`, `hpettest`, `pietest`, `barriertest`, `kwxtest`, `smpschedtest`, `msixtest`, `nettest`, `smaptest`, `dhcptest`, `fscrctest`, `ipctest`, `cowtest`, `tcptest`, `nvmetest`, `isttest`, `ucowtest`, `ahcitest`, `rngtest`, `rtctest`, `sigtest`, `aslrtest`, `vgputest`, `xhcitest`, `spawn`, `gui`, `ui`, `uimac`, `selftest`, `poweroff`).

- **Ring 3 `#ui/widgets` Graphical Desktop (`userprog/desktop/`)**:
  - Compiled as both unmodified Linux ELF64 (`/bin/desktop_linux`) and macOS Mach-O (`/bin/desktop_macos`) targets from the exact same `#ui/widgets` source (`main.xu`, `xdf_sw.xu`).
  - Uses `widgets.hostless_screen(1280.0, 800.0)` and `xdf_sw.xu` (a 4×AA XDF1 software rasterizer with TrueType Lato `/etc/font.ttf` glyph atlas caching) to render System Overview, XuFS Explorer (with nested Ring 3 `/bin/linux_app` & `/bin/macos_app` execution + `/proc/app_out` output capture), and interactive Widget Showcase controls.

## Prerequisites

- Xu toolchain (`XU` defaults to `xu` v0.15.0+ from `PATH`)
- `x86_64-elf-as`, `x86_64-elf-ld`, `x86_64-elf-objcopy`
- `qemu-system-x86_64`
- `python3`

## Build, Run & Verify

```bash
# Type-check kernel + Ring 3 #ui/widgets desktop
make check

# Build kernel (build/os.elf), VirtIO disk (build/disk.img), NVMe FAT32 (build/nvme.img), and AHCI ext2 (build/sata.img)
make

# Run automated 42-check full QEMU verification suite
make verify

# Launch interactive 1280x800 QEMU Cocoa GUI (boots straight into Ring 3 desktop)
make gui

# Launch headless UART shell in QEMU
make qemu
```

## Assets & License

- `assets/font.ttf`: **Lato Regular** by Łukasz Dziedzic, licensed under the **SIL Open Font License 1.1** (see `assets/FONT_LICENSE.txt`).
