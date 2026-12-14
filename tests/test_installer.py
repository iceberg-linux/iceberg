#!/usr/bin/env python3
"""Unit tests for the Iceberg installer's pure logic.

Run with: python3 -m unittest discover -s tests -v
"""

import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from collections import namedtuple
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
        script = ii._finalize_script(
            cfg, ["# fstab"], "/dev/vda3", True, "/run/iceberg"
        )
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
            cfg,
            ["# fstab"],
            "/dev/mapper/iceberg-root",
            True,
            "/run/iceberg",
            "luks-uuid",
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

    def test_bootc_args_skip_fetch_check(self):
        cfg = ii.InstallConfig(
            root="/mnt/target",
            image="example.invalid/iceberg:45",
            username="test",
            password="secret123",
            skip_fetch_check=True,
        )
        root = ii.Mount("/", "/dev/vda3", "root-uuid", "btrfs", "rw")
        args = ii._bootc_install_args(cfg, root, None, True)
        self.assertIn("--skip-fetch-check", args)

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


class ImageInspectTests(unittest.TestCase):
    def _inspect(self, output: str, image: str = "ghcr.io/iceberg-linux/iceberg:45"):
        with mock.patch.object(
            ii,
            "run",
            return_value=subprocess.CompletedProcess([], 0, stdout=output, stderr=""),
        ) as fake:
            return ii.inspect_image(image), fake

    def test_parses_digest_and_layer_sizes(self):
        info, fake = self._inspect("sha256:" + "a" * 64 + "|100 250 50 ")
        self.assertEqual(info.digest, "sha256:" + "a" * 64)
        self.assertEqual(info.compressed_bytes, 400)
        self.assertEqual(info.source, "docker://ghcr.io/iceberg-linux/iceberg:45")
        self.assertIn("--no-creds", fake.call_args.args[0])
        self.assertGreaterEqual(info.staging_bytes, 400)

    def test_non_ghcr_skips_no_creds(self):
        info, fake = self._inspect(
            "sha256:" + "b" * 64 + "|10 ",
            "10.0.2.2:5000/iceberg:45",
        )
        self.assertEqual(info.source, "docker://10.0.2.2:5000/iceberg:45")
        self.assertNotIn("--no-creds", fake.call_args.args[0])

    def test_ghcr_403_explains_anonymous_access(self):
        error = ii.InstallError(
            "Requesting bearer token: received unexpected HTTP status: 403 Forbidden"
        )
        with mock.patch.object(ii, "run", side_effect=error):
            with self.assertRaises(ii.InstallError) as caught:
                ii.inspect_image("ghcr.io/iceberg-linux/iceberg:45")
        message = str(caught.exception)
        self.assertIn("anonymous access", message)
        self.assertIn("do not require GitHub credentials", message)
        self.assertIn("skopeo inspect --no-creds", message)

    def test_manifest_unknown_is_explained(self):
        error = ii.InstallError("manifest unknown")
        with mock.patch.object(ii, "run", side_effect=error):
            with self.assertRaises(ii.InstallError) as caught:
                ii.inspect_image("ghcr.io/iceberg-linux/iceberg:99")
        self.assertIn("does not exist", str(caught.exception))

    def test_missing_digest_is_rejected(self):
        with mock.patch.object(
            ii,
            "run",
            return_value=subprocess.CompletedProcess([], 0, stdout="|1 ", stderr=""),
        ):
            with self.assertRaises(ii.InstallError) as caught:
                ii.inspect_image("10.0.2.2:5000/iceberg:45")
        self.assertIn("unverifiable", str(caught.exception))

    def test_signature_is_verified_before_download(self):
        calls: list[list[str]] = []

        def fake_run(cmd, **kwargs):
            calls.append([str(part) for part in cmd])
            return subprocess.CompletedProcess(
                cmd, 0, stdout="sha256:" + "c" * 64 + "|1 ", stderr=""
            )

        with mock.patch.object(ii, "run", side_effect=fake_run), \
             mock.patch.object(ii.shutil, "which", return_value="/usr/bin/cosign"):
            ii.inspect_image("ghcr.io/iceberg-linux/iceberg:45", "/keys/cosign.pub")
        self.assertEqual(calls[0][0], "skopeo")
        self.assertEqual(calls[1][:3], ["cosign", "verify", "--key"])
        self.assertIn("ghcr.io/iceberg-linux/iceberg:45", calls[1])


class ProgressTests(unittest.TestCase):
    def test_format_bytes(self):
        self.assertEqual(ii._format_bytes(0), "0 B")
        self.assertEqual(ii._format_bytes(1536), "1.5 KiB")
        self.assertEqual(ii._format_bytes(2 * 1024**3), "2.0 GiB")

    def test_download_monitor_reports_staged_bytes(self):
        with tempfile.TemporaryDirectory() as path:
            with open(os.path.join(path, "blob"), "wb") as handle:
                handle.write(b"12345")
            updates: list[tuple[float, str]] = []

            class OneShotStop:
                calls = 0

                def wait(self, timeout):
                    self.calls += 1
                    return self.calls > 1

            ii._monitor_download(
                path, 10, lambda value, message: updates.append((value, message)),
                OneShotStop(),
            )
            self.assertEqual(len(updates), 1)
            self.assertAlmostEqual(updates[0][0], 0.23)
            self.assertIn("5 B / 10 B", updates[0][1])


class StageImageTests(unittest.TestCase):
    def test_digest_mismatch_is_rejected_and_cleaned(self):
        info = ii.ImageInfo(
            image="example.invalid/iceberg:45",
            source="docker://example.invalid/iceberg:45",
            digest="sha256:" + "a" * 64,
            compressed_bytes=10,
        )
        with tempfile.TemporaryDirectory() as path:
            staging = ii.StagingArea(path=path)

            def fake_run(cmd, **kwargs):
                digestfile = cmd[cmd.index("--digestfile") + 1]
                with open(digestfile, "w", encoding="utf-8") as handle:
                    handle.write("sha256:" + "b" * 64 + "\n")
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            with mock.patch.object(ii, "run", side_effect=fake_run):
                with self.assertRaises(ii.InstallError) as caught:
                    ii.stage_image(info, staging)
            self.assertIn("does not match", str(caught.exception))
            self.assertEqual(os.listdir(path), [])
            self.assertEqual(staging.image_dir, "")

    def test_uses_dir_transport_and_digestfile(self):
        info = ii.ImageInfo(
            image="example.invalid/iceberg:45",
            source="docker://example.invalid/iceberg:45",
            digest="sha256:" + "a" * 64,
            compressed_bytes=10,
        )
        with tempfile.TemporaryDirectory() as path:
            staging = ii.StagingArea(path=path)
            commands: list[list[str]] = []

            def fake_run(cmd, **kwargs):
                commands.append([str(part) for part in cmd])
                digestfile = cmd[cmd.index("--digestfile") + 1]
                with open(digestfile, "w", encoding="utf-8") as handle:
                    handle.write(info.digest + "\n")
                image_dir = cmd[-1].split(":", 1)[1]
                with open(os.path.join(image_dir, "manifest.json"), "w", encoding="utf-8") as handle:
                    handle.write("{}")
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            with mock.patch.object(ii, "run", side_effect=fake_run):
                with self.assertRaises(ii.InstallError):
                    # manifest {} does not match the expected digest
                    ii.stage_image(info, staging)
            self.assertIn("--digestfile", commands[0])
            self.assertTrue(commands[0][-1].startswith("dir:"))

    def test_progress_callback_receives_the_verification_stage(self):
        manifest = b"{}"
        payload = b"layer data"
        digest = "sha256:" + hashlib.sha256(manifest).hexdigest()
        info = ii.ImageInfo(
            image="example.invalid/iceberg:45",
            source="docker://example.invalid/iceberg:45",
            digest=digest,
            compressed_bytes=len(payload),
        )
        with tempfile.TemporaryDirectory() as path:
            staging = ii.StagingArea(path=path)
            updates: list[tuple[float, str]] = []

            def fake_run(cmd, **kwargs):
                digestfile = cmd[cmd.index("--digestfile") + 1]
                with open(digestfile, "w", encoding="utf-8") as handle:
                    handle.write(digest + "\n")
                image_dir = cmd[-1].split(":", 1)[1]
                with open(os.path.join(image_dir, "manifest.json"), "wb") as handle:
                    handle.write(manifest)
                blob = hashlib.sha256(payload).hexdigest()
                with open(os.path.join(image_dir, blob), "wb") as handle:
                    handle.write(payload)
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            with mock.patch.object(ii, "run", side_effect=fake_run):
                ii.stage_image(
                    info,
                    staging,
                    progress=lambda value, message: updates.append((value, message)),
                )
            self.assertIn((0.38, "Verifying the downloaded image"), updates)

    def test_interrupted_download_leaves_no_partial_image(self):
        info = ii.ImageInfo(
            image="example.invalid/iceberg:45",
            source="docker://example.invalid/iceberg:45",
            digest="sha256:" + "a" * 64,
            compressed_bytes=10,
        )
        with tempfile.TemporaryDirectory() as path:
            staging = ii.StagingArea(path=path)

            def fake_run(cmd, **kwargs):
                image_dir = cmd[-1].split(":", 1)[1]
                with open(os.path.join(image_dir, "partial-blob"), "wb") as handle:
                    handle.write(b"partial")
                raise ii.InstallError("connection reset")

            with mock.patch.object(ii, "run", side_effect=fake_run):
                with self.assertRaises(ii.InstallError):
                    ii.stage_image(info, staging)
            self.assertEqual(os.listdir(path), [])
            self.assertEqual(staging.image_dir, "")

    def test_blob_checksum_is_verified(self):
        payload = b"layer data"
        blob = hashlib.sha256(payload).hexdigest()
        manifest = b"{}"
        expected = "sha256:" + hashlib.sha256(manifest).hexdigest()
        with tempfile.TemporaryDirectory() as path:
            with open(os.path.join(path, "manifest.json"), "wb") as handle:
                handle.write(manifest)
            with open(os.path.join(path, blob), "wb") as handle:
                handle.write(payload)
            ii.verify_staged_image(path, expected)
            with open(os.path.join(path, blob), "wb") as handle:
                handle.write(b"corrupted")
            with self.assertRaises(ii.InstallError) as caught:
                ii.verify_staged_image(path, expected)
        self.assertIn("failed its checksum", str(caught.exception))

    def test_manifest_checksum_is_verified(self):
        with tempfile.TemporaryDirectory() as path:
            with open(os.path.join(path, "manifest.json"), "wb") as handle:
                handle.write(b"{}")
            with self.assertRaises(ii.InstallError) as caught:
                ii.verify_staged_image(path, "sha256:" + "0" * 64)
        self.assertIn("manifest failed", str(caught.exception))

    def test_image_without_layers_is_rejected(self):
        manifest = b"{}"
        expected = "sha256:" + hashlib.sha256(manifest).hexdigest()
        with tempfile.TemporaryDirectory() as path:
            with open(os.path.join(path, "manifest.json"), "wb") as handle:
                handle.write(manifest)
            with self.assertRaises(ii.InstallError) as caught:
                ii.verify_staged_image(path, expected)
        self.assertIn("no layers", str(caught.exception))


class StagingDeviceTests(unittest.TestCase):
    def _fake_run(self, kind="disk", size=20 * 1024**3):
        def fake_run(cmd, **kwargs):
            cmd = [str(part) for part in cmd]
            if cmd[:2] == ["lsblk", "-dno"] and "TYPE" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout=kind + "\n", stderr="")
            if cmd[:2] == ["blockdev", "--getsize64"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=f"{size}\n", stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        return fake_run

    def test_accepts_a_dedicated_blank_disk(self):
        with mock.patch.object(ii, "run", side_effect=self._fake_run()), \
             mock.patch.object(ii, "live_media_disks", return_value=set()), \
             mock.patch.object(ii, "disk_in_use", return_value=False), \
             mock.patch.object(ii, "_parent_disk", side_effect=lambda p: p), \
             mock.patch.object(ii.os.path, "exists", return_value=True), \
             mock.patch.object(ii.os, "stat") as fake_stat:
            fake_stat.return_value.st_mode = stat.S_IFBLK | 0o600
            self.assertTrue(
                ii.validate_staging_device("/dev/vdb", "/dev/vda", 1024)
            )

    def test_rejects_the_target_disk(self):
        with mock.patch.object(ii, "run", side_effect=self._fake_run()), \
             mock.patch.object(ii, "live_media_disks", return_value=set()), \
             mock.patch.object(ii, "disk_in_use", return_value=False), \
             mock.patch.object(ii, "_parent_disk", side_effect=lambda p: p), \
             mock.patch.object(ii.os.path, "exists", return_value=True), \
             mock.patch.object(ii.os, "stat") as fake_stat:
            fake_stat.return_value.st_mode = stat.S_IFBLK | 0o600
            with self.assertRaises(ii.InstallError) as caught:
                ii.validate_staging_device("/dev/vda", "/dev/vda", 1024)
        self.assertIn("same disk", str(caught.exception))

    def test_rejects_the_live_media(self):
        with mock.patch.object(ii, "run", side_effect=self._fake_run()), \
             mock.patch.object(ii, "live_media_disks", return_value={"/dev/vdb"}), \
             mock.patch.object(ii, "disk_in_use", return_value=False), \
             mock.patch.object(ii, "_parent_disk", side_effect=lambda p: p), \
             mock.patch.object(ii.os.path, "exists", return_value=True), \
             mock.patch.object(ii.os, "stat") as fake_stat:
            fake_stat.return_value.st_mode = stat.S_IFBLK | 0o600
            with self.assertRaises(ii.InstallError) as caught:
                ii.validate_staging_device("/dev/vdb", "/dev/vda", 1024)
        self.assertIn("live installation medium", str(caught.exception))

    def test_rejects_a_partition(self):
        with mock.patch.object(ii, "run", side_effect=self._fake_run(kind="part")), \
             mock.patch.object(ii, "live_media_disks", return_value=set()), \
             mock.patch.object(ii, "disk_in_use", return_value=False), \
             mock.patch.object(ii, "_parent_disk", side_effect=lambda p: p), \
             mock.patch.object(ii.os.path, "exists", return_value=True), \
             mock.patch.object(ii.os, "stat") as fake_stat:
            fake_stat.return_value.st_mode = stat.S_IFBLK | 0o600
            with self.assertRaises(ii.InstallError) as caught:
                ii.validate_staging_device("/dev/vdb1", "/dev/vda", 1024)
        self.assertIn("partition", str(caught.exception))

    def test_rejects_a_disk_that_is_too_small(self):
        with mock.patch.object(ii, "run", side_effect=self._fake_run(size=1024)), \
             mock.patch.object(ii, "live_media_disks", return_value=set()), \
             mock.patch.object(ii, "disk_in_use", return_value=False), \
             mock.patch.object(ii, "_parent_disk", side_effect=lambda p: p), \
             mock.patch.object(ii.os.path, "exists", return_value=True), \
             mock.patch.object(ii.os, "stat") as fake_stat:
            fake_stat.return_value.st_mode = stat.S_IFBLK | 0o600
            with self.assertRaises(ii.InstallError) as caught:
                ii.validate_staging_device("/dev/vdb", "/dev/vda", 4096)
        self.assertIn("too small", str(caught.exception))


class StagingSelectionTests(unittest.TestCase):
    def _info(self, size=1024):
        return ii.ImageInfo(
            image="example.invalid/iceberg:45",
            source="docker://example.invalid/iceberg:45",
            digest="sha256:" + "a" * 64,
            compressed_bytes=size,
        )

    def test_no_staging_means_direct_mode(self):
        cfg = ii.InstallConfig(root="/mnt/target", image="x", username="u", password="p")
        with mock.patch.object(ii, "cleanup_stale_image_staging"):
            self.assertIsNone(ii.prepare_image_staging(cfg, self._info()))

    def test_insufficient_staging_directory_is_rejected(self):
        cfg = ii.InstallConfig(
            root="/mnt/target",
            image="x",
            username="u",
            password="p",
            staging_dir="/staging",
        )
        with mock.patch.object(ii.os.path, "isdir", return_value=True), \
             mock.patch.object(ii, "_findmnt_source", return_value=""), \
             mock.patch.object(ii.shutil, "disk_usage") as usage:
            usage.return_value = namedtuple("Usage", "total used free")(0, 0, 1024)
            with self.assertRaises(ii.InstallError) as caught:
                ii.prepare_image_staging(cfg, self._info(10 * 1024**3))
        self.assertIn("Not enough temporary storage", str(caught.exception))

    def test_staging_directory_on_the_target_disk_is_rejected(self):
        cfg = ii.InstallConfig(
            root="/mnt/target",
            disk="/dev/vda",
            image="x",
            username="u",
            password="p",
            staging_dir="/staging",
        )
        with mock.patch.object(ii.os.path, "isdir", return_value=True), \
             mock.patch.object(ii, "_findmnt_source", return_value="/dev/vda1"), \
             mock.patch.object(ii, "_parent_disk", return_value="/dev/vda"), \
             mock.patch.object(ii, "live_media_disks", return_value=set()):
            with self.assertRaises(ii.InstallError) as caught:
                ii.prepare_image_staging(cfg, self._info(1024))
        self.assertIn("installation target disk", str(caught.exception))

    def test_device_is_formatted_before_mount(self):
        cfg = ii.InstallConfig(
            root="/mnt/target",
            image="x",
            username="u",
            password="p",
            staging_device="/dev/vdb",
        )
        calls: list[list[str]] = []

        def fake_run(cmd, **kwargs):
            calls.append([str(part) for part in cmd])
            if str(cmd[0]).startswith("mkfs"):
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        with mock.patch.object(ii, "validate_staging_device", return_value="/dev/vdb"), \
             mock.patch.object(ii, "run", side_effect=fake_run), \
             mock.patch.object(ii.shutil, "disk_usage") as usage, \
             mock.patch.object(ii.os, "makedirs"):
            usage.return_value = namedtuple("Usage", "total used free")(0, 0, 30 * 1024**3)
            area = ii.prepare_image_staging(cfg, self._info(10))
        flat = [" ".join(call) for call in calls]
        self.assertTrue(any(call.startswith("wipefs -a /dev/vdb") for call in flat))
        self.assertTrue(any(call.startswith("mkfs.ext4") for call in flat))
        self.assertTrue(any(call == f"mount /dev/vdb {ii.IMAGE_STAGING_MOUNT}" for call in flat))
        self.assertEqual(area.device, "/dev/vdb")
        self.assertTrue(area.mounted)


class PasswordPolicyTests(unittest.TestCase):
    def test_short_password_is_rejected(self):
        with self.assertRaises(ii.InstallError) as caught:
            ii.validate_account_password("test", "short")
        self.assertIn("at least 8", str(caught.exception))

    def test_pwquality_rejection_is_reported(self):
        proc = subprocess.CompletedProcess(
            [], 1, stdout="", stderr="The password contains the user name in some form"
        )
        with mock.patch.object(ii.shutil, "which", return_value="/usr/sbin/pwscore"), \
             mock.patch.object(ii.os.path, "exists", return_value=True), \
             mock.patch.object(ii.subprocess, "run", return_value=proc):
            with self.assertRaises(ii.InstallError) as caught:
                ii.validate_account_password("test", "iceberg-test")
        self.assertIn("stronger", str(caught.exception))
        self.assertIn("user name", str(caught.exception))

    def test_strong_password_passes(self):
        proc = subprocess.CompletedProcess([], 0, stdout="100\n", stderr="")
        with mock.patch.object(ii.shutil, "which", return_value="/usr/sbin/pwscore"), \
             mock.patch.object(ii.os.path, "exists", return_value=True), \
             mock.patch.object(ii.subprocess, "run", return_value=proc):
            ii.validate_account_password("test", "Iceberg-7f3Kx9")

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


class BootcSourceTests(unittest.TestCase):
    def _args(self, source):
        cfg = ii.InstallConfig(
            root="/mnt/target",
            image="example.invalid/iceberg:45",
            username="test",
            password="secret123",
        )
        root = ii.Mount("/", "/dev/vda3", "root-uuid", "btrfs", "rw")
        return ii._bootc_install_args(
            cfg, root, None, True, source_imgref=source
        )

    def test_staged_source_is_a_local_directory(self):
        args = self._args("dir:/run/iceberg/image-staging/image-abc")
        text = " ".join(args)
        self.assertIn("--source-imgref dir:/run/iceberg/image-staging/image-abc", text)
        # bootc must still record the registry reference for future updates.
        self.assertIn("--target-imgref example.invalid/iceberg:45", text)
        self.assertNotIn("--source-imgref docker://", text)

    def test_direct_source_is_the_registry(self):
        args = self._args("docker://example.invalid/iceberg:45")
        self.assertIn(
            "--source-imgref docker://example.invalid/iceberg:45", " ".join(args)
        )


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


class OfflineImageTests(unittest.TestCase):
    def _payload(self, root, *, desktop="console", digest=None):
        path = os.path.join(root, "offline-image")
        os.makedirs(path)
        layer = b"offline layer data"
        name = hashlib.sha256(layer).hexdigest()
        with open(os.path.join(path, name), "wb") as handle:
            handle.write(layer)
        manifest = json.dumps(
            {
                "schemaVersion": 2,
                "layers": [
                    {
                        "mediaType": "application/vnd.oci.image.layer.v1.tar+zstd",
                        "digest": f"sha256:{name}",
                        "size": len(layer),
                    }
                ],
            }
        ).encode()
        with open(os.path.join(path, "manifest.json"), "wb") as handle:
            handle.write(manifest)
        actual = f"sha256:{hashlib.sha256(manifest).hexdigest()}"
        metadata = {
            "desktop": desktop,
            "image": ii.DEFAULT_IMAGES[desktop],
            "digest": digest or actual,
            "compressed_bytes": len(layer),
        }
        with open(os.path.join(root, "offline-image.json"), "w", encoding="utf-8") as handle:
            json.dump(metadata, handle)
        return path, actual

    def test_detects_and_describes_a_bundled_image(self):
        with tempfile.TemporaryDirectory() as root:
            path, digest = self._payload(root)
            with mock.patch.dict(os.environ, {ii.OFFLINE_IMAGE_ENV: path}):
                image = ii.offline_image()
        self.assertIsNotNone(image)
        self.assertEqual(image.path, path)
        self.assertEqual(image.desktop, "console")
        self.assertEqual(image.digest, digest)
        self.assertEqual(image.image, ii.DEFAULT_IMAGES["console"])
        self.assertGreater(image.compressed_bytes, 0)

    def test_missing_metadata_is_rejected(self):
        with tempfile.TemporaryDirectory() as root:
            path, _digest = self._payload(root)
            os.unlink(os.path.join(root, "offline-image.json"))
            with mock.patch.dict(os.environ, {ii.OFFLINE_IMAGE_ENV: path}):
                with self.assertRaises(ii.InstallError) as caught:
                    ii.offline_image()
        self.assertIn("metadata", str(caught.exception))

    def test_digest_mismatch_is_rejected(self):
        with tempfile.TemporaryDirectory() as root:
            path, _digest = self._payload(root, digest="sha256:" + "0" * 64)
            with mock.patch.dict(os.environ, {ii.OFFLINE_IMAGE_ENV: path}):
                with self.assertRaises(ii.InstallError) as caught:
                    ii.offline_image()
        self.assertIn("does not match its metadata", str(caught.exception))

    def test_no_payload_returns_none(self):
        with tempfile.TemporaryDirectory() as root:
            with mock.patch.dict(
                os.environ,
                {ii.OFFLINE_IMAGE_ENV: os.path.join(root, "missing")},
            ):
                self.assertIsNone(ii.offline_image())


class InstallFlowTests(unittest.TestCase):
    def _cfg(self, **kwargs):
        return ii.InstallConfig(
            root="/mnt/target",
            disk="/dev/vda",
            image="example.invalid/iceberg:45",
            username="test",
            password="secret123",
            **kwargs,
        )

    def _patches(self, info, area, stage_side_effect, partition):
        return [
            mock.patch.object(ii, "_check_platform"),
            mock.patch.object(ii, "validate_account_password"),
            mock.patch.object(ii, "_hash_account_password", return_value=""),
            mock.patch.object(ii, "validate_install_disk"),
            mock.patch.object(ii, "cleanup_stale_image_staging"),
            mock.patch.object(ii, "_acquire_install_lock", return_value=mock.Mock()),
            mock.patch.object(ii, "inspect_image", return_value=info),
            mock.patch.object(ii, "prepare_image_staging", return_value=area),
            mock.patch.object(ii, "_bind_var_tmp", return_value="/staging/.tmp"),
            mock.patch.object(ii, "_unbind_var_tmp"),
            mock.patch.object(ii, "stage_image", side_effect=stage_side_effect),
            mock.patch.object(ii, "partition_disk", side_effect=partition),
        ]

    def test_staged_image_is_downloaded_before_partitioning(self):
        info = ii.ImageInfo(
            "example.invalid/iceberg:45",
            "docker://example.invalid/iceberg:45",
            "sha256:" + "a" * 64,
            1,
        )
        area = ii.StagingArea(path="/staging")
        area.cleanup = mock.Mock()  # type: ignore[method-assign]
        calls: list[str] = []

        def stage(_info, _area, _progress=None):
            calls.append("download+verify")

        def partition(_cfg):
            calls.append("partition")
            raise RuntimeError("stop after ordering assertion")

        patches = self._patches(info, area, stage, partition)
        for patcher in patches:
            patcher.start()
        try:
            with self.assertRaises(RuntimeError):
                ii.install(self._cfg(staging_device="/dev/vdb"))
        finally:
            for patcher in reversed(patches):
                patcher.stop()
        self.assertEqual(calls, ["download+verify", "partition"])
        area.cleanup.assert_called_once()

    def test_failed_download_never_partitions_the_target(self):
        info = ii.ImageInfo(
            "example.invalid/iceberg:45",
            "docker://example.invalid/iceberg:45",
            "sha256:" + "a" * 64,
            1,
        )
        area = ii.StagingArea(path="/staging")
        area.cleanup = mock.Mock()  # type: ignore[method-assign]

        def stage(_info, _area, _progress=None):
            raise ii.InstallError("download failed")

        partition = mock.Mock()
        patches = self._patches(info, area, stage, partition)
        for patcher in patches:
            patcher.start()
        try:
            with self.assertRaises(ii.InstallError):
                ii.install(self._cfg(staging_device="/dev/vdb"))
        finally:
            for patcher in reversed(patches):
                patcher.stop()
        partition.assert_not_called()
        area.cleanup.assert_called_once()

    def test_direct_mode_skips_staging(self):
        info = ii.ImageInfo(
            "example.invalid/iceberg:45",
            "docker://example.invalid/iceberg:45",
            "sha256:" + "a" * 64,
            1,
        )
        stage = mock.Mock()
        partition = mock.Mock(side_effect=RuntimeError("stop"))
        patches = self._patches(info, None, stage, partition)
        for patcher in patches:
            patcher.start()
        try:
            with self.assertRaises(RuntimeError):
                ii.install(self._cfg())
        finally:
            for patcher in reversed(patches):
                patcher.stop()
        stage.assert_not_called()
        partition.assert_called_once()

    def test_offline_image_is_verified_before_partitioning_without_staging(self):
        offline = ii.OfflineImage(
            path="/media/offline-image",
            desktop="console",
            image=ii.DEFAULT_IMAGES["console"],
            digest="sha256:" + "b" * 64,
            compressed_bytes=1024,
        )
        calls: list[str] = []
        verify = mock.Mock(side_effect=lambda _path, _digest: calls.append("verify"))

        def partition(_cfg):
            calls.append("partition")
            raise RuntimeError("stop")

        partition = mock.Mock(side_effect=partition)
        inspect = mock.Mock()
        staging = mock.Mock()
        stage = mock.Mock()
        patches = [
            mock.patch.object(ii, "_check_platform"),
            mock.patch.object(ii, "validate_account_password"),
            mock.patch.object(ii, "_hash_account_password", return_value=""),
            mock.patch.object(ii, "validate_install_disk"),
            mock.patch.object(ii, "cleanup_stale_image_staging"),
            mock.patch.object(ii, "_acquire_install_lock", return_value=mock.Mock()),
            mock.patch.object(ii, "offline_image", return_value=offline),
            mock.patch.object(ii, "verify_staged_image", verify),
            mock.patch.object(ii, "inspect_image", inspect),
            mock.patch.object(ii, "prepare_image_staging", staging),
            mock.patch.object(ii, "stage_image", stage),
            mock.patch.object(ii, "partition_disk", partition),
        ]
        for patcher in patches:
            patcher.start()
        cfg = self._cfg(desktop="console")
        try:
            with self.assertRaises(RuntimeError):
                ii.install(cfg)
        finally:
            for patcher in reversed(patches):
                patcher.stop()
        self.assertEqual(calls, ["verify", "partition"])
        verify.assert_called_once_with(offline.path, offline.digest)
        inspect.assert_not_called()
        staging.assert_not_called()
        stage.assert_not_called()
        self.assertEqual(cfg.image, offline.image)
        self.assertTrue(cfg.skip_fetch_check)

    def test_offline_iso_rejects_a_different_edition(self):
        offline = ii.OfflineImage(
            path="/media/offline-image",
            desktop="console",
            image=ii.DEFAULT_IMAGES["console"],
            digest="sha256:" + "b" * 64,
            compressed_bytes=1024,
        )
        verify = mock.Mock()
        patches = [
            mock.patch.object(ii, "_check_platform"),
            mock.patch.object(ii, "validate_account_password"),
            mock.patch.object(ii, "_hash_account_password", return_value=""),
            mock.patch.object(ii, "validate_install_disk"),
            mock.patch.object(ii, "cleanup_stale_image_staging"),
            mock.patch.object(ii, "_acquire_install_lock", return_value=mock.Mock()),
            mock.patch.object(ii, "offline_image", return_value=offline),
            mock.patch.object(ii, "verify_staged_image", verify),
        ]
        for patcher in patches:
            patcher.start()
        try:
            with self.assertRaises(ii.InstallError) as caught:
                ii.install(self._cfg(desktop="gnome"))
        finally:
            for patcher in reversed(patches):
                patcher.stop()
        self.assertIn("contains the console edition", str(caught.exception))
        verify.assert_not_called()


class SafetyCheckTests(unittest.TestCase):
    def _block_device(self):
        patcher = mock.patch.object(ii.os.path, "exists", return_value=True)
        stat_patcher = mock.patch.object(ii.os, "stat")
        fake_stat = stat_patcher.start()
        fake_stat.return_value.st_mode = stat.S_IFBLK | 0o600
        patcher.start()
        self.addCleanup(stat_patcher.stop)
        self.addCleanup(patcher.stop)

    def test_rejects_the_live_medium_as_the_target(self):
        self._block_device()
        with mock.patch.object(ii, "_mounted_sources", return_value=set()), \
             mock.patch.object(ii, "live_media_disks", return_value={"/dev/sda"}), \
             mock.patch.object(ii, "disk_in_use", return_value=False):
            with self.assertRaises(ii.InstallError) as caught:
                ii.validate_install_disk("/dev/sda")
        self.assertIn("live installation medium", str(caught.exception))

    def test_accepts_an_empty_disk(self):
        self._block_device()
        with mock.patch.object(ii, "_mounted_sources", return_value=set()), \
             mock.patch.object(ii, "live_media_disks", return_value={"/dev/sda"}), \
             mock.patch.object(ii, "disk_in_use", return_value=False), \
             mock.patch.object(
                 ii,
                 "run",
                 return_value=subprocess.CompletedProcess(
                     [], 0, stdout=str(40 * 1024**3), stderr=""
                 ),
             ):
            self.assertEqual(ii.validate_install_disk("/dev/vda"), "/dev/vda")

    def test_existing_operating_system_is_rejected(self):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "usr"))
            with self.assertRaises(ii.InstallError) as caught:
                ii._check_target_empty(root)
        self.assertIn("already contains an operating system", str(caught.exception))

    def test_empty_target_is_accepted(self):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "boot"))
            ii._check_target_empty(root)

    def test_target_without_enough_space_is_rejected(self):
        with tempfile.TemporaryDirectory() as root:
            usage = namedtuple("Usage", "total used free")(
                0, 0, ii.MIN_ROOT_BYTES - 1
            )
            with mock.patch.object(ii.shutil, "disk_usage", return_value=usage), \
                 mock.patch.object(
                     ii.os, "statvfs",
                     return_value=mock.Mock(
                         f_bavail=(ii.MIN_ROOT_BYTES - 1) // 4096,
                         f_frsize=4096,
                     ),
                 ):
                with self.assertRaises(ii.InstallError) as caught:
                    ii._check_disk_space(root)
        self.assertIn("too small", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
