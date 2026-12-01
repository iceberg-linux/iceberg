#!/usr/bin/env python3
"""Unit tests for the Iceberg installer's pure logic.

Run with: python3 -m unittest discover -s tests -v
"""

import os
import sys
import unittest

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
        self.assertIn("useradd --root", script)
        self.assertIn("/var/home", script)
        self.assertNotIn("secret123", script)
        # The password must be read from the state directory, not embedded.
        self.assertIn("PASSWORD_FILE=/run/iceberg/password", script)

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


if __name__ == "__main__":
    unittest.main()
