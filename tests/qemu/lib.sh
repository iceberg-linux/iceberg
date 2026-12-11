#!/usr/bin/env bash
# Shared helpers for the QEMU harnesses.  Source this file; do not execute it.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
WORK="${WORK:-$ROOT/tests/qemu/work}"
ISO="${ISO:-$ROOT/output/iceberg-1.0.iso}"
MEMORY="${MEMORY:-4096}"
CPUS="${CPUS:-2}"
DESKTOP="${DESKTOP:-lxqt}"
# Interpreter used for the pexpect-based boot checks.  Some development shells
# put a virtualenv first on PATH; PYTHON lets the caller pick the interpreter
# that actually has pexpect installed.
PYTHON="${PYTHON:-python3}"
TEST_USER="${TEST_USER:-test}"
TEST_PASSWORD="${TEST_PASSWORD:-Iceberg-7f3Kx9}"
TEST_HOSTNAME="${TEST_HOSTNAME:-iceberg-test}"

# Registry defaults to the public image.  Set REGISTRY to a local plain-HTTP
# registry (for example localhost:5000) and IMAGE to the pushed tag to test
# without internet access.
IMAGE="${IMAGE:-ghcr.io/iceberg-linux/iceberg-lxqt:45}"
REGISTRY="${REGISTRY:-}"

OVMF_CODE="${OVMF_CODE:-/usr/share/edk2/ovmf/OVMF_CODE.fd}"
OVMF_VARS_SRC="${OVMF_VARS_SRC:-/usr/share/edk2/ovmf/OVMF_VARS.fd}"
if [ "${SECURE_BOOT:-0}" = "1" ]; then
    OVMF_CODE="${OVMF_CODE_OVERRIDE:-/usr/share/edk2/ovmf/OVMF_CODE.secboot.fd}"
    OVMF_VARS_SRC="${OVMF_VARS_OVERRIDE:-/usr/share/edk2/ovmf/OVMF_VARS.secboot.fd}"
fi
if [ "${SECURE_BOOT:-0}" = "1" ]; then
    # Secure Boot needs a variable store with the pre-enrolled PK/KEK/db
    # databases; keep it separate from the ordinary one so the two test modes
    # never share a NVRAM file.
    OVMF_VARS="${OVMF_VARS:-$WORK/OVMF_VARS.secboot.fd}"
else
    OVMF_VARS="${OVMF_VARS:-$WORK/OVMF_VARS.fd}"
fi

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
    if [ ! -f "$OVMF_VARS" ] || [ "${SECURE_BOOT:-0}" = "1" ]; then
        cp "$OVMF_VARS_SRC" "$OVMF_VARS"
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
# the ICBAUTOTEST label, so the ISO can be booted through real UEFI
# firmware: kernel command-line arguments are not available on that path.
make_seed_image() {
    local image="$1" config="$2"
    require mkfs.vfat mcopy
    rm -f "$image"
    truncate -s 16M "$image"
    mkfs.vfat -F 16 -n ICBAUTOTEST "$image" >/dev/null
    mcopy -i "$image" "$config" ::/autotest.json
}

# Build the common QEMU arguments (firmware, memory, serial) into QEMU_ARGS.
# Callers append their own drives and devices.
qemu_base_args() {
    local machine="q35,accel=$(qemu_accel)"
    local firmware_args=()
    if [ "${SECURE_BOOT:-0}" = "1" ]; then
        # Fedora's secboot OVMF requires SMM and a protected pflash device to
        # enforce Secure Boot; without it the firmware reports setup mode.
        machine="${machine},smm=on"
        firmware_args=(-global driver=cfi.pflash01,property=secure,value=on)
    fi
    QEMU_ARGS=(
        -machine "$machine"
        -cpu max
        -m "$MEMORY" -smp "$CPUS"
        "${firmware_args[@]}"
        -drive "if=pflash,format=raw,readonly=on,file=$OVMF_CODE"
        -drive "if=pflash,format=raw,file=$OVMF_VARS"
        -display none -monitor none -no-reboot
    )
}

# Run QEMU to completion, capturing the serial console to a file.
# Arguments: logfile, timeout-seconds, extra qemu arguments...
run_qemu_serial_file() {
    local log="$1" timeout="$2"
    shift 2
    qemu_base_args
    rm -f "$log"
    timeout --foreground "$timeout" qemu-system-x86_64 \
        "${QEMU_ARGS[@]}" \
        -serial "file:$log" \
        "$@"
}
