#!/usr/bin/env bash
# GNOME desktop finalisation.  Runs as root inside the image.
set -euo pipefail

test "$1" = "gnome"

# GDM is the only display manager in this image.
systemctl enable gdm.service
systemctl set-default graphical.target
systemctl disable sddm.service 2>/dev/null || true

# Compile the dconf defaults shipped in rootfs-gnome/.
dconf update

# GNOME Software should use the system Flatpak installation and the Flathub
# remote that is declared in /etc/flatpak/remotes.d.
install -d -m 0755 /etc/dconf/db/local.d
cat > /etc/dconf/db/local.d/01-iceberg-software <<'EOF'
[org/gnome/software]
download-updates=false
download-updates-notify=true
EOF
dconf update

# Keep the GNOME session on the distro wallpaper even for new users.
cat > /etc/dconf/db/local.d/02-iceberg-session <<'EOF'
[org/gnome/desktop/interface]
color-scheme='prefer-dark'
clock-format='24h'

[org/gnome/desktop/background]
picture-uri='file:///usr/share/backgrounds/iceberg/iceberg.png'
picture-uri-dark='file:///usr/share/backgrounds/iceberg/iceberg.png'
picture-options='zoom'
primary-color='#1f1f2e'

[org/gnome/desktop/screensaver]
picture-uri='file:///usr/share/backgrounds/iceberg/iceberg.png'
EOF
dconf update

test -f /usr/share/backgrounds/iceberg/iceberg.png
test -x /usr/bin/gnome-shell
test -x /usr/sbin/gdm || test -x /usr/bin/gdm
