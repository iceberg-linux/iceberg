# Recovery

Iceberg keeps the previous deployment bootable, so most failures can be
recovered from the boot menu without external media.

## The system does not boot after an update

1. Reboot and open the firmware boot menu (usually F12, F11 or Esc).
2. Select the bootloader entry for the previous Iceberg deployment. Entries are
   named with the image version and deployment index.
3. Once the old deployment is running, stage a permanent rollback:

   ```sh
   iceberg-rollback
   sudo systemctl reboot
   ```

4. Investigate the failed update with `journalctl -b -1` and report the issue.

## The bootloader does not appear

- Confirm the firmware is in UEFI mode, not legacy/CSM.
- Confirm the ESP is intact: boot the live ISO and run
  `efibootmgr -v` and `ls /boot/efi/EFI`.
- Reinstall the bootloader from the live environment by rerunning the installer
  after backing up `/var/home`, or by using `bootc install` tooling.

## The live ISO does not boot

- Try the "basic graphics" entry, which adds `nomodeset`.
- The live session is the same console-first environment for every edition, and
  it streams the image to disk instead of holding it in RAM. If it still runs
  out of memory, check the target and temporary-storage space rather than the
  desktop edition.
- Verify the USB write with `sha256sum` against the published checksum.
- The ISO uses the Microsoft-signed shim and a Fedora-signed GRUB and kernel. If
  the firmware does not trust the Microsoft third-party CA, enroll the keys
  manually or disable Secure Boot until enrollment.

## A filesystem check is required

Boot the live ISO, then:

```sh
sudo btrfs check --readonly /dev/nvme0n1p3
sudo fsck.vfat -n /dev/nvme0n1p1
sudo fsck.ext4 -n /dev/nvme0n1p2
```

Do not run repair modes on a mounted filesystem. Back up `/var/home` first.

## Reinstalling without losing user data

The installer erases the target disk by default. To preserve data:

1. Back up `/var/home` to external storage.
2. Install Iceberg normally.
3. Restore the files into `/var/home/<user>` and fix ownership with
   `chown -R <user>:<user>`.

There is no in-place "repair install" mode. Because the OS is an image,
reinstalling the same image is the supported repair path.

## Recovering a full disk

If `/sysroot` is full, updates cannot be staged. Boot the previous deployment,
then remove unused container images and old deployments:

```sh
sudo podman image prune -a
sudo bootc status
```

Do not delete files under `/sysroot/ostree` manually; use bootc's commands.

## Getting help

Collect:

```sh
iceberg-status
cat /etc/iceberg-release
journalctl -b -1 --no-pager
```

Attach them to an issue at
<https://github.com/iceberg-linux/iceberg/issues>.
