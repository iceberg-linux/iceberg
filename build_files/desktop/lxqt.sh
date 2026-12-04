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

# LXQt reads the XDG defaults above for a new profile, but pcmanfm-qt can
# override them.  Apply the wallpaper once on first login as well.
install -d -m 0755 /usr/libexec/iceberg /etc/xdg/autostart
cat > /usr/libexec/iceberg/iceberg-wallpaper-lxqt <<'EOF'
#!/bin/sh
[ -e "$HOME/.config/iceberg-wallpaper-applied" ] && exit 0
if command -v pcmanfm-qt >/dev/null 2>&1; then
    pcmanfm-qt --set-wallpaper=/usr/share/backgrounds/iceberg/iceberg.png >/dev/null 2>&1 \
        && touch "$HOME/.config/iceberg-wallpaper-applied"
fi
exit 0
EOF
chmod 0755 /usr/libexec/iceberg/iceberg-wallpaper-lxqt
cat > /etc/xdg/autostart/iceberg-wallpaper.desktop <<'EOF'
[Desktop Entry]
Type=Application
Name=Iceberg wallpaper
Comment=Apply the Iceberg desktop background on first login
Exec=/usr/libexec/iceberg/iceberg-wallpaper-lxqt
OnlyShowIn=LXQt;
NoDisplay=true
EOF

test -f /usr/share/backgrounds/iceberg/iceberg.png
test -x /usr/bin/lxqt-session
test -x /usr/bin/sddm
