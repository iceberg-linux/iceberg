# Known limitations

Iceberg is a complete but deliberately scoped distribution. The following
limitations are real and are not hidden behind marketing language.

## Installer and platform

- **UEFI only by default.** Legacy BIOS requires `allow_bios: true` and is
  unsupported.
- **x86_64 only.** There are no ARM, RISC-V or 32-bit images.
- **One image per offline ISO.** Offline ISOs are available for each edition,
  but each one carries a single edition. The online ISO can install any of the
  four editions but needs network access to the registry. The console offline
  ISO is the only offline edition validated end-to-end so far.
- **Secure Boot uses the Microsoft-trusted chain.** The ISO and installed system
  boot through the signed shim, GRUB and a Fedora-signed kernel, so Secure Boot
  can stay enabled. Firmware that does not trust the Microsoft third-party CA
  needs manual key enrollment, which the installer does not automate.
- **Single-disk installation.** The installer supports one target disk with
  optional LUKS2 encryption on the root partition. It does not configure RAID,
  LVM or multi-disk Btrfs.
- **No automatic dual-boot configuration.** It will not detect or preserve
  another operating system's bootloader.

## Storage

- Root is Btrfs by default; ext4 and XFS are accepted but do not get the
  subvolume layout or snapshot directory.
- No swap partition or swapfile. zram provides compressed RAM swap only.
- `/var/home` is used instead of `/home`, matching bootc conventions. Some
  third-party scripts assume `/home`.
- No built-in snapshot/rollback tooling for `/var`. Rollback applies to the OS
  deployment only.

## Desktops

- One desktop per image. There is no package-level desktop mixing.
- GNOME and KDE are not stripped down for very low RAM; LXQt is the low-resource
  option.
- NVIDIA proprietary drivers, codecs with patent restrictions and some
  firmware are not included.
- Flatpak applications are the supported way to add GUI software; the base
  image does not include a general-purpose package manager workflow.

## Updates

- Updates require network access to the registry.
- `iceberg-update` uses `bootc upgrade --apply`, which reboots automatically.
- Only the immediately previous deployment is available through
  `iceberg-rollback`; older entries may remain in the boot menu but are not
  managed by the helper.
- There is no delta-update optimization beyond what bootc/containers provide.

## Live environment

- The live session is not persistent.
- The live image is console-first: it runs the dialog installer on tty1 and does
  not start a graphical desktop, regardless of the edition being installed.
- The installer downloads the selected image from the registry, or installs the
  image bundled in an offline ISO. The image is never loaded into RAM: it is
  streamed to a disk-backed staging area or directly into the target, or read
  from the ISO. Staged and offline modes verify the manifest and every layer
  before the target is partitioned. Direct mode (no second disk) partitions the
  target before the download and cannot verify the image first; the TUI warns
  before using it. An offline ISO contains one edition; it does not provide
  updates after installation.
- If temporary storage is too small, the installer refuses to start and the
  target is not modified. If the target fills during the import, the installer
  reports it explicitly; the target needs room for the deployment and the
  import scratch files. A later "no space left" message means the target disk
  is too small.
- The installer's automated test mode reads a small `ICBAUTOTEST` volume; it
  is shipped in the live image and is intended only for automated testing.

## Verification

- Full QEMU install, update and rollback verification depends on a working UEFI
  firmware setup and a reachable registry. The current status of each check is
  recorded in [testing.md](testing.md).
- Hardware coverage is necessarily limited; see [hardware.md](hardware.md).

## Not yet implemented

- Secure Boot key enrollment for firmware that does not trust the Microsoft
  third-party CA.
- Snapper or similar `/var` snapshot integration.
- A graphical first-boot setup wizard.
- Automated image signing and SBOM publication.
