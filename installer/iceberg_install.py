#!/usr/bin/env python3
"""Iceberg Linux installer core.

This module is shared by the Calamares job and by the non-interactive
``iceberg-install`` command used in automated tests.  It intentionally depends
only on the Python standard library so it can run inside the live image, inside
Calamares, and on a normal Fedora host.

The installer never edits the running live system.  It prepares the target
filesystem, asks bootc to install the selected image into it, and mutates the
new deployment through ``bootc install mount``.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Mapping, Sequence

DESKTOPS = ("gnome", "kde", "lxqt", "console")

DEFAULT_IMAGES = {
    "gnome": "ghcr.io/iceberg-linux/iceberg:45",
    "kde": "ghcr.io/iceberg-linux/iceberg-kde:45",
    "lxqt": "ghcr.io/iceberg-linux/iceberg-lxqt:45",
    "console": "ghcr.io/iceberg-linux/iceberg-console:45",
}

# Flat subvolume layout.  The root subvolume is mounted at / and holds the
# ostree/composefs deployment plus the shared /var state.  /var/home, /var/log,
# /var/cache and /.snapshots are separate subvolumes mounted at boot by fstab.
# There is deliberately no /var subvolume and no fstab entry for /: ostree
# binds /var from the stateroot, and bootc passes rootflags=subvol=@root.
SUBVOLUMES = (
    ("@root", "/"),
    ("@home", "/var/home"),
    ("@log", "/var/log"),
    ("@cache", "/var/cache"),
    ("@snapshots", "/.snapshots"),
)

BTRFS_OPTIONS = "noatime,compress=zstd:1"
MIN_ROOT_BYTES = 20 * 1024**3

USER_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
HOSTNAME_RE = re.compile(
    r"^(?=.{1,253}$)(?!-)[A-Za-z0-9-]{1,63}(?<!-)(\.(?!-)[A-Za-z0-9-]{1,63}(?<!-))*$"
)
LOCALE_RE = re.compile(r"^[A-Za-z0-9_@.-]+$")


class InstallError(RuntimeError):
    """A user-facing installation failure."""


def log(message: str) -> None:
    print(f"iceberg-install: {message}", flush=True)


def run(
    cmd: Sequence[str],
    *,
    check: bool = True,
    capture: bool = False,
    input_text: str | None = None,
    retries: int = 0,
    retry_delay: float = 2.0,
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a command, logging it, and turn failures into InstallError.

    ``retries`` is used for network operations only.  It retries on any
    non-zero exit, with a short backoff, and reports the final error verbatim.
    """
    printable = " ".join(shlex.quote(str(part)) for part in cmd)
    log(printable)

    attempt = 0
    while True:
        try:
            proc = subprocess.run(
                [str(part) for part in cmd],
                check=False,
                text=True,
                input=input_text,
                capture_output=capture,
                env=dict(env) if env else None,
            )
        except FileNotFoundError as exc:
            raise InstallError(f"Required command not found: {cmd[0]}") from exc

        if proc.returncode == 0:
            return proc

        if attempt < retries:
            attempt += 1
            log(f"command failed (attempt {attempt}/{retries + 1}); retrying in {retry_delay:g}s")
            time.sleep(retry_delay)
            continue

        detail = ""
        if capture:
            detail = (proc.stderr or proc.stdout or "").strip()
        if detail:
            raise InstallError(f"Command failed: {printable}\n{detail}")
        raise InstallError(f"Command failed: {printable}")

    raise AssertionError("unreachable")


@dataclass(frozen=True)
class Mount:
    path: str
    source: str
    uuid: str
    fstype: str
    options: str

    @property
    def spec(self) -> str:
        if self.uuid:
            return f"UUID={self.uuid}"
        return self.source

    @property
    def subvol(self) -> str | None:
        for option in self.options.split(","):
            if option.startswith("subvol="):
                return option.split("=", 1)[1]
        return None


def findmnt(path: str) -> Mount:
    """Return the mount that contains ``path``."""
    proc = run(
        ["findmnt", "-n", "-o", "SOURCE,UUID,FSTYPE,OPTIONS", "--target", path],
        capture=True,
    )
    fields = proc.stdout.strip().split(None, 3)
    if len(fields) < 4:
        raise InstallError(f"Could not determine the filesystem mounted at {path}.")
    source, uuid, fstype, options = fields
    return Mount(path=path, source=source, uuid=uuid, fstype=fstype, options=options)


def is_mount(path: str) -> bool:
    return os.path.ismount(path)


def normalize_desktop(value: Any, images: Mapping[str, str]) -> str:
    """Turn Calamares' packagechooser value into a known desktop id."""
    if isinstance(value, (list, tuple)):
        value = value[0] if value else None
    if isinstance(value, str):
        # Calamares has historically returned "gnome" and, in some versions,
        # "gnome,console".  Accept the first non-empty token.
        value = next((part.strip() for part in value.split(",") if part.strip()), None)
    if not value:
        value = "gnome"
    if value not in images:
        raise InstallError(
            f"Unknown desktop '{value}'. Available desktops: {', '.join(sorted(images))}."
        )
    return str(value)


def validate_hostname(hostname: str) -> str:
    hostname = (hostname or "").strip()
    if not hostname or not HOSTNAME_RE.match(hostname):
        raise InstallError(
            "The hostname is invalid. Use letters, digits, dots and hyphens "
            "(for example, 'iceberg-laptop')."
        )
    return hostname


def validate_username(username: str) -> str:
    username = (username or "").strip()
    if not USER_RE.match(username):
        raise InstallError(
            "The username is invalid. Use 1-32 lowercase letters, digits, "
            "underscores or hyphens, starting with a letter or underscore."
        )
    return username


def validate_locale(locale: str) -> str:
    locale = (locale or "en_US.UTF-8").strip()
    if not LOCALE_RE.match(locale):
        raise InstallError(f"The locale '{locale}' is invalid.")
    return locale


def validate_timezone(region: str, zone: str) -> str:
    if not region or not zone:
        raise InstallError("A timezone must be selected.")
    if not re.match(r"^[A-Za-z0-9_+-]+$", region) or not re.match(
        r"^[A-Za-z0-9_+-]+$", zone
    ):
        raise InstallError("The selected timezone is invalid.")
    return f"{region}/{zone}"


def parse_subvolume_list(output: str) -> set[str]:
    """Parse ``btrfs subvolume list -o`` output.

    Each line looks like:
        ID 256 gen 10 top level 5 path @root
    Paths may contain spaces; the path is everything after `` path ``.
    """
    found: set[str] = set()
    for line in output.splitlines():
        marker = " path "
        if marker in line:
            found.add(line.split(marker, 1)[1].strip())
    return found


def missing_subvolumes(existing: Iterable[str]) -> list[tuple[str, str]]:
    existing_set = set(existing)
    return [(name, mountpoint) for name, mountpoint in SUBVOLUMES if name not in existing_set]


def fstab_lines(
    root: Mount,
    boot: Mount | None,
    efi: Mount | None,
    btrfs: bool,
) -> list[str]:
    """Build a minimal fstab.

    There is intentionally no entry for ``/``.  On bootc/composefs the root is
    described with ``root=`` and ``rootflags=`` kernel arguments, and an fstab
    entry for / would fight the initramfs and the read-only sysroot.
    """
    lines = ["# /etc/fstab: generated by the Iceberg installer"]
    if efi is not None:
        lines.append(
            f"{efi.spec} /boot/efi vfat umask=0077,shortname=winnt 0 2"
        )
    if boot is not None:
        lines.append(f"{boot.spec} /boot {boot.fstype} defaults 1 2")
    if btrfs:
        for name, mountpoint in SUBVOLUMES:
            if name == "@root":
                continue
            lines.append(
                f"{root.spec} {mountpoint} btrfs "
                f"subvol={name},{BTRFS_OPTIONS} 0 0"
            )
    return lines


def rootflags_for(root: Mount, btrfs: bool) -> str | None:
    if not btrfs:
        return None
    return f"subvol=@root,{BTRFS_OPTIONS}"


def _umount(path: str) -> None:
    if not is_mount(path):
        return
    # Calamares may mount extra filesystems below the target root (for example
    # a btrfs @home subvolume at /home).  A plain umount would fail on those
    # nested mounts, so unmount the whole tree.
    proc = subprocess.run(
        ["umount", "-R", path],
        text=True,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0 and is_mount(path):
        detail = (proc.stderr or proc.stdout or "").strip()
        raise InstallError(f"Could not unmount {path}: {detail}")


def prepare_btrfs_layout(root: str, boot: Mount | None, efi: Mount | None) -> None:
    """Create and mount the Iceberg Btrfs subvolume layout at ``root``.

    The caller has already mounted the target root (possibly at the Btrfs
    top-level).  /boot and /boot/efi may be mounted below it.  We unmount those
    first, create the flat subvolume set, remount @root at the target, then
    remount the boot filesystems and the remaining subvolumes.
    """
    root_mount = findmnt(root)
    if root_mount.fstype != "btrfs":
        return

    efi_path = os.path.join(root, "boot/efi")
    boot_path = os.path.join(root, "boot")

    # Unmount deepest-first.
    _umount(efi_path)
    _umount(boot_path)
    _umount(root)

    # Mount the top-level subvolume to create a flat layout.  subvolid=5 is
    # stable and works even when the default subvolume has been changed.
    top = tempfile.mkdtemp(prefix="iceberg-btrfs-")
    try:
        run(["mount", "-t", "btrfs", "-o", "subvolid=5", root_mount.source, top])
        proc = run(
            ["btrfs", "subvolume", "list", "-o", top],
            capture=True,
        )
        existing = parse_subvolume_list(proc.stdout)
        for name, _mountpoint in missing_subvolumes(existing):
            run(["btrfs", "subvolume", "create", os.path.join(top, name)])
    finally:
        _umount(top)
        os.rmdir(top)

    # Remount the target root on @root.
    os.makedirs(root, exist_ok=True)
    run(["mount", "-t", "btrfs", "-o", f"subvol=@root,{BTRFS_OPTIONS}", root_mount.source, root])

    # Remount the boot filesystems that Calamares prepared.
    if boot is not None:
        os.makedirs(boot_path, exist_ok=True)
        run(["mount", boot.spec, boot_path])
    if efi is not None:
        os.makedirs(efi_path, exist_ok=True)
        run(["mount", efi.spec, efi_path])

    # The data subvolumes (@home, @log, @cache, @snapshots) are mounted at boot
    # by /etc/fstab.  They are NOT mounted at the physical root here: on an
    # ostree/composefs system /var is a bind of the stateroot var, so mounting
    # a subvolume at /var would be hidden (or hide the deployment state).  The
    # finalize script mounts @home inside the deployment to create user homes.


def prepare_layout(root: str) -> tuple[Mount, Mount | None, Mount | None, bool, list[str]]:
    """Prepare the target and return mounts, btrfs flag and fstab lines."""
    if not os.path.isdir(root):
        raise InstallError(f"The target mount point {root} does not exist.")
    if not is_mount(root):
        raise InstallError(
            f"The target root {root} is not mounted. Partition and mount the disk first."
        )

    root_mount = findmnt(root)
    efi_path = os.path.join(root, "boot/efi")
    boot_path = os.path.join(root, "boot")

    efi = findmnt(efi_path) if is_mount(efi_path) else None
    boot = findmnt(boot_path) if is_mount(boot_path) else None

    # A /boot that resolves to the root filesystem is not a separate boot
    # partition and must not get an fstab entry.
    if boot is not None and boot.source == root_mount.source and boot.fstype == root_mount.fstype:
        boot = None

    btrfs = root_mount.fstype == "btrfs"
    if btrfs:
        prepare_btrfs_layout(root, boot, efi)
        root_mount = findmnt(root)
        efi = findmnt(efi_path) if is_mount(efi_path) else None
        boot = findmnt(boot_path) if is_mount(boot_path) else None
        if boot is not None and boot.source == root_mount.source and boot.fstype == root_mount.fstype:
            boot = None

    lines = fstab_lines(root_mount, boot, efi, btrfs)
    return root_mount, boot, efi, btrfs, lines


def pull_image(image: str, retries: int = 3) -> None:
    log(f"Pulling {image}")
    run(["podman", "pull", image], retries=retries, retry_delay=3.0)
    run(["podman", "image", "exists", image])


def _finalize_script(
    cfg: "InstallConfig", fstab: list[str], root_spec: str, btrfs: bool
) -> str:
    """Generate the shell script executed inside the installed image.

    Keeping this script inside the same privileged container as the bootc
    install means ``bootc install mount`` and ``bootc install finalize`` share
    one mount namespace and the target is never left half-configured.
    """
    e = shlex.quote
    locale = cfg.locale
    keyboard_layout = cfg.keyboard_layout or "us"
    keyboard_variant = cfg.keyboard_variant or ""
    timezone = cfg.timezone
    fstab_text = "\n".join(fstab) + "\n"
    fullname = cfg.fullname or cfg.username
    groups = ",".join(cfg.groups) if cfg.groups else "wheel"

    # The password is written to a separate 0600 file in the bind-mounted state
    # directory, never into argv or the generated script.
    script = f"""#!/usr/bin/env bash
set -euo pipefail

ROOT=/target
MNT=/mnt/iceberg-installed
USER={e(cfg.username)}
FULLNAME={e(fullname)}
HOSTNAME={e(cfg.hostname)}
LOCALE={e(locale)}
TZ={e(timezone)}
KBD_LAYOUT={e(keyboard_layout)}
KBD_VARIANT={e(keyboard_variant)}
GROUPS={e(groups)}
FSTAB={e(fstab_text)}
PASSWORD_FILE=/run/iceberg/password
ROOT_SPEC={e(root_spec)}
BTRFS={1 if btrfs else 0}
BTRFS_OPTIONS={e(BTRFS_OPTIONS)}

cleanup() {{
    if mountpoint -q "$MNT"; then
        umount -R "$MNT" || true
    fi
}}
trap cleanup EXIT

mkdir -p "$MNT"
bootc install mount --sysroot "$ROOT" --latest "$MNT"

# --- identity ---------------------------------------------------------------
printf '%s\\n' "$HOSTNAME" > "$MNT/etc/hostname"
cat > "$MNT/etc/hosts" <<EOF
127.0.0.1   localhost localhost.localdomain
::1         localhost localhost.localdomain
127.0.1.1   $HOSTNAME
EOF

# --- timezone ---------------------------------------------------------------
if [ -e "$MNT/usr/share/zoneinfo/$TZ" ]; then
    ln -sfn "/usr/share/zoneinfo/$TZ" "$MNT/etc/localtime"
else
    echo "iceberg-install: warning: timezone $TZ not found in image" >&2
fi
printf '%s\\n' "$TZ" > "$MNT/etc/timezone" 2>/dev/null || true

# --- locale and keyboard ----------------------------------------------------
printf 'LANG=%s\\n' "$LOCALE" > "$MNT/etc/locale.conf"
printf 'KEYMAP=%s\\n' "$KBD_LAYOUT" > "$MNT/etc/vconsole.conf"
mkdir -p "$MNT/etc/X11/xorg.conf.d"
cat > "$MNT/etc/X11/xorg.conf.d/00-keyboard.conf" <<EOF
Section "InputClass"
    Identifier "system-keyboard"
    MatchIsKeyboard "on"
    Option "XkbLayout" "$KBD_LAYOUT"
    Option "XkbVariant" "$KBD_VARIANT"
EndSection
EOF

# Wayland sessions do not read the X11 keyboard file.  Write per-desktop
# defaults so a fresh GNOME or Plasma user starts with the chosen layout.
if [ -n "$KBD_VARIANT" ]; then
    KBD_FULL="$KBD_LAYOUT+$KBD_VARIANT"
else
    KBD_FULL="$KBD_LAYOUT"
fi
if [ -d "$MNT/etc/dconf/db/local.d" ]; then
    cat > "$MNT/etc/dconf/db/local.d/00-keyboard" <<EOF
[org/gnome/desktop/input-sources]
sources=[('xkb', '$KBD_FULL')]
EOF
    chroot "$MNT" dconf update >/dev/null 2>&1 || true
fi
if [ -d "$MNT/etc/skel" ]; then
    mkdir -p "$MNT/etc/skel/.config"
    cat > "$MNT/etc/skel/.config/kxkbrc" <<EOF
[Layout]
Use=true
LayoutList=$KBD_LAYOUT
VariantList=$KBD_VARIANT
EOF
fi

# --- fstab ------------------------------------------------------------------
printf '%s' "$FSTAB" > "$MNT/etc/fstab"
chmod 0644 "$MNT/etc/fstab"

# --- home subvolume ---------------------------------------------------------
# /home is a symlink to /var/home, and the deployment's /var is the shared
# stateroot var.  Mount @home over /var/home so the user's files live on their
# own subvolume; fstab mounts it there at every boot as well.
if [ "$BTRFS" = "1" ]; then
    install -d -m 0755 "$MNT/var/home"
    mount -t btrfs -o "subvol=@home,$BTRFS_OPTIONS" "$ROOT_SPEC" "$MNT/var/home"
fi

# --- user -------------------------------------------------------------------
if ! grep -q "^$USER:" "$MNT/etc/passwd"; then
    useradd --root "$MNT" -M -s /bin/bash -c "$FULLNAME" -G "$GROUPS" "$USER"
fi
USER_LINE="$(grep "^$USER:" "$MNT/etc/passwd" | head -n1)"
UID_NUM="$(printf '%s' "$USER_LINE" | cut -d: -f3)"
GID_NUM="$(printf '%s' "$USER_LINE" | cut -d: -f4)"
if [ -z "$UID_NUM" ] || [ -z "$GID_NUM" ]; then
    echo "iceberg-install: failed to create the user account" >&2
    exit 1
fi

if [ -d "$MNT/var/home" ]; then
    HOME_BASE="$MNT/var/home"
else
    HOME_BASE="$MNT/home"
fi
install -d -m 0700 -o "$UID_NUM" -g "$GID_NUM" "$HOME_BASE/$USER"
if [ -d "$MNT/etc/skel" ]; then
    cp -a "$MNT/etc/skel/." "$HOME_BASE/$USER/" || true
    chown -R "$UID_NUM:$GID_NUM" "$HOME_BASE/$USER"
    chmod 0700 "$HOME_BASE/$USER"
fi

if [ -s "$PASSWORD_FILE" ]; then
    printf '%s:%s\\n' "$USER" "$(cat "$PASSWORD_FILE")" | chpasswd --root "$MNT"
fi
passwd -R "$MNT" -l root >/dev/null 2>&1 || true

# --- machine identity and final checks --------------------------------------
systemd-machine-id-setup --root="$MNT" >/dev/null 2>&1 || true
bootc install finalize "$ROOT"
sync
"""
    return script


def _podman_install_args(cfg: "InstallConfig", state_dir: str) -> list[str]:
    args = [
        "podman",
        "run",
        "--rm",
        "--privileged",
        "--pid=host",
        "--ipc=host",
        "--network=host",
        "--security-opt",
        "label=disable",
        "-v",
        "/dev:/dev",
        "-v",
        "/var/lib/containers:/var/lib/containers",
        "-v",
        f"{cfg.root}:/target:rbind",
        "-v",
        f"{state_dir}:/run/iceberg:ro",
    ]
    # Let bootc inside the container see host registry overrides (for example
    # a local plain-HTTP test registry).  The live system writes these files
    # before invoking the installer.
    registries = "/etc/containers/registries.conf.d"
    if os.path.isdir(registries):
        args.extend(["-v", f"{registries}:{registries}:ro"])
    args.extend([cfg.image, "/bin/bash", "/run/iceberg/finalize.sh"])
    return args


def _bootc_install_args(
    cfg: "InstallConfig",
    root_mount: Mount,
    boot: Mount | None,
    btrfs: bool,
) -> list[str]:
    args = [
        "bootc",
        "install",
        "to-filesystem",
        "/target",
        "--target-imgref",
        cfg.image,
        "--root-mount-spec",
        root_mount.spec,
        "--stateroot",
        "default",
        # The finalize script mounts the deployment, mutates it (users, locale,
        # fstab) and only then calls `bootc install finalize`.  Without this the
        # target is remounted read-only before we can configure it.
        "--skip-finalize",
    ]
    if boot is not None:
        args.extend(["--boot-mount-spec", boot.spec])
    flags = rootflags_for(root_mount, btrfs)
    if flags:
        args.extend(["--karg", f"rootflags={flags}"])
    for karg in cfg.extra_kargs:
        args.extend(["--karg", karg])
    if cfg.skip_fetch_check:
        args.append("--skip-fetch-check")
    return args


@dataclass
class InstallConfig:
    root: str
    image: str
    desktop: str = "gnome"
    hostname: str = "iceberg"
    timezone: str = "UTC"
    locale: str = "en_US.UTF-8"
    keyboard_layout: str = "us"
    keyboard_variant: str = ""
    username: str = ""
    fullname: str = ""
    password: str = ""
    groups: list[str] = field(default_factory=lambda: ["wheel"])
    extra_kargs: list[str] = field(default_factory=list)
    skip_fetch_check: bool = False
    allow_bios: bool = False

    @classmethod
    def from_calamares(cls, gs: Any, job_config: Mapping[str, Any]) -> "InstallConfig":
        images = dict(DEFAULT_IMAGES)
        images.update(job_config.get("images") or {})
        desktop = normalize_desktop(gs.value("packagechooser_desktop"), images)

        locale_conf = gs.value("localeConf") or {}
        if not isinstance(locale_conf, Mapping):
            locale_conf = {}
        locale = validate_locale(str(locale_conf.get("LANG", "en_US.UTF-8")))

        region = str(gs.value("locationRegion") or "UTC")
        zone = str(gs.value("locationZone") or "")
        timezone = "UTC" if not zone else validate_timezone(region, zone)

        groups_value = gs.value("groups")
        if isinstance(groups_value, (list, tuple)):
            groups = [str(g) for g in groups_value]
        else:
            groups = ["wheel"]

        return cls(
            root=str(gs.value("rootMountPoint") or ""),
            image=images[desktop],
            desktop=desktop,
            hostname=validate_hostname(str(gs.value("hostname") or "iceberg")),
            timezone=timezone,
            locale=locale,
            keyboard_layout=str(gs.value("keyboardLayout") or "us"),
            keyboard_variant=str(gs.value("keyboardVariant") or ""),
            username=validate_username(str(gs.value("username") or "")),
            fullname=str(gs.value("fullName") or ""),
            password=str(gs.value("password") or ""),
            groups=groups,
            extra_kargs=list(job_config.get("extra_kargs") or []),
            skip_fetch_check=bool(job_config.get("skip_fetch_check", False)),
            allow_bios=bool(job_config.get("allow_bios", False)),
        )

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> "InstallConfig":
        images = dict(DEFAULT_IMAGES)
        images.update(data.get("images") or {})
        desktop = normalize_desktop(data.get("desktop"), images)
        timezone = str(data.get("timezone") or "UTC")
        if timezone != "UTC":
            parts = timezone.split("/", 1)
            if len(parts) != 2:
                raise InstallError(f"The timezone '{timezone}' is invalid.")
            timezone = validate_timezone(parts[0], parts[1])
        return cls(
            root=str(data["root"]),
            image=str(data.get("image") or images[desktop]),
            desktop=desktop,
            hostname=validate_hostname(str(data.get("hostname") or "iceberg")),
            timezone=timezone,
            locale=validate_locale(str(data.get("locale") or "en_US.UTF-8")),
            keyboard_layout=str(data.get("keyboard_layout") or "us"),
            keyboard_variant=str(data.get("keyboard_variant") or ""),
            username=validate_username(str(data.get("username") or "")),
            fullname=str(data.get("fullname") or ""),
            password=str(data.get("password") or ""),
            groups=list(data.get("groups") or ["wheel"]),
            extra_kargs=list(data.get("extra_kargs") or []),
            skip_fetch_check=bool(data.get("skip_fetch_check", False)),
            allow_bios=bool(data.get("allow_bios", False)),
        )


def _check_platform(cfg: InstallConfig) -> None:
    if os.path.isdir("/sys/firmware/efi"):
        return
    if cfg.allow_bios:
        log("UEFI firmware not detected; continuing because allow_bios is enabled.")
        return
    raise InstallError(
        "Iceberg currently requires UEFI firmware. Boot the installer in UEFI "
        "mode, or enable allow_bios in the installer configuration for an "
        "unsupported legacy installation."
    )


def _check_disk_space(root: str) -> None:
    try:
        st = os.statvfs(root)
    except OSError as exc:
        raise InstallError(f"Cannot inspect the target filesystem: {exc}") from exc
    available = st.f_bavail * st.f_frsize
    if available < MIN_ROOT_BYTES:
        raise InstallError(
            "The target filesystem is too small. Iceberg needs at least "
            f"{MIN_ROOT_BYTES // 1024**3} GiB; this target has "
            f"{available / 1024**3:.1f} GiB free."
        )


def _check_target_empty(root: str) -> None:
    """Reject a target that already contains an operating system.

    /boot, /var and /.snapshots are legitimate mount points created by the
    partitioner or by our own layout.  /usr or /ostree mean the user selected
    an existing installation; bootc must not be pointed at that by accident.
    """
    for entry in ("usr", "ostree", "sysroot"):
        if os.path.lexists(os.path.join(root, entry)):
            raise InstallError(
                "The target root already contains an operating system. "
                "Reformat the root filesystem before installing."
            )


def install(
    cfg: InstallConfig,
    *,
    progress: Callable[[float], None] | None = None,
) -> None:
    """Perform a complete installation.  Raises InstallError on any failure."""
    progress = progress or (lambda _value: None)

    _check_platform(cfg)
    if not cfg.root:
        raise InstallError("No target root mount point was provided.")
    if not cfg.username:
        raise InstallError("A user account is required.")
    if not cfg.password:
        raise InstallError("A password is required for the user account.")
    _check_disk_space(cfg.root)
    _check_target_empty(cfg.root)

    progress(0.05)
    log(f"Installing {cfg.desktop} from {cfg.image}")

    # Pull before touching the target so a network failure leaves the disk
    # exactly as it was.
    pull_image(cfg.image)
    progress(0.20)

    root_mount, boot, efi, btrfs, fstab = prepare_layout(cfg.root)
    # Re-check after the Btrfs @root subvolume is mounted: an existing
    # installation can hide inside a subvolume that was not visible at the
    # top level.
    _check_target_empty(cfg.root)
    if btrfs:
        log("Btrfs layout prepared: @root @home @log @cache @snapshots")
    else:
        log(f"Using {root_mount.fstype} on {root_mount.spec}")
    progress(0.35)

    state_dir = tempfile.mkdtemp(prefix="iceberg-install-state-")
    try:
        os.chmod(state_dir, 0o700)
        script = _finalize_script(cfg, fstab, root_mount.spec, btrfs)
        script_path = os.path.join(state_dir, "finalize.sh")
        with open(script_path, "w", encoding="utf-8") as handle:
            handle.write(script)
        os.chmod(script_path, 0o700)
        if cfg.password:
            password_path = os.path.join(state_dir, "password")
            fd = os.open(password_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(cfg.password)
                if not cfg.password.endswith("\n"):
                    handle.write("\n")

        # The finalize script calls bootc install to-filesystem itself, so the
        # entire install runs in one container and one mount namespace.
        args = _podman_install_args(cfg, state_dir)
        bootc_args = _bootc_install_args(cfg, root_mount, boot, btrfs)
        # Replace the script invocation with a wrapper that runs bootc first.
        wrapper = (
            "set -euo pipefail\n"
            + " ".join(shlex.quote(part) for part in bootc_args)
            + "\n"
            + "exec /bin/bash /run/iceberg/finalize.sh\n"
        )
        wrapper_path = os.path.join(state_dir, "run.sh")
        with open(wrapper_path, "w", encoding="utf-8") as handle:
            handle.write(wrapper)
        os.chmod(wrapper_path, 0o700)
        args[-1] = "/run/iceberg/run.sh"

        progress(0.45)
        run(args)
        progress(0.95)
    finally:
        shutil.rmtree(state_dir, ignore_errors=True)

    progress(1.0)
    log("Installation complete.")


def main_cli(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="iceberg-install",
        description="Install Iceberg Linux from a live environment.",
    )
    parser.add_argument(
        "--config",
        required=True,
        help="JSON file with root, desktop, hostname, user and locale settings.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate the configuration and target without writing to disk.",
    )
    args = parser.parse_args(argv)

    try:
        with open(args.config, encoding="utf-8") as handle:
            data = json.load(handle)
        cfg = InstallConfig.from_mapping(data)
        _check_platform(cfg)
        _check_disk_space(cfg.root)
        if args.dry_run:
            log("Configuration is valid.")
            return 0
        install(cfg, progress=lambda value: log(f"progress {value * 100:.0f}%"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"iceberg-install: {exc}", file=sys.stderr)
        return 1
    except InstallError as exc:
        print(f"iceberg-install: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main_cli())
