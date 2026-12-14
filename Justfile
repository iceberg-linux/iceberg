# Iceberg Linux build and test recipes.
#
# The default recipes are rootless: they build images with podman and run the
# static/unit tests.  Disk-image and ISO recipes that need to mount filesystems
# are marked and require root or a rootful podman socket.

set dotenv-load := false

registry := env("ICEBERG_REGISTRY", "ghcr.io/iceberg-linux")
version  := env("ICEBERG_VERSION", "45")
local    := "localhost"
build_id := env("ICEBERG_BUILD_ID", "dev")
revision := env("ICEBERG_REVISION", "unknown")
desktop  := env("ICEBERG_DESKTOP", "lxqt")

image_gnome   := local + "/iceberg:" + version
image_kde     := local + "/iceberg-kde:" + version
image_lxqt    := local + "/iceberg-lxqt:" + version
image_console := local + "/iceberg-console:" + version
image_live    := local + "/iceberg-live:" + version

# Build every installable variant plus the live installer image.
build: build-gnome build-kde build-lxqt build-console build-live

build-gnome:
    podman build --target gnome \
      --build-arg VERSION={{version}} \
      --build-arg BUILD_ID={{build_id}} \
      --build-arg REVISION={{revision}} \
      -t {{image_gnome}} .

build-kde:
    podman build --target kde \
      --build-arg VERSION={{version}} \
      --build-arg BUILD_ID={{build_id}} \
      --build-arg REVISION={{revision}} \
      -t {{image_kde}} .

build-lxqt:
    podman build --target lxqt \
      --build-arg VERSION={{version}} \
      --build-arg BUILD_ID={{build_id}} \
      --build-arg REVISION={{revision}} \
      -t {{image_lxqt}} .

build-console:
    podman build --target console \
      --build-arg VERSION={{version}} \
      --build-arg BUILD_ID={{build_id}} \
      --build-arg REVISION={{revision}} \
      -t {{image_console}} .

build-live:
    podman build --target live \
      --build-arg VERSION={{version}} \
      --build-arg BUILD_ID={{build_id}} \
      --build-arg REVISION={{revision}} \
      -t {{image_live}} .

# bootc's own image contract check for every variant.
lint:
    podman run --rm {{image_gnome}} bootc container lint
    podman run --rm {{image_kde}} bootc container lint
    podman run --rm {{image_lxqt}} bootc container lint
    podman run --rm {{image_console}} bootc container lint
    podman run --rm {{image_live}} bootc container lint

# Fast checks that do not need a container.
test:
    python3 tests/validate.py
    python3 -m unittest discover -s tests -v

validate:
    python3 tests/validate.py

unit:
    python3 -m unittest discover -s tests -v

# Build the bootable UEFI Secure Boot live ISO from the local live image.
iso: build-live
    IMAGE={{image_live}} OUT=output/iceberg-1.0.iso scripts/build-live-iso.sh

# Offline ISOs embed one edition, so no network is needed at install time.
iso-offline-console: build-live build-console
    OFFLINE_DESKTOP=console OUT=output/iceberg-1.0-console-offline.iso scripts/build-live-iso.sh

# Offline ISO with the LXQt image embedded.
iso-offline-lxqt: build-live build-lxqt
    OFFLINE_DESKTOP=lxqt OUT=output/iceberg-1.0-lxqt-offline.iso scripts/build-live-iso.sh

# Offline ISO with the GNOME image embedded.
iso-offline-gnome: build-live build-gnome
    OFFLINE_DESKTOP=gnome OUT=output/iceberg-1.0-gnome-offline.iso scripts/build-live-iso.sh

# Offline ISO with the KDE Plasma image embedded.
iso-offline-kde: build-live build-kde
    OFFLINE_DESKTOP=kde OUT=output/iceberg-1.0-kde-offline.iso scripts/build-live-iso.sh

# Boot the live ISO in QEMU with UEFI firmware and a scratch disk.
run-live: iso
    tests/qemu/run-live.sh

# Verify that the live ISO starts the TUI installer automatically.
tui-test: iso
    tests/qemu/tui-test.sh

# Non-interactive install into a scratch QEMU disk (requires the live ISO).
# Builds the selected desktop image (ICEBERG_DESKTOP, default lxqt) and serves
# it from a throwaway local registry on port 5000.
install-test: iso
    podman build --target {{desktop}} -t localhost/{{ if desktop == "gnome" { "iceberg" } else { "iceberg-" + desktop } }}:{{version}} .
    DESKTOP={{desktop}} REGISTRY=localhost:5000 tests/qemu/install-test.sh

# LUKS2 encrypted install and boot.
luks-test: iso
    podman build --target console -t localhost/iceberg-console:{{version}} .
    DESKTOP=console REGISTRY=localhost:5000 tests/qemu/luks-test.sh

# Secure Boot install and boot with OVMF's Secure Boot firmware.
secureboot-test: iso
    podman build --target console -t localhost/iceberg-console:{{version}} .
    DESKTOP=console REGISTRY=localhost:5000 tests/qemu/secureboot-test.sh

# Real update/rollback test: build two revisions, install, switch, roll back.
update-test: iso
    DESKTOP={{desktop}} tests/qemu/update-test.sh

# Quick qcow2 without the TUI installer.  Requires root/rootful podman.
qcow2: build-gnome
    mkdir -p output
    sudo podman run --rm -it --privileged --pull=newer \
      -v ./output:/output \
      -v ./config.toml:/config.toml:ro \
      -v /var/lib/containers/storage:/var/lib/containers/storage \
      quay.io/centos-bootc/bootc-image-builder:latest \
      --type qcow2 --local {{image_gnome}}

# Push versioned images to the configured registry.
push:
    podman tag {{image_gnome}}   {{registry}}/iceberg:{{version}}
    podman tag {{image_kde}}     {{registry}}/iceberg-kde:{{version}}
    podman tag {{image_lxqt}}    {{registry}}/iceberg-lxqt:{{version}}
    podman tag {{image_console}} {{registry}}/iceberg-console:{{version}}
    podman push {{registry}}/iceberg:{{version}}
    podman push {{registry}}/iceberg-kde:{{version}}
    podman push {{registry}}/iceberg-lxqt:{{version}}
    podman push {{registry}}/iceberg-console:{{version}}

clean:
    rm -rf output tests/qemu/work
    find . -name __pycache__ -type d -prune -exec rm -rf {} +
