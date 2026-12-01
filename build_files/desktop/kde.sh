#!/usr/bin/env bash
# KDE Plasma desktop finalisation.  Runs as root inside the image.
set -euo pipefail

test "$1" = "kde"

systemctl enable sddm.service
systemctl set-default graphical.target
systemctl disable gdm.service 2>/dev/null || true

install -d -m 0755 /etc/sddm.conf.d
cat > /etc/sddm.conf.d/10-iceberg.conf <<'EOF'
[General]
HaltCommand=/usr/bin/systemctl poweroff
RebootCommand=/usr/bin/systemctl reboot
Numlock=on

[Theme]
Current=breeze
EOF

# Plasma's default look-and-feel points at the Iceberg wallpaper.  This file is
# owned by plasma-workspace, but the image layer is applied after the package,
# so the distro default wins for new users.
wallpaper=/usr/share/backgrounds/iceberg/iceberg.png
if [ -f /usr/share/plasma/look-and-feel/org.kde.breeze.desktop/contents/defaults ]; then
  sed -i "s|^Image=.*|Image=${wallpaper}|" \
    /usr/share/plasma/look-and-feel/org.kde.breeze.desktop/contents/defaults
fi

# A small, deterministic set of system-wide defaults for new users.
install -d -m 0755 /etc/xdg
cat > /etc/xdg/kdeglobals <<'EOF'
[General]
ColorScheme=BreezeDark
Name=Breeze Dark

[KDE]
SingleClick=false
EOF

test -x /usr/bin/plasmashell
test -x /usr/bin/sddm
