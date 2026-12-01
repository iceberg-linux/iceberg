# Hardware support

Iceberg targets x86_64 hardware, including machines that are old enough that
current mainstream distributions feel slow.

## Minimum and recommended

| Variant | Minimum RAM | Recommended RAM | Disk |
| --- | --- | --- | --- |
| Console | 1 GB | 2 GB | 20 GB |
| LXQt | 2 GB | 2–4 GB | 20 GB |
| GNOME | 4 GB | 8 GB | 25 GB |
| KDE Plasma | 4 GB | 8 GB | 25 GB |

The running system requirements above are separate from the live installer.
The live ISO runs a graphical session and pulls the chosen image into RAM-backed
live storage before installing; 6–8 GiB of RAM is recommended for installation.
The installed system itself runs comfortably in the minimum figures above.

The installer requires 20 GiB of free space. An update needs room for a second
deployment; `iceberg-update` refuses to start with less than 2 GiB free on
`/sysroot`.

## Firmware and boot

- UEFI is required. Secure Boot is not configured by Iceberg; disable it or
  enroll your own keys if the firmware enforces it.
- Legacy BIOS is unsupported unless `allow_bios: true` is set explicitly.
- The ESP is 1 GiB, which is enough for the kernel, initramfs and bootloader
  entries used by bootc.

## Graphics

- Intel integrated graphics, AMD GPUs and NVIDIA GPUs supported by Fedora's
  open-source drivers work out of the box.
- NVIDIA's proprietary driver is not part of the image. It requires a layered
  image or a vendor-specific build.
- The live ISO includes a `nomodeset` boot entry for machines with problematic
  graphics.

## Wireless and Bluetooth

- `NetworkManager`, `wpa_supplicant`, `iw`, `wireless-regdb` and
  `linux-firmware` are installed.
- Bluetooth is enabled by default through `bluetooth.service`.
- Some Broadcom and Realtek devices need firmware that Fedora does not
  redistribute; these are not supported.

## Power management

- TLP is enabled and `power-profiles-daemon` is masked so only one power policy
  runs.
- zram provides compressed RAM swap sized at half of RAM, capped at 4 GiB. There
  is no disk swap by default.
- `fstrim.timer` trims SSDs weekly.

## Virtual machines

- QEMU/KVM, VirtualBox and VMware guests are supported. `qemu-guest-agent` is
  enabled for QEMU.
- The live ISO and installed system both include virtio drivers through the
  Fedora kernel.
- Nested virtualization depends on the host firmware and is not guaranteed.

## Unsupported hardware

- 32-bit x86, ARM, RISC-V and other non-x86_64 architectures.
- Machines without UEFI (unless explicitly overridden).
- Devices requiring out-of-tree kernel modules that are not packaged by Fedora.
- Systems with less than 1 GB RAM.
