#!/usr/bin/env python3
"""Iceberg Linux installer core.

This module is shared by the interactive ``iceberg-tui`` installer and by the
non-interactive ``iceberg-install`` command used in automated tests.  It
intentionally depends only on the Python standard library so it can run inside
the live image and on a normal Fedora host.

The installer never edits the running live system.  It prepares the target
filesystem (optionally with LUKS2 encryption), asks bootc to install the
selected image into it, and mutates the new deployment through
``bootc install mount``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Mapping, Sequence

ProgressCallback = Callable[[float, str], None]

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

SUPPORTED_FILESYSTEMS = ("btrfs", "ext4", "xfs")
ENCRYPTION_NAME = "iceberg-root"
ESP_SIZE_MIB = 1024
BOOT_SIZE_MIB = 1024
DEFAULT_TARGET = "/mnt/target"

# bootc and containers/image stage multi-gigabyte files in /var/tmp.  During
# an install that directory is rebound onto the target (or the staging device)
# instead of the RAM-backed live overlay.  The image itself is never copied
# through memory: skopeo streams it to disk and bootc streams it into the
# target ostree repository.
STAGING_DIRNAME = ".iceberg-install-tmp"
VAR_TMP_BIND_DIRNAME = ".iceberg-var-tmp"

# Disk-backed temporary storage for the downloaded image.  A staging device is
# formatted and mounted here; a user-supplied staging directory is used in
# place.  The mount point is dedicated to this installer.
IMAGE_STAGING_MOUNT = "/run/iceberg/image-staging"
# Offline ISOs carry one OCI image in the live root as a containers/image
# ``dir:`` tree.  The metadata says which edition it is and which registry
# reference the installed system should use for future updates.
OFFLINE_IMAGE_DIR = "/usr/share/iceberg/offline-image"
OFFLINE_IMAGE_METADATA = "/usr/share/iceberg/offline-image.json"
OFFLINE_IMAGE_ENV = "ICEBERG_OFFLINE_IMAGE"
# Minimum size offered for a staging disk.  Iceberg images are up to ~3 GB
# compressed, plus manifest and filesystem overhead.
STAGING_MIN_BYTES = 8 * 1024**3
STAGING_HEADROOM = 1.15
STAGING_EXTRA_BYTES = 192 * 1024**2
INSTALL_LOCK_PATH = "/run/iceberg-installer.lock"


USER_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
HOSTNAME_RE = re.compile(
    r"^(?=.{1,253}$)(?!-)[A-Za-z0-9-]{1,63}(?<!-)(\.(?!-)[A-Za-z0-9-]{1,63}(?<!-))*$"
)
LOCALE_RE = re.compile(r"^[A-Za-z0-9_@.-]+$")


class InstallError(RuntimeError):
    """A user-facing installation failure."""


@dataclass(frozen=True)
class ImageInfo:
    """Registry metadata for the image being installed.

    ``digest`` is the platform manifest digest and ``compressed_bytes`` is the
    sum of the compressed layer sizes reported by the registry.  Neither
    requires downloading the image, so the installer can decide whether the
    staging area is large enough before it writes anything.
    """

    image: str
    source: str
    digest: str
    compressed_bytes: int

    @property
    def staging_bytes(self) -> int:
        return int(self.compressed_bytes * STAGING_HEADROOM) + STAGING_EXTRA_BYTES


@dataclass(frozen=True)
class OfflineImage:
    """A complete image bundled in the live ISO.

    ``path`` is a containers/image directory tree, ``desktop`` is the edition
    it contains and ``image`` is the registry reference written to the target
    so that future updates still come from the normal registry.
    """

    path: str
    desktop: str
    image: str
    digest: str
    compressed_bytes: int


@dataclass
class StagingArea:
    """A writable, disk-backed directory used to stage the image."""

    path: str
    device: str = ""
    mounted: bool = False
    image_dir: str = ""

    def cleanup(self) -> None:
        if self.image_dir:
            shutil.rmtree(self.image_dir, ignore_errors=True)
        try:
            os.unlink(os.path.join(self.path, ".iceberg-manifest-digest"))
        except OSError:
            pass
        if self.mounted:
            try:
                run(["umount", self.path], capture=True)
            except InstallError as exc:
                log(f"Warning: could not unmount staging storage {self.path}: {exc}")
                return
            try:
                os.rmdir(self.path)
            except OSError:
                pass


def _source_ref(image: str) -> str:
    """Return a skopeo/bootc reference, defaulting to the docker transport."""
    return image if "://" in image else f"docker://{image}"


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
    """Normalize a configured desktop identifier into a known image id."""
    if isinstance(value, (list, tuple)):
        value = value[0] if value else None
    if isinstance(value, str):
        # Configuration files and older clients may pass a comma-separated
        # value.  Accept the first non-empty token.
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


@dataclass(frozen=True)
class PartitionResult:
    root_device: str
    boot_device: str
    efi_device: str
    luks_uuid: str | None = None


def partition_path(disk: str, number: int) -> str:
    """Return the kernel device path for a partition.

    ``/dev/vda`` -> ``/dev/vda1``, ``/dev/nvme0n1`` -> ``/dev/nvme0n1p1``.
    """
    disk = disk.rstrip("/")
    if not disk:
        raise InstallError("The installation disk path is empty.")
    if disk[-1].isdigit():
        return f"{disk}p{number}"
    return f"{disk}{number}"


def _mounted_sources() -> set[str]:
    sources: set[str] = set()
    try:
        with open("/proc/self/mountinfo", encoding="utf-8") as handle:
            for line in handle:
                try:
                    _pre, post = line.split(" - ", 1)
                except ValueError:
                    continue
                fields = post.split()
                if len(fields) >= 2:
                    sources.add(os.path.realpath(fields[1]))
    except OSError:
        pass
    return sources


def disk_in_use(disk: str) -> bool:
    """True when the disk or any of its partitions is mounted or used as swap."""
    mounted = _mounted_sources()
    try:
        proc = run(
            ["lsblk", "--json", "--output", "PATH,MOUNTPOINTS", disk],
            capture=True,
        )
        data = json.loads(proc.stdout or "{}")
    except (InstallError, json.JSONDecodeError):
        return True

    def walk(device: Mapping[str, Any]) -> bool:
        if device.get("mountpoints"):
            return True
        path = os.path.realpath(str(device.get("path", "")))
        if path and path in mounted:
            return True
        return any(walk(child) for child in device.get("children") or [])

    return any(walk(device) for device in data.get("blockdevices") or [])


def validate_install_disk(disk: str) -> str:
    disk = (disk or "").strip()
    if not disk.startswith("/dev/"):
        raise InstallError(f"The installation disk must be a /dev path, not '{disk}'.")
    if not os.path.exists(disk):
        raise InstallError(f"The installation disk {disk} does not exist.")
    if not stat.S_ISBLK(os.stat(disk).st_mode):
        raise InstallError(f"{disk} is not a block device.")
    if os.path.realpath(disk) in _mounted_sources():
        raise InstallError(
            f"{disk} is currently mounted. Choose a different disk or unmount it first."
        )
    if os.path.realpath(disk) in live_media_disks():
        raise InstallError(
            f"{disk} is the live installation medium.  Choose the disk you want "
            "to install to, not the medium the installer is running from."
        )
    if disk_in_use(disk):
        raise InstallError(
            f"{disk} has mounted partitions. Unmount them before installing."
        )
    try:
        size = int(run(["blockdev", "--getsize64", disk], capture=True).stdout.strip())
    except (InstallError, ValueError):
        size = 0
    if size and size < MIN_ROOT_BYTES:
        raise InstallError(
            f"{disk} is too small ({size / 1024**3:.1f} GiB). "
            f"Iceberg needs at least {MIN_ROOT_BYTES // 1024**3} GiB."
        )
    return disk


def crypttab_line(luks_uuid: str, name: str = ENCRYPTION_NAME) -> str:
    return f"{name} UUID={luks_uuid} none luks,discard"


def _write_passphrase(passphrase: str, directory: str = "/run") -> str:
    """Write the passphrase to a private key file.

    cryptsetup treats the bytes of ``--key-file`` literally.  Adding a
    trailing newline would make it part of the LUKS key, while the
    interactive boot prompt strips the newline the user types.  Write the
    exact passphrase so the installer and the boot prompt agree.
    """
    fd, path = tempfile.mkstemp(prefix="iceberg-luks-", dir=directory)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(passphrase.encode("utf-8"))
    except BaseException:
        os.unlink(path)
        raise
    return path


def partition_disk(cfg: "InstallConfig") -> PartitionResult:
    """Partition, optionally encrypt, format and mount the target disk.

    The layout is a 1 GiB ESP, a 1 GiB ext4 /boot and a root partition that
    fills the rest.  With ``encrypt`` the root partition is a LUKS2 container
    and the filesystem lives on ``/dev/mapper/iceberg-root``.
    """
    disk = validate_install_disk(cfg.disk)
    filesystem = cfg.filesystem
    if filesystem not in SUPPORTED_FILESYSTEMS:
        raise InstallError(f"Unsupported filesystem '{filesystem}'.")

    esp_end = 1 + ESP_SIZE_MIB
    boot_end = esp_end + BOOT_SIZE_MIB
    root_type = filesystem

    log(f"Partitioning {disk}: ESP {ESP_SIZE_MIB} MiB, /boot {BOOT_SIZE_MIB} MiB, root {filesystem}")
    run(["wipefs", "-a", disk], check=False)
    run(["parted", "-s", disk, "mklabel", "gpt"])
    run(["parted", "-s", disk, "mkpart", "ESP", "fat32", "1MiB", f"{esp_end}MiB"])
    run(["parted", "-s", disk, "set", "1", "esp", "on"])
    run(["parted", "-s", disk, "mkpart", "boot", "ext4", f"{esp_end}MiB", f"{boot_end}MiB"])
    run(["parted", "-s", disk, "mkpart", "root", root_type, f"{boot_end}MiB", "100%"])
    run(["udevadm", "settle"], check=False)

    efi_dev = partition_path(disk, 1)
    boot_dev = partition_path(disk, 2)
    root_part = partition_path(disk, 3)
    for device in (efi_dev, boot_dev, root_part):
        for _ in range(40):
            if os.path.exists(device):
                break
            time.sleep(0.25)
        else:
            raise InstallError(f"Partition device {device} did not appear.")

    run(["mkfs.fat", "-F32", "-n", "ICEBERG-ESP", efi_dev])
    run(["mkfs.ext4", "-F", "-L", "ICEBERG-BOOT", boot_dev])

    luks_uuid: str | None = None
    root_dev = root_part
    passfile: str | None = None
    try:
        if cfg.encrypt:
            passfile = _write_passphrase(cfg.luks_passphrase)
            run(
                [
                    "cryptsetup", "luksFormat", "--type", "luks2",
                    "--cipher", "aes-xts-plain64", "--key-size", "512",
                    "--pbkdf", "argon2id", "--batch-mode",
                    "--key-file", passfile, root_part,
                ]
            )
            run(["cryptsetup", "open", "--key-file", passfile, root_part, cfg.luks_name])
            luks_uuid = run(
                ["cryptsetup", "luksUUID", root_part], capture=True
            ).stdout.strip()
            root_dev = f"/dev/mapper/{cfg.luks_name}"
    finally:
        if passfile:
            try:
                os.unlink(passfile)
            except OSError:
                pass

    if filesystem == "btrfs":
        run(["mkfs.btrfs", "-f", "-L", "ICEBERG-ROOT", root_dev])
    elif filesystem == "ext4":
        run(["mkfs.ext4", "-F", "-L", "ICEBERG-ROOT", root_dev])
    else:
        run(["mkfs.xfs", "-f", "-L", "ICEBERG-ROOT", root_dev])

    os.makedirs(cfg.root, exist_ok=True)
    run(["mount", root_dev, cfg.root])
    os.makedirs(os.path.join(cfg.root, "boot"), exist_ok=True)
    run(["mount", boot_dev, os.path.join(cfg.root, "boot")])
    os.makedirs(os.path.join(cfg.root, "boot/efi"), exist_ok=True)
    run(["mount", efi_dev, os.path.join(cfg.root, "boot/efi")])

    return PartitionResult(
        root_device=root_dev,
        boot_device=boot_dev,
        efi_device=efi_dev,
        luks_uuid=luks_uuid,
    )


def _umount(path: str) -> None:
    if not is_mount(path):
        return
    # A previous installer or test harness may have mounted extra filesystems
    # below the target root (for example a btrfs @home subvolume at /home).  A
    # plain umount would fail on those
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

    # Remount the boot filesystems that the partitioner prepared.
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


def _image_inspect_error(image: str, detail: str) -> InstallError:
    """Turn a registry error into an actionable explanation."""
    lowered = detail.lower()
    if any(token in lowered for token in ("403", "denied", "unauthorized", "forbidden")):
        return InstallError(
            f"The registry denied anonymous access to {image}.\n\n"
            "Iceberg images are public and do not require GitHub credentials.\n"
            "This usually means the image tag has not been published yet, or\n"
            "the image name/tag is wrong.  Check it with:\n"
            f"  skopeo inspect --no-creds docker://{image}\n\n"
            f"Registry response:\n{detail}"
        )
    if any(token in lowered for token in ("manifest unknown", "not found", "name unknown")):
        return InstallError(
            f"The image {image} does not exist or the tag is missing.\n"
            f"Check the edition and tag with:\n"
            f"  skopeo inspect --no-creds docker://{image}\n\n"
            f"Registry response:\n{detail}"
        )
    return InstallError(
        f"Could not reach the registry for {image}.\n"
        "Check the network connection and DNS, then retry.\n\n"
        f"Registry response:\n{detail}"
    )


def inspect_image(image: str, verify_key: str = "") -> ImageInfo:
    """Read the manifest digest and layer sizes without downloading layers.

    The result is used to check staging space and to verify the downloaded
    image.  For ghcr.io the lookup proves anonymous access first, so a missing
    package or a wrong tag produces an explanation instead of a bare 403.
    """
    source = _source_ref(image)
    command = ["skopeo", "inspect", "--retry-times", "1"]
    if image.startswith("ghcr.io/"):
        command.append("--no-creds")
    command.extend(
        [
            "--format",
            "{{.Digest}}|{{range .LayersData}}{{.Size}} {{end}}",
            source,
        ]
    )
    log(f"Inspecting {image}")
    try:
        proc = run(command, capture=True)
    except InstallError as exc:
        if image.startswith("ghcr.io/"):
            raise _image_inspect_error(image, str(exc)) from exc
        raise

    digest = ""
    sizes: list[int] = []
    try:
        digest, raw_sizes = (proc.stdout or "").split("|", 1)
        digest = digest.strip()
        sizes = [int(value) for value in raw_sizes.split()]
    except ValueError as exc:
        raise InstallError(
            f"The registry returned an unexpected manifest for {image}."
        ) from exc
    if not digest.startswith("sha256:"):
        raise InstallError(
            f"The registry did not report a manifest digest for {image}; "
            "refusing to install an unverifiable image."
        )

    if verify_key:
        _verify_signature(image, verify_key)

    info = ImageInfo(
        image=image,
        source=source,
        digest=digest,
        compressed_bytes=sum(sizes),
    )
    log(
        f"Image {digest[:19]} requires about "
        f"{info.compressed_bytes / 1024**3:.2f} GiB of staging space"
    )
    return info


def offline_image() -> OfflineImage | None:
    """Return the image bundled in this live ISO, if there is one.

    The payload is a containers/image ``dir:`` tree, so it can be verified and
    installed without a registry.  Metadata next to the directory records the
    edition and the registry reference that future updates should use.
    """
    path = os.environ.get(OFFLINE_IMAGE_ENV) or OFFLINE_IMAGE_DIR
    if not os.path.isdir(path):
        return None

    metadata_path = os.path.join(
        os.path.dirname(path.rstrip("/")),
        os.path.basename(OFFLINE_IMAGE_METADATA),
    )
    try:
        with open(metadata_path, encoding="utf-8") as handle:
            metadata = json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        raise InstallError(
            f"The offline image metadata is missing or unreadable: {exc}"
        ) from exc
    if not isinstance(metadata, dict):
        raise InstallError("The offline image metadata is malformed.")

    desktop = metadata.get("desktop")
    if not desktop:
        raise InstallError("The offline image metadata does not name an edition.")
    desktop = normalize_desktop(desktop, DEFAULT_IMAGES)
    image = str(metadata.get("image") or DEFAULT_IMAGES[desktop])

    manifest_path = os.path.join(path, "manifest.json")
    try:
        with open(manifest_path, "rb") as handle:
            manifest_bytes = handle.read()
    except OSError as exc:
        raise InstallError(
            f"The offline image has no readable manifest: {exc}"
        ) from exc
    try:
        manifest = json.loads(manifest_bytes)
        layers = manifest["layers"]
        sizes = [int(layer["size"]) for layer in layers]
    except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        raise InstallError(
            "The offline image manifest is malformed; the ISO is damaged."
        ) from exc
    if not sizes:
        raise InstallError("The offline image contains no layers.")

    digest = f"sha256:{hashlib.sha256(manifest_bytes).hexdigest()}"
    expected = str(metadata.get("digest") or "")
    if expected and expected != digest:
        raise InstallError(
            "The offline image does not match its metadata.\n\n"
            f"  expected: {expected}\n"
            f"  actual:   {digest}\n\n"
            "The ISO is damaged; do not install from it."
        )

    return OfflineImage(
        path=path,
        desktop=desktop,
        image=image,
        digest=digest,
        compressed_bytes=sum(sizes),
    )


def _verify_signature(image: str, key: str) -> None:
    """Verify a cosign signature before anything is written to disk.

    The signature covers the manifest digest.  The staged image is later
    checked against that same digest, so a verified signature still applies
    to the disk-backed copy.
    """
    if not shutil.which("cosign"):
        raise InstallError(
            "Signature verification was requested, but cosign is not "
            "installed in the live environment."
        )
    ref = image[len("docker://") :] if image.startswith("docker://") else image
    log(f"Verifying the signature on {ref}")
    try:
        run(["cosign", "verify", "--key", key, ref], retries=1, retry_delay=2.0)
    except InstallError as exc:
        raise InstallError(
            f"The signature on {image} could not be verified with {key}.\n\n{exc}"
        ) from exc


def _format_bytes(value: float) -> str:
    """Short human-readable size for the progress line."""
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            if unit == "B":
                return f"{value:.0f} {unit}"
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TiB"


def _tree_bytes(path: str) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return total


def _monitor_download(
    image_dir: str,
    total: int,
    progress: ProgressCallback,
    stop: threading.Event,
) -> None:
    """Report bytes written to the staging directory while skopeo runs.

    The download is the longest part of a staged install.  Reporting only its
    start and end made the progress dialog look frozen, so a disk-size sample
    gives the user a moving meter and a byte counter without touching the
    streaming code.
    """
    started = time.monotonic()
    while not stop.wait(0.5):
        done = _tree_bytes(image_dir)
        fraction = min(1.0, done / total) if total > 0 else 0.0
        elapsed = max(0.001, time.monotonic() - started)
        progress(
            0.08 + 0.30 * fraction,
            f"Downloading: {_format_bytes(done)} / {_format_bytes(total)} "
            f"({_format_bytes(done / elapsed)}/s)",
        )


def stage_image(
    info: ImageInfo,
    staging: "StagingArea",
    progress: ProgressCallback | None = None,
) -> None:
    """Download the image into disk-backed storage and verify every byte.

    ``skopeo copy`` streams one blob at a time and verifies each blob digest
    as it writes.  This function then checks the manifest digest reported by
    the registry and re-hashes every stored blob, so a truncated or corrupted
    download is rejected before the target disk is touched.
    """
    progress = progress or (lambda _value, _message: None)
    os.makedirs(staging.path, mode=0o700, exist_ok=True)
    image_dir = tempfile.mkdtemp(prefix="image-", dir=staging.path)
    staging.image_dir = image_dir
    digestfile = os.path.join(staging.path, ".iceberg-manifest-digest")
    try:
        log(f"Downloading {info.image} to {staging.path}")
        stop = threading.Event()
        monitor = threading.Thread(
            target=_monitor_download,
            args=(image_dir, info.compressed_bytes, progress, stop),
            daemon=True,
        )
        monitor.start()
        try:
            run(
                [
                    "skopeo",
                    "copy",
                    "--retry-times",
                    "3",
                    "--digestfile",
                    digestfile,
                    info.source,
                    f"dir:{image_dir}",
                ],
                retries=1,
                retry_delay=5.0,
            )
        finally:
            stop.set()
            monitor.join(timeout=2)
        with open(digestfile, encoding="utf-8") as handle:
            copied_digest = handle.read().strip()
        if copied_digest != info.digest:
            raise InstallError(
                "The downloaded image does not match the registry manifest.\n\n"
                f"  registry: {info.digest}\n"
                f"  download: {copied_digest or '(missing)'}\n\n"
                "The download may have been truncated or altered.  Nothing "
                "has been written to the installation disk."
            )
        progress(0.38, "Verifying the downloaded image")
        verify_staged_image(image_dir, info.digest)
    except BaseException:
        shutil.rmtree(image_dir, ignore_errors=True)
        staging.image_dir = ""
        try:
            os.unlink(digestfile)
        except OSError:
            pass
        raise


def verify_staged_image(image_dir: str, expected_digest: str) -> None:
    """Verify the manifest and every blob of a ``dir:`` image.

    Hashes are computed with a fixed 1 MiB buffer, so memory use is
    independent of the image size.
    """
    manifest_path = os.path.join(image_dir, "manifest.json")
    try:
        with open(manifest_path, "rb") as handle:
            manifest_digest = hashlib.sha256(handle.read()).hexdigest()
    except OSError as exc:
        raise InstallError(
            f"The image has no readable manifest: {exc}"
        ) from exc
    if f"sha256:{manifest_digest}" != expected_digest:
        raise InstallError(
            "The image manifest failed its checksum.\n\n"
            f"  expected: {expected_digest}\n"
            f"  actual:   sha256:{manifest_digest}"
        )

    buffer = bytearray(1024 * 1024)
    verified = 0
    for name in sorted(os.listdir(image_dir)):
        path = os.path.join(image_dir, name)
        if not os.path.isfile(path) or not re.fullmatch(r"[0-9a-f]{64}", name):
            continue
        digest = hashlib.sha256()
        view = memoryview(buffer)
        try:
            with open(path, "rb") as handle:
                while True:
                    count = handle.readinto(buffer)
                    if not count:
                        break
                    digest.update(view[:count])
        except OSError as exc:
            raise InstallError(
                f"Could not read the image blob {name}: {exc}"
            ) from exc
        if digest.hexdigest() != name:
            raise InstallError(
                "An image layer failed its checksum.\n\n"
                f"  blob:     {name}\n"
                f"  actual:   {digest.hexdigest()}\n\n"
                "The image is corrupted.  Nothing has been written to the "
                "installation disk."
            )
        verified += 1
    if verified == 0:
        raise InstallError(
            "The image contains no layers; refusing to install it."
        )
    log(f"Verified the manifest and {verified} image layers")


def _findmnt_source(path: str) -> str:
    try:
        proc = run(
            ["findmnt", "-n", "-o", "SOURCE", path],
            capture=True,
            check=False,
        )
    except InstallError:
        return ""
    return (proc.stdout or "").strip()


def _parent_disk(path: str) -> str:
    """Return the whole-disk device that contains ``path``.

    ``lsblk -no PKNAME`` is empty for a whole disk and contains the parent
    name for a partition.  Missing devices return their real path unchanged.
    """
    if not path:
        return ""
    try:
        proc = run(
            ["lsblk", "-dno", "PKNAME", path],
            capture=True,
            check=False,
        )
    except InstallError:
        return os.path.realpath(path)
    parent = (proc.stdout or "").strip().splitlines()
    if parent and parent[0]:
        return os.path.realpath(f"/dev/{parent[0]}")
    return os.path.realpath(path)


def live_media_disks() -> set[str]:
    """Disks that back the running live installation medium.

    Formatting one of these would destroy the installer while it runs.  The
    ISO may be mounted as a whole disk, a partition or a loop device, so
    resolve every candidate to its parent disk and also look for the ISO
    label.
    """
    candidates: set[str] = set()
    for mountpoint in ("/run/initramfs/live", "/run/initramfs/squashfs", "/sysroot"):
        source = _findmnt_source(mountpoint)
        if source.startswith("/dev/"):
            candidates.add(source)
    try:
        proc = run(
            ["lsblk", "-rno", "PATH,LABEL"],
            capture=True,
            check=False,
        )
        for line in (proc.stdout or "").splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[1] == "ICEBERG-LIVE":
                candidates.add(parts[0])
    except InstallError:
        pass
    return {_parent_disk(path) for path in candidates if path}


def validate_staging_device(device: str, target_disk: str, required: int) -> str:
    """Validate a disk before formatting it for temporary image storage."""
    device = (device or "").strip()
    if not device.startswith("/dev/"):
        raise InstallError(
            f"The staging device must be a /dev path, not '{device}'."
        )
    if not os.path.exists(device):
        raise InstallError(f"The staging device {device} does not exist.")
    if not stat.S_ISBLK(os.stat(device).st_mode):
        raise InstallError(f"{device} is not a block device.")

    real = os.path.realpath(device)
    try:
        proc = run(["lsblk", "-dno", "TYPE", real], capture=True, check=False)
        kind = (proc.stdout or "").strip()
    except InstallError as exc:
        raise InstallError(f"Cannot inspect {device}: {exc}") from exc
    if kind != "disk":
        raise InstallError(
            f"{device} is a partition, not a whole disk.  Use the whole disk "
            "for temporary image storage."
        )

    if target_disk:
        target = _parent_disk(target_disk)
        if real == target:
            raise InstallError(
                "The staging device and the installation target are the same "
                "disk.  Choose a different disk for temporary storage, or let "
                "the installer download directly to the target."
            )
    if real in live_media_disks():
        raise InstallError(
            f"{device} is the live installation medium.  Refusing to format "
            "the disk the installer is running from."
        )
    if disk_in_use(real):
        raise InstallError(
            f"{device} is mounted or in use.  Unmount it or choose another "
            "staging disk."
        )
    try:
        size = int(
            run(["blockdev", "--getsize64", real], capture=True).stdout.strip()
        )
    except (InstallError, ValueError):
        size = 0
    if size < required:
        raise InstallError(
            f"The staging disk {device} is too small: "
            f"{size / 1024**3:.1f} GiB available, "
            f"{required / 1024**3:.1f} GiB required for this image.\n\n"
            "Use a larger staging disk, or let the installer download "
            "directly to the target disk."
        )
    return real


def _staging_required(info: ImageInfo) -> int:
    return max(STAGING_MIN_BYTES, info.staging_bytes)


def prepare_image_staging(
    cfg: "InstallConfig", info: ImageInfo
) -> StagingArea | None:
    """Select and prepare disk-backed temporary storage for the image.

    Returns ``None`` when no staging storage is configured.  In that case the
    installer streams the image directly into the target after partitioning,
    which still uses bounded memory but cannot verify the blobs before the
    target is touched.
    """
    required = _staging_required(info)
    if cfg.staging_device:
        device = validate_staging_device(cfg.staging_device, cfg.disk, required)
        log(
            f"Formatting {device} as temporary image storage "
            f"({required / 1024**3:.1f} GiB required)"
        )
        # The device is explicitly dedicated to this install; the TUI says so
        # before it is selected.
        run(["wipefs", "-a", device], check=False)
        run(["mkfs.ext4", "-F", "-L", "ICEBERG-STAGING", device])
        os.makedirs(IMAGE_STAGING_MOUNT, mode=0o700, exist_ok=True)
        run(["mount", device, IMAGE_STAGING_MOUNT])
        area = StagingArea(
            path=IMAGE_STAGING_MOUNT, device=device, mounted=True
        )
    elif cfg.staging_dir:
        path = os.path.abspath(cfg.staging_dir)
        if not os.path.isdir(path):
            raise InstallError(f"The staging directory {path} does not exist.")
        source = _findmnt_source(path)
        if source.startswith("/dev/"):
            source_disk = _parent_disk(source)
            if cfg.disk and source_disk == _parent_disk(cfg.disk):
                raise InstallError(
                    "The staging directory is on the installation target disk. "
                    "Partitioning that disk would destroy the downloaded image. "
                    "Choose a directory on a different disk."
                )
            if source_disk in live_media_disks():
                raise InstallError(
                    "The staging directory is on the live installation medium. "
                    "Choose a directory on a different disk."
                )
        area = StagingArea(path=path)
    else:
        log(
            "No staging disk configured; the image will be streamed directly "
            "to the target after partitioning"
        )
        return None

    free = shutil.disk_usage(area.path).free
    if free < required:
        area.cleanup()
        raise InstallError(
            f"Not enough temporary storage on {area.path}: "
            f"{free / 1024**3:.1f} GiB free, "
            f"{required / 1024**3:.1f} GiB required for this image.\n\n"
            "Nothing has been written to the installation disk."
        )
    log(f"Staging area ready: {area.path} ({free / 1024**3:.1f} GiB free)")
    return area


def cleanup_stale_image_staging() -> None:
    """Remove staging storage left behind by an interrupted installer.

    Only the installer's dedicated mount points are touched.  A reboot clears
    them as well, because they live under /run.  A stale /var/tmp bind is
    unmounted first so a restarted installer does not stack mounts on top of
    it.
    """
    source = _findmnt_source("/var/tmp")
    if source and (
        source.startswith(IMAGE_STAGING_MOUNT + "/")
        or STAGING_DIRNAME in source
        or VAR_TMP_BIND_DIRNAME in source
    ):
        try:
            run(["umount", "/var/tmp"], capture=True)
        except InstallError as exc:
            log(f"Warning: could not unmount stale /var/tmp staging: {exc}")

    if is_mount(IMAGE_STAGING_MOUNT):
        try:
            run(["umount", IMAGE_STAGING_MOUNT], capture=True)
        except InstallError as exc:
            log(f"Warning: could not unmount stale staging storage: {exc}")
            return
    try:
        os.rmdir(IMAGE_STAGING_MOUNT)
    except OSError:
        pass


def _bind_var_tmp(path: str) -> str:
    """Bind a disk-backed directory over /var/tmp for one operation."""
    bind = os.path.join(path, VAR_TMP_BIND_DIRNAME)
    os.makedirs(bind, mode=0o700, exist_ok=True)
    run(["mount", "--bind", bind, "/var/tmp"])
    return bind


def _unbind_var_tmp(bind: str) -> None:
    try:
        run(["umount", "/var/tmp"], capture=True)
    except InstallError as exc:
        log(f"Warning: could not restore /var/tmp: {exc}")
    shutil.rmtree(bind, ignore_errors=True)


def _finalize_script(
    cfg: "InstallConfig",
    fstab: list[str],
    root_spec: str,
    btrfs: bool,
    state_dir: str,
    luks_uuid: str | None = None,
) -> str:
    """Generate the shell script that finalizes the installed deployment.

    The script runs on the live host after ``bootc install to-filesystem``.
    It mounts the new deployment through ``bootc install mount``, mutates it
    (users, locale, fstab) and then calls ``bootc install finalize``.
    """
    e = shlex.quote
    locale = cfg.locale
    keyboard_layout = cfg.keyboard_layout or "us"
    keyboard_variant = cfg.keyboard_variant or ""
    timezone = cfg.timezone
    fstab_text = "\n".join(fstab) + "\n"
    fullname = cfg.fullname or cfg.username
    groups = ",".join(cfg.groups) if cfg.groups else "wheel"

    # The account password is hashed on the live system and written to a
    # separate 0600 file in the bind-mounted state directory, never into argv
    # or the generated script.
    script = f"""#!/usr/bin/env bash
set -euo pipefail

ROOT={e(cfg.root)}
MNT=/var/mnt/iceberg-installed
USER={e(cfg.username)}
FULLNAME={e(fullname)}
HOSTNAME={e(cfg.hostname)}
LOCALE={e(locale)}
TZ={e(timezone)}
KBD_LAYOUT={e(keyboard_layout)}
KBD_VARIANT={e(keyboard_variant)}
USER_GROUPS={e(groups)}
FSTAB={e(fstab_text)}
PASSWORD_HASH_FILE={e(os.path.join(state_dir, "password-hash"))}
ROOT_SPEC={e(root_spec)}
BTRFS={1 if btrfs else 0}
BTRFS_OPTIONS={e(BTRFS_OPTIONS)}
LUKS_UUID={e(luks_uuid or "")}
LUKS_NAME={e(cfg.luks_name)}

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

# --- encryption -------------------------------------------------------------
# The image's generic initramfs already contains crypt/cryptsetup/dm-crypt and
# the rd.luks.name kernel argument added by the installer drives the unlock.
# Record the container in crypttab so the system knows how to open it.
if [ -n "$LUKS_UUID" ]; then
    printf '%s UUID=%s none luks,discard\\n' "$LUKS_NAME" "$LUKS_UUID" > "$MNT/etc/crypttab"
    chmod 0600 "$MNT/etc/crypttab"
fi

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
    useradd --root "$MNT" -M -s /bin/bash -c "$FULLNAME" -G "$USER_GROUPS" "$USER"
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

if [ -s "$PASSWORD_HASH_FILE" ]; then
    # usermod writes the pre-hashed field directly, so the deployment's PAM
    # stack cannot reject a password that already passed the live check.
    if ! usermod --root "$MNT" --password "$(cat "$PASSWORD_HASH_FILE")" "$USER"; then
        echo "iceberg-install: could not set the account password in the installed system" >&2
        exit 1
    fi
fi
passwd -R "$MNT" -l root >/dev/null 2>&1 || true

# --- machine identity and final checks --------------------------------------
systemd-machine-id-setup --root="$MNT" >/dev/null 2>&1 || true

# Encryption needs no initramfs rebuild here: the bootc image ships a generic
# initramfs that already contains crypt/cryptsetup/dm-crypt, and bootc mounts
# the deployment's /usr read-only (by design).  The rd.luks.name karg added by
# the installer is what systemd-cryptsetup-generator consumes at boot.

bootc install finalize "$ROOT"
sync
"""
    return script


def _bootc_install_args(
    cfg: "InstallConfig",
    root_mount: Mount,
    boot: Mount | None,
    btrfs: bool,
    *,
    source_imgref: str | None = None,
    root_spec: str | None = None,
    luks_uuid: str | None = None,
) -> list[str]:
    args = [
        "bootc",
        "install",
        "to-filesystem",
        cfg.root,
        "--target-imgref",
        cfg.image,
        "--root-mount-spec",
        root_spec or root_mount.spec,
        "--stateroot",
        "default",
        # The finalize script mounts the deployment, mutates it (users, locale,
        # fstab) and only then calls `bootc install finalize`.  Without this the
        # target is remounted read-only before we can configure it.
        "--skip-finalize",
    ]
    if source_imgref:
        # With --source-imgref bootc does not look in the live podman store.
        # It streams the image straight from the staging directory or registry
        # into the target ostree repository.
        args.extend(["--source-imgref", source_imgref])
    if boot is not None:
        args.extend(["--boot-mount-spec", boot.spec])
    flags = rootflags_for(root_mount, btrfs)
    if flags:
        args.extend(["--karg", f"rootflags={flags}"])
    if luks_uuid:
        # systemd-cryptsetup-generator turns rd.luks.name into a
        # systemd-cryptsetup@... service and makes the mapper device require
        # it, so root=/dev/mapper/iceberg-root waits for the unlock.  Do not
        # also pass rd.luks.uuid: dracut's 70crypt udev rule then tries to
        # start a double-escaped unit name (iceberg\\x2droot) that systemd
        # never created and logs a spurious failure on every encrypted boot.
        args.extend(["--karg", f"rd.luks.name={luks_uuid}={cfg.luks_name}"])
    for karg in cfg.extra_kargs:
        args.extend(["--karg", karg])
    if cfg.skip_fetch_check:
        args.append("--skip-fetch-check")
    if cfg.enforce_signature:
        args.append("--enforce-container-sigpolicy")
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
    # When ``disk`` is set the installer partitions and formats the disk
    # itself.  When it is empty, ``root`` must already be a mounted target
    # (used by external tooling and by the legacy QEMU harness).
    disk: str = ""
    filesystem: str = "btrfs"
    encrypt: bool = False
    luks_passphrase: str = ""
    luks_name: str = ENCRYPTION_NAME
    # Disk-backed temporary storage for the downloaded image.  Exactly one of
    # these may be set; both empty means "stream directly to the target".
    staging_device: str = ""
    staging_dir: str = ""
    # Optional cosign public key and bootc signature-policy enforcement.
    verify_key: str = ""
    enforce_signature: bool = False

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
        filesystem = str(data.get("filesystem") or "btrfs").lower()
        if filesystem not in SUPPORTED_FILESYSTEMS:
            raise InstallError(
                f"Unsupported filesystem '{filesystem}'. "
                f"Choose one of: {', '.join(SUPPORTED_FILESYSTEMS)}."
            )
        disk = str(data.get("disk") or "").strip()
        root = str(data.get("root") or "").strip()
        if not disk and not root:
            raise InstallError("Either 'disk' or a mounted 'root' is required.")
        staging_device = str(data.get("staging_device") or "").strip()
        staging_dir = str(data.get("staging_dir") or "").strip()
        if staging_device and staging_dir:
            raise InstallError(
                "Set either 'staging_device' or 'staging_dir', not both."
            )
        if staging_device and not staging_device.startswith("/dev/"):
            raise InstallError(
                "The staging device must be a whole-disk /dev path."
            )
        if staging_dir and not os.path.isabs(staging_dir):
            raise InstallError("The staging directory must be an absolute path.")
        verify_key = str(data.get("verify_key") or "").strip()
        if verify_key and not os.path.isabs(verify_key):
            raise InstallError("The signature verification key must be a path.")
        encrypt = bool(data.get("encrypt", False))
        luks_passphrase = str(data.get("luks_passphrase") or "")
        if encrypt and len(luks_passphrase) < 8:
            raise InstallError(
                "Disk encryption requires a LUKS passphrase of at least 8 characters."
            )
        return cls(
            root=root,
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
            disk=disk,
            filesystem=filesystem,
            encrypt=encrypt,
            luks_passphrase=luks_passphrase,
            staging_device=staging_device,
            staging_dir=staging_dir,
            verify_key=verify_key,
            enforce_signature=bool(data.get("enforce_signature", False)),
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


def _prepare_staging(root: str) -> str:
    """Move the live session's /var/tmp onto the target disk.

    During the import bootc may create files as large as the container image
    in /var/tmp, and containers/image deliberately stages large blobs there
    rather than in /tmp (see its internal/tmpdir package).  On the live ISO
    /var/tmp is part of the RAM-backed overlay, so importing a desktop image
    can exhaust memory even when the target disk has plenty of room.

    The target has just been formatted and is where the image is going
    anyway.  Bind a directory on it over /var/tmp for the rest of the
    install, then unmount it in :func:`_release_staging`.  The directory is
    also bind-mounted onto itself: bootc refuses a target root that contains
    anything but mount points, and a bind mount makes the directory count as
    a mount point while keeping its data on the target filesystem.
    """
    staging = os.path.join(root, STAGING_DIRNAME)
    os.makedirs(staging, mode=0o700, exist_ok=True)
    try:
        run(["mount", "--bind", staging, staging])
        run(["mount", "--bind", staging, "/var/tmp"])
    except InstallError:
        try:
            run(["umount", staging], capture=True)
        except InstallError:
            pass
        shutil.rmtree(staging, ignore_errors=True)
        raise
    free = shutil.disk_usage(staging).free
    log(f"Staging large image files on the target disk ({free / 1024**3:.1f} GiB free)")
    return staging


def _release_staging(staging: str | None, root: str) -> None:
    """Undo :func:`_prepare_staging`, restoring the live /var/tmp."""
    if not staging:
        return
    for mountpoint in ("/var/tmp", staging):
        try:
            run(["umount", mountpoint], capture=True)
        except InstallError as exc:
            # The live session is about to end, but never fail silently: a
            # stuck mount would be surprising for anyone who retries.
            log(f"Warning: could not unmount {mountpoint}: {exc}")
    if not os.path.lexists(staging):
        # The install container may have removed it already.
        return
    try:
        os.rmdir(staging)
        return
    except FileNotFoundError:
        return
    except OSError as exc:
        # bootc finalize remounts the target read-only, so removing the
        # directory can fail with EROFS.  Reopen the filesystem briefly.
        log(f"Staging directory still present ({exc}); remounting the target")
    try:
        run(["mount", "-o", "remount,rw", root], capture=True)
        shutil.rmtree(staging)
        run(["mount", "-o", "remount,ro", root], capture=True)
    except (InstallError, OSError) as exc:
        log(
            "Warning: could not remove the install staging directory "
            f"{staging}: {exc}"
        )


def validate_account_password(username: str, password: str) -> None:
    """Apply the target's password policy before touching the disk.

    The account is created inside the installed image, where PAM runs
    libpwquality.  Rejecting a weak password there would happen after the
    multi-gigabyte download and after the target had been formatted.  Run the
    same check on the live system first; ``pwscore`` is part of the live image
    and reads the candidate password from standard input.
    """
    if len(password) < 8:
        raise InstallError("The password must be at least 8 characters long.")
    pwscore = shutil.which("pwscore") or "/usr/sbin/pwscore"
    if not os.path.exists(pwscore):
        return
    proc = subprocess.run(
        [pwscore, username],
        input=password + "\n",
        text=True,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        raise InstallError(
            "The system rejected the account password. Choose a stronger one "
            "(8 characters or more, not containing the user name).\n"
            + (detail or "")
        )


def _hash_account_password(password: str) -> str:
    """Hash the account password for the installed system's shadow file.

    The target deployment runs ``chpasswd`` inside an ostree-managed ``/etc``;
    its PAM stack may refuse a password change (``pam_chauthtok() failed``)
    even for a valid password.  Hash the password on the live system instead
    and write the resulting field with ``usermod --password``, which does not
    go through PAM.  The password policy has already been enforced by
    :func:`validate_account_password`.
    """
    openssl = shutil.which("openssl") or "/usr/sbin/openssl"
    if not os.path.exists(openssl):
        raise InstallError("openssl is required to set the account password.")
    proc = subprocess.run(
        [openssl, "passwd", "-6", "-stdin"],
        input=password + "\n",
        text=True,
        capture_output=True,
        check=False,
    )
    digest = proc.stdout.strip()
    if proc.returncode != 0 or not digest.startswith("$6$"):
        detail = (proc.stderr or proc.stdout).strip()
        raise InstallError(
            "Could not hash the account password."
            + (f"\n{detail}" if detail else "")
        )
    return digest


def install(
    cfg: InstallConfig,
    *,
    progress: ProgressCallback | None = None,
) -> None:
    """Perform a complete installation.  Raises InstallError on any failure."""
    progress = progress or (lambda _value, _message: None)
    progress(0.02, "Preparing the installation")

    _check_platform(cfg)
    if not cfg.username:
        raise InstallError("A user account is required.")
    if not cfg.password:
        raise InstallError("A password is required for the user account.")
    validate_account_password(cfg.username, cfg.password)
    # Hash early: a hashing failure must not happen after the target disk has
    # already been partitioned.
    password_hash = _hash_account_password(cfg.password)
    if not cfg.disk and not cfg.root:
        raise InstallError("No installation disk or mounted target was provided.")
    if cfg.encrypt and len(cfg.luks_passphrase) < 8:
        raise InstallError(
            "Disk encryption requires a LUKS passphrase of at least 8 characters."
        )

    # Validate the disk before downloading anything.  A network failure in
    # staged mode must leave the target exactly as it was.
    if cfg.disk:
        validate_install_disk(cfg.disk)
        if not cfg.root:
            cfg.root = DEFAULT_TARGET

    log(f"Installing {cfg.desktop} from {cfg.image}")
    cleanup_stale_image_staging()

    lock = _acquire_install_lock()
    image_area: StagingArea | None = None
    try:
        offline = offline_image()
        if offline is not None:
            # An offline ISO holds one edition.  Installing a different one
            # would write the bundled image while labelling it as another
            # edition, so refuse instead of silently substituting it.
            if offline.desktop != cfg.desktop:
                raise InstallError(
                    f"This offline ISO contains the {offline.desktop} edition, "
                    f"but the configuration requests {cfg.desktop}.\n\n"
                    "Choose the bundled edition, or use the online ISO to "
                    "install a different one."
                )
            if cfg.verify_key:
                raise InstallError(
                    "Cosign verification requires the registry, so it cannot "
                    "be used with an offline image."
                )
            # The image is read-only media and is verified below before the
            # target is partitioned.  No staging disk or download is needed.
            # The target reference comes from the ISO metadata even if the
            # configuration names something else: it is only metadata for
            # future updates, and bootc must not try to fetch it during an
            # offline install.
            if cfg.image != offline.image:
                log(
                    f"Bundled image target reference is {offline.image} "
                    f"(configuration named {cfg.image})"
                )
                cfg.image = offline.image
            info = ImageInfo(
                image=cfg.image,
                source=f"dir:{offline.path}",
                digest=offline.digest,
                compressed_bytes=offline.compressed_bytes,
            )
            log(f"Using the bundled {offline.desktop} image at {offline.path}")
            progress(0.08, "Verifying the bundled installation image")
            verify_staged_image(offline.path, offline.digest)
            progress(0.40, "Bundled image verified")
            source_ref = info.source
            cfg.skip_fetch_check = True
        else:
            # Metadata only: digest and compressed layer sizes.  This is a few
            # kilobytes and lets us reject an image that cannot fit in staging
            # before writing anything.
            info = inspect_image(cfg.image, cfg.verify_key)
            progress(0.08, "Image inspected; preparing temporary storage")

            image_area = prepare_image_staging(cfg, info)
            if image_area is not None:
                # containers/image stages blobs in /var/tmp.  Point that at
                # the staging disk while downloading, so even the per-blob
                # scratch is disk-backed.
                bind = _bind_var_tmp(image_area.path)
                try:
                    stage_image(info, image_area, progress)
                finally:
                    _unbind_var_tmp(bind)
                source_ref = f"dir:{image_area.image_dir}"
            else:
                source_ref = info.source
            progress(0.40, "Image downloaded and verified")

        partitions: PartitionResult | None = None
        if cfg.disk:
            partitions = partition_disk(cfg)
            log(f"Target disk {cfg.disk} prepared")

        root_mount, boot, efi, btrfs, fstab = prepare_layout(cfg.root)
        _check_disk_space(cfg.root)
        # Re-check after the Btrfs @root subvolume is mounted: an existing
        # installation can hide inside a subvolume that was not visible at the
        # top level.
        _check_target_empty(cfg.root)
        if btrfs:
            log("Btrfs layout prepared: @root @home @log @cache @snapshots")
        else:
            log(f"Using {root_mount.fstype} on {root_mount.spec}")
        progress(0.50, "Target disk prepared")

        luks_uuid = partitions.luks_uuid if partitions else None
        # The initramfs unlocks the container first, so root= points at the
        # mapper device rather than at the encrypted partition.
        root_spec = root_mount.spec
        if luks_uuid:
            root_spec = f"/dev/mapper/{cfg.luks_name}"
            log(f"LUKS2 enabled on {cfg.disk} (mapper {root_spec})")

        state_dir = tempfile.mkdtemp(prefix="iceberg-install-state-")
        target_staging: str | None = None
        try:
            os.chmod(state_dir, 0o700)
            script = _finalize_script(
                cfg, fstab, root_spec, btrfs, state_dir, luks_uuid
            )
            script_path = os.path.join(state_dir, "finalize.sh")
            with open(script_path, "w", encoding="utf-8") as handle:
                handle.write(script)
            os.chmod(script_path, 0o700)
            if password_hash:
                hash_path = os.path.join(state_dir, "password-hash")
                fd = os.open(
                    hash_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600
                )
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(password_hash + "\n")

            bootc_args = _bootc_install_args(
                cfg,
                root_mount,
                boot,
                btrfs,
                source_imgref=source_ref,
                root_spec=root_spec,
                luks_uuid=luks_uuid,
            )
            # bootc pulls from the staging directory (or the registry in
            # direct mode) straight into the target ostree repository.  It
            # never copies the whole image through the live podman store.
            target_staging = _prepare_staging(cfg.root)
            progress(
                0.55,
                "Installing the system image"
                if image_area is not None
                else "Downloading and installing the system image",
            )
            try:
                run(bootc_args)
                run(["bash", script_path])
            except InstallError as exc:
                if "no space left" in str(exc).lower():
                    raise InstallError(
                        "The installation ran out of space while importing the "
                        "image.\n\n"
                        "The target needs room for the image, the temporary "
                        "import files and the deployment.  Use a larger target "
                        "disk (40 GiB or more for a desktop edition), or a "
                        "larger staging disk.\n\n"
                        f"{exc}"
                    ) from exc
                raise
            _rename_efi_boot_entry(cfg)
            progress(0.95, "Finishing the installation")
        finally:
            _release_staging(target_staging, cfg.root)
            shutil.rmtree(state_dir, ignore_errors=True)
    finally:
        if image_area is not None:
            image_area.cleanup()
        lock.close()

    progress(1.0, "Installation complete")
    log("Installation complete.")
    _log_peak_memory()


def _log_peak_memory() -> None:
    """Report peak RSS once, without depending on external samplers.

    Linux reports ru_maxrss in KiB.  RUSAGE_CHILDREN is the largest single
    waited-for child (skopeo or bootc), not the sum, which is exactly what
    matters for the memory bound.
    """
    import resource

    self_peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    child_peak = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss / 1024
    log(
        f"ICEBERG-MEM: installer peak RSS {self_peak:.1f} MiB; "
        f"largest child peak RSS {child_peak:.1f} MiB"
    )


def _acquire_install_lock():
    """Refuse to run two installers against the same staging mount."""
    import fcntl

    os.makedirs(os.path.dirname(INSTALL_LOCK_PATH), mode=0o755, exist_ok=True)
    handle = open(INSTALL_LOCK_PATH, "w", encoding="utf-8")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        handle.close()
        raise InstallError(
            "Another Iceberg installation is already running."
        ) from exc
    return handle


def _efi_boot_entries(listing: str, partuuid: str) -> list[tuple[str, str, str]]:
    """Return (bootnum, label, loader) for entries pointing at ``partuuid``."""
    entries: list[tuple[str, str, str]] = []
    for line in listing.splitlines():
        if partuuid.lower() not in line.lower():
            continue
        match = re.match(r"Boot([0-9A-Fa-f]{4})\*?\s+(.*?)\t(.*)$", line)
        if not match:
            continue
        bootnum, label, device_path = match.groups()
        loader = re.search(r"(\\EFI\\[^\s]*)$", device_path, re.IGNORECASE)
        if loader:
            entries.append((bootnum, label.strip(), loader.group(1)))
    return entries


def _rename_efi_boot_entry(cfg: "InstallConfig") -> None:
    """Give the firmware boot entry the Iceberg name.

    bootc/bootupd creates the UEFI entry with the label ``Fedora`` even when
    the image is branded differently.  ``efibootmgr`` cannot change the label
    of an existing entry (its ``-L`` option only applies to ``-c``/``-B`` and
    is silently ignored with ``-b``), so create an identical entry named
    ``Iceberg Linux`` first and only then delete the Fedora one.  If the
    firmware drops the new entry, the old one is left in place so the machine
    stays bootable.  This runs on the live system, which has efivarfs mounted.
    """
    if not cfg.disk or shutil.which("efibootmgr") is None:
        return
    if not os.path.isdir("/sys/firmware/efi/efivars"):
        return

    esp = partition_path(cfg.disk, 1)
    try:
        partuuid = run(
            ["blkid", "-s", "PARTUUID", "-o", "value", esp], capture=True
        ).stdout.strip()
    except InstallError:
        log(f"warning: could not read the PARTUUID of {esp}; UEFI entry not renamed")
        return
    if not partuuid:
        log(f"warning: {esp} has no PARTUUID; UEFI entry not renamed")
        return

    try:
        listing = run(["efibootmgr", "-v"], capture=True).stdout
    except InstallError as exc:
        log(f"warning: could not list UEFI boot entries: {exc}")
        return

    entries = _efi_boot_entries(listing, partuuid)
    if not entries:
        log(f"warning: no UEFI boot entry points at {esp}; label not changed")
        return

    if not any(label == "Iceberg Linux" for _, label, _ in entries):
        # Prefer a Fedora entry as the template; fall back to the first entry
        # for this ESP if the label was already changed by something else.
        source_num, _, loader = next(
            ((n, l, p) for n, l, p in entries if l == "Fedora"), entries[0]
        )
        try:
            run(
                [
                    "efibootmgr",
                    "-c",
                    "-d",
                    cfg.disk,
                    "-p",
                    "1",
                    "-L",
                    "Iceberg Linux",
                    "-l",
                    loader,
                ]
            )
        except InstallError as exc:
            log(
                f"warning: could not create an Iceberg Linux boot entry for "
                f"Boot{source_num}: {exc}"
            )
            return

        try:
            after = run(["efibootmgr", "-v"], capture=True).stdout
        except InstallError as exc:
            after = ""
            log(f"warning: could not re-read UEFI boot entries: {exc}")
        if not any(
            label == "Iceberg Linux"
            for _, label, _ in _efi_boot_entries(after, partuuid)
        ):
            log(
                "warning: the firmware did not keep the Iceberg Linux boot "
                "entry; keeping the existing entry so the system stays bootable"
            )
            return

    for bootnum, label, _ in entries:
        if label != "Fedora":
            continue
        try:
            run(["efibootmgr", "-b", bootnum, "-B"])
        except InstallError as exc:
            log(f"warning: could not remove UEFI entry Boot{bootnum}: {exc}")
        else:
            log(f"UEFI boot entry Boot{bootnum} replaced with Iceberg Linux")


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
        if args.dry_run:
            if cfg.disk:
                validate_install_disk(cfg.disk)
            elif cfg.root:
                _check_disk_space(cfg.root)
            log("Configuration is valid.")
            return 0
        install(
            cfg,
            progress=lambda value, message: log(
                f"progress {value * 100:.0f}% {message}"
            ),
        )
    except (OSError, json.JSONDecodeError) as exc:
        print(f"iceberg-install: {exc}", file=sys.stderr)
        return 1
    except InstallError as exc:
        print(f"iceberg-install: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main_cli())
