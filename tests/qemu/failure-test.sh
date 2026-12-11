#!/usr/bin/env bash
# Negative installer tests: prove that a failure before verification never
# touches the target disk.
#
# Modes (set MODE):
#   insufficient-staging  scratch disk is too small for the image
#   missing-image         the registry manifest cannot be fetched
#   interrupt             kill QEMU while skopeo is downloading
#
# Every mode attaches an empty raw target disk, records the first and last
# MiB, boots the live ISO, and fails if either region changes.  Use this with
# REGISTRY=localhost:5000 for interrupt mode so the download is local.
set -euo pipefail

source "$(dirname "$0")/lib.sh"

require qemu-system-x86_64 qemu-img xorriso timeout sha256sum
prepare_work
cp "$OVMF_VARS_SRC" "$OVMF_VARS"

MODE="${MODE:-insufficient-staging}"
DISK="$WORK/failure-${MODE}.raw"
LOG="$WORK/failure-${MODE}.log"
rm -f "$DISK"
truncate -s 40G "$DISK"

hash_edges() {
    {
        dd if="$DISK" bs=1M count=1 status=none
        dd if="$DISK" bs=1M skip=40959 status=none
    } | sha256sum | awk '{print $1}'
}
before="$(hash_edges)"

SCRATCH_ARGS=()
STAGING_DEVICE=""
case "$MODE" in
    insufficient-staging)
        SCRATCH="$WORK/failure-scratch-small.qcow2"
        rm -f "$SCRATCH"
        qemu-img create -f qcow2 "$SCRATCH" 2G >/dev/null
        SCRATCH_ARGS=(-drive "file=$SCRATCH,if=virtio,format=qcow2")
        STAGING_DEVICE="/dev/vdc"
        DESKTOP="${DESKTOP:-console}"
        case "$DESKTOP" in
            gnome)   DEFAULT_IMAGE="ghcr.io/iceberg-linux/iceberg:45" ;;
            kde)     DEFAULT_IMAGE="ghcr.io/iceberg-linux/iceberg-kde:45" ;;
            lxqt)    DEFAULT_IMAGE="ghcr.io/iceberg-linux/iceberg-lxqt:45" ;;
            console) DEFAULT_IMAGE="ghcr.io/iceberg-linux/iceberg-console:45" ;;
            *) die "unknown DESKTOP=$DESKTOP" ;;
        esac
        IMAGE="${IMAGE:-$DEFAULT_IMAGE}"
        ;;
    missing-image)
        DESKTOP="${DESKTOP:-console}"
        IMAGE="ghcr.io/iceberg-linux/iceberg-does-not-exist:45"
        ;;
    interrupt)
        DESKTOP="${DESKTOP:-console}"
        if [ -n "${REGISTRY:-}" ]; then
            HOST_PORT="${REGISTRY##*:}"
            GUEST_REGISTRY="10.0.2.2:${HOST_PORT}"
            case "$DESKTOP" in
                gnome) REPO_NAME="iceberg" ;;
                *)     REPO_NAME="iceberg-${DESKTOP}" ;;
            esac
            LOCAL_IMAGE="localhost/${REPO_NAME}:45"
            HOST_IMAGE="localhost:${HOST_PORT}/${REPO_NAME}:45"
            GUEST_IMAGE="${GUEST_REGISTRY}/${REPO_NAME}:45"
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
                || die "local image $LOCAL_IMAGE not found"
            podman tag "$LOCAL_IMAGE" "$HOST_IMAGE"
            podman push --tls-verify=false "$HOST_IMAGE" >/dev/null
            IMAGE="$GUEST_IMAGE"
        else
            IMAGE="${IMAGE:-ghcr.io/iceberg-linux/iceberg-console:45}"
        fi
        SCRATCH="$WORK/failure-scratch.qcow2"
        rm -f "$SCRATCH"
        qemu-img create -f qcow2 "$SCRATCH" 20G >/dev/null
        SCRATCH_ARGS=(-drive "file=$SCRATCH,if=virtio,format=qcow2")
        STAGING_DEVICE="/dev/vdc"
        ;;
    *)
        die "unknown MODE=$MODE"
        ;;
esac

CONFIG="$WORK/failure-${MODE}.json"
cat > "$CONFIG" <<EOF
{
  "disk": "/dev/vda",
  "staging_device": "${STAGING_DEVICE}",
  "registry": "${GUEST_REGISTRY:-}",
  "root": "/mnt/target",
  "desktop": "${DESKTOP}",
  "image": "${IMAGE}",
  "filesystem": "btrfs",
  "encrypt": false,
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
SEED="$WORK/failure-${MODE}.img"
make_seed_image "$SEED" "$CONFIG"

qemu_base_args
QEMU_ARGS+=(
    -serial "file:$LOG"
    -drive "file=$DISK,if=virtio,format=raw"
    -drive "file=$SEED,if=virtio,format=raw,readonly=on"
    "${SCRATCH_ARGS[@]}"
    -cdrom "$ISO"
    -netdev user,id=net0 -device virtio-net-pci,netdev=net0
    -boot order=d
)

say "MODE=$MODE desktop=$DESKTOP image=$IMAGE"
if [ "$MODE" = "interrupt" ]; then
    rm -f "$LOG"
    qemu-system-x86_64 "${QEMU_ARGS[@]}" >/dev/null 2>&1 &
    qpid=$!
    for _ in $(seq 1 180); do
        grep -q "Downloading" "$LOG" 2>/dev/null && break
        kill -0 "$qpid" 2>/dev/null || break
        sleep 1
    done
    sleep 3
    kill -9 "$qpid" 2>/dev/null || true
    wait "$qpid" 2>/dev/null || true
    grep -q "Downloading" "$LOG" || die "the download never started"
    say "killed the installer during the download"
else
    set +e
    timeout --foreground 1200 qemu-system-x86_64 "${QEMU_ARGS[@]}"
    rc=$?
    set -e
    grep -q "ICEBERG-AUTOTEST: FAILED" "$LOG" || {
        tail -n 80 "$LOG" >&2 || true
        die "the installer did not fail as expected (qemu exit $rc)"
    }
    case "$MODE" in
        insufficient-staging)
            grep -Eqi "too small|Not enough temporary storage" "$LOG" \
                || die "the failure did not mention insufficient staging storage"
            ;;
        missing-image)
            grep -Eqi "does not exist|manifest|Could not reach the registry" "$LOG" \
                || die "the failure did not mention the missing image"
            ;;
    esac
fi

after="$(hash_edges)"
if [ "$before" != "$after" ]; then
    die "the target disk changed even though the install failed"
fi

say "PASS: $MODE left the target disk untouched"
