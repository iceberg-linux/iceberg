# Troubleshooting

## The installer cannot reach the registry

Calamares requires internet access to pull the selected image. Check:

```sh
ping -c1 ghcr.io
curl -I https://ghcr.io/v2/
```

If the machine is behind a proxy, configure it for the live session and for
podman. In the live session, podman reads proxy settings from its engine
environment:

```sh
sudo mkdir -p /etc/containers/containers.conf.d
sudo tee /etc/containers/containers.conf.d/10-proxy.conf <<'EOF'
[engine]
env = [
  "HTTP_PROXY=http://proxy.example:3128",
  "HTTPS_PROXY=http://proxy.example:3128",
  "NO_PROXY=localhost,127.0.0.1,10.0.2.2"
]
EOF
```

Export the same variables in the shell that launches Calamares so the
connectivity check and any direct downloads use the proxy:

```sh
export HTTP_PROXY=http://proxy.example:3128
export HTTPS_PROXY=http://proxy.example:3128
export NO_PROXY=localhost,127.0.0.1,10.0.2.2
```

For a permanent proxy on the installed system, create the same
`containers.conf.d` drop-in and add the variables to the shell profile.

For an offline or insecure test registry, set `skip_fetch_check: true` in
`iceberg-install.conf` and configure the registry under
`/etc/containers/registries.conf.d/`.

## "The target root already contains an operating system"

The installer refuses to overwrite an existing `/usr`, `/ostree` or `/sysroot`.
Reformat the root filesystem (and, for a clean install, the boot partitions) in
the partitioning page, then retry. This guard prevents accidentally pointing
bootc at a running system.

## "The target filesystem is too small"

Iceberg requires 20 GiB. Use a larger disk or a larger root partition. The
message reports the detected free space.

## "Iceberg currently requires UEFI firmware"

The live session booted in legacy/CSM mode. Reboot and select the UEFI entry
for the USB device. `allow_bios: true` exists only for explicit, unsupported
testing.

## Calamares fails at the install step

Open the log viewer in Calamares or read `/root/.cache/calamares/session.log`
from the live session. The custom job logs every command it runs. Common
causes:

- Registry authentication or rate limiting.
- The target disk disappeared (USB or failing drive).
- The chosen image tag does not exist for the architecture.

A failed pull happens before the target is modified. A failure after
`bootc install to-filesystem` starts leaves an incomplete deployment; reformat
and retry.

## The installed system boots to a black screen

- Switch to a TTY with `Ctrl+Alt+F3` and log in.
- Check the display manager: `systemctl status gdm` or `systemctl status sddm`.
- Check the GPU driver: `journalctl -b -p err`.
- Boot the previous deployment from the boot menu.

## GNOME Software shows no applications

Confirm the Flathub remote and network:

```sh
flatpak remotes
flatpak remote-ls flathub | head
```

The remote descriptor is `/etc/flatpak/remotes.d/flathub.flatpakrepo`. If the
system is offline, Flatpak cannot list or install applications.

## `iceberg-update` says there is not enough space

Free at least 2 GiB on `/sysroot`. Remove unused container images
(`sudo podman image prune -a`) and avoid keeping multiple old deployments.

## Wi-Fi is not detected

```sh
nmcli device status
rfkill list
dmesg | grep -i firmware
```

Missing firmware for some Broadcom/Realtek chips is a known limitation; see
[hardware.md](hardware.md).

## Bluetooth does not work

```sh
systemctl status bluetooth
bluetoothctl show
```

The service is enabled by default. If the adapter is soft-blocked, run
`rfkill unblock bluetooth`.

## Audio is silent

PipeWire and WirePlumber are installed. Check:

```sh
systemctl --user status pipewire wireplumber
wpctl status
```

Some older laptops need `alsa-sof-firmware`, which is included. Check
`dmesg | grep -i sof` for missing firmware.

## Reading the installer log after a failed test

The non-interactive installer prints every command with an `iceberg-install:`
prefix. In QEMU tests the serial console captures it. See
[testing.md](testing.md).
