# Installing Iceberg Linux

## Requirements

- x86_64 machine with UEFI firmware (legacy BIOS is unsupported by default).
- At least 20 GiB of free disk space on the target disk. The installer refuses
  smaller targets. The image is also staged temporarily on the target disk
  while it is imported, so 40 GiB is recommended for the desktop editions.
- At least 2 GiB of RAM to run the installed LXQt system; 4 GiB is recommended
  for GNOME and KDE Plasma. The live installer keeps memory use bounded: it
  streams the image to disk-backed temporary storage or directly into the
  target and never holds the whole image in RAM. The live session itself is
  console-only. Measured installer memory figures for each tested edition are
  in [testing.md](testing.md).
- Network access when using the online ISO. The installer downloads the
  selected image from `ghcr.io` during installation. Iceberg images are public:
  no GitHub account or token is required. The offline ISO contains one edition
  and needs no network access at all; see [Offline ISO](#offline-iso).
- A target disk whose contents may be erased. The installer validates that the
  target does not already contain an operating system, but partitioning is
  destructive.

The live session is not persistent. In the recommended online workflow the
target is not written until the image has been downloaded and verified. A second
disk (or an existing writable filesystem on another disk) can be selected as
temporary storage in the TUI; it is erased and used only for the download.
Without one, the installer offers a direct mode that partitions the target before
the download, so a failed download can leave an incomplete partition table. The
TUI warns before using that mode. An offline ISO skips both the download and the
temporary-storage step: its image is already on the medium and is verified
before the target is partitioned.

## Creating the USB stick

Build or download the ISO, then write it to a USB device. Replace `/dev/sdX`
with the correct device — this erases it.

```sh
sudo dd if=output/iceberg-1.0.iso of=/dev/sdX bs=4M status=progress oflag=sync
```

Fedora Media Writer and other raw-image writers also work. The ISO is a hybrid
UEFI image; boot the firmware in UEFI mode and select the USB device. Secure
Boot may remain enabled.

## Offline ISO

The offline ISOs are named `iceberg-1.0-<edition>-offline.iso` and contain the
live installer plus the complete image for one edition. They are larger than the
online ISO because they carry the installation image. An offline ISO installs
with no network connection:

- The installer detects the bundled containers/image `dir:` tree, reads its
  metadata and verifies the manifest digest and every layer before the target is
  partitioned. A damaged ISO is rejected; nothing is written to the target.
- The network, temporary-storage and edition steps are skipped. A short offline
  confirmation replaces the network step and still offers an explicit exit. The
  bundled edition is fixed, so an `iceberg-install` configuration that requests
  a different edition is refused instead of silently installing the wrong image.
- The installed system records the normal `ghcr.io` reference as its target
  image, so later updates still come from the registry when a network is
  available. The offline ISO itself is not an update source.
- Cosign verification needs the registry and is rejected for offline installs.

Build the console, LXQt, GNOME or KDE offline ISO with the matching recipe:

```sh
just iso-offline-console   # output/iceberg-1.0-console-offline.iso
just iso-offline-lxqt
just iso-offline-gnome
just iso-offline-kde
```

The underlying options are `OFFLINE_DESKTOP=<edition>` and optionally
`OFFLINE_IMAGE=<local image>` on `scripts/build-live-iso.sh`. Only the console
offline ISO has been exercised end-to-end so far; the desktop recipes build the
same payload and produce correspondingly larger ISOs.

The console offline ISO is about 3 GB. That exceeds GitHub's 2 GiB limit for a
single release asset, so the `v1.0` release does not attach an offline ISO; its
`iceberg-1.0.iso` is the online installer. Build an offline ISO from source
with the recipes above.

## Guided installation (TUI)

The live image boots to a text console on tty1 and starts `iceberg-tui`
automatically. It uses `dialog`, needs only a keyboard, and fits an 80×24
terminal. Use the arrow keys and Enter. Menu, input and password screens show
a **Return** button; it (or Escape) goes back one step and keeps the choices
already made, so the installer can be corrected without starting over. Only
the explicit exit in the network menu cancels an installation before it
starts.

1. **Welcome** — explains the keyboard controls and the destructive nature of
   the installer.
2. **Network** — verifies that `ghcr.io:443` is reachable. If it is not, the
   installer can bring up an Ethernet or Wi-Fi interface through NetworkManager
   and then retry. This step is skipped on an offline ISO, which instead shows a
   short offline confirmation with an explicit exit.
3. **Disk** — lists whole disks with size and model. Mounted disks and the
   live medium are shown as in use and are rejected. The selected disk is
   erased.
4. **Temporary storage** — optionally select a second whole disk for the
   downloaded image. A second disk lets the installer download and verify the
   complete image before the target is touched. The target disk and the live
   medium are never offered. If no second disk is available, the direct option
   partitions the target before downloading; the TUI warns explicitly. This
   step is skipped on an offline ISO.
5. **Edition** — GNOME, KDE Plasma, LXQt or Console. This selects the image to
   install, not a package set to merge. On an offline ISO the bundled edition is
   used and this step is skipped.
6. **Filesystem** — Btrfs (recommended) or ext4.
7. **Encryption** — optionally enables LUKS2 on the root partition. The
   passphrase must be entered twice and be at least eight characters long.
8. **User** — a non-root user in the `wheel` group, with a password of at least
   eight characters. The root account is locked; administration is done with
   `sudo`.
9. **Hostname**, **timezone** and **keyboard layout** — written into the
   installed deployment.
10. **Summary** — shows every choice, the target disk and the temporary storage,
    followed by a second confirmation that all data on the target disk will be
    destroyed. With an offline ISO the summary marks the image as bundled and
    the temporary storage as not needed.
11. **Install** — the installer reads the image metadata, checks that the
    temporary storage is large enough, downloads the image with `skopeo` and
    verifies the manifest digest and every layer. A progress screen stays
    visible for the whole install and shows the current stage, percentage,
    downloaded bytes and elapsed time, so a slow download cannot look like a
    hang. Only after verification does it partition the disk, create the
    filesystem, optionally format and open the LUKS2 container, run
    `bootc install to-filesystem`, write hostname/timezone/locale/keyboard,
    create the user, configure crypttab and the `rd.luks.name` kernel argument
    when encryption is enabled, and finalize the deployment. The image's
    generic initramfs already provides the LUKS unlock, so no initramfs rebuild
    is needed. The temporary image is removed when the install finishes. On an
    offline ISO the bundled image is verified in place and used directly; no
    download or temporary image is created.
12. **Finish** — remove the installation medium and reboot.

If a step fails, the installer shows the error, writes the full log to
`/tmp/iceberg-install.log`, and offers to display it. With temporary storage,
a failed download or checksum verification happens before the target is
modified. A failure during `bootc install` leaves an incomplete deployment;
rerun the installer after reformatting the target. In direct mode, the target
has already been partitioned when the download starts, so a network failure
leaves an incomplete partition table.

The installer can also be started manually from another VT with
`sudo iceberg-tui`, and its environment can be checked without installing:

```sh
sudo iceberg-tui --check
```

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

## LUKS2 encryption

When encryption is enabled, the third partition is a LUKS2 container using
AES-XTS-512 with Argon2id. The unlocked mapper device is
`/dev/mapper/iceberg-root`, and the filesystem is created on top of it. The
installed system gets:

```
/etc/crypttab:
iceberg-root UUID=<luks-uuid> none luks,discard
```

The installer adds `rd.luks.name=<luks-uuid>=iceberg-root` to the kernel
command line and points the root mount specification at
`/dev/mapper/iceberg-root`. The bootc image ships a generic initramfs that
already contains `crypt`, `cryptsetup` and `dm-crypt`, so no initramfs rebuild
is needed. On boot, `systemd-cryptsetup-generator` creates the unlock unit from
`rd.luks.name`, asks for the passphrase before mounting the root filesystem,
and the mapper device satisfies `root=/dev/mapper/iceberg-root`. Losing the
passphrase means the data is unrecoverable.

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
  "disk": "/dev/vda",
  "staging_device": "/dev/vdb",
  "desktop": "lxqt",
  "image": "ghcr.io/iceberg-linux/iceberg-lxqt:45",
  "filesystem": "btrfs",
  "encrypt": false,
  "luks_passphrase": "",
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

`disk` makes the installer create the partition table, filesystems and mounts
itself. To install into an already prepared target instead, omit `disk` and set
`root` to a mount point that already has `/boot` and `/boot/efi` mounted below
it. `filesystem` is one of `btrfs`, `ext4` or `xfs`; `encrypt` requires
`luks_passphrase` (at least eight characters).

`staging_device` names a whole disk that the installer may erase and use for
the downloaded image. `staging_dir` names an existing directory on a different
disk; the installer creates and removes its own files there. Set at most one.
With either option the image is downloaded and verified before partitioning.
Omit both to use direct mode, which partitions the target first and then
streams the image into it. `verify_key` optionally points at a cosign public
key; the live image must also contain `cosign` for this check. The command
validates the platform, disk, target and available temporary space before it
writes anything. `--dry-run` performs validation only.

On an offline ISO the bundled image is used instead: `desktop` must match the
edition on the medium, `verify_key` is refused, staging options are ignored and
the pre-partition verification runs against the local payload.

Do not put the password in a world-readable file. The CLI reads it from the
JSON, writes it to a `0600` file in a private temporary directory, and the
finalize script reads it from there; the password is never placed on a command
line.

## After installation

- The installed system boots into the selected desktop (or a text console).
- With LUKS2, enter the passphrase at the boot prompt.
- `iceberg-status` shows the active and previous deployments.
- `iceberg-update` stages updates; see [updates.md](updates.md).
- The first boot may take longer while systemd presets and Flatpak metadata are
  initialized.

## Secure Boot

The ISO and the installed system use Fedora's Microsoft-signed shim and
Fedora-signed GRUB and kernel. Secure Boot should normally require no manual
enrollment. If a machine has a customized key database that does not trust the
Microsoft third-party CA, enroll the shim through the firmware UI (or disable
Secure Boot) and report the machine model. See [testing.md](testing.md) for the
actual Secure Boot validation performed.

## Unsupported configurations

- Legacy BIOS boot without `allow_bios: true`.
- Installing to a disk smaller than 20 GiB.
- Multi-boot with another Linux distribution sharing the same `/boot`.
- Root-on-NFS, iSCSI or other network block devices.
- 32-bit x86, ARM or RISC-V.

See [limitations.md](limitations.md) for the complete list.
