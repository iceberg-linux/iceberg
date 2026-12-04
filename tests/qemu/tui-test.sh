#!/usr/bin/env bash
# Boot the live ISO without an autotest seed and verify that the TUI installer
# started automatically on tty1.
set -euo pipefail

source "$(dirname "$0")/lib.sh"

require qemu-system-x86_64 qemu-img xorriso timeout mkfs.vfat mcopy
prepare_work

DISK="${DISK:-$WORK/tui-check.qcow2}"
rm -f "$DISK"
qemu-img create -f qcow2 "$DISK" 20G >/dev/null

SEED="$WORK/tui-check-seed.img"
rm -f "$SEED"
truncate -s 16M "$SEED"
mkfs.vfat -F 16 -n ICBTUITEST "$SEED" >/dev/null
echo "tui-check" > "$WORK/tui-check.txt"
mcopy -i "$SEED" "$WORK/tui-check.txt" ::/marker.txt

LOG="$WORK/tui-check.log"
say "booting the live ISO and waiting for the TUI installer"
set +e
run_qemu_serial_file "$LOG" "${TIMEOUT:-420}" \
    -drive "file=$DISK,if=virtio,format=qcow2" \
    -drive "file=$SEED,if=virtio,format=raw,readonly=on" \
    -cdrom "$ISO" \
    -netdev user,id=net0 -device virtio-net-pci,netdev=net0 \
    -boot order=d
rc=$?
set -e

if ! grep -q "ICEBERG-TUI-CHECK: OK: TUI installer started on tty1" "$LOG"; then
    echo "--- live serial log (tail) ---" >&2
    tail -n 120 "$LOG" >&2 || true
    die "the TUI installer did not start automatically (qemu exit $rc)"
fi

say "PASS: the TUI installer started automatically on tty1"
