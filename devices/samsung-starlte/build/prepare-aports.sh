#!/bin/bash
# Prepare a pmaports/Cheip/Nura checkout for a starlte build.
#
#   devices/samsung-starlte/build/prepare-aports.sh <pmaports-checkout>
#
# Removes archived starlte packages (device-samsung-starlte and
# linux-samsung-starlte) that would collide with the new bigOS/Nura package
# set, then copies the reusable device and kernel packages from this device
# directory. bigOS layer.sh/overlay/vendor files are NOT copied.
set -euo pipefail
if [ $# -ne 1 ]; then
	echo "usage: $0 <pmaports-checkout>" >&2
	exit 2
fi
PMAPORTS=$(cd "$1" && pwd)
DEVICE_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
ROOT=$(cd "$DEVICE_DIR/../.." && pwd)

# Remove archived/stale packages by package name or directory name.
while IFS= read -r -d '' old; do
	rm -rf "$old"
done < <(find "$PMAPORTS/device" -type d \( \
	-name 'device-samsung-starlte' -o \
	-name 'linux-samsung-starlte' \) -prune -print0)

DEST_DEVICE=$PMAPORTS/device/samsung/device-samsung-starlte
DEST_KERNEL=$PMAPORTS/device/samsung/linux-postmarketos-exynos9810
DEST_FW=$PMAPORTS/device/samsung/firmware-samsung-starlte
rm -rf "$DEST_DEVICE" "$DEST_KERNEL" "$DEST_FW"
mkdir -p "$DEST_DEVICE" "$DEST_KERNEL" "$DEST_FW"
cp -a "$DEVICE_DIR/device-samsung-starlte/." "$DEST_DEVICE/"
cp -a "$DEVICE_DIR/kernel/APKBUILD" "$DEVICE_DIR/kernel/README.md" \
	"$DEVICE_DIR/kernel/config-postmarketos-exynos9810.aarch64" \
	"$DEVICE_DIR/kernel/config-additions" "$DEVICE_DIR/kernel/modules.toml" \
	"$DEST_KERNEL/"
rm -rf "$DEST_KERNEL/patches" "$DEST_KERNEL/dts"
cp -a "$DEVICE_DIR/kernel/patches" "$DEVICE_DIR/kernel/dts" "$DEST_KERNEL/"
# Firmware package: copy APKBUILD and the tracked blobs renamed for brcmfmac.
cp -a "$DEVICE_DIR/firmware-samsung-starlte/APKBUILD" "$DEST_FW/"
cp "$ROOT/firmware/bcmdhd_sta.bin_b2" "$DEST_FW/brcmfmac4361-pcie.bin"
cp "$ROOT/firmware/nvram.txt_r02a_b2" "$DEST_FW/brcmfmac4361-pcie.txt"
cp "$ROOT/firmware/bcmdhd_clm.blob" "$DEST_FW/brcmfmac4361-pcie.clm_blob"
cp "$ROOT/third_party/s9plus/firmware/bcm4361B2_semco.hcd" "$DEST_FW/BCM.samsung,starlte.hcd"
cp "$ROOT/third_party/s9plus/firmware/regulatory.db" \
	"$ROOT/third_party/s9plus/firmware/regulatory.db.p7s" "$DEST_FW/"
echo "prepared $DEST_DEVICE, $DEST_KERNEL and $DEST_FW"
