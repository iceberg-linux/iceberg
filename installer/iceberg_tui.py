#!/usr/bin/env python3
"""Iceberg Linux terminal installer.

A keyboard-only, dialog(1)-based installer for the Iceberg live environment.
It collects the same settings as the non-interactive ``iceberg-install``
command and then calls the shared installer core, so the interactive and the
automated installation paths cannot drift apart.

The UI is intentionally plain: low-resolution terminals (80x24), serial
consoles and UEFI machines without a graphical desktop are all supported.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from dataclasses import dataclass
from typing import Iterable, Sequence, TextIO

sys.path.insert(0, "/usr/libexec/iceberg")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import iceberg_install as core  # noqa: E402

BACKTITLE = "Iceberg Linux Installer"
LOG_PATH = "/tmp/iceberg-install.log"

EDITIONS = (
    ("gnome", "GNOME - full desktop, recommended for modern hardware"),
    ("kde", "KDE Plasma - full desktop, Qt based"),
    ("lxqt", "LXQt - lightweight desktop for older hardware"),
    ("console", "Console - no graphical desktop, servers and very old machines"),
)

FILESYSTEMS = (
    ("btrfs", "Btrfs - snapshots, compression (recommended)"),
    ("ext4", "ext4 - simple and widely understood"),
)

COMMON_KEYMAPS = (
    "us", "us-intl", "uk", "de", "de-latin1", "fr", "fr-latin1", "es", "it",
    "pt", "pt-latin1", "br", "abnt2", "nl", "be", "ch", "ch-fr", "at", "se",
    "no", "dk", "fi", "pl", "cz", "sk", "hu", "ro", "ru", "ua", "tr", "gr",
    "il", "jp106", "kr", "cn", "in", "ca", "mx", "ar", "us-acentos",
)


class Cancelled(Exception):
    """The user asked to leave the installer."""


class Back(Exception):
    """The user pressed Return: go to the previous screen."""


@dataclass(frozen=True)
class DiskInfo:
    path: str
    size: int
    model: str
    removable: bool
    in_use: bool

    @property
    def label(self) -> str:
        size = human_size(self.size)
        model = self.model.strip() or "disk"
        suffix = " (in use)" if self.in_use else ""
        return f"{size:>8}  {model}{suffix}"


def human_size(value: int) -> str:
    if value <= 0:
        return "?"
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024.0
    return f"{value:.1f} TiB"


def _has_mount(value) -> bool:
    if isinstance(value, (list, tuple)):
        return any(bool(item) for item in value)
    return bool(value)


def parse_disks(data: dict) -> list[DiskInfo]:
    """Turn ``lsblk --json`` output into installable disks.

    Loop, zram, optical and network-backed devices are never offered.  A disk
    that is mounted (or has a mounted partition) is still listed but marked as
    in use, so the explanation is visible instead of the disk silently
    disappearing from the menu.
    """
    disks: list[DiskInfo] = []
    for device in data.get("blockdevices") or []:
        if device.get("type") != "disk":
            continue
        name = str(device.get("name") or "")
        path = str(device.get("path") or (f"/dev/{name}" if name else ""))
        if not path or path.startswith(("/dev/loop", "/dev/zram", "/dev/sr", "/dev/fd")):
            continue
        if name.startswith(("loop", "zram", "sr", "fd", "dm-")):
            continue
        size = int(device.get("size") or 0)
        in_use = _has_mount(device.get("mountpoints")) or _has_mount(device.get("mountpoint"))
        for child in device.get("children") or []:
            if _has_mount(child.get("mountpoints")) or _has_mount(child.get("mountpoint")):
                in_use = True
                break
        disks.append(
            DiskInfo(
                path=path,
                size=size,
                model=str(device.get("model") or ""),
                removable=bool(device.get("rm")),
                in_use=in_use,
            )
        )
    return disks


def list_disks() -> list[DiskInfo]:
    try:
        proc = subprocess.run(
            [
                "lsblk", "--json", "--bytes",
                "--output", "NAME,PATH,SIZE,TYPE,MODEL,RM,MOUNTPOINTS",
            ],
            text=True,
            capture_output=True,
            check=False,
        )
        data = json.loads(proc.stdout or "{}")
    except (OSError, json.JSONDecodeError):
        return []
    return parse_disks(data)


def load_timezones(path: str = "/usr/share/zoneinfo/zone.tab") -> dict[str, list[str]]:
    regions: dict[str, list[str]] = {}
    try:
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                if not line.strip() or line.startswith("#"):
                    continue
                fields = line.rstrip("\n").split("\t")
                if len(fields) < 3:
                    continue
                zone = fields[2].strip()
                region, sep, _city = zone.partition("/")
                if not sep:
                    continue
                regions.setdefault(region, []).append(zone)
    except OSError:
        pass
    regions.setdefault("UTC", ["UTC"])
    for values in regions.values():
        values.sort()
    return dict(sorted(regions.items()))


def keymaps() -> list[str]:
    try:
        proc = subprocess.run(
            ["localectl", "list-keymaps"], text=True, capture_output=True, check=False
        )
        found = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
        if found:
            return found
    except OSError:
        pass
    return list(COMMON_KEYMAPS)


def validate_passphrase(first: str, second: str) -> str:
    if len(first) < 8:
        raise ValueError("The passphrase must be at least 8 characters long.")
    if first != second:
        raise ValueError("The two passphrases do not match.")
    return first


def validate_user_password(first: str, second: str) -> str:
    if len(first) < 8:
        raise ValueError("The password must be at least 8 characters long.")
    if first != second:
        raise ValueError("The two passwords do not match.")
    return first


def ignore_terminal_interrupts() -> None:
    """Make Ctrl+C, Ctrl+Z and Ctrl+\\ harmless while the installer runs.

    The TUI is the only interface on tty1: a stray Ctrl+C used to kill it and
    leave the user on the live system with every answer lost.  dialog children
    inherit the ignored disposition, and Cancel/Escape still work inside
    dialogs, so leaving is an explicit menu choice.
    """
    for sig in (signal.SIGINT, signal.SIGTSTP, signal.SIGQUIT):
        try:
            signal.signal(sig, signal.SIG_IGN)
        except (AttributeError, OSError, ValueError):
            # Not the main thread (unit tests) or unsupported signal.
            pass


def log_failure(stream: TextIO, error: BaseException) -> None:
    """Write the reason an installation stopped to the installer log."""
    try:
        stream.write(f"iceberg-install: {type(error).__name__}: {error}\n")
        traceback.print_exc(file=stream)
        stream.flush()
    except (OSError, ValueError):
        pass


def network_reachable(host: str = "ghcr.io", port: int = 443, timeout: float = 4.0) -> bool:
    import socket

    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def summary_text(
    cfg: core.InstallConfig,
    size: int | None = None,
    offline: core.OfflineImage | None = None,
) -> str:
    fs = cfg.filesystem
    encryption = "LUKS2 (passphrase required at boot)" if cfg.encrypt else "none"
    disk = cfg.disk
    if size:
        disk = f"{disk}  ({human_size(size)})"
    if offline is not None:
        staging = "not needed (image is on this ISO)"
    elif cfg.staging_device:
        staging = f"{cfg.staging_device} (WILL BE ERASED)"
    elif cfg.staging_dir:
        staging = f"{cfg.staging_dir} (temporary files only)"
    else:
        staging = "direct to target (partitioned before download)"
    image = f"{cfg.image} (bundled offline)" if offline is not None else cfg.image
    lines = [
        "Review the installation settings.",
        "",
        f"  Disk        : {disk}",
        f"  Filesystem  : {fs}",
        f"  Encryption  : {encryption}",
        f"  Temporary   : {staging}",
        f"  Edition     : {cfg.desktop}",
        f"  Image       : {image}",
        f"  Hostname    : {cfg.hostname}",
        f"  User        : {cfg.username} ({cfg.fullname or cfg.username})",
        f"  Timezone    : {cfg.timezone}",
        f"  Keyboard    : {cfg.keyboard_layout}"
        + (f" ({cfg.keyboard_variant})" if cfg.keyboard_variant else ""),
        "",
        "ALL DATA ON THE SELECTED DISK WILL BE DESTROYED.",
    ]
    return "\n".join(lines)


class Dialog:
    """Thin wrapper around dialog(1)."""

    def __init__(self, backtitle: str = BACKTITLE) -> None:
        self.backtitle = backtitle
        self.env = dict(os.environ)
        self.env.setdefault("TERM", "linux")

    def _run(self, args: Sequence[str]) -> tuple[int, str]:
        # Screens that can go back pass --cancel-label "Return"; the rest use
        # dialog's standard OK/Yes/No buttons, which are always available.
        cmd = [
            "dialog", "--stdout", "--backtitle", self.backtitle, "--no-collapse"
        ]
        cmd.extend(args)
        # dialog draws on stderr and writes the selected value to stdout (with
        # --stdout).  Leave stderr attached to the terminal so the UI is
        # visible; only capture stdout.  Callers decide what a non-zero exit
        # code means (Escape is 255, No is 1 for --yesno).
        proc = subprocess.run(
            cmd, text=True, stdout=subprocess.PIPE, env=self.env, check=False
        )
        return proc.returncode, (proc.stdout or "").strip()

    def msgbox(self, title: str, text: str, *, height: int = 14, width: int = 70) -> None:
        # Escape just closes a message box; it is not a cancellation.
        self._run(["--title", title, "--msgbox", text, str(height), str(width)])

    def textbox(self, title: str, path: str, *, height: int = 20, width: int = 76) -> None:
        self._run(["--title", title, "--textbox", path, str(height), str(width)])

    def yesno(self, title: str, text: str, *, height: int = 12, width: int = 70) -> bool:
        rc, _ = self._run(["--title", title, "--yesno", text, str(height), str(width)])
        if rc == 255:
            raise Back()
        return rc == 0

    def inputbox(
        self, title: str, text: str, initial: str = "", *, height: int = 11, width: int = 70
    ) -> str:
        rc, out = self._run(
            ["--title", title, "--cancel-label", "Return",
             "--inputbox", text, str(height), str(width), initial]
        )
        if rc != 0:
            raise Back()
        return out

    def passwordbox(self, title: str, text: str, *, height: int = 10, width: int = 60) -> str:
        rc, out = self._run(
            ["--title", title, "--cancel-label", "Return",
             "--insecure", "--passwordbox", text, str(height), str(width)]
        )
        if rc != 0:
            raise Back()
        return out

    def menu(self, title: str, text: str, items: Sequence[tuple[str, str]]) -> str:
        if not items:
            raise Back()
        menu_height = min(max(len(items), 3), 12)
        args: list[str] = ["--title", title, "--cancel-label", "Return"]
        args.extend(["--menu", text or title, "18", "74", str(menu_height)])
        for tag, label in items:
            args.extend([tag, label])
        rc, out = self._run(args)
        if rc != 0 or not out:
            raise Back()
        return out

    def gauge(self, stderr: int | None = None) -> subprocess.Popen:
        # The installer redirects fd 1/2 to the log file while it runs, so the
        # progress dialog must draw on the saved terminal descriptor instead of
        # inheriting the redirected one.
        #
        # dialog only draws its interface on stderr when --stdout is in effect.
        # Without it the gauge is written to stdout, which is discarded here,
        # so the screen stays blank for the whole installation.
        return subprocess.Popen(
            [
                "dialog", "--stdout", "--backtitle", self.backtitle,
                "--title", "Installing Iceberg Linux",
                "--gauge", "Preparing the installation...", "10", "70", "0",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=stderr,
            text=True,
            env=self.env,
        )


class GaugeProgress:
    """Drive dialog's gauge with a stage message, percentage and elapsed time.

    dialog's gauge input protocol is an ``XXX`` line, a percentage line, one
    or more prompt lines and another ``XXX`` to end the prompt.  The heartbeat
    keeps the elapsed clock moving during long stages such as the bootc import,
    where no byte-level progress is available.
    """

    def __init__(self, stream: TextIO) -> None:
        self.stream = stream
        self.lock = threading.Lock()
        self.started = time.monotonic()
        self.value = 0
        self.message = "Preparing the installation"
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._heartbeat, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=2)

    def update(self, value: float, message: str) -> None:
        self.value = max(0, min(100, int(value * 100)))
        self.message = message
        self._render()

    def _heartbeat(self) -> None:
        while not self._stop.wait(5.0):
            self._render()

    def _render(self) -> None:
        seconds = int(time.monotonic() - self.started)
        text = f"{self.message} - elapsed {seconds // 60}:{seconds % 60:02d}"
        with self.lock:
            try:
                self.stream.write(f"XXX\n{self.value}\n{text}\nXXX\n")
                self.stream.flush()
            except (BrokenPipeError, OSError, ValueError):
                pass


class Installer:
    def __init__(self, ui: Dialog) -> None:
        self.ui = ui
        self.offline = core.offline_image()
        if self.offline is not None:
            self.cfg = core.InstallConfig(
                root="", image=self.offline.image, desktop=self.offline.desktop
            )
        else:
            self.cfg = core.InstallConfig(root="", image=core.DEFAULT_IMAGES["gnome"])
        self.disk_size: int | None = None

    # -- steps -------------------------------------------------------------
    def welcome(self) -> None:
        offline_note = (
            "\nThis ISO contains the installation image.  No network\n"
            "connection is needed and nothing will be downloaded.\n"
            if self.offline is not None
            else ""
        )
        self.ui.msgbox(
            "Welcome",
            "Welcome to Iceberg Linux.\n\n"
            "This installer runs in a text console, works on low-resolution\n"
            "displays and needs no graphical desktop.\n\n"
            f"{offline_note}"
            "Use the arrow keys and Enter to navigate.  The Return button (or\n"
            "Escape) goes back one step.  The installation only starts after\n"
            "a final confirmation.",
        )

    def network(self) -> None:
        if self.offline is not None:
            # There is no network step, but the installer still needs a way to
            # leave before anything is written.  Return goes back to welcome;
            # only the explicit Exit item cancels.
            choice = self.ui.menu(
                "Offline installation",
                "This ISO already contains the Iceberg image for\n"
                f"{self.offline.desktop}.  No network connection is needed.\n\n"
                "Continue with the installation?",
                [("continue", "Continue with the installation"),
                 ("exit", "Exit the installer")],
            )
            if choice == "exit":
                raise Cancelled()
            return
        for _ in range(3):
            if network_reachable():
                return
            time.sleep(2)
        while True:
            # Return goes back to the welcome screen; only the explicit Exit
            # item leaves the installer.
            choice = self.ui.menu(
                "Network",
                "No network connection was detected.\n\n"
                "The installer downloads the Iceberg image from ghcr.io and\n"
                "needs working networking.",
                [("retry", "Retry the connection test"),
                 ("configure", "Configure a network interface"),
                 ("exit", "Exit the installer")],
            )
            if choice == "exit":
                raise Cancelled()
            if choice == "configure":
                self.configure_network()
            if network_reachable():
                self.ui.msgbox("Network", "Network connection established.")
                return

    def configure_network(self) -> None:
        devices = self._network_devices()
        if not devices:
            self.ui.msgbox(
                "Network",
                "No usable network interface was found.\n\n"
                "Check the cable or firmware, then choose Retry.",
            )
            return
        items = [(dev, f"{kind} - {state}") for dev, kind, state in devices]
        try:
            device = self.ui.menu("Network interface", "Select an interface to connect.", items)
        except Back:
            return
        kind = next(kind for dev, kind, _state in devices if dev == device)
        if kind == "wifi":
            self._connect_wifi(device)
        else:
            self._run_nmcli(["device", "connect", device])

    def _network_devices(self) -> list[tuple[str, str, str]]:
        try:
            proc = subprocess.run(
                ["nmcli", "-t", "-f", "DEVICE,TYPE,STATE", "device", "status"],
                text=True, capture_output=True, check=False,
            )
        except OSError:
            return []
        found: list[tuple[str, str, str]] = []
        for line in proc.stdout.splitlines():
            parts = line.split(":")
            if len(parts) < 3:
                continue
            device, kind, state = parts[0], parts[1], parts[2]
            if device == "lo" or kind not in ("ethernet", "wifi"):
                continue
            found.append((device, kind, state))
        return found

    def _connect_wifi(self, device: str) -> None:
        try:
            proc = subprocess.run(
                ["nmcli", "-t", "-f", "SSID,SIGNAL,SECURITY", "device", "wifi", "list",
                 "ifname", device, "--rescan", "yes"],
                text=True, capture_output=True, check=False,
            )
        except OSError:
            return
        seen: set[str] = set()
        items: list[tuple[str, str]] = []
        for line in proc.stdout.splitlines():
            parts = line.split(":")
            if len(parts) < 3 or not parts[0]:
                continue
            ssid, signal, security = parts[0], parts[1], parts[2]
            if ssid in seen:
                continue
            seen.add(ssid)
            label = f"{ssid}  ({signal}%"
            label += ", secured)" if security else ", open)"
            items.append((ssid, label))
        if not items:
            self.ui.msgbox("Wi-Fi", "No wireless networks were found.")
            return
        try:
            ssid = self.ui.menu("Wi-Fi network", "Select a wireless network.", items)
        except Back:
            return
        security = ""
        for line in proc.stdout.splitlines():
            parts = line.split(":")
            if len(parts) >= 3 and parts[0] == ssid:
                security = parts[2]
                break
        command = ["device", "wifi", "connect", ssid, "ifname", device]
        if security:
            try:
                password = self.ui.passwordbox(
                    "Wi-Fi password", f"Enter the passphrase for {ssid}."
                )
            except Back:
                return
            command.extend(["password", password])
        self._run_nmcli(command)

    def _run_nmcli(self, args: Sequence[str]) -> None:
        try:
            proc = subprocess.run(
                ["nmcli", *args], text=True, capture_output=True, check=False
            )
        except OSError as exc:
            self.ui.msgbox("Network", f"Could not run nmcli: {exc}")
            return
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "unknown error").strip()
            self.ui.msgbox("Network", f"The connection failed:\n\n{detail[:1500]}")

    def choose_disk(self) -> None:
        disks = list_disks()
        if not disks:
            raise core.InstallError(
                "No installable disk was found. Attach a disk or check the "
                "storage controller, then restart the installer."
            )
        items = []
        for disk in disks:
            tag = disk.path
            label = disk.label
            if disk.in_use:
                label += " - unmount before installing"
            items.append((tag, label))
        while True:
            choice = self.ui.menu(
                "Installation disk",
                "Select the disk that will receive Iceberg Linux.\n"
                "Every partition and every file on it will be erased.",
                items,
            )
            disk = next(d for d in disks if d.path == choice)
            if disk.in_use:
                self.ui.msgbox(
                    "Installation disk",
                    f"{disk.path} has mounted partitions. Unmount it or "
                    "choose another disk.",
                )
                continue
            self.disk_size = disk.size
            self.cfg.disk = disk.path
            self.cfg.root = core.DEFAULT_TARGET
            return

    def choose_staging(self) -> None:
        """Pick disk-backed temporary storage for the downloaded image.

        This is optional: without it the installer streams the image directly
        into the target after partitioning, which also keeps memory use
        constant.  A second disk lets the installer download and verify the
        image before the target is touched.  An offline ISO already contains a
        verified image and needs neither a download nor staging space.
        """
        if self.offline is not None:
            self.cfg.staging_device = ""
            return
        self.cfg.staging_device = ""
        live = core.live_media_disks()
        candidates = [
            disk
            for disk in list_disks()
            if disk.path != self.cfg.disk
            and not disk.in_use
            and disk.size >= core.STAGING_MIN_BYTES
            and core._parent_disk(disk.path) not in live
        ]
        items = []
        for disk in candidates:
            items.append(
                (
                    disk.path,
                    f"{disk.path}  {human_size(disk.size)}  - ALL DATA ERASED",
                )
            )
        items.append(
            (
                "direct",
                "Download directly to the target - target is partitioned first",
            )
        )
        while True:
            # Return from this menu leaves the whole step (the step loop goes
            # back to the disk screen); declining a confirmation only returns
            # to this menu.
            choice = self.ui.menu(
                "Temporary storage",
                "Iceberg downloads the image to disk-backed temporary storage.\n"
                "Using a second disk verifies the whole image before the target\n"
                "disk is touched, and works on machines with 2 GB of RAM.\n\n"
                "If you choose a disk here, everything on it will be erased.\n"
                "The installation disk is never offered as temporary storage.\n\n"
                "The direct option uses constant memory too, but partitions the\n"
                "target before the download and cannot verify the image first.",
                items,
            )
            if choice == "direct":
                try:
                    confirmed = self.ui.yesno(
                        "Direct download",
                        "Without a temporary disk the target cannot be verified before\n"
                        "it is partitioned.  If the download fails, the target will\n"
                        "already have been changed.\n\n"
                        "Continue with the direct download?",
                        height=10,
                    )
                except Back:
                    continue
                if confirmed:
                    self.cfg.staging_device = ""
                    return
                continue
            try:
                confirmed = self.ui.yesno(
                    "Erase temporary disk",
                    f"Use {choice} for temporary image storage?\n\n"
                    "Every partition and every file on that disk will be erased.\n"
                    "It is only used during this installation.",
                    height=10,
                )
            except Back:
                continue
            if confirmed:
                self.cfg.staging_device = choice
                return

    def choose_edition(self) -> None:
        if self.offline is not None:
            # The ISO contains one edition; asking the user to choose another
            # would only produce an install that cannot work offline.
            self.cfg.desktop = self.offline.desktop
            self.cfg.image = self.offline.image
            return
        choice = self.ui.menu(
            "Edition",
            "Choose the Iceberg edition to install.",
            [(tag, label) for tag, label in EDITIONS],
        )
        self.cfg.desktop = choice
        self.cfg.image = core.DEFAULT_IMAGES[choice]

    def choose_filesystem(self) -> None:
        choice = self.ui.menu(
            "Filesystem",
            "Choose the root filesystem.",
            [(tag, label) for tag, label in FILESYSTEMS],
        )
        self.cfg.filesystem = choice

    def choose_encryption(self) -> None:
        while True:
            enabled = self.ui.yesno(
                "Disk encryption",
                "Encrypt the root filesystem with LUKS2?\n\n"
                "You will have to type a passphrase every time the system boots.\n"
                "If the passphrase is lost, the data is unrecoverable.",
            )
            self.cfg.encrypt = enabled
            if not enabled:
                self.cfg.luks_passphrase = ""
                return
            while True:
                try:
                    first = self.ui.passwordbox(
                        "Encryption passphrase",
                        "Enter the LUKS2 passphrase (at least 8 characters).\n"
                        "This passphrase is required at every boot.",
                    )
                except Back:
                    break  # back to the encryption question
                try:
                    second = self.ui.passwordbox(
                        "Encryption passphrase", "Enter the same passphrase again."
                    )
                except Back:
                    continue  # back to the first passphrase
                try:
                    self.cfg.luks_passphrase = validate_passphrase(first, second)
                    return
                except ValueError as exc:
                    self.ui.msgbox("Encryption passphrase", str(exc))

    def choose_user(self) -> None:
        # Each Return goes back exactly one prompt: password confirmation to
        # the password, password to the full name, full name to the username.
        stage = "username"
        while True:
            if stage == "username":
                try:
                    value = self.ui.inputbox(
                        "User account",
                        "Username (lowercase letters, digits, _ or -):",
                        self.cfg.username or "iceberg",
                    ).strip()
                except Back:
                    raise
                try:
                    self.cfg.username = core.validate_username(value)
                except core.InstallError as exc:
                    self.ui.msgbox("User account", str(exc))
                    continue
                stage = "fullname"
            elif stage == "fullname":
                try:
                    self.cfg.fullname = self.ui.inputbox(
                        "User account", "Full name (optional):", self.cfg.username
                    ).strip()
                except Back:
                    stage = "username"
                    continue
                stage = "password"
            else:
                try:
                    first = self.ui.passwordbox(
                        "User password",
                        "Enter the password for this account (at least 8 characters).",
                    )
                except Back:
                    stage = "fullname"
                    continue
                try:
                    second = self.ui.passwordbox(
                        "User password", "Enter the same password again."
                    )
                except Back:
                    continue  # back to the first password prompt
                try:
                    password = validate_user_password(first, second)
                    # Apply the installed system's policy now, not after the
                    # download and partitioning, so a rejected password costs
                    # nothing and the user can simply try again.
                    core.validate_account_password(self.cfg.username, password)
                except (ValueError, core.InstallError) as exc:
                    self.ui.msgbox("User password", str(exc))
                    continue
                self.cfg.password = password
                return

    def choose_hostname(self) -> None:
        while True:
            value = self.ui.inputbox(
                "Hostname", "Computer name:", self.cfg.hostname or "iceberg"
            ).strip()
            try:
                self.cfg.hostname = core.validate_hostname(value)
                return
            except core.InstallError as exc:
                self.ui.msgbox("Hostname", str(exc))

    def choose_timezone(self) -> None:
        regions = load_timezones()
        while True:
            region = self.ui.menu(
                "Timezone",
                "Select a region.",
                [(name, name) for name in regions],
            )
            zones = [
                (zone, zone.split("/", 1)[-1].replace("_", " "))
                for zone in regions[region]
            ]
            try:
                zone = self.ui.menu("Timezone", f"Select a city in {region}.", zones)
            except Back:
                continue  # back to the region list
            self.cfg.timezone = zone
            return

    def choose_keyboard(self) -> None:
        maps = keymaps()
        current = "us" if "us" in maps else maps[0]
        layout = self.ui.menu(
            "Keyboard layout",
            "Select the keyboard layout.",
            [(name, name) for name in maps],
        )
        self.cfg.keyboard_layout = layout
        if layout != current:
            self.cfg.keyboard_variant = ""

    def confirm(self) -> None:
        text = summary_text(self.cfg, self.disk_size, self.offline)
        # "No" and Return both mean the same thing here: go back and change
        # something.  Only the explicit exit in the network menu cancels.
        if not self.ui.yesno("Confirm installation", text, height=18, width=74):
            raise Back()

    def run(self) -> None:
        # A Return repeats the previous screen instead of ending the installer.
        # Every step reads the configuration when it runs, so going back and
        # forward again picks up whatever was changed in between.
        steps = (
            self.welcome,
            self.network,
            self.choose_disk,
            self.choose_staging,
            self.choose_edition,
            self.choose_filesystem,
            self.choose_encryption,
            self.choose_user,
            self.choose_hostname,
            self.choose_timezone,
            self.choose_keyboard,
            self.confirm,
        )
        index = 0
        while index < len(steps):
            try:
                steps[index]()
            except Back:
                if index == 0:
                    raise Cancelled()
                index -= 1
                continue
            index += 1
        self._install()

    def _install(self) -> None:
        # Keep the real terminal descriptors so the progress dialog stays
        # visible while the installer's own output is captured in the log.
        saved_stdout = os.dup(1)
        saved_stderr = os.dup(2)
        gauge = self.ui.gauge(stderr=saved_stderr)
        if gauge.stdin is None:
            raise core.InstallError("The progress dialog could not be started.")
        progress = GaugeProgress(gauge.stdin)
        logfile = open(LOG_PATH, "w", encoding="utf-8")
        try:
            os.dup2(logfile.fileno(), 1)
            os.dup2(logfile.fileno(), 2)

            progress.start()
            core.install(self.cfg, progress=progress.update)
        except BaseException as exc:  # reported to the user below
            error = exc
            # The dialog says the details are in the log; put the exception
            # itself there so that promise is true even for early failures.
            log_failure(logfile, exc)
        else:
            error = None
        finally:
            progress.close()
            try:
                gauge.stdin.close()
            except OSError:
                pass
            gauge.wait()
            logfile.close()
            os.dup2(saved_stdout, 1)
            os.dup2(saved_stderr, 2)
            os.close(saved_stdout)
            os.close(saved_stderr)

        if error is not None:
            self._show_failure(error)
            return

        self.ui.msgbox(
            "Installation complete",
            "Iceberg Linux has been installed.\n\n"
            "Remove the installation medium and press OK to reboot.\n"
            f"\nA log is available at {LOG_PATH}.",
        )
        if os.environ.get("ICEBERG_TUI_NO_REBOOT") == "1":
            return
        subprocess.run(["systemctl", "reboot"], check=False)

    def _show_failure(self, error: BaseException) -> None:
        self.ui.msgbox(
            "Installation failed",
            f"The installation did not complete:\n\n{error}\n\n"
            f"Details were written to {LOG_PATH}.",
            height=14,
        )
        if os.path.exists(LOG_PATH):
            try:
                view = self.ui.yesno(
                    "Installation failed", "View the installation log?"
                )
            except Back:
                return
            if view:
                self.ui.textbox("Installation log", LOG_PATH)


def environment_check() -> list[str]:
    problems: list[str] = []
    if os.geteuid() != 0:
        problems.append("the installer must run as root")
    if not shutil.which("dialog"):
        problems.append("dialog is not installed")
    if not os.path.isdir("/sys/firmware/efi"):
        problems.append("UEFI firmware was not detected")
    if not shutil.which("skopeo"):
        problems.append("skopeo is not installed")
    if not shutil.which("bootc"):
        problems.append("bootc is not installed")
    if not shutil.which("parted"):
        problems.append("parted is not installed")
    if not list_disks():
        problems.append("no installable disk was found")
    return problems


def main(argv: Sequence[str] | None = None) -> int:
    # Ctrl+C must not tear down an unattended install or lose a half-filled
    # form.  Exit is available from the main menu.
    ignore_terminal_interrupts()
    parser = argparse.ArgumentParser(
        prog="iceberg-tui", description="Iceberg Linux terminal installer"
    )
    parser.add_argument("--check", action="store_true", help="check the environment and exit")
    parser.add_argument("--no-reboot", action="store_true", help="do not reboot after installing")
    args = parser.parse_args(argv)

    problems = environment_check()
    if args.check:
        if problems:
            print("iceberg-tui: environment problems:")
            for problem in problems:
                print(f"  - {problem}")
            return 1
        print("iceberg-tui: environment looks usable")
        return 0

    if args.no_reboot:
        os.environ["ICEBERG_TUI_NO_REBOOT"] = "1"
    if problems:
        print("iceberg-tui: cannot start:", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1

    ui = Dialog()
    try:
        installer = Installer(ui)
    except core.InstallError as exc:
        ui.msgbox("Installer error", str(exc))
        return 1
    try:
        installer.run()
    except Cancelled:
        ui.msgbox("Installation cancelled", "No changes were made.")
        return 130
    except Back:
        # Only reachable if the first screen is left; treat it as a cancel.
        ui.msgbox("Installation cancelled", "No changes were made.")
        return 130
    except core.InstallError as exc:
        ui.msgbox("Installation error", str(exc))
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
