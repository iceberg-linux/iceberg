#!/usr/bin/env bash
# Try the Iceberg text installer from a stock Fedora system (a VM is fine).
#
# This is a development shortcut, not the supported installation path.  The
# supported path is the Iceberg live ISO, which already contains bootc, skopeo,
# dialog and both installer entry points.
#
# WARNING: the installer can erase the disk you select.  Use a VM.
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"

sudo dnf install -y dialog skopeo bootc parted btrfs-progs e2fsprogs \
    xfsprogs dosfstools cryptsetup openssl

sudo install -d -m 0755 /usr/libexec/iceberg
sudo install -m 0755 "$here/iceberg_install.py" /usr/libexec/iceberg/iceberg_install.py
sudo install -m 0755 "$here/iceberg_tui.py" /usr/libexec/iceberg/iceberg_tui.py
sudo install -m 0755 "$here/iceberg-install" /usr/bin/iceberg-install
sudo install -m 0755 "$here/iceberg-tui" /usr/bin/iceberg-tui

echo "Starting the Iceberg text installer.  Select a scratch disk in a VM."
exec sudo -E /usr/bin/iceberg-tui
