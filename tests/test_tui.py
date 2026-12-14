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

    def test_offline_summary_says_the_image_is_bundled(self):
        cfg = ii.InstallConfig(
            root="/mnt/target",
            image=ii.DEFAULT_IMAGES["console"],
            desktop="console",
            disk="/dev/vda",
            username="test",
        )
        offline = ii.OfflineImage(
            "/media/offline-image",
            "console",
            ii.DEFAULT_IMAGES["console"],
            "sha256:" + "a" * 64,
            1024,
        )
        text = tui.summary_text(cfg, 40 * 1024**3, offline)
        self.assertIn("bundled offline", text)
        self.assertIn("not needed", text)
        self.assertNotIn("direct to target", text)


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

    def test_return_from_direct_warning_reshows_the_menu(self):
        installer, ui = self.installer([(0, "direct"), (1, ""), (255, "")])
        with self.assertRaises(tui.Back):
            self.choose(installer, [staging_disk()])
        menus = [call for call in ui.calls if "--menu" in call]
        self.assertEqual(len(menus), 2)
        self.assertEqual(installer.cfg.staging_device, "")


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

    def test_return_at_the_password_goes_back_to_the_full_name(self):
        ui = ScriptedDialog(
            [
                (0, "alice"),
                (0, ""),
                (255, ""),  # Return at the first password prompt
                (0, "Alice"),  # full name, asked again
                (0, "S3cure-Pass"),
                (0, "S3cure-Pass"),
            ]
        )
        installer = tui.Installer(ui)
        with mock.patch.object(tui.core, "validate_account_password"):
            installer.choose_user()
        self.assertEqual(installer.cfg.fullname, "Alice")
        self.assertEqual(installer.cfg.password, "S3cure-Pass")


class DialogTests(unittest.TestCase):
    def test_gauge_draws_on_the_saved_terminal(self):
        # dialog only paints on stderr when --stdout is in effect.  Without
        # it the gauge goes to stdout, which is discarded during the install,
        # leaving the user with a blank screen while the disk is written.
        ui = tui.Dialog()
        with mock.patch.object(tui.subprocess, "Popen") as popen:
            popen.return_value = mock.Mock(stdin=mock.Mock())
            ui.gauge(stderr=7)
        cmd = popen.call_args.args[0]
        self.assertIn("--stdout", cmd)
        self.assertEqual(popen.call_args.kwargs["stdout"], tui.subprocess.DEVNULL)
        self.assertEqual(popen.call_args.kwargs["stderr"], 7)


class GaugeProgressTests(unittest.TestCase):
    def test_update_uses_the_gauge_prompt_protocol(self):
        stream = io.StringIO()
        gauge = tui.GaugeProgress(stream)
        gauge.update(0.42, "Downloading the image")
        self.assertEqual(
            stream.getvalue(),
            "XXX\n42\nDownloading the image - elapsed 0:00\nXXX\n",
        )
        gauge.close()

    def test_update_clamps_the_percentage(self):
        stream = io.StringIO()
        gauge = tui.GaugeProgress(stream)
        gauge.update(-1.0, "low")
        gauge.update(2.0, "high")
        self.assertIn("\n0\nlow", stream.getvalue())
        self.assertIn("\n100\nhigh", stream.getvalue())
        gauge.close()

    def test_close_stops_the_heartbeat(self):
        gauge = tui.GaugeProgress(io.StringIO())
        gauge.start()
        gauge.close()
        self.assertFalse(gauge._thread.is_alive())


class InstallProgressTests(unittest.TestCase):
    def test_install_drives_the_gauge_and_reports_completion(self):
        class RecordingStream(io.StringIO):
            def close(self):
                pass

        stream = RecordingStream()

        class FakeGauge:
            def __init__(self):
                self.stdin = stream
                self.waited = False

            def wait(self):
                self.waited = True

        gauge = FakeGauge()
        ui = mock.Mock(spec=tui.Dialog)
        ui.gauge.return_value = gauge
        installer = tui.Installer(ui)

        def fake_install(cfg, progress):
            progress(0.5, "Installing the system image")

        with tempfile.NamedTemporaryFile("w") as logfile, \
             mock.patch.object(tui, "LOG_PATH", logfile.name), \
             mock.patch.dict(os.environ, {"ICEBERG_TUI_NO_REBOOT": "1"}), \
             mock.patch.object(tui.core, "install", side_effect=fake_install):
            installer._install()

        self.assertIn(
            "XXX\n50\nInstalling the system image - elapsed 0:00\nXXX\n",
            stream.getvalue(),
        )
        self.assertTrue(gauge.waited)
        self.assertIn("Installation complete", ui.msgbox.call_args[0][0])


class OfflineInstallerTests(unittest.TestCase):
    def _offline(self) -> ii.OfflineImage:
        return ii.OfflineImage(
            "/media/offline-image",
            "console",
            ii.DEFAULT_IMAGES["console"],
            "sha256:" + "a" * 64,
            1024,
        )

    def test_offline_installer_skips_network_edition_and_staging(self):
        with mock.patch.object(
            tui.core, "offline_image", return_value=self._offline()
        ):
            ui = ScriptedDialog([(0, "continue")])
            installer = tui.Installer(ui)
        self.assertEqual(installer.cfg.desktop, "console")
        self.assertEqual(installer.cfg.image, ii.DEFAULT_IMAGES["console"])
        with mock.patch.object(tui, "network_reachable") as reachable:
            installer.network()
            reachable.assert_not_called()
        self.assertTrue(any("Offline installation" in call for call in ui.calls))
        installer.choose_edition()
        installer.choose_staging()
        self.assertEqual(installer.cfg.staging_device, "")
        self.assertEqual(len(ui.calls), 1)

    def test_offline_installer_can_exit_explicitly(self):
        with mock.patch.object(
            tui.core, "offline_image", return_value=self._offline()
        ):
            installer = tui.Installer(ScriptedDialog([(0, "exit")]))
        with self.assertRaises(tui.Cancelled):
            installer.network()

    def test_offline_welcome_says_no_network_is_needed(self):
        with mock.patch.object(
            tui.core, "offline_image", return_value=self._offline()
        ):
            ui = ScriptedDialog([(0, "")])
            installer = tui.Installer(ui)
        installer.welcome()
        text = " ".join(ui.calls[0])
        self.assertIn("No network", text)
        self.assertIn("nothing will be downloaded", text)


class ConfirmTests(unittest.TestCase):
    def test_no_returns_to_the_previous_screen(self):
        installer = tui.Installer(ScriptedDialog([(1, "")]))
        with self.assertRaises(tui.Back):
            installer.confirm()

    def test_escape_returns_to_the_previous_screen(self):
        installer = tui.Installer(ScriptedDialog([(255, "")]))
        with self.assertRaises(tui.Back):
            installer.confirm()


class RunStepTests(unittest.TestCase):
    def test_return_repeats_the_previous_step(self):
        installer = tui.Installer(ScriptedDialog([]))
        order: list[str] = []
        names = [
            "welcome", "network", "choose_disk", "choose_staging",
            "choose_edition", "choose_filesystem", "choose_encryption",
            "choose_user", "choose_hostname", "choose_timezone",
            "choose_keyboard", "confirm",
        ]

        def make(name: str):
            def step() -> None:
                order.append(name)
                # Return from the filesystem screen once, then continue.
                if name == "choose_filesystem" and order.count(name) == 1:
                    raise tui.Back()
            return step

        for name in names:
            setattr(installer, name, make(name))
        installer._install = lambda: order.append("_install")
        installer.run()
        expected = (
            names[:6]
            + ["choose_edition", "choose_filesystem"]
            + names[6:]
            + ["_install"]
        )
        self.assertEqual(order, expected)

    def test_return_on_the_first_step_cancels(self):
        installer = tui.Installer(ScriptedDialog([]))
        installer.welcome = mock.Mock(side_effect=tui.Back())
        with self.assertRaises(tui.Cancelled):
            installer.run()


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
