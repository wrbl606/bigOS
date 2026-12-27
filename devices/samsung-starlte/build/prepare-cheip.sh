#!/bin/bash
# Copy the reusable starlte device/kernel/firmware/boot package layer into a
# Cheip OS checkout without bigOS's runtime layer.
#
#   devices/samsung-starlte/build/prepare-cheip.sh <cheip-checkout>
set -euo pipefail
if [ $# -ne 1 ]; then
	echo "usage: $0 <cheip-checkout>" >&2
	exit 2
fi
CHEIP=$(cd "$1" && pwd)
DEVICE_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
ROOT=$(cd "$DEVICE_DIR/../.." && pwd)
DEST=$CHEIP/devices/samsung-starlte
rm -rf "$DEST"
mkdir -p "$DEST"
cp -a "$DEVICE_DIR/device-samsung-starlte" "$DEVICE_DIR/kernel" \
	"$DEVICE_DIR/firmware-samsung-starlte" "$DEVICE_DIR/boot" \
	"$DEVICE_DIR/SHARING.md" "$DEST/"
# Copy firmware blobs into the Cheip firmware package (not the bigOS layer).
FW=$DEST/firmware-samsung-starlte
cp "$ROOT/firmware/bcmdhd_sta.bin_b2" "$FW/brcmfmac4361-pcie.bin"
cp "$ROOT/firmware/nvram.txt_r02a_b2" "$FW/brcmfmac4361-pcie.txt"
cp "$ROOT/firmware/bcmdhd_clm.blob" "$FW/brcmfmac4361-pcie.clm_blob"
cp "$ROOT/third_party/s9plus/firmware/bcm4361B2_semco.hcd" "$FW/BCM.samsung,starlte.hcd"
cp "$ROOT/third_party/s9plus/firmware/regulatory.db" \
	"$ROOT/third_party/s9plus/firmware/regulatory.db.p7s" "$FW/"
echo "prepared shared starlte package layer at $DEST"
