XU ?= xu
CROSS_AS ?= x86_64-elf-as
CROSS_LD ?= x86_64-elf-ld
CROSS_OBJCOPY ?= x86_64-elf-objcopy
QEMU ?= qemu-system-x86_64
PYTHON ?= python3

XU_SRCS := main.xu serial.xu idt.xu pmm.xu vmm.xu heap.xu sched.xu user.xu exec_vfs.xu blk.xu fs.xu font.xu fb.xu input.xu gui.xu shell.xu substrate.xu smp.xu pci.xu net.xu ipc.xu nvme.xu ahci.xu rng.xu rtc.xu vgpu.xu xhci.xu xsave.xu harden.xu slab.xu v9p.xu commpage.xu mach.xu kqueue.xu gcd.xu iokit.xu apfs.xu codesign.xu sandbox.xu vm_compress.xu launchd.xu darwin_notify.xu oslog.xu kmeta/mod.xu
DESKTOP_SRCS := userprog/desktop/main.xu userprog/desktop/xdf_sw.xu userprog/desktop/aqua_wm.xu userprog/desktop/aqua_ux.xu userprog/desktop/xu.xun
CPU_FLAGS := max

.PHONY: all qemu gui gui-console verify clean check debug

all: build/os.elf build/disk.img build/nvme.img build/sata.img

debug: build/os64_dbg.elf

build/kernel_xu_dbg.o: $(XU_SRCS) xu.xun | build
	$(XU) build --profile=freestanding --target=x64-none --no-sse -g --emit-obj . -o build/kernel_xu_dbg.o

build/os64_dbg.elf: build/boot.o build/kernel_xu_dbg.o arch/x86_64/linker.ld
	$(CROSS_LD) -T arch/x86_64/linker.ld -z max-page-size=0x1000 -nostdlib build/boot.o build/kernel_xu_dbg.o -o build/os64_dbg.elf

build:
	mkdir -p build

HOST_XU_ROOT ?= $(abspath ../xu)
HOST_XU_LINUX_BIN ?= $(HOST_XU_ROOT)/bin/platform/linux-x64/xu

build/hostshare/hello_host.txt: build/hostshare/bin/xu | build
	mkdir -p build/hostshare/bin build/hostshare/cache build/hostshare/tmp
	printf 'XUOS-9P2000L-HOST-SEED!\n' > build/hostshare/hello_host.txt

build/hostshare/bin/xu: $(HOST_XU_LINUX_BIN) | build
	mkdir -p build/hostshare/bin build/hostshare/cache build/hostshare/tmp
	cp -f "$(HOST_XU_LINUX_BIN)" build/hostshare/bin/xu && chmod 755 build/hostshare/bin/xu
	@if [ -d "$(HOST_XU_ROOT)/src" ]; then \
		rsync -a --delete "$(HOST_XU_ROOT)/src/" build/hostshare/src/; \
	fi

build/kernel_xu.o: $(XU_SRCS) xu.xun | build
	XU_SYMMAP=build/kernel_xu.symmap $(XU) build --profile=freestanding --target=x64-none --chip=x86-64-generic --no-sse --emit-obj . -o build/kernel_xu.o

build/user_hello.o: userprog/hello.xu | build
	$(XU) build --profile=freestanding --target=x64-none --chip=x86-64-generic --emit-obj userprog/hello.xu -o build/user_hello.o

build/hello.elf: build/user_hello.o userprog/linker.ld
	$(CROSS_LD) -T userprog/linker.ld -z max-page-size=0x1000 -nostdlib build/user_hello.o -o build/hello.elf

build/user_fault.o: userprog/fault.xu | build
	$(XU) build --profile=freestanding --target=x64-none --chip=x86-64-generic --emit-obj userprog/fault.xu -o build/user_fault.o

build/fault.elf: build/user_fault.o userprog/linker.ld
	$(CROSS_LD) -T userprog/linker.ld -z max-page-size=0x1000 -nostdlib build/user_fault.o -o build/fault.elf

build/user_vfs_ipc.o: userprog/vfs_ipc.xu | build
	$(XU) build --profile=freestanding --target=x64-none --chip=x86-64-generic --emit-obj userprog/vfs_ipc.xu -o build/user_vfs_ipc.o

build/vfs_ipc.elf: build/user_vfs_ipc.o userprog/linker.ld
	$(CROSS_LD) -T userprog/linker.ld -z max-page-size=0x1000 -nostdlib build/user_vfs_ipc.o -o build/vfs_ipc.elf

build/user_darwin_xnu.o: userprog/darwin_xnu.xu | build
	$(XU) build --profile=freestanding --target=x64-none --chip=x86-64-generic --emit-obj userprog/darwin_xnu.xu -o build/user_darwin_xnu.o

build/darwin_xnu.elf: build/user_darwin_xnu.o userprog/linker.ld
	$(CROSS_LD) -T userprog/linker.ld -z max-page-size=0x1000 -nostdlib build/user_darwin_xnu.o -o build/darwin_xnu.elf

build/linux_app: userprog/guest_cli.xu | build
	$(XU) build --target=linux-x64 userprog/guest_cli.xu -o build/linux_app

build/macos_app: userprog/guest_cli.xu | build
	$(XU) build --target=macos-x64 userprog/guest_cli.xu -o build/macos_app

build/desktop_linux: $(DESKTOP_SRCS) | build
	$(XU) build --target=linux-x64 userprog/desktop -o build/desktop_linux

build/desktop_macos: $(DESKTOP_SRCS) | build
	$(XU) build --target=macos-x64 userprog/desktop -o build/desktop_macos

build/boot.o: arch/x86_64/boot.S | build
	$(CROSS_AS) --64 arch/x86_64/boot.S -o build/boot.o

build/os64.elf: build/boot.o build/kernel_xu.o arch/x86_64/linker.ld
	$(CROSS_LD) -T arch/x86_64/linker.ld -z max-page-size=0x1000 -nostdlib build/boot.o build/kernel_xu.o -o build/os64.elf

build/os.elf: build/os64.elf
	$(CROSS_OBJCOPY) -O elf32-i386 build/os64.elf build/os.elf

build/disk.img: build/hello.elf build/fault.elf build/vfs_ipc.elf build/darwin_xnu.elf build/linux_app build/macos_app build/desktop_linux build/desktop_macos assets/font.ttf scripts/mkdisk.py | build
	$(PYTHON) scripts/mkdisk.py build/disk.img \
		/bin/hello.elf=build/hello.elf \
		/bin/fault.elf=build/fault.elf \
		/bin/vfs_ipc.elf=build/vfs_ipc.elf \
		/bin/darwin_xnu.elf=build/darwin_xnu.elf \
		/bin/linux_app=build/linux_app \
		/bin/macos_app=build/macos_app \
		/bin/desktop_linux=build/desktop_linux \
		/bin/desktop_macos=build/desktop_macos \
		/etc/font.ttf=assets/font.ttf

build/nvme.img: scripts/mkfat32.py | build
	$(PYTHON) scripts/mkfat32.py build/nvme.img

build/sata.img: scripts/mkext2.py | build
	$(PYTHON) scripts/mkext2.py build/sata.img

check:
	$(XU) check --target=x64-none .
	$(XU) check --target=x64-none userprog/vfs_ipc.xu
	$(XU) check --target=x64-none userprog/darwin_xnu.xu
	$(XU) check userprog/desktop

qemu: build/os.elf build/disk.img build/nvme.img build/sata.img build/hostshare/hello_host.txt
	$(QEMU) -m 256M -cpu $(CPU_FLAGS) -smp 2 -kernel build/os.elf -drive file=build/disk.img,if=none,format=raw,id=hd0 -device virtio-blk-pci,drive=hd0 -drive file=build/nvme.img,if=none,format=raw,id=nvme0 -device nvme,serial=xuos0,drive=nvme0 -drive file=build/sata.img,if=none,format=raw,id=sata0 -device ich9-ahci,id=ahci -device ide-hd,drive=sata0,bus=ahci.0 -device virtio-rng-pci -device virtio-gpu-pci -device qemu-xhci,id=xhci -device usb-kbd,bus=xhci.0 -fsdev local,id=fsdev0,path=build/hostshare,security_model=none -device virtio-9p-pci,fsdev=fsdev0,mount_tag=hostshare -netdev user,id=n0 -device virtio-net-pci,netdev=n0 -serial stdio -display none -no-reboot

gui: build/os.elf build/disk.img build/nvme.img build/sata.img build/hostshare/hello_host.txt
	$(QEMU) -accel tcg,thread=multi -M pc,vmport=on -m 256M -cpu $(CPU_FLAGS) -smp 2 -vga std -global VGA.refresh_rate=120 -display cocoa,show-cursor=off -kernel build/os.elf -append ui -drive file=build/disk.img,if=none,format=raw,id=hd0 -device virtio-blk-pci,drive=hd0 -drive file=build/nvme.img,if=none,format=raw,id=nvme0 -device nvme,serial=xuos0,drive=nvme0 -drive file=build/sata.img,if=none,format=raw,id=sata0 -device ich9-ahci,id=ahci -device ide-hd,drive=sata0,bus=ahci.0 -device virtio-rng-pci -device virtio-gpu-pci -device qemu-xhci,id=xhci -fsdev local,id=fsdev0,path=build/hostshare,security_model=none -device virtio-9p-pci,fsdev=fsdev0,mount_tag=hostshare -netdev user,id=n0 -device virtio-net-pci,netdev=n0 -serial stdio -no-reboot

gui-console: build/os.elf build/disk.img build/nvme.img build/sata.img build/hostshare/hello_host.txt
	$(QEMU) -accel tcg,thread=multi -M pc,vmport=on -m 256M -cpu $(CPU_FLAGS) -smp 2 -vga std -global VGA.refresh_rate=120 -display cocoa,show-cursor=off -kernel build/os.elf -drive file=build/disk.img,if=none,format=raw,id=hd0 -device virtio-blk-pci,drive=hd0 -drive file=build/nvme.img,if=none,format=raw,id=nvme0 -device nvme,serial=xuos0,drive=nvme0 -drive file=build/sata.img,if=none,format=raw,id=sata0 -device ich9-ahci,id=ahci -device ide-hd,drive=sata0,bus=ahci.0 -device virtio-rng-pci -device virtio-gpu-pci -device qemu-xhci,id=xhci -device usb-kbd,bus=xhci.0 -fsdev local,id=fsdev0,path=build/hostshare,security_model=none -device virtio-9p-pci,fsdev=fsdev0,mount_tag=hostshare -netdev user,id=n0 -device virtio-net-pci,netdev=n0 -serial stdio -no-reboot

verify: build/os.elf build/disk.img build/nvme.img build/sata.img
	$(PYTHON) scripts/verify_qemu.py

clean:
	rm -rf build
