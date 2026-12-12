# Hardware support

Iceberg targets x86_64 hardware, including machines that are old enough that
current mainstream distributions feel slow.

## Minimum and recommended

| Variant | Minimum RAM | Recommended RAM | Disk |
| --- | --- | --- | --- |
| Console | 1 GB | 2 GB | 20 GB |
| LXQt | 2 GB | 2–4 GB | 40 GB |
| GNOME | 4 GB | 8 GB | 40 GB |
| KDE Plasma | 4 GB | 8 GB | 40 GB |

The running system requirements above are separate from the live installer.
The live ISO boots to a text console and runs the dialog installer; no graphical
session is needed. The installer streams the selected image to disk-backed
temporary storage or directly into the target and keeps its own memory use
bounded, so the live session no longer needs RAM sized for the whole image.
The installed system itself runs comfortably in the minimum figures above.
All four editions, including GNOME and KDE Plasma, have also been installed and
booted in a 2 GiB guest; the 4 GiB figure for those desktops is the recommended
minimum for daily use, not a hard installer limit. Measured live-installer
memory figures are in [testing.md](testing.md); do not treat them as a
guarantee for untested editions or hardware.

The installer requires 20 GiB of free space; 40 GiB is recommended for the
desktop editions because the image is staged on the target while it is
imported. Temporary storage for the download needs at least 8 GiB, or about
1.15 times the compressed image size plus 192 MiB if that is larger. An update
needs room for a second deployment; `iceberg-update` refuses to start with less
than 2 GiB free on `/sysroot`.

## Firmware and boot

- UEFI is required.
- Secure Boot is supported with the Microsoft-signed Fedora shim,
  Fedora-signed GRUB and a signed kernel. The live ISO and the installed system
  boot with Secure Boot enabled when the firmware trusts the Microsoft
  third-party CA; no MOK enrollment or custom keys are required.
- Firmware whose key database does not include the Microsoft third-party CA
  still needs Secure Boot disabled or custom keys enrolled.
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
