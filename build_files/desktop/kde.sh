#!/usr/bin/env bash
# KDE Plasma desktop finalisation.  Runs as root inside the image.
set -euo pipefail

test "$1" = "kde"

# Fedora 45 switched the KDE desktop to Plasma Login Manager (plasmalogin).
# Use it when present and keep SDDM as the fallback for older package sets;
# enabling SDDM unconditionally fails because the KDE group already owns
# display-manager.service and points it at plasmalogin.
if [ -f /usr/lib/systemd/system/plasmalogin.service ]; then
    display_manager=plasmalogin.service
elif [ -f /usr/lib/systemd/system/sddm.service ]; then
    display_manager=sddm.service
else
    echo "kde.sh: no display manager is installed" >&2
    exit 1
fi
systemctl enable "$display_manager"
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

# Plasma Login Manager is an SDDM fork but reads its own drop-in directory.
# Only the general settings are shared; its theme name is left at the default
# so a missing theme cannot block the login screen.
if [ -d /usr/share/plasmalogin ]; then
    install -d -m 0755 /etc/plasmalogin.conf.d
    cat > /etc/plasmalogin.conf.d/10-iceberg.conf <<'EOF'
[General]
HaltCommand=/usr/bin/systemctl poweroff
RebootCommand=/usr/bin/systemctl reboot
Numlock=on
EOF
fi

# Plasma's look-and-feel defaults point at the Iceberg wallpaper.  Both the
# light and the dark Breeze defaults are patched, then new users are pinned to
# the light Breeze layout through /etc/xdg/kdeglobals.
wallpaper=/usr/share/backgrounds/iceberg/iceberg.png
test -f "$wallpaper"
for defaults in \
    /usr/share/plasma/look-and-feel/org.kde.breeze.desktop/contents/defaults \
    /usr/share/plasma/look-and-feel/org.kde.breezedark.desktop/contents/defaults; do
    [ -f "$defaults" ] || continue
    if grep -q '^\[Wallpaper\]' "$defaults"; then
        sed -i "s|^Image=.*|Image=${wallpaper}|" "$defaults"
    else
        printf '\n[Wallpaper]\nImage=%s\n' "$wallpaper" >> "$defaults"
    fi
done

# A first-login helper guarantees the wallpaper even when an old Plasma
# profile or a third-party look-and-feel package overrides the defaults.  It
# runs once per user and never fights a wallpaper the user sets later.
install -d -m 0755 /usr/libexec/iceberg /etc/xdg/autostart
cat > /usr/libexec/iceberg/iceberg-wallpaper-kde <<'EOF'
#!/bin/sh
[ -e "$HOME/.config/iceberg-wallpaper-applied" ] && exit 0
if command -v plasma-apply-wallpaperimage >/dev/null 2>&1; then
    plasma-apply-wallpaperimage /usr/share/backgrounds/iceberg/iceberg.png >/dev/null 2>&1 \
        && touch "$HOME/.config/iceberg-wallpaper-applied"
fi
exit 0
EOF
chmod 0755 /usr/libexec/iceberg/iceberg-wallpaper-kde
cat > /etc/xdg/autostart/iceberg-wallpaper.desktop <<'EOF'
[Desktop Entry]
Type=Application
Name=Iceberg wallpaper
Comment=Apply the Iceberg desktop background on first login
Exec=/usr/libexec/iceberg/iceberg-wallpaper-kde
OnlyShowIn=KDE;
X-KDE-autostart-after=panel
NoDisplay=true
EOF

# A small, deterministic set of system-wide defaults for new users.
install -d -m 0755 /etc/xdg
cat > /etc/xdg/kdeglobals <<'EOF'
[General]
ColorScheme=BreezeDark
Name=Breeze Dark

[KDE]
SingleClick=false
LookAndFeelPackage=org.kde.breeze.desktop
EOF

test -x /usr/bin/plasmashell
test -f "/usr/lib/systemd/system/${display_manager}"
