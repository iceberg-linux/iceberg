#!/usr/bin/env bash
# Configure the Iceberg live installer image.  Runs as root at image build time.
set -euo pipefail

# --- live user --------------------------------------------------------------
# The installer itself runs as root from systemd.  The live user exists so a
# technician can open a shell on another VT for recovery and testing.
#
# /root and /home are symlinks into /var on bootc.  systemd-tmpfiles normally
# creates the targets at boot, but dracut's base module installs /root while
# this image is built, so the target must already exist here or the live
# initramfs build fails with "installing '/root' to '/root'".  The mailbox
# directory likewise avoids a useradd warning.
install -d -m 0700 /var/roothome
install -d -m 0775 /var/spool/mail
if ! id liveuser >/dev/null 2>&1; then
    useradd -m -c "Iceberg Live User" -s /bin/bash liveuser
fi
passwd -d liveuser >/dev/null
usermod -aG wheel,video,audio,input,render liveuser 2>/dev/null || true

install -d -m 0755 /etc/sudoers.d
printf 'liveuser ALL=(ALL) NOPASSWD: ALL\n' > /etc/sudoers.d/10-liveuser
chmod 0440 /etc/sudoers.d/10-liveuser

# --- identity ---------------------------------------------------------------
cat > /etc/motd.d/20-iceberg-live <<'EOF'
Iceberg Linux live installer

The text installer starts automatically on this console.  If it is closed,
log in on another VT and run `sudo iceberg-tui`.

The live session is not persistent.  Nothing is written to your disks until
you confirm the installation.
EOF

# Do not run first-boot prompts in the live session.
systemctl mask systemd-firstboot.service
# The live root is a dmsquash overlay, not an ostree/composefs deployment.
# Keep the bootc/ostree boot units from trying to prepare, remount or finalize
# it; the installer runs bootc against the target, never against the live root.
systemctl mask \
    ostree-prepare-root.service \
    ostree-remount.service \
    ostree-finalize-staged.service \
    bootc-root-setup.service \
    bootc-finalize-staged.service \
    bootc-fetch-apply-updates.service \
    bootc-fetch-apply-updates.timer \
    rpm-ostreed-automatic.service \
    rpm-ostreed-automatic.timer \
    bootloader-update.service 2>/dev/null || true

# Console-first live environment: the installer owns tty1, NetworkManager
# brings up the network, and the automated test unit runs only when the QEMU
# harness attached its seed volume.
systemctl enable NetworkManager.service
# finalize.sh masks kmscon on every variant.  Mask it again here in case the
# live package install re-enables the tty1 unit: it must not take over tty1
# and hide the installer.
systemctl mask kmsconvt@tty1.service 2>/dev/null || true
systemctl disable kmsconvt@tty1.service 2>/dev/null || true
systemctl enable iceberg-autotest.service
systemctl enable iceberg-tui-check.service
systemctl enable iceberg-installer.service
systemctl set-default multi-user.target

# --- live initramfs ---------------------------------------------------------
# The live environment must not try to mount a composefs/bootc root.
install -d -m 0755 /etc/dracut.conf.d
cat > /etc/dracut.conf.d/90-iceberg-live.conf <<'EOF'
# Live ISO initramfs: squashfs root with a writable overlay.
add_dracutmodules+=" dmsquash-live livenet network "
omit_dracutmodules+=" bootc "
compress="zstd"
EOF

kver="$(ls /usr/lib/modules | sort -V | tail -n1)"
if [ -z "${kver}" ]; then
    echo "build-live: no kernel module directory found" >&2
    exit 1
fi
test -f "/usr/lib/modules/${kver}/vmlinuz"

dracut --force --no-hostonly \
    --add "dmsquash-live livenet network" \
    "/usr/lib/modules/${kver}/initramfs.img" "${kver}"
test -s "/usr/lib/modules/${kver}/initramfs.img"

# --- image-builder / bootc-image-builder ISO contract -----------------------
install -d -m 0755 /usr/lib/image-builder/bootc /usr/lib/bootc-image-builder
for dir in /usr/lib/image-builder/bootc /usr/lib/bootc-image-builder; do
    cat > "${dir}/iso.yaml" <<'EOF'
label: "ICEBERG-LIVE"
kernel_args:
  - "rd.live.image"
  - "quiet"
  - "console=tty0"
grub2:
  timeout: 10
  entries:
    - name: "Iceberg Linux Live"
      linux: "${kernelpath} ${root} rd.live.image quiet console=tty0"
      initrd: "${initrdpath}"
EOF
done

# --- checks -----------------------------------------------------------------
test -x /usr/bin/dialog
test -x /usr/bin/iceberg-tui
test -x /usr/bin/iceberg-install
test -x /usr/libexec/iceberg/live-installer
test -f /usr/libexec/iceberg/iceberg_install.py
test -f /usr/libexec/iceberg/iceberg_tui.py
test -x /usr/bin/podman
test -s "/usr/lib/modules/${kver}/vmlinuz"
test -s "/usr/lib/modules/${kver}/initramfs.img"
