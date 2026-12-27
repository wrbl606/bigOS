#!/bin/bash
# Build the bigOS boot image for the Galaxy S9 (starlte): mainline 7.1 kernel
# from the device-local numbered patch series + canonical config, our
# initramfs built in, wrapped in uniLoader, packed as a Samsung boot image
# using devices/samsung-starlte/boot/boot-image.json.
#
#   scripts/build-boot.sh <name> [options]
#     --fallback boot|recovery   where a watchdog reset / panic lands (default
#                                recovery: TWRP on RECOVERY, this image on BOOT)
#     --no-ufs                   leave the UFS host disabled
#     --power                    MAX77705 charger + fuel gauge (canonical on)
#     --acpm                     ACPM mailbox to S2MPS18 PMIC (canonical on)
#     --cpufreq                  CPU frequency scaling (canonical on)
#     --touch                    S6SY761 touch controller (canonical on)
#     --gpu                      Mali-G72 through Panfrost (canonical on)
#     --decon                    DECON scanout instead of bootloader fb (canonical on)
#     --wlan                     BCM4361 with this phone's firmware
#     --pm-debug                 suspend stage tests and device PM diagnostics
#     --lockup                   soft/hard lockup detectors that panic
#     --cmdline "..."            extra kernel command line (zboot.rescue=1 ...)
#     --legacy-patches           accepted for old invocations (no-op; the
#                                numbered patch queue is always used)
#
# Output: out/<name>.img (+ .config, .dts, .cmdline, .sha256). Runs unprivileged;
# the toolchain, kernel tree and busybox live under build/.
set -euo pipefail
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
B=$ROOT/build
SRC=$B/linux-7.1
PORT=$ROOT/third_party/s9plus
DEV=$ROOT/devices/samsung-starlte
MANIFEST=$DEV/boot/boot-image.json
CANONICAL_CONFIG=$DEV/kernel/config-postmarketos-exynos9810.aarch64
CONFIG_ADDITIONS=$DEV/kernel/config-additions
PATCH_DIR=$DEV/kernel/patches
DTS_SCRIPT=$DEV/kernel/dts/make-dts.py
DTS_SOURCE=$DEV/kernel/dts/exynos9810-star2lte.dts
TC=$B/toolchain/arm-gnu-toolchain-14.2.rel1-x86_64-aarch64-none-linux-gnu/bin
export PATH=$TC:$PATH LC_ALL=C ARCH=arm64 CROSS_COMPILE=aarch64-none-linux-gnu-

NAME=${1:?image name}
shift
FALLBACK=$(python3 "$ROOT/scripts/boot_image.py" fallback --manifest "$MANIFEST" | head -1)
DTS_FLAGS=()
EXTRA=
UFS=1 ACPM= CPUFREQ= GPU= DECON= WLAN= PMDEBUG= LOCKUP=
while [ $# -gt 0 ]; do
	case "$1" in
	--fallback) FALLBACK=$2; shift ;;
	--no-ufs) UFS= ;;
	--power) DTS_FLAGS+=(--power) ;;
	--touch) DTS_FLAGS+=(--touch); ACPM=1 ;;
	--gpu) DTS_FLAGS+=(--gpu); GPU=1; ACPM=1 ;;
	--decon) DTS_FLAGS+=(--decon); DECON=1 ;;
	--wlan) DTS_FLAGS+=(--wlan); WLAN=1 ;;
	--pm-debug) PMDEBUG=1 ;;
	--lockup) LOCKUP=1 ;;
	--acpm) ACPM=1 ;;
	--cpufreq) CPUFREQ=1; ACPM=1 ;;
	--cmdline) EXTRA=$2; shift ;;
	--legacy-patches) ;; # compatibility flag; plain patch queue is canonical
	*) echo "unknown option $1" >&2; exit 2 ;;
	esac
	shift
done
[ -n "$UFS" ] && DTS_FLAGS+=(--ufs)
INFORM3=$(python3 "$ROOT/scripts/boot_image.py" fallback --manifest "$MANIFEST" --target "$FALLBACK")
mkdir -p "$ROOT/out"
OUT=$ROOT/out/$NAME

echo "=== device tree ==="
DTS=arch/arm64/boot/dts/exynos/exynos9810-starlte-zt.dts
python3 "$DTS_SCRIPT" "$DTS_SOURCE" "$SRC/$DTS" "${DTS_FLAGS[@]}" --fallback "$FALLBACK"
grep -q starlte-zt "$SRC/arch/arm64/boot/dts/exynos/Makefile" ||
	sed -i 's|^\(\s*\)exynos9810-starlte.dtb\(.*\)$|&\n\1exynos9810-starlte-zt.dtb\2|' \
		"$SRC/arch/arm64/boot/dts/exynos/Makefile"
grep -q starlte-zt "$SRC/arch/arm64/boot/dts/exynos/Makefile"

echo "=== kernel patch queue ==="
SERIES_HASH=$(cd "$ROOT" && {
	sha256sum "$CANONICAL_CONFIG" "$CONFIG_ADDITIONS"
	for p in "$PATCH_DIR"/[0-9]*.patch; do sha256sum "$p"; done
} | sha256sum | awk '{print $1}')
STAMP=$SRC/.bigos-kernel-packaging.stamp
patches_applied_sentinels() {
	grep -q 's9p_dsim_read' "$SRC/drivers/gpu/drm/s9p/s9p-decon.c" 2>/dev/null &&
	grep -q 'S9P-VENDOR-DEFAULTS' "$SRC/arch/arm64/kernel/psci.c" 2>/dev/null &&
	test -f "$SRC/drivers/soc/samsung/s9p-acpm.c" &&
	grep -q 'zboot: retain Hibern8' "$SRC/drivers/ufs/host/ufs-exynos9810.c" 2>/dev/null &&
	grep -q 'exynos9810_pcie_guard_cfg' "$SRC/drivers/pci/controller/dwc/pcie-exynos9810.c" 2>/dev/null &&
	grep -q 'zboot: fixed touch supplies' "$SRC/drivers/input/touchscreen/s6sy761.c" 2>/dev/null &&
	grep -q 'samsung_pinctrl_resume_in_noirq' "$SRC/drivers/pinctrl/samsung/pinctrl-samsung.c" 2>/dev/null
}
if [ -f "$STAMP" ] && [ "$(cat "$STAMP")" = "$SERIES_HASH" ]; then
	echo "patch series already applied (stamp matches)"
elif patches_applied_sentinels; then
	# Migrating an already-built legacy tree: apply any patch that is not
	# present yet (for example the DTS display node) and record the stamp.
	for p in "$PATCH_DIR"/[0-9]*.patch; do
		if patch -d "$SRC" -p1 --forward --dry-run -s < "$p" >/dev/null 2>&1; then
			echo "applying missing $(basename "$p")"
			patch -d "$SRC" -p1 --forward --no-backup-if-mismatch < "$p" >/dev/null
		fi
	done
	echo "$SERIES_HASH" > "$STAMP"
else
	# Clean tree: apply the ordered plain series. No Python mutators.
	for p in "$PATCH_DIR"/[0-9]*.patch; do
		case "$p" in *.py) echo "Python patch entry forbidden: $p" >&2; exit 1 ;; esac
		echo "applying $(basename "$p")"
		patch -d "$SRC" -p1 --forward --no-backup-if-mismatch < "$p"
	done
	echo "$SERIES_HASH" > "$STAMP"
fi

echo "=== initramfs ==="
LIST=$B/initramfs.list
cat > "$LIST" <<EOF
dir /bin 0755 0 0
dir /dev 0755 0 0
dir /proc 0755 0 0
dir /sys 0755 0 0
dir /run 0755 0 0
dir /tmp 1777 0 0
dir /etc 0755 0 0
dir /newroot 0755 0 0
nod /dev/console 0600 0 0 c 5 1
nod /dev/null 0666 0 0 c 1 3
nod /dev/kmsg 0600 0 0 c 1 11
file /bin/busybox $B/busybox-arm64 0755 0 0
slink /bin/sh busybox 0777 0 0
file /init $ROOT/initramfs/init 0755 0 0
EOF

echo "=== config ==="
mkdir -p "$SRC/out"
cp "$CANONICAL_CONFIG" "$SRC/out/.config"
# Apply the explicit local delta last (same rule as export-kernel-config.sh).
while IFS= read -r line || [ -n "$line" ]; do
	case "$line" in
	CONFIG_*=*)
		sym=${line%%=*}
		if grep -q "^$sym=" "$SRC/out/.config"; then
			sed -i "s|^$sym=.*|$line|" "$SRC/out/.config"
		else
			printf '%s\n' "$line" >> "$SRC/out/.config"
		fi
		;;
	"# CONFIG_"*" is not set")
		sym=${line#\# }; sym=${sym%% *}
		sed -i "/^$sym=/d;/^# $sym is not set/d" "$SRC/out/.config"
		printf '%s\n' "$line" >> "$SRC/out/.config"
		;;
	esac
done < "$CONFIG_ADDITIONS"
cd "$SRC"
cfg() { ./scripts/config --file out/.config "$@"; }
if [ -z "$UFS" ]; then
	cfg --disable SCSI_UFS_EXYNOS9810
fi
# Suspend stage tests are opt-in and do not enter sleep automatically.
if [ -n "$PMDEBUG" ]; then
	cfg --enable PM_DEBUG
	cfg --enable PM_ADVANCED_DEBUG
fi
# A CPU stuck with interrupts on or off panics with its backtrace (into
# ramoops) instead of hanging silently until the hardware watchdog.
if [ -n "$LOCKUP" ]; then
	cfg --enable SOFTLOCKUP_DETECTOR
	cfg --enable BOOTPARAM_SOFTLOCKUP_PANIC
	cfg --enable HARDLOCKUP_DETECTOR
	cfg --enable HARDLOCKUP_DETECTOR_PREFER_BUDDY
	cfg --enable BOOTPARAM_HARDLOCKUP_PANIC
fi
if [ -n "$WLAN" ]; then
	# The firmware is this phone's own, out of its VENDOR partition, renamed
	# the way brcmfmac asks for it; the nvram names itself "STAR1 KR", so it
	# is the S9's calibration and not the S9+'s.
	for f in bcmdhd_sta.bin_b2 nvram.txt_r02a_b2 bcmdhd_clm.blob; do
		[ -s "$ROOT/firmware/$f" ] || { echo "missing firmware/$f" >&2; exit 1; }
	done
	FW=$B/firmware
	mkdir -p "$FW/brcm"
	cp "$ROOT/firmware/bcmdhd_sta.bin_b2" "$FW/brcm/brcmfmac4361-pcie.bin"
	cp "$ROOT/firmware/nvram.txt_r02a_b2" "$FW/brcm/brcmfmac4361-pcie.txt"
	cp "$ROOT/firmware/bcmdhd_clm.blob" "$FW/brcm/brcmfmac4361-pcie.clm_blob"
	sed -i 's/\r$//' "$FW/brcm/brcmfmac4361-pcie.txt"
	cp "$PORT/firmware/regulatory.db" "$PORT/firmware/regulatory.db.p7s" "$FW/"
	cfg --set-str EXTRA_FIRMWARE_DIR "$FW"
	cfg --set-str EXTRA_FIRMWARE "brcm/brcmfmac4361-pcie.bin brcm/brcmfmac4361-pcie.txt brcm/brcmfmac4361-pcie.clm_blob regulatory.db regulatory.db.p7s"
else
	cfg --set-str EXTRA_FIRMWARE ""
	cfg --set-str EXTRA_FIRMWARE_DIR ""
fi
cfg --set-str INITRAMFS_SOURCE "$LIST"
cfg --set-val CMA_SIZE_MBYTES 128
cfg --set-str LOCALVERSION "-zboot"
cfg --enable CMDLINE_FORCE
# The watchdog is armed by uniLoader and again by the clock-gates node, then
# taken over by s3c2410_wdt (tmr_atboot). The kernel pets it until userspace
# opens /dev/watchdog, so a wedged kernel resets into the fallback target.
CMDLINE="console=tty0 console=ramoops-1 loglevel=7 panic=5 keep_bootcon maxcpus=8 s9p_vendor_m3_defaults s3c2410_wdt.tmr_atboot=1 s3c2410_wdt.tmr_margin=60${EXTRA:+ $EXTRA}"
cfg --set-str CMDLINE "$CMDLINE"
make -s O=out olddefconfig
grep -E '^CONFIG_(CMDLINE|SCSI_UFS_EXYNOS9810|USB_CONFIGFS_NCM|S3C2410_WATCHDOG|PSTORE_RAM|DRM_EXYNOS_BOOTFB|PHY_EXYNOS5_USBDRD|USB_DWC3_GADGET|USB_DWC3_MODE)=' out/.config ||
	true
grep -E '^(# )?CONFIG_(S9P_ACPM|ARM_S9P_CPUFREQ|DRM_PANFROST|DRM_S9P_DECON|CPU_FREQ|FS_ENCRYPTION)[ =]' out/.config || true

echo "=== kernel ==="
make -j"$(nproc)" O=out Image dtbs > "$B/kernel-build.log" 2>&1 || {
	grep -nE '\*\*\*|error:|Error [0-9]|undefined reference' "$B/kernel-build.log" | head -40
	exit 1
}
IMAGE=$SRC/out/arch/arm64/boot/Image
DTB=$SRC/out/arch/arm64/boot/dts/exynos/exynos9810-starlte-zt.dtb
ls -l "$IMAGE" "$DTB"
if grep -q '=m$' out/.config; then
	echo "note: $(grep -c '=m$' out/.config) symbols are =m and are not built"
fi

echo "=== uniLoader ==="
STAGE=$B/uniloader-stage
rm -rf "$STAGE"
cp -r "$PORT/bootloader/uniLoader" "$STAGE"
for p in "$DEV"/boot/uniloader/*.patch; do
	[ -f "$p" ] || continue
	patch -d "$STAGE" -p1 --forward --no-backup-if-mismatch < "$p"
done
# Substitute the manifest-selected fallback INFORM3 value into the patched hook.
sed -i "s/0x1406080c = 0x[0-9a-fA-F]*;/0x1406080c = ${INFORM3};/" \
	"$STAGE/board/samsung/board-starlte.c"
mkdir -p "$STAGE/blob"
cp "$IMAGE" "$STAGE/blob/Image"
cp "$DTB" "$STAGE/blob/dtb"
# The port's validated ramdisk blob: a 20-byte empty gzip (see its
# build_uniloader.sh for why this is not a cpio archive).
printf '' | gzip -n > "$STAGE/blob/ramdisk"
(
	cd "$STAGE"
	make ARCH=aarch64 CROSS_COMPILE=$CROSS_COMPILE star2lte_defconfig
	make ARCH=aarch64 CROSS_COMPILE=$CROSS_COMPILE -j"$(nproc)"
) > "$B/uniloader-build.log" 2>&1 || { tail -n 30 "$B/uniloader-build.log"; exit 1; }
ls -l "$STAGE/uniLoader"

echo "=== boot image ==="
rm -f "$OUT.img"
python3 "$ROOT/scripts/boot_image.py" pack --manifest "$MANIFEST" \
	--kernel "$STAGE/uniLoader" --cmdline "console=tty0" -o "$OUT.img"
cp "$SRC/out/.config" "$OUT.config"
cp "$SRC/$DTS" "$OUT.dts"
echo "$CMDLINE" > "$OUT.cmdline"
(cd "$ROOT/out" && sha256sum "$NAME.img" > "$NAME.img.sha256" && cat "$NAME.img.sha256")
echo "BUILD_OK $OUT.img fallback=$FALLBACK"
