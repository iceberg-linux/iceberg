# Troubleshooting

## The installer cannot reach the registry

The installer requires internet access to pull the selected image. Check:

```sh
ping -c1 ghcr.io
curl -I https://ghcr.io/v2/
```

If the machine is behind a proxy, configure it for the live session and for
podman. In the live session, podman reads proxy settings from its engine
environment:

```sh
sudo mkdir -p /etc/containers/containers.conf.d
sudo tee /etc/containers/containers.conf.d/10-proxy.conf <<'EOF'
[engine]
env = [
  "HTTP_PROXY=http://proxy.example:3128",
  "HTTPS_PROXY=http://proxy.example:3128",
  "NO_PROXY=localhost,127.0.0.1,10.0.2.2"
]
EOF
```

Export the same variables in the shell that launches `iceberg-tui` or
`iceberg-install` so the connectivity check and any direct downloads use the
proxy:

```sh
export HTTP_PROXY=http://proxy.example:3128
export HTTPS_PROXY=http://proxy.example:3128
export NO_PROXY=localhost,127.0.0.1,10.0.2.2
```

For a permanent proxy on the installed system, create the same
`containers.conf.d` drop-in and add the variables to the shell profile.

For an offline or insecure test registry, set `skip_fetch_check: true` in the
`iceberg-install` JSON and configure the registry under
`/etc/containers/registries.conf.d/`.

## "unexpected HTTP status: 403 Forbidden" from ghcr.io

Iceberg images are public and must be pullable without GitHub credentials. A
403 from GHCR has two common causes, and the installer now distinguishes them
with a preflight `skopeo inspect --no-creds`:

1. **The image tag has not been published yet.** GHCR answers anonymous token
   requests with 403 when the repository does not exist, because it will not
   reveal whether a private repository exists. Check from the live session:

   ```sh
   skopeo inspect --no-creds docker://ghcr.io/iceberg-linux/iceberg:45
   ```

   If this fails with "manifest unknown", the tag is missing. If it fails with
   403, the package has not been published at all. This is a publishing
   problem, not a user credential problem.

2. **A stale container credential is being used.** The installer asks skopeo
   for the manifest anonymously on ghcr.io; a stale credential can still
   interfere with a registry that requires authentication. Remove a bad entry
   with:

   ```sh
   podman logout ghcr.io
   skopeo inspect --no-creds docker://ghcr.io/iceberg-linux/iceberg:45
   ```

   Do not ask users to create a GitHub token. If an image is genuinely public,
   anonymous access must work.

The installer's error message includes the registry response and the exact
`skopeo inspect` command to run.

## "The target root already contains an operating system"

The installer refuses to overwrite an existing `/usr`, `/ostree` or `/sysroot`.
Reformat the root filesystem (and, for a clean install, the boot partitions) in
the partitioning page, then retry. This guard prevents accidentally pointing
bootc at a running system.

## "The target filesystem is too small"

Iceberg requires 20 GiB. Use a larger disk or a larger root partition; 40 GiB
is recommended for the desktop editions because the image is staged on the
target while it is imported. The message reports the detected free space.

## "Iceberg currently requires UEFI firmware"

The live session booted in legacy/CSM mode. Reboot and select the UEFI entry
for the USB device. `allow_bios: true` exists only for explicit, unsupported
testing.

## The live ISO resets immediately or stops at a `grub>` prompt

Two build-time mistakes cause this, and both are checked by
`tests/validate.py`:

- **`Reset System` appears right after the firmware starts the DVD/USB.**
  The El Torito EFI image must not contain shim's fallback binary
  (`/EFI/BOOT/fbx64.efi`). When it is present, the firmware runs it, it
  updates the boot variables and calls `ResetSystem()`, so the machine
  reboots before GRUB is reached. `scripts/build-live-iso.sh` intentionally
  ships only shim, GRUB, MokManager and the configuration.
- **GRUB starts but shows the minimal `grub>` prompt.** Fedora's signed GRUB
  reads its configuration from the ISO9660 filesystem at its compiled-in
  prefix (`/EFI/fedora/grub.cfg`), not from the FAT El Torito image. The
  builder writes the same configuration to `EFI/fedora/grub.cfg`,
  `EFI/BOOT/grub.cfg` and `boot/grub2/grub.cfg` in the ISO tree for this
  reason. If the kernel is not found after editing the configuration, check
  that the `search --file /images/pxeboot/vmlinuz` line is present.

## The TUI installer starts and exits immediately, or tty1 has no login prompt

The Fedora base image ships `kmscon`, a userspace console that replaces
`agetty` on tty1 (`kmsconvt@tty1.service`). It owns the virtual terminal and
hides the kernel VT, so `dialog` cannot draw on tty1 and boot messages
disappear. The installer service starts, fails to use the terminal and exits a
few seconds later.

Check for it with:

```sh
systemctl status kmsconvt@tty1.service
readlink /etc/systemd/system/getty.target.wants/kmsconvt@tty1.service
```

Iceberg keeps the package (other package sets depend on it) but masks the
tty1 unit and enables the standard getty in `build_files/finalize.sh` and in
the live image build. If a custom image reintroduces it, run:

```sh
sudo systemctl mask kmsconvt@tty1.service
sudo systemctl disable kmsconvt@tty1.service
sudo systemctl enable getty@tty1.service
```

## The installer fails at the install step

Read `/tmp/iceberg-install.log` from the live session (the TUI offers to show
it). Every command is logged with an `iceberg-install:` prefix. Common causes:

- Registry authentication or rate limiting (see the 403 section above).
- The target disk disappeared (USB or failing drive).
- The chosen image tag does not exist for the architecture.
- A LUKS passphrase that does not meet the eight-character minimum.

A failed download happens before the target is modified when temporary storage
is used. In direct mode the target is partitioned before the download starts.
A failure after `bootc install to-filesystem` starts leaves an incomplete
deployment; reformat and retry.

## "Not enough temporary storage" or "staging disk is too small"

Staged mode downloads the image to a disk-backed area before partitioning. The
area must have at least 8 GiB, or about 1.15 times the compressed image size
plus 192 MiB if that is larger. Choose a larger second disk, or choose the
direct option in the TUI. The target disk has not been modified when this check
fails.

## "The installation ran out of space"

The multi-gigabyte import scratch files that bootc and containers/image write
to `/var/tmp` are staged on the target disk for the duration of the install, so
they do not consume live RAM. "No space left" during the import means the
target disk is too small, not that the machine needs more memory. Use a larger
target (40 GiB or more for a desktop edition).

During boot, dracut prints two misleading lines about
`/run/initramfs/overlayfs` and `/run does not exist` when this sized overlay is
used. They come from dracut's fallback path, which runs after the overlay has
already been set up; they are not fatal.

## The encrypted system does not ask for a passphrase

Check the installed deployment, not the live system:

```sh
sudo bootc install mount --sysroot /sysroot --latest /mnt
sudo cat /mnt/etc/crypttab
sudo umount -R /mnt
cat /proc/cmdline
```

`/etc/crypttab` must contain `iceberg-root UUID=...`. The kernel command line
must contain `rd.luks.name=<uuid>=iceberg-root` and
`root=/dev/mapper/iceberg-root`. The bootc image's generic initramfs already
contains `crypt`, `cryptsetup` and `dm-crypt`, so no initramfs rebuild is
needed.

Do not add `rd.luks.uuid` alongside `rd.luks.name` on current Fedora: dracut's
`70crypt` udev rule double-escapes the dash in `iceberg-root` and logs
`Failed to start systemd-cryptsetup@iceberg\\x2droot.service: Unit ... not
found`. The generator-created unit still unlocks the disk, but removing
`rd.luks.uuid` keeps the boot log clean.

## The installed system boots to a black screen

- Switch to a TTY with `Ctrl+Alt+F3` and log in.
- Check the display manager: `systemctl status gdm` or `systemctl status sddm`.
- Check the GPU driver: `journalctl -b -p err`.
- Boot the previous deployment from the boot menu.

## GNOME Software shows no applications

Confirm the Flathub remote and network:

```sh
flatpak remotes
flatpak remote-ls flathub | head
```

The remote descriptor is `/etc/flatpak/remotes.d/flathub.flatpakrepo`. If the
system is offline, Flatpak cannot list or install applications.

## `iceberg-update` says there is not enough space

Free at least 2 GiB on `/sysroot`. Remove unused container images
(`sudo podman image prune -a`) and avoid keeping multiple old deployments.

## Wi-Fi is not detected

```sh
nmcli device status
rfkill list
dmesg | grep -i firmware
```

Missing firmware for some Broadcom/Realtek chips is a known limitation; see
[hardware.md](hardware.md).

## Bluetooth does not work

```sh
systemctl status bluetooth
bluetoothctl show
```

The service is enabled by default. If the adapter is soft-blocked, run
`rfkill unblock bluetooth`.

## Audio is silent

PipeWire and WirePlumber are installed. Check:

```sh
systemctl --user status pipewire wireplumber
wpctl status
```

Some older laptops need `alsa-sof-firmware`, which is included. Check
`dmesg | grep -i sof` for missing firmware.

## Installation fails while setting the account password

If the installer stops after `Installation complete!` with:

```
chpasswd: (user ...) pam_chauthtok() failed, error:
Authentication token manipulation error
```

the target deployment's PAM stack refused the change even though the password
passed the live `pwscore` policy check. The installer therefore hashes the
password on the live system and writes the field with `usermod --password`,
which does not call PAM. Both the live pre-check and the target account use the
same password; the failure is reported with the command that failed, never
silently ignored.

## Reading the installer log after a failed test

The non-interactive installer prints every command with an `iceberg-install:`
prefix. In QEMU tests the serial console captures it. See
[testing.md](testing.md).
