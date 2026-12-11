#!/usr/bin/env bash
# Build a bootable UEFI live ISO from the local iceberg-live image.
#
# This script is deliberately rootless: it uses podman's user namespace to
# preserve ownership while extracting the image, mksquashfs for the live root,
# and xorriso for the ISO.  It produces the same layout the image-builder
# generic-iso contract expects, so it can be used locally and in CI.
#
# Usage:
#   podman build --target live -t localhost/iceberg-live:45 .
#   scripts/build-live-iso.sh
#
# Environment:
#   IMAGE   container image (default localhost/iceberg-live:45)
#   OUT     output ISO path (default output/iceberg-1.0.iso)
#   LABEL   ISO volume label (default ICEBERG-LIVE)
set -euo pipefail

cd "$(dirname "$0")/.."

IMAGE="${IMAGE:-localhost/iceberg-live:45}"
OUT="${OUT:-output/iceberg-1.0.iso}"
LABEL="${LABEL:-ICEBERG-LIVE}"

for tool in podman mksquashfs xorriso mformat mcopy mmd isoinfo; do
    if ! command -v "$tool" >/dev/null 2>&1; then
        echo "build-live-iso: missing required tool: $tool" >&2
        exit 1
    fi
done

if ! podman image exists "$IMAGE"; then
    echo "build-live-iso: image $IMAGE not found." >&2
    echo "Build it first: podman build --target live -t $IMAGE ." >&2
    exit 1
fi

# Keep the large intermediate tree next to the output (on real disk), not in
# TMPDIR, which is frequently a small tmpfs.
work_root="${ISO_WORK:-$(dirname "$OUT")/.iso-work}"
mkdir -p "$(dirname "$OUT")" "$work_root"
work="$(mktemp -d "$work_root/iceberg-live-iso.XXXXXX")"
cleanup() {
    podman unshare rm -rf "$work" 2>/dev/null || rm -rf "$work" 2>/dev/null || true
}
trap cleanup EXIT

rootfs="$work/rootfs"
iso="$work/iso"
mkdir -p "$rootfs" "$iso/LiveOS" "$iso/images/pxeboot" "$iso/EFI/BOOT" "$iso/boot/grub2" "$iso/isolinux"

echo "==> exporting $IMAGE"
cid="$(podman create "$IMAGE" /bin/true)"
trap 'podman rm -f "$cid" >/dev/null 2>&1 || true; cleanup' EXIT
podman export "$cid" -o "$work/rootfs.tar"
podman rm -f "$cid" >/dev/null
cid=""

echo "==> extracting root filesystem (preserving ownership in the user namespace)"
podman unshare bash -c 'tar --numeric-owner -xpf "$1" -C "$2"' _ "$work/rootfs.tar" "$rootfs"
rm -f "$work/rootfs.tar"

kver="$(find "$rootfs/usr/lib/modules" -mindepth 1 -maxdepth 1 -type d -printf '%f\n' | sort -V | tail -n1)"
if [ -z "$kver" ]; then
    echo "build-live-iso: no kernel found in the live image" >&2
    exit 1
fi
kernel="$rootfs/usr/lib/modules/$kver/vmlinuz"
initrd="$rootfs/usr/lib/modules/$kver/initramfs.img"
for file in "$kernel" "$initrd"; do
    if [ ! -s "$file" ]; then
        echo "build-live-iso: missing $file" >&2
        exit 1
    fi
done
echo "==> kernel $kver"

echo "==> creating squashfs"
podman unshare mksquashfs "$rootfs" "$iso/LiveOS/squashfs.img" \
    -comp zstd -noappend -processors "$(nproc)" -quiet
cp -f "$kernel" "$iso/images/pxeboot/vmlinuz"
cp -f "$initrd" "$iso/images/pxeboot/initrd.img"

echo "==> locating the signed Secure Boot chain"
shim="$(find "$rootfs/usr/lib/efi/shim" -path '*/EFI/BOOT/BOOTX64.EFI' -print -quit 2>/dev/null || true)"
mokmanager="$(find "$rootfs/usr/lib/efi/shim" -path '*/EFI/fedora/mmx64.efi' -print -quit 2>/dev/null || true)"
signed_grub="$(find "$rootfs/usr/lib/efi/grub2" -path '*/EFI/fedora/grubx64.efi' -print -quit 2>/dev/null || true)"
for signed in "$shim" "$signed_grub"; do
    if [ ! -s "$signed" ]; then
        echo "build-live-iso: missing signed EFI component." >&2
        echo "The live image must contain Fedora-signed shim-x64 and grub2-efi-x64." >&2
        exit 1
    fi
done
echo "==> shim: $shim"
echo "==> grub: $signed_grub"

# Verify that every component carries an Authenticode certificate table.  The
# real chain validation is the Secure Boot QEMU test; this catches an unsigned
# binary before a 2 GiB ISO is produced.
verify_pe_signature() {
    python3 - "$1" <<'PY'
import struct, sys
path = sys.argv[1]
with open(path, "rb") as handle:
    data = handle.read()
if data[:2] != b"MZ":
    sys.exit(f"{path}: not a PE image")
pe = struct.unpack_from("<I", data, 0x3C)[0]
if data[pe:pe + 4] != b"PE\0\0":
    sys.exit(f"{path}: missing PE signature")
magic = struct.unpack_from("<H", data, pe + 24)[0]
directories = pe + 24 + (112 if magic == 0x20B else 96)
_va, size = struct.unpack_from("<II", data, directories + 4 * 8)
if size == 0:
    sys.exit(f"{path}: no Authenticode signature")
print(f"{path}: signed ({size} bytes of certificate data)")
PY
}
verify_pe_signature "$shim"
verify_pe_signature "$signed_grub"
verify_pe_signature "$kernel"

echo "==> generating GRUB configuration"
grub_cfg="$work/grub.cfg"
cat > "$grub_cfg" <<EOF
set default=0
set timeout=10
# Locate the ISO9660 filesystem that holds the kernel.  Looking for the file
# itself is more robust than a label lookup: it works no matter how the medium
# is attached (CD-ROM, USB, virtual drive) and does not depend on the ISO
# volume id being readable at this point.  The label search is the fallback for
# firmware/GRUB combinations where --file is unavailable.
if ! search --no-floppy --file --set=root /images/pxeboot/vmlinuz; then
    search --no-floppy --label ${LABEL} --set=root
fi
# rd.overlay=tmpfs:size=30% puts the writable live layer on a tmpfs.  The
# installer no longer stages the whole image there (it streams to a disk-backed
# staging area or directly into the target), so the live layer only needs room
# for logs and small state.  Keeping it at 30% of RAM also bounds how much
# memory the live session can consume on a 2 GB machine.
#
# dracut's dmsquash-live module also parses rd.overlay and, for the tmpfs:
# form, asks for confirmation before creating a temporary overlay.  The answer
# is always "yes" for a live medium, so disable that prompt; otherwise every
# boot stops at a question on the console.
menuentry "Iceberg Linux Live" {
    linux /images/pxeboot/vmlinuz root=live:CDLABEL=${LABEL} rd.live.image rd.overlay=tmpfs:size=30% rd.live.overlay.nouserconfirmprompt=1 selinux=1 enforcing=0 quiet console=tty0 console=ttyS0,115200
    initrd /images/pxeboot/initrd.img
}
menuentry "Iceberg Linux Live (safe graphics)" {
    linux /images/pxeboot/vmlinuz root=live:CDLABEL=${LABEL} rd.live.image rd.overlay=tmpfs:size=30% rd.live.overlay.nouserconfirmprompt=1 selinux=1 enforcing=0 nomodeset console=tty0 console=ttyS0,115200
    initrd /images/pxeboot/initrd.img
}
EOF

# A FAT image is the El Torito EFI boot image.  Firmware starts BOOTX64.EFI,
# which is the Microsoft-signed shim; shim verifies the Fedora-signed GRUB,
# and GRUB verifies the Fedora-signed kernel through the shim lock protocol.
# GRUB is placed in both locations shim may use for its second stage.
efi_img="$work/efi.img"
dd if=/dev/zero of="$efi_img" bs=1M count=24 status=none
mformat -i "$efi_img" -v ICEBERG-ESP ::
mmd -i "$efi_img" ::/EFI ::/EFI/BOOT ::/EFI/fedora
mcopy -i "$efi_img" "$shim" ::/EFI/BOOT/BOOTX64.EFI
mcopy -i "$efi_img" "$shim" ::/EFI/fedora/shimx64.efi
mcopy -i "$efi_img" "$signed_grub" ::/EFI/BOOT/grubx64.efi
mcopy -i "$efi_img" "$signed_grub" ::/EFI/fedora/grubx64.efi
mcopy -i "$efi_img" "$grub_cfg" ::/EFI/BOOT/grub.cfg
mcopy -i "$efi_img" "$grub_cfg" ::/EFI/fedora/grub.cfg
if [ -s "$mokmanager" ]; then
    mcopy -i "$efi_img" "$mokmanager" ::/EFI/BOOT/mmx64.efi
    mcopy -i "$efi_img" "$mokmanager" ::/EFI/fedora/mmx64.efi
fi
# NOTE: shim's fallback binary (fbx64.efi) must NOT be shipped on the ISO.
# When it is present next to BOOTX64.EFI, this firmware runs it instead of the
# shim (or immediately after shim returns) and that binary updates the boot
# variables and calls ResetSystem(), which makes every ISO boot appear to fail
# with "Reset System" before GRUB is ever reached.  A live medium is booted
# directly, so the fallback boot-entry manager is not needed.

mkdir -p "$iso/EFI/fedora" "$iso/boot/grub2"
cp -f "$grub_cfg" "$iso/EFI/BOOT/grub.cfg"
cp -f "$grub_cfg" "$iso/EFI/fedora/grub.cfg"
cp -f "$grub_cfg" "$iso/boot/grub2/grub.cfg"
cp -f "$signed_grub" "$iso/EFI/fedora/grubx64.efi"
cp -f "$efi_img" "$iso/EFI/BOOT/efi.img"

mkdir -p "$(dirname "$OUT")"
echo "==> building ISO $OUT"
xorriso -as mkisofs \
    -o "$OUT" \
    -volid "$LABEL" \
    -iso-level 3 \
    -full-iso9660-filenames \
    -joliet \
    -joliet-long \
    -rational-rock \
    -eltorito-alt-boot \
    -e EFI/BOOT/efi.img \
    -no-emul-boot \
    -isohybrid-gpt-basdat \
    "$iso" >/dev/null

echo "==> verifying ISO"
isoinfo -d -i "$OUT" | grep -E 'Volume id|Volume size' || true
if ! isoinfo -d -i "$OUT" | grep -q "Volume id: ${LABEL}"; then
    echo "build-live-iso: ISO label verification failed" >&2
    exit 1
fi
ls -lh "$OUT"
echo "Build complete: $OUT"
