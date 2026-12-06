# Known limitations

Iceberg is a complete but deliberately scoped distribution. The following
limitations are real and are not hidden behind marketing language.

## Installer and platform

- **UEFI only by default.** Legacy BIOS requires `allow_bios: true` and is
  unsupported.
- **x86_64 only.** There are no ARM, RISC-V or 32-bit images.
- **Online installation.** The installer pulls the selected image from a
  registry. There is no offline ISO with every desktop embedded.
- **No Secure Boot signing.** The bootloader is unsigned; Secure Boot must be
  disabled or keys enrolled manually.
- **Single-disk installation.** The installer does not configure RAID, LUKS,
  LVM or multi-disk Btrfs. Encryption is not offered yet.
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
- The installer pulls the selected image into live storage before installing.
  The live root is RAM-backed, so the live session needs enough memory to stage
  the image: 8 GiB for the console edition, 12 GiB for LXQt or GNOME and 16 GiB
  for KDE. The installed system itself is much lighter; the console and LXQt
  variants run in far less. The automated harness keeps the container store on
  a scratch disk, so its 4 GiB guests do not reflect the real requirement.
- If the live session runs out of space during the pull, the installer reports
  it explicitly. Booting with more RAM or using the automated harness's scratch
  disk avoids it; the target disk is not written until the image is staged.
  Import scratch files are kept on the target, so a later "no space left"
  message means the target disk is too small.
- The installer's automated test mode reads a small `ICBAUTOTEST` volume; it
  is shipped in the live image and is intended only for automated testing.

## Verification

- Full QEMU install, update and rollback verification depends on a working UEFI
  firmware setup and a reachable registry. The current status of each check is
  recorded in [testing.md](testing.md).
- Hardware coverage is necessarily limited; see [hardware.md](hardware.md).

## Not yet implemented

- LUKS full-disk encryption.
- Secure Boot key enrollment.
- Offline/local installation media containing the target images.
- Snapper or similar `/var` snapshot integration.
- A graphical first-boot setup wizard.
- Automated image signing and SBOM publication.
