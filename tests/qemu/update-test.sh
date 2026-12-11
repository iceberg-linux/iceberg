#!/usr/bin/env bash
# Build two image revisions, push them to a local registry, install the first,
# then verify that bootc can switch to the second and roll back.
#
# This is a heavier test than install-test.sh.  It requires:
#   - a local rootful or rootless registry reachable at 10.0.2.2 from the guest
#   - images built with different BUILD_ID values
#
# It is intentionally opt-in: run `tests/qemu/update-test.sh` manually or in a
# dedicated CI job.
set -euo pipefail

source "$(dirname "$0")/lib.sh"

require qemu-system-x86_64 qemu-img xorriso podman
prepare_work

DESKTOP="${DESKTOP:-lxqt}"
HOST_PORT="${HOST_PORT:-5000}"
GUEST_REGISTRY="10.0.2.2:${HOST_PORT}"
IMAGE_A="${GUEST_REGISTRY}/iceberg-${DESKTOP}:v1"
IMAGE_B="${GUEST_REGISTRY}/iceberg-${DESKTOP}:v2"

say "building v1 and v2 of the $DESKTOP image"
podman build --target "$DESKTOP" --build-arg BUILD_ID=v1 \
    -t "localhost/iceberg-${DESKTOP}:v1" "$ROOT" >/dev/null
podman build --target "$DESKTOP" --build-arg BUILD_ID=v2 \
    -t "localhost/iceberg-${DESKTOP}:v2" "$ROOT" >/dev/null

say "starting registry"
if ! podman container exists iceberg-test-registry; then
    podman run -d --name iceberg-test-registry -p "${HOST_PORT}:5000" \
        docker.io/library/registry:2 >/dev/null
else
    podman start iceberg-test-registry >/dev/null
fi
for _ in $(seq 1 30); do
    curl -fsS "http://localhost:${HOST_PORT}/v2/" >/dev/null 2>&1 && break
    sleep 1
done
HOST_IMAGE_A="localhost:${HOST_PORT}/iceberg-${DESKTOP}:v1"
HOST_IMAGE_B="localhost:${HOST_PORT}/iceberg-${DESKTOP}:v2"
podman tag "localhost/iceberg-${DESKTOP}:v1" "$HOST_IMAGE_A"
podman tag "localhost/iceberg-${DESKTOP}:v2" "$HOST_IMAGE_B"
podman push --tls-verify=false "$HOST_IMAGE_A" >/dev/null
podman push --tls-verify=false "$HOST_IMAGE_B" >/dev/null

DISK="$WORK/update-${DESKTOP}.qcow2"
rm -f "$DISK"
qemu-img create -f qcow2 "$DISK" 40G >/dev/null

INSTALL_LOG="$WORK/update-install.log"
CONFIG="$WORK/update-autotest.json"
cat > "$CONFIG" <<EOF
{
  "disk": "/dev/vda",
  "staging_device": "/dev/vdc",
  "registry": "${GUEST_REGISTRY}",
  "root": "/mnt/target",
  "desktop": "${DESKTOP}",
  "image": "${IMAGE_A}",
  "hostname": "${TEST_HOSTNAME}",
  "timezone": "UTC",
  "locale": "en_US.UTF-8",
  "keyboard_layout": "us",
  "username": "${TEST_USER}",
  "fullname": "Iceberg Test User",
  "password": "${TEST_PASSWORD}",
  "groups": ["wheel"],
  "extra_kargs": ["console=tty0", "console=ttyS0,115200"],
  "skip_fetch_check": true
}
EOF
SEED="$WORK/update-seed.img"
make_seed_image "$SEED" "$CONFIG"

SCRATCH="$WORK/update-scratch.qcow2"
rm -f "$SCRATCH"
qemu-img create -f qcow2 "$SCRATCH" 20G >/dev/null

say "installing v1 over UEFI"
run_qemu_serial_file "$INSTALL_LOG" 1800 \
    -drive "file=$DISK,if=virtio,format=qcow2" \
    -drive "file=$SEED,if=virtio,format=raw,readonly=on" \
    -drive "file=$SCRATCH,if=virtio,format=qcow2" \
    -cdrom "$ISO" \
    -netdev user,id=net0 -device virtio-net-pci,netdev=net0 \
    -boot order=d
grep -q "ICEBERG-AUTOTEST: OK: installation finished" "$INSTALL_LOG" \
    || die "v1 installation failed"

say "booting v1 and switching to v2"
"$PYTHON" "$(dirname "$0")/update-check.py" \
    --disk "$DISK" --vars "$OVMF_VARS" --code "$OVMF_CODE" \
    --user "$TEST_USER" --password "$TEST_PASSWORD" \
    --switch-to "$IMAGE_B" --registry "$GUEST_REGISTRY" --log "$WORK/update.log"

say "PASS: update and rollback verified"
