# Desktop variants

Iceberg ships four independent images. The installer chooses one image and
installs it; desktop packages are never combined on a single system. This
prevents display-manager conflicts, duplicated settings daemons and
package-set drift.

## GNOME (`iceberg`)

- Display manager: GDM
- Shell: GNOME Shell with the Fedora `@gnome-desktop` group
- Applications: Files, Terminal, Software, Text Editor, Tweaks, Extensions,
  Disk Utility, System Monitor, Calculator, Archive Manager, Image Viewer,
  Document Viewer, Loupe and Firefox
- Defaults: dark color scheme, 24-hour clock, Iceberg wallpaper, Flathub
  enabled for GNOME Software
- Recommended: 4 GB RAM or more

GNOME is the default target of `podman build .` and the recommended choice for
most users.

## KDE Plasma (`iceberg-kde`)

- Display manager: SDDM (Breeze theme)
- Plasma with the Fedora `@kde-desktop` group
- Applications: Dolphin, Konsole, Kate, Ark, Discover, Print Manager and Firefox
- Defaults: Breeze Dark color scheme, single-click disabled, Iceberg wallpaper
- Recommended: 4 GB RAM or more

## LXQt (`iceberg-lxqt`)

- Display manager: SDDM
- LXQt with Openbox, the Breeze icon theme and PCManFM-Qt
- Applications: QTerminal, FeatherPad, LXQt Archiver and Firefox
- Defaults: light Fusion style, Iceberg wallpaper
- Recommended: 2 GB RAM; suitable for older machines

LXQt is also the desktop used by the live installer environment, so its
behaviour is exercised on every installation.

## Console (`iceberg-console`)

- No display manager and no graphical session
- Default systemd target: `multi-user.target`
- Intended for servers, kiosks, virtual machines and very old hardware
- All base tooling is present: networking, firewalld, podman, flatpak, TLP,
  zram, SSH client, editors and diagnostic tools

SSH is installed but disabled. Enable it explicitly:

```sh
sudo systemctl enable --now sshd
```

## Changing desktop later

Because each desktop is a separate image, changing desktops means switching the
image reference, not installing packages:

```sh
sudo bootc switch ghcr.io/iceberg-linux/iceberg-kde:45
sudo systemctl reboot
```

This stages the other desktop as a new deployment. The previous desktop remains
available for rollback. Files in `/var/home` are preserved.

## Adding applications

The base system is immutable. Install GUI applications as Flatpaks:

```sh
flatpak install flathub org.mozilla.firefox
```

For development toolchains or CLI tools, use a distrobox container:

```sh
distrobox create --name dev --image registry.fedoraproject.org/fedora:45
distrobox enter dev
```

`dnf install` on the host is not supported and will not survive an update.
