#!/usr/bin/env bash
# Try the installer from a stock Fedora Workstation live session (a VM is fine).
#
# This is a development shortcut, not the supported installation path.  The
# supported path is the Iceberg live ISO, which already contains Calamares,
# podman and the installer modules.
#
# WARNING: the installer can erase the disk you select.  Use a VM.
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"

sudo dnf install -y calamares calamares-libs podman btrfs-progs

sudo install -d -m 0755 /etc/calamares
sudo cp -r "$here/calamares/." /etc/calamares/
sudo install -D -m 0755 "$here/iceberg_install.py" \
    /etc/calamares/modules/iceberg-install/iceberg_install.py
sudo install -D -m 0755 "$here/iceberg_install.py" /usr/libexec/iceberg/iceberg_install.py
sudo install -D -m 0755 "$here/iceberg-install" /usr/bin/iceberg-install

echo "Starting Calamares.  Select a scratch disk in a VM."
exec sudo -E calamares -d
