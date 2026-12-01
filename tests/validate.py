#!/usr/bin/env python3
"""Static validation for the Iceberg repository.

This is intentionally dependency-light: PyYAML is the only third-party module.
It catches the mistakes that image builds alone do not: stale placeholders,
COPY sources that do not exist, installer/CI registry drift, broken shell
scripts and missing branding files.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ERRORS: list[str] = []


def fail(message: str) -> None:
    ERRORS.append(message)


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def check_placeholders() -> None:
    forbidden = ("USERNAME", "TODO:", "FIXME:", "example.com/", "your-org", "<owner>")
    this_file = Path(__file__).resolve()
    for path in ROOT.rglob("*"):
        if not path.is_file() or ".git" in path.parts or "output" in path.parts:
            continue
        # The validator necessarily contains the marker list it searches for.
        if path.resolve() == this_file:
            continue
        if path.suffix in {".png", ".iso", ".qcow2", ".raw", ".tar", ".gz", ".xz"}:
            continue
        try:
            text = read(path)
        except UnicodeDecodeError:
            continue
        for marker in forbidden:
            if marker in text:
                fail(f"{path.relative_to(ROOT)} contains placeholder {marker!r}")


def check_copy_sources() -> None:
    containerfile = read(ROOT / "Containerfile")
    for match in re.finditer(r"^\s*COPY\s+(?:--\S+\s+)*(.+?)\s+\S+\s*$", containerfile, re.M):
        sources = match.group(1).split()
        for source in sources:
            if source.startswith("--"):
                continue
            if source.startswith("$") or "*" in source:
                continue
            if not (ROOT / source).exists():
                fail(f"Containerfile COPY source does not exist: {source}")


def check_yaml() -> None:
    try:
        import yaml
    except ImportError:
        fail("PyYAML is not installed; cannot validate YAML files")
        return
    for path in list(ROOT.glob("**/*.yml")) + list(ROOT.glob("**/*.yaml")):
        if "output" in path.parts or ".build-tmp" in path.parts:
            continue
        try:
            yaml.safe_load(read(path))
        except Exception as exc:  # noqa: BLE001
            fail(f"{path.relative_to(ROOT)} is not valid YAML: {exc}")

    # Calamares module configs are YAML documents with a leading '---'.
    for path in (ROOT / "installer" / "calamares").rglob("*.conf"):
        try:
            data = yaml.safe_load(read(path))
        except Exception as exc:  # noqa: BLE001
            fail(f"{path.relative_to(ROOT)} is not valid YAML: {exc}")
            continue
        if data is None:
            fail(f"{path.relative_to(ROOT)} is empty")


def check_installer_images() -> None:
    try:
        import yaml
    except ImportError:
        return
    config = yaml.safe_load(read(ROOT / "installer/calamares/modules/iceberg-install.conf"))
    images = config.get("images", {})
    expected = {"gnome", "kde", "lxqt", "console"}
    if set(images) != expected:
        fail(f"installer images keys are {sorted(images)}, expected {sorted(expected)}")
    for desktop, image in images.items():
        if "USERNAME" in image or not re.match(
            r"^[a-z0-9.-]+(:[0-9]+)?/[a-z0-9._/-]+:[A-Za-z0-9._-]+$", image
        ):
            fail(f"installer image for {desktop} is not a valid registry reference: {image}")

    # The desktop ids in the packagechooser must match the image ids.
    chooser = yaml.safe_load(
        read(ROOT / "installer/calamares/modules/packagechooser_desktop.conf")
    )
    ids = {item["id"] for item in chooser.get("items", [])}
    if ids != expected:
        fail(f"packagechooser ids are {sorted(ids)}, expected {sorted(expected)}")


def check_os_release() -> None:
    text = read(ROOT / "rootfs/usr/lib/os-release")
    required = {
        "NAME",
        "ID",
        "ID_LIKE",
        "VERSION_ID",
        "PRETTY_NAME",
        "VARIANT",
        "VARIANT_ID",
        "HOME_URL",
        "LOGO",
    }
    for key in required:
        if not re.search(rf"^{key}=", text, re.M):
            fail(f"os-release is missing {key}")
    if "ID=iceberg" not in text:
        fail("os-release must use ID=iceberg")
    if 'ID_LIKE="fedora"' not in text:
        fail("os-release must declare ID_LIKE=fedora")


def check_shell() -> None:
    for path in ROOT.rglob("*.sh"):
        if "output" in path.parts:
            continue
        proc = subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True)
        if proc.returncode != 0:
            fail(f"{path.relative_to(ROOT)} has a shell syntax error: {proc.stderr.strip()}")
    for path in (ROOT / "rootfs/usr/bin").glob("iceberg-*"):
        proc = subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True)
        if proc.returncode != 0:
            fail(f"{path.relative_to(ROOT)} has a shell syntax error: {proc.stderr.strip()}")
    for path in (
        ROOT / "rootfs-live/usr/libexec/iceberg/autotest-install",
        ROOT / "rootfs/usr/libexec/iceberg/build-live.sh",
    ):
        if path.is_file():
            proc = subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True)
            if proc.returncode != 0:
                fail(f"{path.relative_to(ROOT)} has a shell syntax error: {proc.stderr.strip()}")


def check_python() -> None:
    for path in ROOT.rglob("*.py"):
        if "output" in path.parts:
            continue
        proc = subprocess.run(
            [sys.executable, "-m", "py_compile", str(path)],
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            fail(f"{path.relative_to(ROOT)} does not compile: {proc.stderr.strip()}")
    # The CLI wrapper has no .py suffix so it can live in /usr/bin.
    cli = ROOT / "installer/iceberg-install"
    proc = subprocess.run(
        [sys.executable, "-m", "py_compile", str(cli)],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        fail(f"{cli.relative_to(ROOT)} does not compile: {proc.stderr.strip()}")


def check_branding() -> None:
    branding = ROOT / "installer/calamares/branding/iceberg"
    for name in ("branding.desc", "show.qml", "logo.png", "icon.png", "welcome.png"):
        if not (branding / name).is_file():
            fail(f"Calamares branding is missing {name}")
    text = read(branding / "branding.desc")
    if "USERNAME" in text:
        fail("branding.desc still contains USERNAME")
    if "github.com/iceberg-linux/iceberg" not in text:
        fail("branding.desc does not point at the Iceberg project URL")

    for icon in (
        "rootfs/usr/share/icons/hicolor/256x256/apps/iceberg-logo.png",
        "rootfs/usr/share/pixmaps/iceberg-gdm.png",
        "rootfs/usr/share/backgrounds/iceberg/iceberg.png",
    ):
        if not (ROOT / icon).is_file():
            fail(f"missing branding asset: {icon}")


def check_desktop_isolation() -> None:
    containerfile = read(ROOT / "Containerfile")
    for desktop in ("gnome", "kde", "lxqt", "console"):
        if not re.search(rf"^FROM base AS {desktop}$", containerfile, re.M):
            fail(f"Containerfile is missing the {desktop} stage")
    for desktop in ("gnome", "kde", "lxqt"):
        if f"build_files/{desktop}-packages.txt" not in containerfile:
            fail(f"Containerfile does not use build_files/{desktop}-packages.txt")
    # No desktop package list may install another desktop environment.
    groups = {
        "gnome": "@gnome-desktop",
        "kde": "@kde-desktop",
        "lxqt": "@lxqt-desktop",
    }
    for desktop, own_group in groups.items():
        text = read(ROOT / f"build_files/{desktop}-packages.txt")
        for other, group in groups.items():
            if other != desktop and group in text:
                fail(f"{desktop} package list installs {group}")


def check_flatpak() -> None:
    path = ROOT / "rootfs/etc/flatpak/remotes.d/flathub.flatpakrepo"
    if not path.is_file():
        fail("Flathub remote descriptor is missing")
        return
    text = read(path)
    if "GPGKey=" not in text or "Url=https://dl.flathub.org/repo/" not in text:
        fail("Flathub remote descriptor is incomplete")


def main() -> int:
    checks = [
        check_placeholders,
        check_copy_sources,
        check_yaml,
        check_installer_images,
        check_os_release,
        check_shell,
        check_python,
        check_branding,
        check_desktop_isolation,
        check_flatpak,
    ]
    for check in checks:
        check()

    if ERRORS:
        print("Validation failed:")
        for error in ERRORS:
            print(f"  - {error}")
        return 1

    print(f"Validation passed ({len(checks)} checks).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
