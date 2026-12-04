#!/usr/bin/env python3
"""Unit tests for the Iceberg TUI installer's pure logic."""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "installer"))

import iceberg_install as ii  # noqa: E402
import iceberg_tui as tui  # noqa: E402


class DiskParsingTests(unittest.TestCase):
    def test_parse_disks_skips_virtual_devices(self):
        data = {
            "blockdevices": [
                {
                    "name": "vda",
                    "path": "/dev/vda",
                    "size": 40 * 1024**3,
                    "type": "disk",
                    "model": "QEMU HARDDISK",
                    "rm": False,
                    "mountpoints": [None],
                    "children": [
                        {"name": "vda1", "path": "/dev/vda1", "mountpoints": [None]},
                    ],
                },
                {"name": "loop0", "path": "/dev/loop0", "type": "loop", "size": 1024},
                {"name": "zram0", "path": "/dev/zram0", "type": "disk", "size": 1024},
            ]
        }
        disks = tui.parse_disks(data)
        self.assertEqual(len(disks), 1)
        disk = disks[0]
        self.assertEqual(disk.path, "/dev/vda")
        self.assertFalse(disk.in_use)
        self.assertIn("QEMU HARDDISK", disk.label)

    def test_parse_disks_marks_mounted_partitions(self):
        data = {
            "blockdevices": [
                {
                    "name": "sda",
                    "path": "/dev/sda",
                    "size": 100,
                    "type": "disk",
                    "mountpoints": [None],
                    "children": [
                        {"name": "sda1", "path": "/dev/sda1", "mountpoints": ["/boot"]},
                    ],
                }
            ]
        }
        disk = tui.parse_disks(data)[0]
        self.assertTrue(disk.in_use)
        self.assertIn("in use", disk.label)


class FormattingTests(unittest.TestCase):
    def test_human_size(self):
        self.assertEqual(tui.human_size(512), "512 B")
        self.assertEqual(tui.human_size(2 * 1024**3), "2.0 GiB")

    def test_summary_text(self):
        cfg = ii.InstallConfig(
            root="/mnt/target",
            image=ii.DEFAULT_IMAGES["kde"],
            desktop="kde",
            disk="/dev/vda",
            filesystem="ext4",
            encrypt=True,
            luks_passphrase="encryption-passphrase",
            username="test",
            hostname="iceberg-test",
            timezone="Europe/Berlin",
        )
        text = tui.summary_text(cfg, 40 * 1024**3)
        self.assertIn("/dev/vda", text)
        self.assertIn("LUKS2", text)
        self.assertIn("ext4", text)
        self.assertIn("kde", text)
        self.assertIn("ALL DATA", text)


class ValidationTests(unittest.TestCase):
    def test_passphrase(self):
        self.assertEqual(tui.validate_passphrase("longenough", "longenough"), "longenough")
        with self.assertRaises(ValueError):
            tui.validate_passphrase("short", "short")
        with self.assertRaises(ValueError):
            tui.validate_passphrase("longenough", "different")

    def test_timezones(self):
        with tempfile.NamedTemporaryFile("w", delete=False) as handle:
            handle.write("# zone.tab\n")
            handle.write("DE\t+5230+01322\tEurope/Berlin\n")
            handle.write("FR\t+4852+00220\tEurope/Paris\n")
            handle.write("UTC\t+0000+00000\tUTC\n")
            path = handle.name
        try:
            zones = tui.load_timezones(path)
        finally:
            os.unlink(path)
        self.assertEqual(zones["Europe"], ["Europe/Berlin", "Europe/Paris"])
        self.assertEqual(zones["UTC"], ["UTC"])

    def test_all_editions_have_images(self):
        for tag, _label in tui.EDITIONS:
            self.assertIn(tag, ii.DEFAULT_IMAGES)


if __name__ == "__main__":
    unittest.main()
