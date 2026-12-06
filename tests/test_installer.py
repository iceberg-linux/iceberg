#!/usr/bin/env python3
"""Unit tests for the Iceberg installer's pure logic.

Run with: python3 -m unittest discover -s tests -v
"""

import os
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "installer"))

import iceberg_install as ii  # noqa: E402


class DesktopSelectionTests(unittest.TestCase):
    def test_none_defaults_to_gnome(self):
        self.assertEqual(ii.normalize_desktop(None, ii.DEFAULT_IMAGES), "gnome")

    def test_list_value(self):
        self.assertEqual(ii.normalize_desktop(["kde"], ii.DEFAULT_IMAGES), "kde")

    def test_string_value(self):
        self.assertEqual(ii.normalize_desktop("lxqt", ii.DEFAULT_IMAGES), "lxqt")

    def test_comma_value(self):
        self.assertEqual(ii.normalize_desktop("console,gnome", ii.DEFAULT_IMAGES), "console")

    def test_unknown_value(self):
        with self.assertRaises(ii.InstallError):
            ii.normalize_desktop("xfce", ii.DEFAULT_IMAGES)

    def test_empty_list_defaults(self):
        self.assertEqual(ii.normalize_desktop([], ii.DEFAULT_IMAGES), "gnome")


class ValidationTests(unittest.TestCase):
    def test_good_hostname(self):
        self.assertEqual(ii.validate_hostname("iceberg-laptop"), "iceberg-laptop")
        self.assertEqual(ii.validate_hostname("a.b.example"), "a.b.example")

    def test_bad_hostname(self):
        for value in ("", "-bad", "bad-", "bad host", "a" * 64, "bad..name"):
            with self.subTest(value=value), self.assertRaises(ii.InstallError):
                ii.validate_hostname(value)

    def test_good_username(self):
        self.assertEqual(ii.validate_username("yssn"), "yssn")
        self.assertEqual(ii.validate_username("_service"), "_service")

    def test_bad_username(self):
        for value in ("", "Root", "1user", "a b", "a" * 33):
            with self.subTest(value=value), self.assertRaises(ii.InstallError):
                ii.validate_username(value)

    def test_locale(self):
        self.assertEqual(ii.validate_locale("en_US.UTF-8"), "en_US.UTF-8")
        with self.assertRaises(ii.InstallError):
            ii.validate_locale("en_US; rm -rf /")

    def test_timezone(self):
        self.assertEqual(ii.validate_timezone("Europe", "Berlin"), "Europe/Berlin")
        with self.assertRaises(ii.InstallError):
            ii.validate_timezone("", "Berlin")


class SubvolumeTests(unittest.TestCase):
    def test_parse_subvolume_list(self):
        output = """ID 256 gen 10 top level 5 path @root
ID 257 gen 10 top level 5 path @home
ID 258 gen 10 top level 5 path @log
"""
        self.assertEqual(
            ii.parse_subvolume_list(output), {"@root", "@home", "@log"}
        )

    def test_missing_subvolumes(self):
        missing = ii.missing_subvolumes({"@root", "@home"})
        names = {name for name, _ in missing}
        self.assertNotIn("@root", names)
        self.assertNotIn("@home", names)
        self.assertIn("@log", names)
        self.assertIn("@snapshots", names)

    def test_all_present(self):
        self.assertEqual(ii.missing_subvolumes({name for name, _ in ii.SUBVOLUMES}), [])


class FstabTests(unittest.TestCase):
    def mount(self, path, uuid, fstype, options="rw"):
        return ii.Mount(path, "/dev/vda3", uuid, fstype, options)

    def test_btrfs_fstab_has_no_root_entry(self):
        root = self.mount("/", "root-uuid", "btrfs")
        boot = self.mount("/boot", "boot-uuid", "ext4")
        efi = self.mount("/boot/efi", "EFI-UUID", "vfat")
        lines = ii.fstab_lines(root, boot, efi, btrfs=True)
        text = "\n".join(lines)
        self.assertNotIn("root-uuid / ", text)
        self.assertIn("UUID=boot-uuid /boot ext4", text)
        self.assertIn("UUID=EFI-UUID /boot/efi vfat", text)
        # /var is deliberately NOT a separate subvolume on this ostree +
        # composefs base: the shared stateroot var is bound at /var.
        self.assertNotIn("subvol=@var", text)
        self.assertNotIn(" /var ", text)
        self.assertIn("subvol=@home", text)
        self.assertIn("subvol=@log", text)
        self.assertIn("subvol=@cache", text)
        self.assertIn("subvol=@snapshots", text)

    def test_ext4_fstab_has_no_subvolumes(self):
        root = self.mount("/", "root-uuid", "ext4")
        lines = ii.fstab_lines(root, None, None, btrfs=False)
        self.assertFalse(any("btrfs" in line for line in lines))

    def test_rootflags(self):
        root = self.mount("/", "root-uuid", "btrfs")
        self.assertEqual(
            ii.rootflags_for(root, True),
            "subvol=@root,noatime,compress=zstd:1",
        )
        self.assertIsNone(ii.rootflags_for(root, False))


class ConfigTests(unittest.TestCase):
    def test_from_mapping(self):
        cfg = ii.InstallConfig.from_mapping(
            {
                "root": "/mnt/target",
                "desktop": "kde",
                "hostname": "iceberg-test",
                "timezone": "Europe/Berlin",
                "username": "test",
                "password": "secret123",
            }
        )
        self.assertEqual(cfg.desktop, "kde")
        self.assertEqual(cfg.image, ii.DEFAULT_IMAGES["kde"])
        self.assertEqual(cfg.timezone, "Europe/Berlin")
        self.assertEqual(cfg.groups, ["wheel"])

    def test_from_mapping_utc(self):
        cfg = ii.InstallConfig.from_mapping(
            {
                "root": "/mnt/target",
                "timezone": "UTC",
                "username": "test",
                "password": "secret123",
            }
        )
        self.assertEqual(cfg.timezone, "UTC")

    def test_from_mapping_bad_timezone(self):
        with self.assertRaises(ii.InstallError):
            ii.InstallConfig.from_mapping(
                {
                    "root": "/mnt/target",
                    "timezone": "Berlin",
                    "username": "test",
                    "password": "secret123",
                }
            )

    def test_image_override(self):
        cfg = ii.InstallConfig.from_mapping(
            {
                "root": "/mnt/target",
                "image": "10.0.2.2:5000/iceberg:45",
                "username": "test",
                "password": "secret123",
            }
        )
        self.assertEqual(cfg.image, "10.0.2.2:5000/iceberg:45")


class ScriptTests(unittest.TestCase):
    def test_finalize_script_is_valid_shell(self):
        cfg = ii.InstallConfig(
            root="/mnt/target",
            image="example.invalid/iceberg:45",
            username="test",
            fullname="Test User",
            password="secret123",
            hostname="iceberg-test",
            timezone="Europe/Berlin",
            locale="en_US.UTF-8",
        )
        script = ii._finalize_script(cfg, ["# fstab"], "/dev/vda3", True)
        self.assertIn("bootc install mount", script)
        self.assertIn("bootc install finalize", script)
        self.assertIn("MNT=/var/mnt/iceberg-installed", script)
        self.assertNotIn("MNT=/mnt/iceberg-installed", script)
        self.assertIn("useradd --root", script)
        # GROUPS is a bash special variable that cannot be assigned; using it
        # silently added users to the container's group (root) instead of
        # wheel, so the installed account could not use sudo.
        self.assertIn("USER_GROUPS=wheel", script)
        self.assertIn('-G "$USER_GROUPS"', script)
        self.assertNotRegex(script, r"(?m)^GROUPS=")
        self.assertIn("/var/home", script)
        self.assertNotIn("secret123", script)
        # The password hash is read from the state directory, not embedded,
        # and is written with usermod so the target PAM stack cannot reject it.
        self.assertIn("PASSWORD_HASH_FILE=/run/iceberg/password-hash", script)
        self.assertIn('usermod --root "$MNT" --password', script)
        self.assertNotIn("chpasswd", script)

    def test_finalize_script_contains_encryption_setup(self):
        cfg = ii.InstallConfig(
            root="/mnt/target",
            image="example.invalid/iceberg:45",
            username="test",
            password="secret123",
            encrypt=True,
            luks_passphrase="encryption-passphrase",
        )
        script = ii._finalize_script(
            cfg, ["# fstab"], "/dev/mapper/iceberg-root", True, "luks-uuid"
        )
        self.assertIn('UUID=%s none luks,discard', script)
        self.assertIn('LUKS_NAME=iceberg-root', script)
        # The bootc image ships a generic initramfs with crypt support and
        # mounts the deployment's /usr read-only, so the installer must not try
        # to regenerate it there.
        self.assertNotIn("90-iceberg-crypt.conf", script)
        self.assertNotIn("dracut --force", script)
        # The LUKS passphrase itself is only used by the host-side cryptsetup.
        self.assertNotIn("encryption-passphrase", script)

    def test_bootc_args(self):
        cfg = ii.InstallConfig(
            root="/mnt/target",
            image="example.invalid/iceberg:45",
            username="test",
            password="secret123",
            extra_kargs=["console=ttyS0,115200"],
        )
        root = ii.Mount("/", "/dev/vda3", "root-uuid", "btrfs", "rw")
        boot = ii.Mount("/boot", "/dev/vda2", "boot-uuid", "ext4", "rw")
        args = ii._bootc_install_args(cfg, root, boot, True)
        text = " ".join(args)
        self.assertIn("--target-imgref example.invalid/iceberg:45", text)
        self.assertIn("--root-mount-spec UUID=root-uuid", text)
        self.assertIn("--boot-mount-spec UUID=boot-uuid", text)
        self.assertIn("rootflags=subvol=@root", text)
        self.assertIn("console=ttyS0,115200", text)

    def test_bootc_args_luks(self):
        cfg = ii.InstallConfig(
            root="/mnt/target",
            image="example.invalid/iceberg:45",
            username="test",
            password="secret123",
        )
        root = ii.Mount("/", "/dev/mapper/iceberg-root", "root-uuid", "btrfs", "rw")
        args = ii._bootc_install_args(
            cfg,
            root,
            None,
            True,
            root_spec="/dev/mapper/iceberg-root",
            luks_uuid="luks-uuid",
        )
        text = " ".join(args)
        self.assertIn("--root-mount-spec /dev/mapper/iceberg-root", text)
        # rd.luks.name alone makes systemd-cryptsetup-generator create the
        # unlock unit and the mapper-device dependency.  rd.luks.uuid would
        # also trigger dracut's 70crypt udev rule, which double-escapes the
        # dash and logs a spurious "unit not found" on every boot.
        self.assertIn("rd.luks.name=luks-uuid=iceberg-root", text)
        self.assertNotIn("rd.luks.uuid=", text)
        self.assertIn("rootflags=subvol=@root", text)


class PullImageTests(unittest.TestCase):
    def test_ghcr_403_explains_anonymous_access(self):
        error = ii.InstallError(
            "Command failed: skopeo inspect ...\n"
            "Requesting bearer token: received unexpected HTTP status: 403 Forbidden"
        )
        with mock.patch.object(ii, "run", side_effect=error):
            with self.assertRaises(ii.InstallError) as caught:
                ii.pull_image("ghcr.io/iceberg-linux/iceberg:45")
        message = str(caught.exception)
        self.assertIn("anonymous access", message)
        self.assertIn("do not require GitHub credentials", message)
        self.assertIn("skopeo inspect --no-creds", message)

    def test_enospc_during_pull_explains_ram_backed_live_root(self):
        error = ii.InstallError(
            "Command failed: podman pull 10.0.2.2:5000/iceberg-console:45\n"
            "write /run/containers/storage/overlay-layers/.tmp-mountpoints.json: "
            "no space left on device"
        )
        with mock.patch.object(ii, "run", side_effect=error):
            with self.assertRaises(ii.InstallError) as caught:
                ii.pull_image("10.0.2.2:5000/iceberg-console:45")
        message = str(caught.exception)
        self.assertIn("ran out of space", message)
        self.assertIn("RAM-backed", message)
        self.assertIn("16 GiB (KDE)", message)
        self.assertIn("has not modified the target disk", message)

    def test_non_ghcr_skips_preflight(self):
        calls: list[list[str]] = []

        def fake_run(cmd, **kwargs):
            calls.append([str(part) for part in cmd])
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        with mock.patch.object(ii, "run", side_effect=fake_run):
            ii.pull_image("10.0.2.2:5000/iceberg:45")
        self.assertEqual(calls[0][:2], ["podman", "pull"])
        self.assertFalse(any(call[0] == "skopeo" for call in calls))


class PasswordPolicyTests(unittest.TestCase):
    def test_short_password_is_rejected(self):
        with self.assertRaises(ii.InstallError) as caught:
            ii._validate_account_password("test", "short")
        self.assertIn("at least 8", str(caught.exception))

    def test_pwquality_rejection_is_reported(self):
        proc = subprocess.CompletedProcess(
            [], 1, stdout="", stderr="The password contains the user name in some form"
        )
        with mock.patch.object(ii.shutil, "which", return_value="/usr/sbin/pwscore"), \
             mock.patch.object(ii.os.path, "exists", return_value=True), \
             mock.patch.object(ii.subprocess, "run", return_value=proc):
            with self.assertRaises(ii.InstallError) as caught:
                ii._validate_account_password("test", "iceberg-test")
        self.assertIn("stronger", str(caught.exception))
        self.assertIn("user name", str(caught.exception))

    def test_strong_password_passes(self):
        proc = subprocess.CompletedProcess([], 0, stdout="100\n", stderr="")
        with mock.patch.object(ii.shutil, "which", return_value="/usr/sbin/pwscore"), \
             mock.patch.object(ii.os.path, "exists", return_value=True), \
             mock.patch.object(ii.subprocess, "run", return_value=proc):
            ii._validate_account_password("test", "Iceberg-7f3Kx9")

    def test_password_is_hashed_with_openssl(self):
        digest = "$6$salt$" + "a" * 86
        proc = subprocess.CompletedProcess([], 0, stdout=digest + "\n", stderr="")
        calls: list[list[str]] = []

        def fake_run(cmd, **kwargs):
            calls.append([str(part) for part in cmd])
            return proc

        with mock.patch.object(ii.shutil, "which", return_value="/usr/sbin/openssl"), \
             mock.patch.object(ii.os.path, "exists", return_value=True), \
             mock.patch.object(ii.subprocess, "run", side_effect=fake_run):
            self.assertEqual(ii._hash_account_password("Iceberg-7f3Kx9"), digest)
        self.assertEqual(calls, [["/usr/sbin/openssl", "passwd", "-6", "-stdin"]])

    def test_hash_failure_is_reported(self):
        proc = subprocess.CompletedProcess([], 1, stdout="", stderr="unsupported")
        with mock.patch.object(ii.shutil, "which", return_value="/usr/sbin/openssl"), \
             mock.patch.object(ii.os.path, "exists", return_value=True), \
             mock.patch.object(ii.subprocess, "run", return_value=proc):
            with self.assertRaises(ii.InstallError) as caught:
                ii._hash_account_password("Iceberg-7f3Kx9")
        self.assertIn("Could not hash", str(caught.exception))


class BootEntryTests(unittest.TestCase):
    def _config(self) -> "ii.InstallConfig":
        return ii.InstallConfig(
            root="/mnt/target",
            disk="/dev/vda",
            image="example.invalid/iceberg:45",
            username="test",
            password="secret123",
        )

    def _run_with(self, listing: str, after_create: str | None = None):
        calls: list[list[str]] = []
        created = False

        def fake_run(cmd, **kwargs):
            nonlocal created
            calls.append([str(part) for part in cmd])
            if cmd[0] == "blkid":
                return subprocess.CompletedProcess(
                    cmd, 0, stdout="1234-ABCD\n", stderr=""
                )
            if cmd[0] == "efibootmgr" and cmd[1] == "-v":
                text = listing
                if created and after_create is not None:
                    text = after_create
                return subprocess.CompletedProcess(cmd, 0, stdout=text, stderr="")
            if cmd[0] == "efibootmgr" and "-c" in cmd:
                created = True
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        with mock.patch.object(ii.shutil, "which", return_value="/usr/sbin/efibootmgr"), \
             mock.patch.object(ii.os.path, "isdir", return_value=True), \
             mock.patch.object(ii, "run", side_effect=fake_run), \
             mock.patch.object(ii, "log"):
            ii._rename_efi_boot_entry(self._config())
        return calls

    def test_replaces_only_the_entry_for_the_target_esp(self):
        target = (
            "Boot0009* Fedora\tHD(1,GPT,1234-abcd-5678,0x800,0x200000)"
            "/\\EFI\\fedora\\shimx64.efi\n"
        )
        other = (
            "Boot000a* Fedora\tHD(1,GPT,ffff-eeee,0x800,0x200000)"
            "/\\EFI\\fedora\\shimx64.efi\n"
        )
        listing = "Boot0002* UEFI QEMU DVD-ROM QM00005\n" + target + other
        after = listing + (
            "Boot000b* Iceberg Linux\tHD(1,GPT,1234-abcd-5678,0x800,0x200000)"
            "/\\EFI\\fedora\\shimx64.efi\n"
        )
        calls = self._run_with(listing, after)

        self.assertIn(
            [
                "efibootmgr",
                "-c",
                "-d",
                "/dev/vda",
                "-p",
                "1",
                "-L",
                "Iceberg Linux",
                "-l",
                "\\EFI\\fedora\\shimx64.efi",
            ],
            calls,
        )
        self.assertIn(["efibootmgr", "-b", "0009", "-B"], calls)
        self.assertFalse(
            any(call[:3] == ["efibootmgr", "-b", "000a"] for call in calls)
        )
        self.assertFalse(
            any(call[:3] == ["efibootmgr", "-b", "0002"] for call in calls)
        )

    def test_keeps_fedora_entry_when_firmware_drops_the_new_one(self):
        listing = (
            "Boot0009* Fedora\tHD(1,GPT,1234-abcd-5678,0x800,0x200000)"
            "/\\EFI\\fedora\\shimx64.efi\n"
        )
        calls = self._run_with(listing, listing)

        self.assertTrue(any("-c" in call for call in calls))
        self.assertFalse(any(call[:3] == ["efibootmgr", "-b", "0009"] for call in calls))

    def test_does_not_duplicate_an_existing_iceberg_entry(self):
        listing = (
            "Boot0009* Iceberg Linux\tHD(1,GPT,1234-abcd-5678,0x800,0x200000)"
            "/\\EFI\\fedora\\shimx64.efi\n"
        )
        calls = self._run_with(listing)

        self.assertFalse(any("-c" in call for call in calls))
        self.assertFalse(any("-B" in call for call in calls))


class PartitionTests(unittest.TestCase):
    def test_partition_path(self):
        self.assertEqual(ii.partition_path("/dev/vda", 1), "/dev/vda1")
        self.assertEqual(ii.partition_path("/dev/nvme0n1", 2), "/dev/nvme0n1p2")
        self.assertEqual(ii.partition_path("/dev/mmcblk0/", 3), "/dev/mmcblk0p3")

    def test_crypttab_line(self):
        self.assertEqual(
            ii.crypttab_line("1234-abcd"), "iceberg-root UUID=1234-abcd none luks,discard"
        )

    def test_encryption_requires_passphrase(self):
        with self.assertRaises(ii.InstallError):
            ii.InstallConfig.from_mapping(
                {
                    "disk": "/dev/vda",
                    "encrypt": True,
                    "luks_passphrase": "short",
                    "username": "test",
                    "password": "secret123",
                }
            )

    def test_disk_only_config(self):
        cfg = ii.InstallConfig.from_mapping(
            {
                "disk": "/dev/vda",
                "filesystem": "ext4",
                "username": "test",
                "password": "secret123",
            }
        )
        self.assertEqual(cfg.disk, "/dev/vda")
        self.assertEqual(cfg.filesystem, "ext4")

    def test_bad_filesystem(self):
        with self.assertRaises(ii.InstallError):
            ii.InstallConfig.from_mapping(
                {
                    "disk": "/dev/vda",
                    "filesystem": "ntfs",
                    "username": "test",
                    "password": "secret123",
                }
            )

    def test_missing_target(self):
        with self.assertRaises(ii.InstallError):
            ii.InstallConfig.from_mapping(
                {"username": "test", "password": "secret123"}
            )

    def test_partition_disk_commands(self):
        cfg = ii.InstallConfig(
            root="/mnt/target",
            image="example.invalid/iceberg:45",
            username="test",
            password="secret123",
            disk="/dev/vda",
            encrypt=True,
            luks_passphrase="encryption-passphrase",
        )
        calls: list[list[str]] = []

        def fake_run(cmd, **kwargs):
            calls.append([str(part) for part in cmd])
            stdout = "luks-uuid\n" if cmd[:2] == ["cryptsetup", "luksUUID"] else ""
            return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")

        with mock.patch.object(ii, "validate_install_disk", return_value="/dev/vda"), \
                mock.patch.object(ii, "run", side_effect=fake_run), \
                mock.patch.object(ii, "_write_passphrase", return_value="/tmp/fake-key"), \
                mock.patch("os.path.exists", return_value=True), \
                mock.patch("os.makedirs"), \
                mock.patch("time.sleep"):
            result = ii.partition_disk(cfg)

        self.assertEqual(result.luks_uuid, "luks-uuid")
        self.assertEqual(result.root_device, "/dev/mapper/iceberg-root")
        flat = [" ".join(call) for call in calls]
        self.assertTrue(any(call.startswith("parted -s /dev/vda mklabel gpt") for call in flat))
        self.assertTrue(any("cryptsetup luksFormat --type luks2" in call for call in flat))
        self.assertTrue(any("mkfs.btrfs -f -L ICEBERG-ROOT /dev/mapper/iceberg-root" in call for call in flat))
        self.assertTrue(any(call == "mount /dev/mapper/iceberg-root /mnt/target" for call in flat))
        self.assertTrue(any("mkfs.ext4 -F -L ICEBERG-BOOT /dev/vda2" in call for call in flat))
        self.assertTrue(any("mkfs.fat -F32 -n ICEBERG-ESP /dev/vda1" in call for call in flat))


class PodmanInstallArgsTests(unittest.TestCase):
    def test_container_var_tmp_is_not_bound(self):
        # bootc mirrors the *live* /var/tmp into its own mount namespace, so a
        # container-local bind of /var/tmp would be discarded.  The installer
        # binds the target disk over the live /var/tmp instead; see
        # InstallStagingTests.
        cfg = ii.InstallConfig(
            root="/mnt/target",
            image="example.invalid/iceberg:45",
            username="test",
            password="secret123",
        )
        with tempfile.TemporaryDirectory() as state:
            args = ii._podman_install_args(cfg, state)
            self.assertFalse(any(str(part).endswith(":/var/tmp") for part in args))


class InstallStagingTests(unittest.TestCase):
    def test_bind_mounts_target_over_var_tmp(self):
        # containers/image stages multi-gigabyte blobs in /var/tmp and bootc
        # mirrors the live /var/tmp.  Staging them on the target disk keeps
        # the live session's RAM overlay out of the import path.  bootc also
        # requires the target root to contain only mount points, so the
        # directory is bind-mounted onto itself as well.
        with tempfile.TemporaryDirectory() as root:
            calls = []

            def fake_run(cmd, **kwargs):
                calls.append(list(cmd))
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            with mock.patch.object(ii, "run", side_effect=fake_run):
                staging = ii._prepare_staging(root)

            self.assertEqual(staging, os.path.join(root, ii.STAGING_DIRNAME))
            self.assertTrue(os.path.isdir(staging))
            self.assertEqual(
                calls,
                [
                    ["mount", "--bind", staging, staging],
                    ["mount", "--bind", staging, "/var/tmp"],
                ],
            )

    def test_release_unmounts_and_removes(self):
        with tempfile.TemporaryDirectory() as root:
            staging = os.path.join(root, ii.STAGING_DIRNAME)
            os.makedirs(staging)
            calls = []

            def fake_run(cmd, **kwargs):
                calls.append(list(cmd))
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            with mock.patch.object(ii, "run", side_effect=fake_run):
                ii._release_staging(staging, root)

            self.assertEqual(
                calls,
                [["umount", "/var/tmp"], ["umount", staging]],
            )
            self.assertFalse(os.path.exists(staging))

    def test_release_tolerates_removed_directory(self):
        # The target filesystem is not remounted when the directory is gone.
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(list(cmd))
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        with mock.patch.object(ii, "run", side_effect=fake_run):
            ii._release_staging("/nonexistent/.iceberg-install-tmp", "/nonexistent")

        self.assertEqual(
            calls,
            [
                ["umount", "/var/tmp"],
                ["umount", "/nonexistent/.iceberg-install-tmp"],
            ],
        )


class LuksPassphraseTests(unittest.TestCase):
    def test_key_file_contains_exact_passphrase(self):
        # cryptsetup uses --key-file bytes literally.  A trailing newline
        # would become part of the key and would not match the newline the
        # interactive boot prompt strips.
        with tempfile.TemporaryDirectory() as directory:
            path = ii._write_passphrase("iceberg-test-passphrase", directory=directory)
            try:
                with open(path, "rb") as handle:
                    self.assertEqual(handle.read(), b"iceberg-test-passphrase")
                self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
            finally:
                os.unlink(path)


if __name__ == "__main__":
    unittest.main()
