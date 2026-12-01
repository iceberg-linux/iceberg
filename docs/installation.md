# Installing Iceberg Linux

## Requirements

- x86_64 machine with UEFI firmware (legacy BIOS is unsupported by default).
- At least 20 GiB of free disk space on the target disk. The installer refuses
  smaller targets.
- At least 2 GiB of RAM to run the installed LXQt system; 4 GiB is recommended
  for GNOME and KDE Plasma. The live installer also stages the downloaded image
  in RAM, so 6–8 GiB of RAM is recommended while installing.
- Wired or wireless network access. The installer pulls the selected image from
  `ghcr.io` during installation.
- A target disk whose contents may be erased. The installer validates that the
  target does not already contain an operating system, but partitioning is
  destructive.

The live session is not persistent. Nothing is written to internal disks until
the Calamares summary is confirmed.

## Creating the USB stick

Build or download `iceberg-live.iso`, then write it to a USB device. Replace
`/dev/sdX` with the correct device — this erases it.

```sh
sudo dd if=output/iceberg-live.iso of=/dev/sdX bs=4M status=progress oflag=sync
```

Fedora Media Writer and other raw-image writers also work. The ISO is a hybrid
UEFI image; boot the firmware in UEFI mode and select the USB device.

## Guided installation (Calamares)

1. **Welcome** — checks storage, RAM, power and network connectivity. An
   internet connection is required to fetch the image.
2. **Location** — region and timezone. These are written into the installed
   deployment.
3. **Keyboard** — layout and variant, applied to both the console and X11.
4. **Users** — a non-root user in the `wheel` group. Passwords must be at least
   eight characters. The root account is locked; administration is done with
   `sudo`.
5. **Desktop** — GNOME, KDE Plasma, LXQt or Console. This selects the image to
   install, not a package set to merge.
6. **Partitions** — the default erases the selected disk and creates the
   Iceberg layout. Manual partitioning is available, but the root filesystem
   must be Btrfs (preferred), ext4 or XFS, and a separate `/boot` and ESP are
   required for a UEFI bootc system.
7. **Summary** — review the choices. Installation cannot be cancelled once the
   write phase starts.
8. **Install** — the installer pulls the image, prepares the Btrfs subvolumes,
   runs `bootc install to-filesystem`, writes hostname/timezone/locale/keyboard,
   creates the user, and finalizes the deployment.
9. **Finish** — reboot into the installed system.

If any step fails, Calamares reports the error and does not reboot. A failed
pull happens before the target is modified. A failure during bootc install
leaves an incomplete deployment; rerun the installer after reformatting the
target.

## Btrfs layout created by the installer

```
@root       -> /
@home       -> /var/home
@log        -> /var/log
@cache      -> /var/cache
@snapshots  -> /.snapshots
```

There is no `@var` subvolume and no `/var` fstab entry. Iceberg is built on the
ostree + composefs backend, where `/var` is the shared stateroot state bound
into the deployment; a separate `/var` mount would be ignored (or hide the
deployment state). User data still lives on its own `@home` subvolume via
`/var/home`.

The root subvolume is selected with `rootflags=subvol=@root,noatime,compress=zstd:1`.
`/boot` and `/boot/efi` are separate partitions and are recorded in `/etc/fstab`.
`/var/home` is used (rather than `/home`) so that user data lives on its own
subvolume while remaining compatible with bootc's `/var` handling.

## Non-interactive installation

The same installer core is available as `iceberg-install` on the live image and
in the source tree. It is used by the QEMU tests and is useful for unattended
installs.

```sh
sudo iceberg-install --config /path/to/install.json
sudo iceberg-install --config /path/to/install.json --dry-run
```

Example configuration:

```json
{
  "root": "/mnt/target",
  "desktop": "lxqt",
  "image": "ghcr.io/iceberg-linux/iceberg-lxqt:45",
  "hostname": "iceberg-laptop",
  "timezone": "Europe/Berlin",
  "locale": "en_US.UTF-8",
  "keyboard_layout": "de",
  "keyboard_variant": "",
  "username": "alice",
  "fullname": "Alice Example",
  "password": "correct horse battery staple",
  "groups": ["wheel"],
  "extra_kargs": [],
  "skip_fetch_check": false
}
```

`root` must already be mounted with `/boot` and `/boot/efi` mounted below it.
The command validates the platform, free space and target emptiness before it
pulls anything. `--dry-run` performs validation only.

Do not put the password in a world-readable file. The CLI reads it from the
JSON, writes it to a `0600` file in a private temporary directory, and the
finalize script reads it from there; the password is never placed on a command
line.

## After installation

- The installed system boots into the selected desktop (or a text console).
- `iceberg-status` shows the active and previous deployments.
- `iceberg-update` stages updates; see [updates.md](updates.md).
- The first boot may take longer while systemd presets and Flatpak metadata are
  initialized.

## Unsupported configurations

- Legacy BIOS boot without `allow_bios: true`.
- Installing to a disk smaller than 20 GiB.
- Multi-boot with another Linux distribution sharing the same `/boot`.
- Root-on-NFS, iSCSI or other network block devices.
- 32-bit x86, ARM or RISC-V.

See [limitations.md](limitations.md) for the complete list.
