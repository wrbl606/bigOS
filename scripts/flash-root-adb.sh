#!/bin/bash
# Write the ztOS root image into USERDATA from TWRP over adb, in verified
# 256 MiB chunks. This is the production install path: it needs no ztOS rescue
# shell, so a --profile=prod image never has to expose USB telnet.
#
#   scripts/flash-root-adb.sh [image] [chunk MiB]
#
# Each chunk is compared against the partition first and only sent when it
# differs, then read back and compared again. That makes the run idempotent
# and resumable: if the cable comes out, run the same command again from TWRP.
set -uo pipefail
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
IMG=${1:-$ROOT/out/arch-root.img}
CHUNK=${2:-256}
PART=/dev/block/sda25
BY=/dev/block/platform/11120000.ufs/by-name/USERDATA
TMP=$(mktemp -d)

sh() { adb shell "$@" | tr -d '\r'; }
cleanup() {
	rm -rf "$TMP"
	if [ "$(adb get-state 2>/dev/null)" = recovery ]; then
		adb shell rm -f /tmp/ztos-root-chunk >/dev/null 2>&1 || true
	fi
}
trap cleanup EXIT

[ -s "$IMG" ] || { echo "no image: $IMG" >&2; exit 1; }
SIZE=$(stat -c %s "$IMG")
(( SIZE % (CHUNK * 1048576) == 0 )) || { echo "image size is not a multiple of ${CHUNK}M" >&2; exit 1; }
N=$(( SIZE / (CHUNK * 1048576) ))

[ "$(adb get-state 2>/dev/null)" = recovery ] || { echo "phone is not in recovery" >&2; exit 1; }
[ "$(sh getprop ro.product.device)" = starlte ] || { echo "not a starlte" >&2; exit 1; }
[ "$(sh readlink -f "$BY")" = "$PART" ] || { echo "USERDATA is not $PART" >&2; exit 1; }
psize=$(sh "blockdev --getsize64 $PART" | tr -dc 0-9)
[ -n "$psize" ] && [ "$psize" -ge "$SIZE" ] ||
	{ echo "partition too small ($psize < $SIZE)" >&2; exit 1; }

echo "image $IMG: $SIZE bytes, $N chunks of ${CHUNK}M -> $PART"
# TWRP may have data/sdcard mounted; write the block device with them out of
# the way when possible.
sh "umount /sdcard 2>/dev/null; umount /data 2>/dev/null; true" >/dev/null 2>&1 || true

# sha256 of one chunk of the partition, as the phone reads it
part_hash() {
	sh "dd if=$PART bs=1M skip=$1 count=$CHUNK 2>/dev/null | sha256sum" |
		awk 'NF {print $1; exit}'
}

sent=0 skipped=0
for ((i = 0; i < N; i++)); do
	off=$(( i * CHUNK ))
	want=$(dd if="$IMG" bs=1M skip="$off" count="$CHUNK" status=none | sha256sum | cut -d' ' -f1)
	have=$(part_hash "$off")
	if [ "$want" = "$have" ]; then
		skipped=$((skipped + 1))
		printf '%3d/%d  skip (identical)  %s\n' "$((i + 1))" "$N" "$(date +%T)"
		continue
	fi
	dd if="$IMG" of="$TMP/chunk" bs=1M skip="$off" count="$CHUNK" status=none
	back=
	for try in 1 2 3; do
		sh "rm -f /tmp/ztos-root-chunk" >/dev/null 2>&1 || true
		if ! adb push "$TMP/chunk" /tmp/ztos-root-chunk >/dev/null 2>&1; then
			echo "   chunk $i push failed (try $try)" >&2
			continue
		fi
		got=$(sh "sha256sum /tmp/ztos-root-chunk" | awk 'NF {print $1; exit}')
		if [ "$got" != "$want" ]; then
			echo "   chunk $i copy mismatch (try $try)" >&2
			continue
		fi
		sh "dd if=/tmp/ztos-root-chunk of=$PART bs=1M seek=$off count=$CHUNK conv=notrunc,fsync 2>/dev/null; sync" >/dev/null
		sh "rm -f /tmp/ztos-root-chunk" >/dev/null 2>&1 || true
		back=$(part_hash "$off")
		[ "$back" = "$want" ] && break
		echo "   chunk $i readback mismatch (try $try)" >&2
	done
	[ "$back" = "$want" ] || { echo "chunk $i failed three times, stopping" >&2; exit 1; }
	sent=$((sent + 1))
	printf '%3d/%d  written and verified  %s\n' "$((i + 1))" "$N" "$(date +%T)"
done
echo "FLASH_ROOT_OK $sent chunk(s) written, $skipped already identical"
