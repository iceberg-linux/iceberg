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
#   OUT     output ISO path (default output/iceberg-live.iso)
#   LABEL   ISO volume label (default ICEBERG-LIVE)
set -euo pipefail

cd "$(dirname "$0")/.."

IMAGE="${IMAGE:-localhost/iceberg-live:45}"
OUT="${OUT:-output/iceberg-live.iso}"
LABEL="${LABEL:-ICEBERG-LIVE}"

GRUB_MKIMAGE="$(command -v grub2-mkimage || command -v grub-mkimage || true)"
if [ -z "$GRUB_MKIMAGE" ]; then
    echo "build-live-iso: missing required tool: grub2-mkimage (or grub-mkimage)" >&2
    exit 1
fi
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

work_root="${TMPDIR:-$(dirname "$OUT")/.iso-work}"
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

echo "==> generating GRUB EFI boot image"
grub_cfg="$work/grub.cfg"
cat > "$grub_cfg" <<EOF
set default=0
set timeout=10
insmod all_video
insmod gfxterm
terminal_output gfxterm
# GRUB starts from the El Torito EFI image; find the ISO9660 filesystem by
# label so /images/pxeboot and /LiveOS resolve on the real CD.
search --no-floppy --label ${LABEL} --set=root
menuentry "Iceberg Linux Live" {
    linux /images/pxeboot/vmlinuz root=live:CDLABEL=${LABEL} rd.live.image rd.overlay=1 enforcing=0 quiet console=tty0 console=ttyS0,115200
    initrd /images/pxeboot/initrd.img
}
menuentry "Iceberg Linux Live (basic graphics)" {
    linux /images/pxeboot/vmlinuz root=live:CDLABEL=${LABEL} rd.live.image rd.overlay=1 enforcing=0 nomodeset console=tty0 console=ttyS0,115200
    initrd /images/pxeboot/initrd.img
}
EOF

# Note: there is no `initrd` module on Fedora -- the `initrd` command lives in
# `linux.mod` (see `/usr/lib/grub/x86_64-efi/command.lst`).  Listing it
# explicitly makes grub2-mkimage fail with "cannot open .../initrd.mod".
"$GRUB_MKIMAGE" -O x86_64-efi -o "$work/grubx64.efi" -p /EFI/BOOT \
    normal linux echo serial terminal part_gpt part_msdos fat ext2 btrfs iso9660 \
    search search_label search_fs_uuid configfile test all_video gfxterm efi_gop efi_uga

# A small FAT image is the El Torito EFI boot image.  Firmware can read this
# directly; it does not need a full ESP on the ISO.
efi_img="$work/efi.img"
dd if=/dev/zero of="$efi_img" bs=1M count=8 status=none
mformat -i "$efi_img" -v ICEBERG-EFI ::
mmd -i "$efi_img" ::/EFI ::/EFI/BOOT
mcopy -i "$efi_img" "$work/grubx64.efi" ::/EFI/BOOT/BOOTX64.EFI
mcopy -i "$efi_img" "$grub_cfg" ::/EFI/BOOT/grub.cfg

cp -f "$grub_cfg" "$iso/EFI/BOOT/grub.cfg"
cp -f "$grub_cfg" "$iso/boot/grub2/grub.cfg"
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
