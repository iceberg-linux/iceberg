#!/usr/bin/env bash
# Shared image configuration.  Runs as root inside the container build.
set -euo pipefail

VERSION="${VERSION:-45}"
BUILD_ID="${BUILD_ID:-rolling}"
REVISION="${REVISION:-unknown}"

# --- identity ---------------------------------------------------------------
# os-release is versioned in rootfs/ and stamped at build time.  Keep
# /etc/os-release as the standard symlink so every tool sees one source.
sed -i \
  -e "s|@VERSION@|${VERSION}|g" \
  -e "s|@BUILD_ID@|${BUILD_ID}|g" \
  -e "s|@REVISION@|${REVISION}|g" \
  /usr/lib/os-release
ln -sfn ../usr/lib/os-release /etc/os-release

# A stable, human-readable build identity is useful for support and rollback.
cat > /etc/iceberg-release <<EOF
ICEBERG_VERSION="${VERSION}"
ICEBERG_BUILD_ID="${BUILD_ID}"
ICEBERG_REVISION="${REVISION}"
ICEBERG_FEDORA_RELEASE="45"
EOF
chmod 0644 /etc/iceberg-release

# --- services ---------------------------------------------------------------
# Enable only services that are useful on every Iceberg system.  Desktop
# display managers are enabled by the per-desktop scripts instead.
systemctl enable \
  chronyd.service \
  bluetooth.service \
  tlp.service \
  NetworkManager.service \
  firewalld.service \
  cups.socket \
  avahi-daemon.socket \
  fstrim.timer \
  qemu-guest-agent.service

# TLP owns power management on Iceberg; do not run a second policy daemon.
systemctl mask power-profiles-daemon.service

# SSH is available but closed by default.  Users opt in with
# `systemctl enable --now sshd`.
systemctl disable sshd.service 2>/dev/null || true

# zram-generator creates zram0 automatically from /etc/systemd/zram-generator.conf.

# --- permissions and directories -------------------------------------------
# /root and /home are symlinks into /var on bootc images; their targets are
# created by tmpfiles at boot, so do not chmod through the symlinks here.

# A btrfs @snapshots subvolume is mounted here at boot.  With composefs the
# logical root is read-only, so the mount point must exist in the image.
install -d -m 0755 /.snapshots

# Build logs are not useful in the shipped image and make builds less
# reproducible.  Package caches are cleaned by each RUN step.
rm -f /var/log/dnf*.log /var/log/hawkey.log /var/log/yum.log

# --- flatpak ----------------------------------------------------------------
# The Flathub remote descriptor is shipped by rootfs/; flatpak installs system
# remotes from /etc/flatpak/remotes.d on startup.  Nothing runs in the
# background and no network access is needed at boot.
if command -v flatpak >/dev/null 2>&1; then
  flatpak --version >/dev/null
fi

# --- final sanity -----------------------------------------------------------
test -s /usr/lib/os-release
test -L /etc/os-release
test -x /usr/bin/bootc
