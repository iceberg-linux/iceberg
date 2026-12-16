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

# --- automatic updates and usage reporting ---------------------------------
# Fedora's bootc base enables a timer that runs `bootc upgrade --apply`.  That
# can install an update and reboot the machine without the user asking for it,
# which contradicts docs/updates.md and is dangerous on a workstation.  Mask
# both the timer and its one-shot service so updates only happen through
# `iceberg-update` or a timer the administrator creates.
#
# The rpm-ostree countme timer reports usage data to Fedora.  docs/privacy.md
# promises that Iceberg does not ship an enabled usage-reporting service, so
# mask it as well.
mask_if_present() {
    unit="$1"
    if [ ! -e "/usr/lib/systemd/system/${unit}" ] \
        && [ ! -e "/etc/systemd/system/${unit}" ] \
        && [ ! -L "/etc/systemd/system/${unit}" ]; then
        return 0
    fi
    # Disable first so a stale *.wants link cannot survive in the image, then
    # mask so a package preset cannot silently re-enable it on a later boot.
    systemctl disable "$unit" >/dev/null 2>&1 || true
    systemctl mask "$unit" >/dev/null 2>&1 || true
    state="$(systemctl is-enabled "$unit" 2>/dev/null || true)"
    if [ "$state" != "masked" ]; then
        echo "finalize: ${unit} is ${state:-not masked}, expected masked" >&2
        exit 1
    fi
}

mask_if_present bootc-fetch-apply-updates.timer
mask_if_present bootc-fetch-apply-updates.service
mask_if_present rpm-ostree-countme.timer
mask_if_present rpm-ostree-countme.service

# The base image's tmpfiles rule creates /usr/local/sbin at boot, but /usr is
# read-only on the deployed system.  Pre-create it so every boot does not log
# a failed tmpfiles job.
install -d -m 0755 /usr/local/sbin
