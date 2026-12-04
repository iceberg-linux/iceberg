#!/usr/bin/env bash
# Final image cleanup.  Runs as root at the very end of every variant.
#
# bootc treats /var as persistent state that is NOT part of the immutable
# image: anything left here is copied into the deployment and can shadow
# runtime-generated data.  Build-time package caches, logs and counters must
# therefore be removed before the image is committed.  /run is a tmpfs at
# boot, so its build residue is harmless but still cleaned for reproducibility.
set -euo pipefail

# Runtime-only state.
rm -rf /run/* 2>/dev/null || true
rm -rf /tmp/* 2>/dev/null || true

# Package-manager and authentication build artefacts.
rm -f /var/log/*.log /var/log/*.log.* 2>/dev/null || true
rm -f /var/log/dnf*.log /var/log/hawkey.log /var/log/yum.log 2>/dev/null || true
rm -f /var/lib/dnf/repos/*/countme 2>/dev/null || true
rm -f /var/lib/authselect/checksum 2>/dev/null || true

# Regenerable caches (fontconfig, libX11 compose, dnf, swcatalog, ...).
rm -rf /var/cache/* 2>/dev/null || true

# Empty transient directories that tmpfiles.d recreates at boot.
rm -rf /var/tmp/* 2>/dev/null || true

# The Fedora base ships kmscon, which replaces agetty on tty1 with a userspace
# console.  It owns the virtual terminal and hides the kernel VT, so the
# dialog installer cannot draw on tty1 and boot messages disappear.  Keep the
# package (other packages depend on it) but mask its tty1 unit and use the
# standard getty instead.  This runs for every variant, including the live
# image.
systemctl mask kmsconvt@tty1.service 2>/dev/null || true
systemctl disable kmsconvt@tty1.service 2>/dev/null || true
systemctl enable getty@tty1.service
