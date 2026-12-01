#!/usr/bin/env bash
# Shared helpers for the QEMU harnesses.  Source this file; do not execute it.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
WORK="${WORK:-$ROOT/tests/qemu/work}"
ISO="${ISO:-$ROOT/output/iceberg-live.iso}"
MEMORY="${MEMORY:-4096}"
CPUS="${CPUS:-2}"
DESKTOP="${DESKTOP:-lxqt}"
TEST_USER="${TEST_USER:-test}"
TEST_PASSWORD="${TEST_PASSWORD:-test}"
TEST_HOSTNAME="${TEST_HOSTNAME:-iceberg-test}"

# Registry defaults to the public image.  Set REGISTRY to a local plain-HTTP
# registry (for example localhost:5000) and IMAGE to the pushed tag to test
# without internet access.
IMAGE="${IMAGE:-ghcr.io/iceberg-linux/iceberg-lxqt:45}"
REGISTRY="${REGISTRY:-}"

OVMF_CODE="${OVMF_CODE:-/usr/share/edk2/ovmf/OVMF_CODE.fd}"
OVMF_VARS_SRC="${OVMF_VARS_SRC:-/usr/share/edk2/ovmf/OVMF_VARS.fd}"

say() {
    printf '==> %s\n' "$*" >&2
}

die() {
    printf 'error: %s\n' "$*" >&2
    exit 1
}

require() {
    for tool in "$@"; do
        command -v "$tool" >/dev/null 2>&1 || die "missing required tool: $tool"
    done
}

prepare_work() {
    mkdir -p "$WORK"
    [ -f "$ISO" ] || die "live ISO not found: $ISO (run 'just iso' first)"
    [ -f "$OVMF_CODE" ] || die "OVMF firmware not found: $OVMF_CODE"
    [ -f "$OVMF_VARS_SRC" ] || die "OVMF variables not found: $OVMF_VARS_SRC"
    if [ ! -f "$WORK/OVMF_VARS.fd" ]; then
        cp "$OVMF_VARS_SRC" "$WORK/OVMF_VARS.fd"
    fi
}

qemu_accel() {
    if [ -w /dev/kvm ]; then
        printf 'kvm'
    else
        printf 'tcg'
    fi
}

# Extract the live kernel and initramfs without mounting the ISO (rootless).
extract_live_kernel() {
    local kernel="$WORK/vmlinuz" initrd="$WORK/initrd.img"
    if [ -s "$kernel" ] && [ -s "$initrd" ]; then
        return
    fi
    say "extracting live kernel from $ISO"
    xorriso -osirrox on -indev "$ISO" \
        -extract /images/pxeboot/vmlinuz "$kernel" \
        -extract /images/pxeboot/initrd.img "$initrd" >/dev/null 2>&1 \
        || die "could not extract the live kernel from the ISO"
}

# Create a small FAT volume carrying autotest.json.  The live image looks for
# the ICEBERG-AUTOTEST label, so the ISO can be booted through real UEFI
# firmware: kernel command-line arguments are not available on that path.
make_seed_image() {
    local image="$1" config="$2"
    require mkfs.vfat mcopy
    rm -f "$image"
    truncate -s 8M "$image"
    mkfs.vfat -F 16 -n ICEBERG-AUTOTEST "$image" >/dev/null
    mcopy -i "$image" "$config" ::/autotest.json
}

# Run QEMU to completion, capturing the serial console to a file.
# Arguments: logfile, timeout-seconds, extra qemu arguments...
run_qemu_serial_file() {
    local log="$1" timeout="$2"
    shift 2
    rm -f "$log"
    timeout --foreground "$timeout" qemu-system-x86_64 \
        -machine "q35,accel=$(qemu_accel)" \
        -cpu max \
        -m "$MEMORY" -smp "$CPUS" \
        -drive "if=pflash,format=raw,readonly=on,file=$OVMF_CODE" \
        -drive "if=pflash,format=raw,file=$WORK/OVMF_VARS.fd" \
        -display none -monitor none -no-reboot \
        -serial "file:$log" \
        "$@"
}
