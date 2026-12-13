#!/usr/bin/env python3
"""Unit tests for the Iceberg TUI installer's pure logic."""

import io
import os
import signal
import sys
import tempfile
import unittest
from unittest import mock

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


class ScriptedDialog(tui.Dialog):
    """Real Dialog subclass that answers from a list instead of running dialog."""

    def __init__(self, answers):
        super().__init__()
        self.answers = list(answers)
        self.calls: list[list[str]] = []

    def _run(self, args):
        self.calls.append(list(args))
        if not self.answers:
            raise AssertionError("dialog called more often than scripted")
        return self.answers.pop(0)


def staging_disk(path: str = "/dev/vdb", size: int = 12 * 1024**3) -> tui.DiskInfo:
    return tui.DiskInfo(
        path=path, size=size, model="test disk", removable=False, in_use=False
    )


class ChooseStagingTests(unittest.TestCase):
    """Drive the real dialog wrapper so call-site arguments are type-checked.

    A Mock accepts any keyword, which is how the first release candidate shipped
    a call to ``Dialog.menu(..., height=20)`` and crashed at "Temporary storage".
    """

    def installer(self, answers):
        ui = ScriptedDialog(answers)
        installer = tui.Installer(ui)
        installer.cfg.disk = "/dev/vda"
        return installer, ui

    def choose(self, installer, disks):
        with mock.patch.object(tui, "list_disks", return_value=disks), \
             mock.patch.object(tui.core, "live_media_disks", return_value=set()), \
             mock.patch.object(tui.core, "_parent_disk", side_effect=lambda p: p):
            installer.choose_staging()

    def test_direct_mode_uses_the_real_wrapper_signature(self):
        installer, ui = self.installer([(0, "direct"), (0, "")])
        self.choose(installer, [staging_disk()])
        self.assertEqual(installer.cfg.staging_device, "")
        menu = next(call for call in ui.calls if "--menu" in call)
        # The wrapper fixes the geometry; the call site must not invent kwargs.
        self.assertIn("18", menu)
        self.assertIn("74", menu)

    def test_selecting_a_staging_disk_records_it(self):
        installer, ui = self.installer([(0, "/dev/vdb"), (0, "")])
        self.choose(installer, [staging_disk()])
        self.assertEqual(installer.cfg.staging_device, "/dev/vdb")
        self.assertTrue(any("Erase temporary disk" in call for call in ui.calls))

    def test_small_disk_is_not_offered(self):
        installer, ui = self.installer([(0, "direct"), (0, "")])
        self.choose(installer, [staging_disk(size=1024**3)])
        menu = next(call for call in ui.calls if "--menu" in call)
        self.assertNotIn("/dev/vdb", menu)

    def test_cancelling_the_direct_warning_leaves_no_staging_device(self):
        installer, _ = self.installer([(0, "direct"), (1, "")])
        with self.assertRaises(tui.Cancelled):
            self.choose(installer, [staging_disk()])


class ChooseUserTests(unittest.TestCase):
    """The password policy must be applied while the form is filled in.

    The first 1.0 ISO only checked length and equality here, so a password
    containing the user name was accepted and then rejected by pwquality at
    the start of the install, after every screen had been completed.
    """

    def test_rejected_password_is_retried_during_setup(self):
        weak = "iceberg-1234"
        strong = "Correct-Horse-9"
        ui = ScriptedDialog(
            [
                (0, "iceberg"),  # username
                (0, ""),  # full name
                (0, weak),  # password
                (0, weak),  # confirmation
                (0, ""),  # msgbox: rejected
                (0, strong),  # password, second attempt
                (0, strong),  # confirmation
            ]
        )
        installer = tui.Installer(ui)

        def policy(username, password):
            if password == weak:
                raise tui.core.InstallError(
                    "The password contains the user name in some form"
                )

        with mock.patch.object(
            tui.core, "validate_account_password", side_effect=policy
        ) as check:
            installer.choose_user()

        self.assertEqual(installer.cfg.username, "iceberg")
        self.assertEqual(installer.cfg.password, strong)
        self.assertEqual(check.call_count, 2)
        messages = [call for call in ui.calls if "--msgbox" in call]
        self.assertTrue(any("user name" in " ".join(call) for call in messages))

    def test_policy_is_checked_with_the_real_username(self):
        ui = ScriptedDialog(
            [(0, "alice"), (0, ""), (0, "S3cure-Pass"), (0, "S3cure-Pass")]
        )
        installer = tui.Installer(ui)
        with mock.patch.object(tui.core, "validate_account_password") as check:
            installer.choose_user()
        check.assert_called_once_with("alice", "S3cure-Pass")


class TerminalSignalTests(unittest.TestCase):
    def test_terminal_interrupts_are_ignored(self):
        signals = (signal.SIGINT, signal.SIGTSTP, signal.SIGQUIT)
        saved = {sig: signal.getsignal(sig) for sig in signals}
        try:
            tui.ignore_terminal_interrupts()
            for sig in signals:
                self.assertIs(signal.getsignal(sig), signal.SIG_IGN)
        finally:
            for sig, handler in saved.items():
                signal.signal(sig, handler)


class FailureLogTests(unittest.TestCase):
    def test_failure_reason_and_traceback_are_written(self):
        stream = io.StringIO()
        try:
            raise tui.core.InstallError(
                "The password contains the user name in some form"
            )
        except tui.core.InstallError as exc:
            tui.log_failure(stream, exc)
        text = stream.getvalue()
        self.assertIn("InstallError", text)
        self.assertIn("user name", text)
        self.assertIn("Traceback", text)


if __name__ == "__main__":
    unittest.main()
