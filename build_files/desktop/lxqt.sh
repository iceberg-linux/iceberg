#!/usr/bin/env bash
# LXQt desktop finalisation.  Runs as root inside the image.
set -euo pipefail

test "$1" = "lxqt"

systemctl enable sddm.service
systemctl set-default graphical.target
systemctl disable gdm.service 2>/dev/null || true

install -d -m 0755 /etc/sddm.conf.d
cat > /etc/sddm.conf.d/10-iceberg.conf <<'EOF'
[General]
HaltCommand=/usr/bin/systemctl poweroff
RebootCommand=/usr/bin/systemctl reboot
Numlock=on
EOF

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

test -x /usr/bin/lxqt-session
test -x /usr/bin/sddm
