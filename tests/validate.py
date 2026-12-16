#!/usr/bin/env python3
"""Static validation for the Iceberg repository.

This is intentionally dependency-light: PyYAML is the only third-party module.
It catches the mistakes that image builds alone do not: stale placeholders,
COPY sources that do not exist, installer/CI registry drift, missing branding
assets, an unsigned boot chain and stale Calamares references.
"""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ERRORS: list[str] = []
EXPECTED_DESKTOPS = {"gnome", "kde", "lxqt", "console"}


def fail(message: str) -> None:
    ERRORS.append(message)


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    # dataclasses (Python 3.12) looks the defining module up in sys.modules;
    # without registering it, loading the installer raises AttributeError.
    previous = sys.modules.get(name)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        if previous is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = previous
        raise
    return module


def text_files():
    for path in ROOT.rglob("*"):
        if not path.is_file() or ".git" in path.parts or "output" in path.parts:
            continue
        if "__pycache__" in path.parts or ".build-tmp" in path.parts:
            continue
        if path.suffix in {".png", ".iso", ".qcow2", ".raw", ".tar", ".gz", ".xz", ".pyc"}:
            continue
        try:
            yield path, read(path)
        except (UnicodeDecodeError, OSError):
            continue


def check_placeholders() -> None:
    forbidden = ("USERNAME", "TODO:", "FIXME:", "example.com/", "your-org", "<owner>")
    this_file = Path(__file__).resolve()
    for path, text in text_files():
        if path.resolve() == this_file:
            continue
        for marker in forbidden:
            if marker in text:
                fail(f"{path.relative_to(ROOT)} contains placeholder {marker!r}")


def check_copy_sources() -> None:
    containerfile = read(ROOT / "Containerfile")
    for match in re.finditer(r"^\s*COPY\s+(?:--\S+\s+)*(.+?)\s+\S+\s*$", containerfile, re.M):
        for source in match.group(1).split():
            if source.startswith(("--", "$")) or "*" in source:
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


def check_installer_images() -> None:
    core = load_module("iceberg_install", ROOT / "installer/iceberg_install.py")
    images = dict(core.DEFAULT_IMAGES)
    if set(images) != EXPECTED_DESKTOPS:
        fail(f"installer images keys are {sorted(images)}, expected {sorted(EXPECTED_DESKTOPS)}")
    for desktop, image in images.items():
        if not re.match(r"^[a-z0-9.-]+(:[0-9]+)?/[a-z0-9._/-]+:[A-Za-z0-9._-]+$", image):
            fail(f"installer image for {desktop} is not a valid registry reference: {image}")
        if image != f"ghcr.io/iceberg-linux/iceberg{'' if desktop == 'gnome' else '-' + desktop}:45":
            fail(f"installer image for {desktop} does not follow the published naming scheme: {image}")

    tui = load_module("iceberg_tui", ROOT / "installer/iceberg_tui.py")
    editions = {tag for tag, _label in tui.EDITIONS}
    if editions != EXPECTED_DESKTOPS:
        fail(f"TUI editions are {sorted(editions)}, expected {sorted(EXPECTED_DESKTOPS)}")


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
    if "Fedora" in text:
        fail("os-release must not present Fedora as the distribution name")


def check_shell() -> None:
    scripts = set(ROOT.rglob("*.sh"))
    scripts.update(
        path
        for path in (
            ROOT / "installer/iceberg-tui",
            ROOT / "build_files/live/usr/libexec/iceberg/live-installer",
            ROOT / "rootfs-live/usr/libexec/iceberg/autotest-install",
            *sorted((ROOT / "rootfs/usr/bin").glob("iceberg-*")),
        )
        if path.is_file()
    )
    for path in sorted(scripts):
        if "output" in path.parts:
            continue
        proc = subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True)
        if proc.returncode != 0:
            fail(f"{path.relative_to(ROOT)} has a shell syntax error: {proc.stderr.strip()}")
    # POSIX sh scripts must also parse with dash-like tooling when available.
    for path in (
        ROOT / "installer/iceberg-tui",
        ROOT / "build_files/live/usr/libexec/iceberg/live-installer",
    ):
        proc = subprocess.run(["sh", "-n", str(path)], capture_output=True, text=True)
        if proc.returncode != 0:
            fail(f"{path.relative_to(ROOT)} has a POSIX shell syntax error: {proc.stderr.strip()}")


def check_python() -> None:
    targets = [p for p in ROOT.rglob("*.py") if "output" not in p.parts and "__pycache__" not in p.parts]
    targets.append(ROOT / "installer/iceberg-install")
    for path in sorted(targets):
        proc = subprocess.run(
            [sys.executable, "-m", "py_compile", str(path)],
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            fail(f"{path.relative_to(ROOT)} does not compile: {proc.stderr.strip()}")


def check_branding() -> None:
    wallpaper = ROOT / "rootfs/usr/share/backgrounds/iceberg/iceberg.png"
    if not wallpaper.is_file() or wallpaper.read_bytes()[:8] != b"\x89PNG\r\n\x1a\n":
        fail("the Iceberg wallpaper is missing or is not a PNG")

    for icon in (
        "rootfs/usr/share/icons/hicolor/256x256/apps/iceberg-logo.png",
        "rootfs/usr/share/pixmaps/iceberg-gdm.png",
    ):
        if not (ROOT / icon).is_file():
            fail(f"missing branding asset: {icon}")

    # Every desktop must point at the same installed wallpaper.
    desktop_files = (
        "rootfs-gnome/etc/dconf/db/local.d/00-iceberg",
        "build_files/desktop/gnome.sh",
        "build_files/desktop/kde.sh",
        "build_files/desktop/lxqt.sh",
        "rootfs-lxqt/etc/skel/.config/pcmanfm-qt/lxqt/settings.conf",
    )
    for name in desktop_files:
        if "iceberg.png" not in read(ROOT / name):
            fail(f"{name} does not configure the Iceberg wallpaper")

    # User-visible distribution name, as opposed to technical package names.
    issue = read(ROOT / "rootfs/etc/issue")
    if "Fedora" in issue:
        fail("/etc/issue still shows Fedora branding")
    iso_script = read(ROOT / "scripts/build-live-iso.sh")
    if "menuentry \"Iceberg Linux Live\"" not in iso_script:
        fail("the ISO GRUB configuration does not use an Iceberg menu entry")
    if re.search(r"menuentry[^\n]*Fedora", iso_script):
        fail("the ISO GRUB menu contains a Fedora-branded entry")


def check_desktop_isolation() -> None:
    containerfile = read(ROOT / "Containerfile")
    for desktop in EXPECTED_DESKTOPS:
        if not re.search(rf"^FROM base AS {desktop}$", containerfile, re.M):
            fail(f"Containerfile is missing the {desktop} stage")
    for desktop in ("gnome", "kde", "lxqt"):
        if f"build_files/{desktop}-packages.txt" not in containerfile:
            fail(f"Containerfile does not use build_files/{desktop}-packages.txt")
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


def check_no_calamares() -> None:
    this_file = Path(__file__).resolve()
    for path, text in text_files():
        if path.resolve() == this_file:
            continue
        if "calamares" in text.lower():
            fail(f"{path.relative_to(ROOT)} still references Calamares")
    if (ROOT / "installer/calamares").exists():
        fail("the obsolete installer/calamares directory still exists")


def check_live_console() -> None:
    packages = read(ROOT / "build_files/live-packages.txt")
    for required in ("dialog", "cryptsetup", "shim-x64", "parted"):
        if not re.search(rf"^{required}$", packages, re.M):
            fail(f"live package list is missing {required}")
    for forbidden in ("calamares", "@lxqt-desktop", "sddm", "xorg-x11-server", "firefox", "mesa-dri"):
        if re.search(rf"^{re.escape(forbidden)}", packages, re.M):
            fail(f"live package list still installs {forbidden}")

    build_live = read(ROOT / "build_files/live/usr/libexec/iceberg/build-live.sh")
    if "systemctl set-default multi-user.target" not in build_live:
        fail("the live image does not boot to a console target")
    if "systemctl enable iceberg-installer.service" not in build_live:
        fail("the live image does not enable the TUI installer service")

    for path in (
        "installer/iceberg_tui.py",
        "installer/iceberg-tui",
        "build_files/live/usr/libexec/iceberg/live-installer",
        "rootfs-live/etc/systemd/system/iceberg-installer.service",
        "rootfs-live/etc/systemd/system/iceberg-autotest.service",
        "rootfs-live/etc/systemd/system/iceberg-tui-check.service",
        "rootfs-live/usr/libexec/iceberg/tui-check",
        "tests/qemu/tui-test.sh",
        "tests/qemu/luks-test.sh",
        "tests/qemu/secureboot-test.sh",
    ):
        if not (ROOT / path).is_file():
            fail(f"missing live installer component: {path}")

    unit = read(ROOT / "rootfs-live/etc/systemd/system/iceberg-installer.service")
    if "TTYPath=/dev/tty1" not in unit:
        fail("the installer service is not attached to tty1")
    if "Conflicts=getty@tty1.service" not in unit:
        fail("the installer service does not replace the tty1 login prompt")

    containerfile = read(ROOT / "Containerfile")
    for source in ("installer/iceberg_tui.py", "installer/iceberg-tui"):
        if source not in containerfile:
            fail(f"Containerfile does not install {source}")
    # kmscon replaces agetty on tty1 with a userspace console and hides the
    # kernel VT, so the dialog installer cannot draw.  Keep the package (some
    # package sets depend on it) but mask its tty1 unit and enable getty.
    finalize = read(ROOT / "build_files/finalize.sh")
    if "systemctl mask kmsconvt@tty1.service" not in finalize:
        fail("finalize.sh does not mask kmsconvt@tty1.service")
    if "systemctl enable getty@tty1.service" not in finalize:
        fail("finalize.sh does not enable the standard tty1 getty")
    if "systemctl mask kmsconvt@tty1.service" not in build_live:
        fail("the live image does not mask kmsconvt@tty1.service")


def check_secure_boot() -> None:
    iso = read(ROOT / "scripts/build-live-iso.sh")
    for needle in (
        "/usr/lib/efi/shim",
        "/usr/lib/efi/grub2",
        "BOOTX64.EFI",
        "grubx64.efi",
        "verify_pe_signature",
    ):
        if needle not in iso:
            fail(f"ISO build script does not handle the signed shim/GRUB chain ({needle})")
    if "grub2-mkimage" in iso:
        fail("ISO build still creates an unsigned GRUB image with grub2-mkimage")
    # shim's fallback binary must not be shipped: the firmware runs it and it
    # immediately resets the machine, so the ISO never reaches GRUB.
    if "::/EFI/BOOT/fbx64.efi" in iso:
        fail("the ISO EFI image ships fbx64.efi, which resets the machine on boot")
    # Fedora's signed GRUB reads its config from the ISO9660 tree, not from the
    # FAT El Torito image.  Both copies must stay in the build.
    for tree_config in ('"$iso/EFI/fedora/grub.cfg"', '"$iso/EFI/BOOT/grub.cfg"'):
        if tree_config not in iso:
            fail(f"the ISO tree does not contain the GRUB configuration ({tree_config})")
    base = read(ROOT / "build_files/base-packages.txt")
    if not re.search(r"^shim-x64$", base, re.M):
        fail("the installed image does not declare shim-x64")
    if not re.search(r"^grub2-efi-x64$", base, re.M):
        fail("the installed image does not declare grub2-efi-x64")


def check_live_storage() -> None:
    """The live session must have room to stage the image it installs."""
    iso = read(ROOT / "scripts/build-live-iso.sh")
    if "rd.overlay=tmpfs:size=" not in iso:
        fail("the live ISO does not size the writable overlay tmpfs")
    if "rd.live.overlay.nouserconfirmprompt=1" not in iso:
        fail("the live ISO would stop at dracut's temporary-overlay prompt")
    storage = ROOT / "rootfs-live/etc/containers/storage.conf"
    if not storage.exists():
        fail("the live image has no container storage configuration")
    text = read(storage)
    if 'runroot = "/var/lib/containers/runroot"' not in text:
        fail("the live container runroot is not on the roomy overlay")
    if 'graphroot = "/var/lib/containers/storage"' not in text:
        fail("the live container graphroot is not on the roomy overlay")


def check_systemd_units() -> None:
    for path in ROOT.rglob("*.service"):
        if "output" in path.parts:
            continue
        text = read(path)
        for section in ("[Unit]", "[Service]", "[Install]"):
            if section not in text:
                fail(f"{path.relative_to(ROOT)} is missing {section}")
        if "ExecStart=" not in text:
            fail(f"{path.relative_to(ROOT)} has no ExecStart")


def check_service_defaults() -> None:
    """Services that would update, reboot or report usage must stay masked."""
    finalize = read(ROOT / "build_files/finalize.sh")
    for unit in (
        "bootc-fetch-apply-updates.timer",
        "bootc-fetch-apply-updates.service",
        "rpm-ostree-countme.timer",
        "rpm-ostree-countme.service",
    ):
        if f"mask_if_present {unit}" not in finalize:
            fail(f"finalize.sh does not mask {unit}")
    if 'if [ "$state" != "masked" ]' not in finalize:
        fail("finalize.sh does not verify that masked units are really masked")
    if "install -d -m 0755 /usr/local/sbin" not in finalize:
        fail("finalize.sh does not pre-create /usr/local/sbin")
    if "does not enable automatic updates" not in read(ROOT / "docs/updates.md"):
        fail("docs/updates.md no longer states that automatic updates are opt-in")
    if "rpm-ostree-countme" not in read(ROOT / "docs/privacy.md"):
        fail("docs/privacy.md does not mention that countme is masked")

    irqbalance = ROOT / "rootfs/etc/systemd/system/irqbalance.service.d/10-vm.conf"
    if not irqbalance.exists():
        fail("the irqbalance VM drop-in is missing")
    elif "ConditionVirtualization=!vm" not in read(irqbalance):
        fail("the irqbalance drop-in does not skip virtual machines")

    # udev only shadows a packaged rule when the override in /etc has the same
    # file name; udftools ships 80-pktsetup.rules in Fedora 45.
    pktcdvd = ROOT / "rootfs/etc/udev/rules.d/80-pktsetup.rules"
    if not pktcdvd.exists():
        fail("the pktcdvd udev override is missing")
    else:
        text = read(pktcdvd)
        if 'ID_CDROM_MEDIA_DVD_RAM}!="1"' not in text:
            fail("the pktcdvd rule does not skip non-rewritable media")
        if 'LABEL="pktsetup_end"' not in text:
            fail("the pktcdvd rule is truncated")


def check_website() -> None:
    """Keep the static landing page accurate and self-contained."""
    from html.parser import HTMLParser

    site = ROOT / "site"
    required = (
        "index.html",
        "styles.css",
        "site.js",
        "assets/iceberg-logo.png",
        "assets/favicon.png",
        "assets/iceberg-hero.webp",
        "assets/iceberg-og.jpg",
    )
    for relative in required:
        if not (site / relative).is_file():
            fail(f"website file is missing: site/{relative}")
    if not (site / "index.html").is_file():
        return

    html = read(site / "index.html")

    class SiteParser(HTMLParser):
        def __init__(self) -> None:
            super().__init__(convert_charrefs=True)
            self.ids: list[str] = []
            self.hrefs: list[str] = []
            self.refs: list[str] = []
            self.copy_targets: list[str] = []
            self.images_without_alt: list[str] = []

        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            values = dict(attrs)
            if values.get("id"):
                self.ids.append(str(values["id"]))
            if tag == "a" and values.get("href"):
                self.hrefs.append(str(values["href"]))
            if tag == "img":
                src = str(values.get("src", ""))
                if "alt" not in values:
                    self.images_without_alt.append(src)
                self.refs.append(src)
            if tag == "script" and values.get("src"):
                self.refs.append(str(values["src"]))
            if tag == "link" and values.get("href"):
                self.refs.append(str(values["href"]))
            if values.get("data-copy"):
                self.copy_targets.append(str(values["data-copy"]))

    parser = SiteParser()
    parser.feed(html)
    duplicates = sorted({item for item in parser.ids if parser.ids.count(item) > 1})
    if duplicates:
        fail(f"site/index.html has duplicate ids: {', '.join(duplicates)}")
    ids = set(parser.ids)
    for href in parser.hrefs:
        if href.startswith("#") and href != "#" and href[1:] not in ids:
            fail(f"site/index.html links to a missing anchor: {href}")
    for target in parser.copy_targets:
        if target not in ids:
            fail(f"site/index.html copy button targets a missing id: {target}")
    for image in parser.images_without_alt:
        fail(f"site/index.html image has no alt text: {image}")
    for ref in parser.refs:
        if ref.startswith(("http://", "https://", "data:", "#")):
            continue
        if not (site / ref).is_file():
            fail(f"site/index.html references a missing local file: {ref}")

    # The download card and checksum must track the published ISO record.
    checksum = re.search(r'<code id="checksum">([0-9a-f]{64})</code>', html)
    if checksum is None:
        fail("site/index.html is missing the published SHA-256 checksum")
    elif checksum.group(1) not in read(ROOT / "docs/testing.md"):
        fail("site/index.html checksum does not match the published ISO in docs/testing.md")
    if "/releases/download/v1.0/iceberg-1.0.iso" not in html:
        fail("site/index.html does not link to the v1.0 ISO release asset")

    # Brand assets are copies; keep them byte-identical to the repository icons.
    for site_asset, source in (
        ("assets/iceberg-logo.png", "rootfs/usr/share/icons/hicolor/128x128/apps/iceberg-logo.png"),
        ("assets/favicon.png", "rootfs/usr/share/icons/hicolor/64x64/apps/iceberg-logo.png"),
    ):
        if (site / site_asset).read_bytes() != (ROOT / source).read_bytes():
            fail(f"site/{site_asset} differs from {source}")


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
        check_no_calamares,
        check_live_console,
        check_secure_boot,
        check_live_storage,
        check_systemd_units,
        check_service_defaults,
        check_website,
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
