#!/bin/bash
# Standard device build entry point:
#   scripts/build-device.sh <codename> [options]
#
# Builds kernel + DTBs from the numbered patch queue/canonical config (via
# scripts/build-boot.sh), builds the boot image from boot/boot-image.json,
# builds the Arch rootfs on the normal installer path, and writes the standard
# artifact contract under out/<codename>/:
#   boot.img  <codename>.img  SHA256SUMS  manifest.json
#
# Options:
#   --validate-only          only run scripts/validate-device.sh
#   --boot-only              build/package the boot image, skip rootfs
#   --boot-name NAME         name of the legacy out/<NAME>.img boot artifact
#                            (installer uses ztos-boot / ztos-boot-dev)
#   --rootfs PATH            reuse an existing rootfs image instead of building
#   --profile prod|dev       installer profile for the rootfs build (prod)
#   --no-boot                skip boot image build and only package rootfs
#   --kernel-tree DIR        clean git Linux baseline for patch validation
#   ...                      remaining options are passed to scripts/build-boot.sh
set -euo pipefail
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)

if [ $# -lt 1 ] || [ "$1" = "-h" ] || [ "$1" = "--help" ]; then
	sed -n '2,24p' "$0"
	exit 0
fi
CODENAME=$1
shift
VALIDATE_ONLY=
BOOT_ONLY=
NO_BOOT=
BOOT_NAME=$CODENAME
ROOTFS=
PROFILE=prod
KERNEL_TREE=${BIGOS_KERNEL_TREE:-}
BOOT_ARGS=()
while [ $# -gt 0 ]; do
	case "$1" in
	--validate-only) VALIDATE_ONLY=1 ;;
	--boot-only) BOOT_ONLY=1 ;;
	--no-boot) NO_BOOT=1 ;;
	--boot-name) BOOT_NAME=$2; shift ;;
	--rootfs) ROOTFS=$2; shift ;;
	--profile) PROFILE=$2; shift ;;
	--kernel-tree) KERNEL_TREE=$2; shift ;;
	--boot-arg) BOOT_ARGS+=("$2"); shift ;;
	-h|--help) sed -n '2,24p' "$0"; exit 0 ;;
	*) BOOT_ARGS+=("$1") ;;
	esac
	shift
done

DEVICE_DIR=$ROOT/devices/$CODENAME
[ -f "$DEVICE_DIR/device.toml" ] || { echo "unknown device: $CODENAME" >&2; exit 2; }
if [ -n "$KERNEL_TREE" ]; then
	"$ROOT/scripts/validate-device.sh" "$CODENAME" --kernel-tree "$KERNEL_TREE"
else
	"$ROOT/scripts/validate-device.sh" "$CODENAME"
fi
if [ -n "$VALIDATE_ONLY" ]; then
	exit 0
fi

case "$CODENAME" in
samsung-starlte) TARGET=starlte ;;
qemu-virt) TARGET=qemu ;;
fujitsu-arrows-tab) TARGET=fujitsu-tablet ;;
*) TARGET=${CODENAME#samsung-} ;;
esac
OUT=$ROOT/out/$CODENAME
mkdir -p "$OUT"

BOOT_IMG=
if [ -z "$NO_BOOT" ]; then
	if [ "$CODENAME" != "samsung-starlte" ]; then
		echo "no boot-image builder for $CODENAME yet; skipping boot image" >&2
	else
		"$ROOT/scripts/build-boot.sh" "$BOOT_NAME" --fallback "${BOOT_FALLBACK:-recovery}" "${BOOT_ARGS[@]}"
		BOOT_IMG=$ROOT/out/$BOOT_NAME.img
		[ -f "$BOOT_IMG" ] || { echo "missing built boot image $BOOT_IMG" >&2; exit 1; }
		cp -f "$BOOT_IMG" "$OUT/boot.img"
	fi
fi

ROOTFS_IMG=
if [ -z "$BOOT_ONLY" ]; then
	if [ -n "$ROOTFS" ]; then
		[ -f "$ROOTFS" ] || { echo "rootfs image not found: $ROOTFS" >&2; exit 1; }
		ext=${ROOTFS##*.}
		if [ "$ext" = "zst" ]; then cp -f "$ROOTFS" "$OUT/$CODENAME.img.zst"; else cp -f "$ROOTFS" "$OUT/$CODENAME.img"; fi
	elif [ "$TARGET" = "qemu" ]; then
		python3 "$ROOT/installer/ztos" build --target qemu --profile="$PROFILE" --user bigos --hostname bigos --timezone UTC
		[ -f "$ROOT/build/ztos/qemu/ztos-qemu.img" ] && cp -f "$ROOT/build/ztos/qemu/ztos-qemu.img" "$OUT/$CODENAME.img"
	else
		python3 "$ROOT/installer/ztos" build --target "$TARGET" --profile="$PROFILE" --user bigos --hostname bigos --timezone UTC
		expected=$ROOT/build/ztos/$TARGET/root.img
		if [ -f "$expected" ]; then
			cp -f "$expected" "$OUT/$CODENAME.img"
		else
			echo "installer finished but $expected was not produced" >&2
			exit 1
		fi
	fi
	[ -f "$OUT/$CODENAME.img" ] && ROOTFS_IMG=$OUT/$CODENAME.img
	[ -f "$OUT/$CODENAME.img.zst" ] && ROOTFS_IMG=$OUT/$CODENAME.img.zst
fi

# Write the standard manifest (kernel/config/patch/DTB hashes + tool versions)
# and checksums next to the artifacts.
python3 - "$ROOT" "$CODENAME" "$DEVICE_DIR" "$OUT" "$TARGET" "$BOOT_NAME" <<'PY'
import hashlib
import json
import subprocess
import sys
import tomllib
from pathlib import Path

root, codename, device_dir, out_dir, target, boot_name = (
    Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3]), Path(sys.argv[4]),
    sys.argv[5], sys.argv[6],
)

def sha256(path: Path) -> str | None:
    if not path.is_file():
        return None
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()

dev = tomllib.loads((device_dir / "device.toml").read_text())
config = device_dir / dev["kernel"].get("pmos_config", "kernel/config")
additions = device_dir / dev["kernel"].get("config_additions", "kernel/config-additions")
patch_dir = device_dir / dev["kernel"].get("patches", "kernel/patches")
patches = sorted(p for p in patch_dir.glob("[0-9]*.patch")) if patch_dir.is_dir() else []

def tool_version(cmd):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        lines = (r.stdout or r.stderr).strip().splitlines()
        return lines[0] if lines else None
    except Exception:
        return None

dtb_candidates = [
    root / "build" / "linux-7.1" / "out" / "arch" / "arm64" / "boot" / "dts" / "exynos" / "exynos9810-starlte-zt.dtb",
]
dtb_hash = next((h for h in (sha256(p) for p in dtb_candidates) if h), None)
manifest = {
    "schema": 1,
    "codename": codename,
    "target": target,
    "kernel": {
        "tag": dev.get("kernel", {}).get("version", ""),
        "soc": dev.get("kernel", {}).get("soc", ""),
        "flavor": dev.get("kernel", {}).get("pmos_flavor", ""),
        "config_sha256": sha256(config),
        "config_additions_sha256": sha256(additions),
        "patch_hashes": {p.name: sha256(p) for p in patches},
        "dtb_sha256": dtb_hash,
    },
    "boot": {
        "manifest_sha256": sha256(device_dir / dev.get("boot", {}).get("manifest", "")) if dev.get("boot", {}).get("manifest") else None,
        "image_sha256": sha256(out_dir / "boot.img"),
        "legacy_name": boot_name,
    },
    "rootfs": {
        "image_sha256": sha256(out_dir / f"{codename}.img") or sha256(out_dir / f"{codename}.img.zst"),
    },
    "tool_versions": {
        "python": tool_version(["python3", "--version"]),
        "make": tool_version([str(Path.home() / ".local/share/mise/installs/make/4.4.1/bin/make"), "--version"]),
        "gcc": tool_version([
            str(root / "build/toolchain/arm-gnu-toolchain-14.2.rel1-x86_64-aarch64-none-linux-gnu/bin/aarch64-none-linux-gnu-gcc"),
            "--version",
        ]),
        "dtc": tool_version(["dtc", "--version"]),
    },
}
(out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
print(f"wrote {out_dir / 'manifest.json'}")
PY
if [ -d "$OUT" ]; then
	(cd "$OUT" && find . -maxdepth 1 -type f ! -name SHA256SUMS -printf '%f\n' | sort | while read -r f; do sha256sum "$f"; done > SHA256SUMS)
	cat "$OUT/SHA256SUMS"
fi
echo "DEVICE_BUILD_OK $CODENAME -> $OUT"
