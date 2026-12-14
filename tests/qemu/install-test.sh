#!/usr/bin/env bash
# Automated end-to-end install test.
#
# Boots the live ISO under UEFI, runs the non-interactive installer against a
# scratch virtio disk, then boots the installed disk and verifies that it reaches
# a login prompt and that iceberg-status works.
#
# Environment:
#   DESKTOP=gnome|kde|lxqt|console   image to install (default lxqt)
#   IMAGE=registry/repo:tag           image reference (default matches DESKTOP)
#   REGISTRY=localhost:5000           start/use a local registry and push IMAGE
#   TIMEOUT=1800                      install timeout in seconds
set -euo pipefail

source "$(dirname "$0")/lib.sh"

require qemu-system-x86_64 qemu-img xorriso timeout
prepare_work

# Start from pristine firmware variables for every install run.  The NVRAM file
# is reused between tests, and a stale Fedora entry from an earlier install
# would otherwise make the boot-label assertion fail for the wrong reason.
cp "$OVMF_VARS_SRC" "$OVMF_VARS"

case "$DESKTOP" in
    gnome)   DEFAULT_IMAGE="ghcr.io/iceberg-linux/iceberg:45" ;;
    kde)     DEFAULT_IMAGE="ghcr.io/iceberg-linux/iceberg-kde:45" ;;
    lxqt)    DEFAULT_IMAGE="ghcr.io/iceberg-linux/iceberg-lxqt:45" ;;
    console) DEFAULT_IMAGE="ghcr.io/iceberg-linux/iceberg-console:45" ;;
    *) die "unknown DESKTOP=$DESKTOP" ;;
esac
IMAGE="${IMAGE:-$DEFAULT_IMAGE}"

GUEST_REGISTRY=""
LOCAL_IMAGE=""
if [ -n "$REGISTRY" ]; then
    HOST_PORT="${REGISTRY##*:}"
    GUEST_REGISTRY="10.0.2.2:${HOST_PORT}"
    # GNOME is published as ghcr.io/iceberg-linux/iceberg:45, the other
    # variants as iceberg-<desktop>:45.  Mirror that exactly in the test
    # registry so the installed image reference looks like production.
    case "$DESKTOP" in
        gnome) REPO_NAME="iceberg" ;;
        *)     REPO_NAME="iceberg-${DESKTOP}" ;;
    esac
    LOCAL_IMAGE="localhost/${REPO_NAME}:45"
    say "starting local registry on port $HOST_PORT"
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
    podman image exists "$LOCAL_IMAGE" \
        || die "local image $LOCAL_IMAGE not found (run 'just build-${DESKTOP}')"
    HOST_IMAGE="localhost:${HOST_PORT}/${REPO_NAME}:45"
    GUEST_IMAGE="${GUEST_REGISTRY}/${REPO_NAME}:45"
    say "pushing $LOCAL_IMAGE to $HOST_IMAGE"
    podman tag "$LOCAL_IMAGE" "$HOST_IMAGE"
    podman push --tls-verify=false "$HOST_IMAGE" >/dev/null
    IMAGE="$GUEST_IMAGE"
fi

DISK="$WORK/install-${DESKTOP}.qcow2"
if [ "${KEEP_DISK:-0}" != "1" ] || [ ! -f "$DISK" ]; then
    rm -f "$DISK"
    say "creating target disk $DISK"
    qemu-img create -f qcow2 "$DISK" 40G >/dev/null
fi

INSTALL_LOG="$WORK/install-${DESKTOP}.log"
CONFIG="$WORK/autotest-${DESKTOP}.json"

# Disk-backed staging for the live session.  Without a scratch disk the
# installer streams the image directly into the target; with one it downloads
# and verifies the image before partitioning.  Both paths use constant memory.
STAGING="${STAGING:-1}"
SCRATCH_ARGS=()
STAGING_DEVICE=""
SCRATCH_SIZE="${SCRATCH_SIZE:-20G}"
if [ "$STAGING" = "1" ]; then
    SCRATCH="$WORK/scratch-${DESKTOP}.qcow2"
    rm -f "$SCRATCH"
    qemu-img create -f qcow2 "$SCRATCH" "$SCRATCH_SIZE" >/dev/null
    SCRATCH_ARGS=(-drive "file=$SCRATCH,if=virtio,format=qcow2")
    STAGING_DEVICE="/dev/vdc"
fi

if [ "${ENCRYPT:-0}" = "1" ]; then
    ENCRYPT_JSON=true
    LUKS_PASSPHRASE="${LUKS_PASSPHRASE:-iceberg-test-passphrase}"
else
    ENCRYPT_JSON=false
    LUKS_PASSPHRASE=""
fi
cat > "$CONFIG" <<EOF
{
  "disk": "/dev/vda",
  "staging_device": "${STAGING_DEVICE}",
  "registry": "${GUEST_REGISTRY}",
  "root": "/mnt/target",
  "desktop": "${DESKTOP}",
  "image": "${IMAGE}",
  "filesystem": "${FILESYSTEM:-btrfs}",
  "encrypt": ${ENCRYPT_JSON},
  "luks_passphrase": "${LUKS_PASSPHRASE}",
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
SEED="$WORK/seed-${DESKTOP}.img"
make_seed_image "$SEED" "$CONFIG"

say "installing $DESKTOP from $IMAGE over UEFI (timeout ${TIMEOUT:-1800}s)"
say "iso $ISO sha256 $(sha256sum "$ISO" | awk '{print $1}')"
if [ "${NET:-user}" = "none" ]; then
    NET_ARGS=(-net none)
    say "networking disabled for this install"
else
    NET_ARGS=(-netdev user,id=net0 -device virtio-net-pci,netdev=net0)
fi
set +e
run_qemu_serial_file "$INSTALL_LOG" "${TIMEOUT:-1800}" \
    -drive "file=$DISK,if=virtio,format=qcow2" \
    -drive "file=$SEED,if=virtio,format=raw,readonly=on" \
    "${SCRATCH_ARGS[@]}" \
    -cdrom "$ISO" \
    "${NET_ARGS[@]}" \
    -boot order=d
rc=$?
set -e

if ! grep -q "ICEBERG-AUTOTEST: OK: installation finished" "$INSTALL_LOG"; then
    echo "--- installer serial log (tail) ---" >&2
    tail -n 80 "$INSTALL_LOG" >&2 || true
    die "installation did not finish successfully (qemu exit $rc)"
fi

if [ "${NET:-user}" = "none" ]; then
    grep -q "Using the bundled console image" "$INSTALL_LOG" \
        || die "the offline installer did not use the bundled image"
    grep -q "Bundled image verified" "$INSTALL_LOG" \
        || die "the offline installer did not verify the bundled image"
    if grep -q "Downloading ghcr.io" "$INSTALL_LOG"; then
        die "the offline installer tried to download an image"
    fi
fi

say "installation finished; booting the installed system"
BOOT_ARGS=(
    --disk "$DISK"
    --vars "$OVMF_VARS"
    --code "$OVMF_CODE"
    --memory "$MEMORY" --cpus "$CPUS"
    --user "$TEST_USER" --password "$TEST_PASSWORD"
    --log "$WORK/boot-${DESKTOP}.log"
)
if [ -n "${LUKS_PASSPHRASE:-}" ]; then
    BOOT_ARGS+=(--passphrase "$LUKS_PASSPHRASE")
fi
if [ "${SECURE_BOOT:-0}" = "1" ]; then
    BOOT_ARGS+=(--secure-boot)
fi
if [ "$DESKTOP" != "console" ]; then
    BOOT_ARGS+=(--desktop "$DESKTOP")
fi
"$PYTHON" "$(dirname "$0")/boot-installed.py" "${BOOT_ARGS[@]}"

say "PASS: $DESKTOP installed and booted"
