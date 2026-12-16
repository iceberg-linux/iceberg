# Iceberg Linux

Website: [iceberg-linux.github.io/iceberg](https://iceberg-linux.github.io/iceberg/)

Iceberg is an atomic, image-based Linux distribution built on
[Fedora bootc](https://bootc.dev). It targets x86_64 machines — including old
and low-resource hardware — and ships one shared base with selectable desktop
variants. The installer lets the user choose GNOME, KDE Plasma, LXQt or a
console-only system, and installs exactly one of those images. Desktop
environments are never mixed in a single system.

| Variant | Image | Desktop | Suggested hardware |
| --- | --- | --- | --- |
| GNOME | `ghcr.io/iceberg-linux/iceberg:45` | GNOME / GDM | 4 GB RAM, 40 GB disk |
| KDE Plasma | `ghcr.io/iceberg-linux/iceberg-kde:45` | Plasma / SDDM | 4 GB RAM, 40 GB disk |
| LXQt | `ghcr.io/iceberg-linux/iceberg-lxqt:45` | LXQt / SDDM | 2 GB RAM, 40 GB disk |
| Console | `ghcr.io/iceberg-linux/iceberg-console:45` | none | 1 GB RAM, 20 GB disk |

All variants are Fedora-based (`ID=iceberg`, `ID_LIKE="fedora"`), use glibc and
systemd, and are distributed as OCI images. Updates and rollbacks are handled by
bootc: a new image is staged as a separate deployment, and the previous
deployment remains bootable.

## What makes it atomic

- The running system is a read-only composefs/bootc deployment. `/usr` is never
  modified in place.
- `iceberg-update` runs `bootc upgrade --apply`, which stages a new deployment
  and reboots into it. The old deployment stays available.
- `iceberg-rollback` stages a switch back to the previous deployment.
- The bootloader lists both deployments, so an unbootable update can be
  recovered without external media.
- An interrupted download leaves the current deployment untouched; re-running
  the update starts a fresh pull.

## Disk layout

The TUI installer creates a GPT/UEFI layout:

| Partition | Filesystem | Size | Mount |
| --- | --- | --- | --- |
| ESP | FAT32 | 1 GiB | `/boot/efi` |
| boot | ext4 | 1 GiB | `/boot` |
| root | Btrfs, ext4 or XFS (optionally LUKS2) | remainder | `/` |

Btrfs uses a flat subvolume layout: `@root` mounted at `/`, `@home` at
`/var/home`, `@log` at `/var/log`, `@cache` at `/var/cache` and `@snapshots` at
`/.snapshots`. There is deliberately no `@var` subvolume and no `/var` fstab
entry: the ostree/composefs stateroot owns `/var`. Compression is `zstd:1` with
`noatime`. There is deliberately no `/etc/fstab` entry for `/`; the initramfs
mounts `@root` using `rootflags=subvol=@root`.

Optional LUKS2 encryption wraps the root partition. The installer opens the
container as `/dev/mapper/iceberg-root`, writes `/etc/crypttab` and adds
`rd.luks.name=<uuid>=iceberg-root`; the image's generic initramfs already
contains `crypt`, so the passphrase prompt appears before the root filesystem is
mounted without an initramfs rebuild.

## Build

Requirements: podman (rootless is fine for image builds), Python 3, and — for
the ISO — `mksquashfs`, `xorriso`, `mtools` and `isoinfo`.

```sh
just build          # all variants + live installer image
just build-gnome    # one variant
just lint           # bootc container lint on every image
just test           # static validation + installer unit tests
just iso            # output/iceberg-1.0.iso (online installer)
just iso-offline-console  # offline ISO with the console image embedded
just iso-offline-lxqt     # offline ISO with the LXQt image embedded
```

Without `just`:

```sh
podman build --target gnome -t localhost/iceberg:45 .
podman build --target live  -t localhost/iceberg-live:45 .
scripts/build-live-iso.sh
```

## Install

1. Write `output/iceberg-1.0.iso` to a USB stick (for example with
   `dd` or Fedora Media Writer) and boot it in UEFI mode. Secure Boot can stay
   enabled: the ISO boots the Microsoft-signed shim, Fedora-signed GRUB and a
   Fedora-signed kernel, and the installed system uses the same chain.
   The installer no longer loads the whole image into RAM. It streams the
   image to disk-backed temporary storage, verifies the manifest and every
   layer, and only then partitions the target. If no second disk is available,
   it can stream the image directly into the target after partitioning; that
   mode still uses constant memory but cannot verify the image first.
2. The live image boots to a text console and starts the Iceberg TUI installer
   automatically. Select the target disk, optional temporary storage, edition,
   filesystem, optional LUKS2 encryption, user, hostname, timezone and keyboard
   layout.
3. The installer downloads and verifies the selected image, partitions the
   disk, and runs `bootc install to-filesystem` plus `bootc install finalize`
   directly on the live host. Reboot when it finishes.

An offline ISO (`iceberg-1.0-<edition>-offline.iso`) contains the selected
edition and installs without any network access. It skips the download,
temporary-storage and edition steps, verifies the bundled image and every layer
before partitioning, and still records the normal `ghcr.io` reference for later
updates. Each offline ISO carries one edition; the online ISO can install any
edition but needs network access.

UEFI is required by default. Legacy BIOS is available only by explicitly
setting `"allow_bios": true` in an `iceberg-install` JSON configuration; it is
not a supported configuration.

See [docs/installation.md](docs/installation.md) for the full walkthrough and
the non-interactive JSON schema.

## Day-to-day use

```sh
iceberg-status      # show current and previous deployments
iceberg-update      # stage an atomic update and reboot
iceberg-rollback    # stage a return to the previous deployment
```

Applications are installed as Flatpaks from Flathub, or inside a `distrobox`
container. `dnf` is not used on the running host; the package set belongs to
the image.

## Repository layout

```
Containerfile                 multi-stage image definitions
build_files/                  package lists and image-time scripts
rootfs/                       files shared by every installed variant
rootfs-gnome/ rootfs-kde/     per-desktop configuration overlays
rootfs-lxqt/
rootfs-live/                  live-only files (installer service, autotest)
installer/                    TUI + non-interactive installer and shared core
scripts/build-live-iso.sh     rootless UEFI Secure Boot live ISO builder
tests/                        static validation, unit tests, QEMU harnesses
docs/                         user and developer documentation
```

## Documentation

- [Installation](docs/installation.md)
- [Desktop variants](docs/desktops.md)
- [Hardware support](docs/hardware.md)
- [Updates and rollback](docs/updates.md)
- [Recovery](docs/recovery.md)
- [Troubleshooting](docs/troubleshooting.md)
- [Known limitations](docs/limitations.md)
- [Development](docs/development.md)
- [Testing](docs/testing.md)
- [Privacy](docs/privacy.md)

## Verification status

This repository is honest about what has and has not been executed. See
[docs/testing.md](docs/testing.md) for the current, dated results. Image
builds, `bootc container lint`, static validation and installer unit tests are
run locally; full QEMU install/update/rollback runs require a working UEFI
firmware setup and a reachable registry and are reported separately.

## License

Apache-2.0. See the image labels and `org.opencontainers.image.licenses`.
