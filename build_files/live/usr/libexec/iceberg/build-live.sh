#!/usr/bin/env bash
# Configure the Iceberg live installer image.  Runs as root at image build time.
set -euo pipefail

# --- live user --------------------------------------------------------------
if ! id liveuser >/dev/null 2>&1; then
    useradd -m -c "Iceberg Live User" -s /bin/bash liveuser
fi
passwd -d liveuser >/dev/null
usermod -aG wheel,video,audio,input,render liveuser 2>/dev/null || true

install -d -m 0755 /etc/sudoers.d
printf 'liveuser ALL=(ALL) NOPASSWD: ALL\n' > /etc/sudoers.d/10-liveuser
chmod 0440 /etc/sudoers.d/10-liveuser

# --- session ----------------------------------------------------------------
# SDDM autologins into LXQt.  Calamares starts from the LXQt autostart file,
# not from a system service, so it inherits the live user's session.
install -d -m 0755 /etc/sddm.conf.d
cat > /etc/sddm.conf.d/10-iceberg-live.conf <<'EOF'
[Autologin]
User=liveuser
Session=lxqt
Relogin=false

[General]
HaltCommand=/usr/bin/systemctl poweroff
RebootCommand=/usr/bin/systemctl reboot
Numlock=on
EOF

install -d -m 0700 -o liveuser -g liveuser /home/liveuser/.config/autostart
cat > /home/liveuser/.config/autostart/iceberg-installer.desktop <<'EOF'
[Desktop Entry]
Type=Application
Name=Install Iceberg
Comment=Install Iceberg Linux on this computer
Exec=sh -c '[ -e /run/iceberg-autotest ] || sudo -E calamares -d'
Icon=iceberg-logo
Terminal=false
X-GNOME-Autostart-enabled=true
X-LXQt-Need-Tray=false
EOF
chown -R liveuser:liveuser /home/liveuser

cat > /usr/share/applications/iceberg-installer.desktop <<'EOF'
[Desktop Entry]
Type=Application
Name=Install Iceberg
Comment=Install Iceberg Linux on this computer
Exec=sudo -E calamares -d
Icon=iceberg-logo
Terminal=false
Categories=System;
EOF

# A visible launcher on the live desktop.
install -d -m 0755 /home/liveuser/Desktop
cp /usr/share/applications/iceberg-installer.desktop /home/liveuser/Desktop/
chown -R liveuser:liveuser /home/liveuser/Desktop

# --- live identity ----------------------------------------------------------
cat > /etc/motd.d/20-iceberg-live <<'EOF'
Iceberg Linux live installer

The installer starts automatically.  If it is closed, open "Install Iceberg"
from the application menu or run `sudo calamares`.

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
systemctl enable sddm.service NetworkManager.service
# The unit is harmless on a normal live boot: it exits immediately when the
# ICEBERG-AUTOTEST seed volume is absent.
systemctl enable iceberg-autotest.service
systemctl set-default graphical.target

# LXQt defaults for the live session (the installed LXQt variant applies the
# same settings through build_files/desktop/lxqt.sh).
install -d -m 0755 /etc/xdg/lxqt /etc/xdg/pcmanfm-qt/lxqt
cat > /etc/xdg/lxqt/lxqt.conf <<'EOF'
[General]
icon_theme=breeze
style=Fusion
theme=light

[Palette]
window_color=#f5f7fa
base_color=#ffffff
text_color=#1f1f2e
window_text_color=#1f1f2e
highlight_color=#2b7fb8
highlighted_text_color=#ffffff
EOF
cat > /etc/xdg/pcmanfm-qt/lxqt/settings.conf <<'EOF'
[System]
DefaultView=browser

[Desktop]
Wallpaper=file:///usr/share/backgrounds/iceberg/iceberg.png
WallpaperMode=zoom
ShowHidden=false
EOF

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
test -x /usr/bin/calamares
test -x /usr/bin/iceberg-install
test -x /usr/bin/podman
test -f /etc/calamares/settings.conf
test -s "/usr/lib/modules/${kver}/vmlinuz"
test -s "/usr/lib/modules/${kver}/initramfs.img"
