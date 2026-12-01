#!/usr/bin/env bash
# Boot the Iceberg live ISO in QEMU with UEFI firmware.
#
# This is an interactive smoke test: it starts the live session and leaves QEMU
# running.  Use Ctrl-A X to quit the serial console, or close the window if a
# graphical display is available.
set -euo pipefail

source "$(dirname "$0")/lib.sh"

require qemu-system-x86_64 qemu-img xorriso
prepare_work

DISK="${DISK:-$WORK/live-scratch.qcow2}"
if [ ! -f "$DISK" ]; then
    say "creating scratch disk $DISK"
    qemu-img create -f qcow2 "$DISK" 40G >/dev/null
fi

say "starting the Iceberg live ISO"
say "UEFI firmware: $OVMF_CODE"
exec qemu-system-x86_64 \
    -machine "q35,accel=$(qemu_accel)" \
    -cpu max \
    -m "$MEMORY" -smp "$CPUS" \
    -drive "if=pflash,format=raw,readonly=on,file=$OVMF_CODE" \
    -drive "if=pflash,format=raw,file=$WORK/OVMF_VARS.fd" \
    -drive "file=$DISK,if=virtio,format=qcow2" \
    -cdrom "$ISO" \
    -netdev user,id=net0 -device virtio-net-pci,netdev=net0 \
    -device qemu-xhci -device usb-tablet \
    -display "${DISPLAY_MODE:-gtk}" \
    -serial mon:stdio
