#!/bin/bash
# Back up the Galaxy S9's stock partitions from TWRP to stock/.
#
#   scripts/backup-starlte.sh [PARTITION...]
#
# With no arguments it saves BOOT, RECOVERY and EFS: the files scripts/flash.sh
# requires before writing anything, and the TWRP image scripts/build-boot.sh
# uses as its Samsung boot-image template. Each partition is read twice and
# verified by size and SHA-256 before it replaces stock/<PARTITION>.img.
set -uo pipefail
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
PARTS=("$@")
[ ${#PARTS[@]} -gt 0 ] || PARTS=(BOOT RECOVERY EFS)
BY=/dev/block/platform/11120000.ufs/by-name

sh() { adb shell "$@" | tr -d '\r'; }
[ "$(adb get-state 2>/dev/null)" = recovery ] || { echo "phone is not in recovery/TWRP" >&2; exit 1; }
[ "$(sh getprop ro.product.device)" = starlte ] || { echo "not a starlte" >&2; exit 1; }

mkdir -p "$ROOT/stock"
for p in "${PARTS[@]}"; do
	case "$p" in
	BOOT|RECOVERY|EFS|CPEFS|RADIO|RADIO2|DTB|DTBO|PARAM|MISC|SYSTEM|VENDOR|USERDATA|CACHE) ;;
	*) echo "refusing unknown partition name '$p' (use an exact starlte PARTITION name)" >&2; exit 2 ;;
	esac
	node=$BY/$p
	resolved=$(sh readlink -f "$node")
	[ -n "$resolved" ] && [ "$resolved" != "$node" ] || { echo "$p: no partition node at $node" >&2; exit 1; }
	size=$(sh "blockdev --getsize64 $node" | tr -dc 0-9)
	[ -n "$size" ] && [ "$size" -gt 0 ] || { echo "$p: cannot read size" >&2; exit 1; }
	out=$ROOT/stock/$p.img
	part=$out.part
	rm -f "$part"
	echo "$p: reading $size bytes from $node..."
	for try in 1 2; do
		if adb exec-out "dd if=$node bs=1M 2>/dev/null" > "$part"; then
			have=$(stat -c %s "$part" 2>/dev/null || echo 0)
			if [ "$have" = "$size" ]; then
				dev_sum=$(sh "dd if=$node bs=1M 2>/dev/null | sha256sum" | awk 'NF {print $1; exit}')
				host_sum=$(sha256sum "$part" | awk '{print $1}')
				if [ -n "$dev_sum" ] && [ "$dev_sum" = "$host_sum" ]; then
					mv -f "$part" "$out"
					echo "$p: saved stock/$p.img ($size bytes, sha256=$host_sum)"
					continue 2
				fi
				echo "$p: hash mismatch (try $try)" >&2
			else
				echo "$p: short read ($have != $size, try $try)" >&2
			fi
		else
			echo "$p: read failed (try $try)" >&2
		fi
	done
	rm -f "$part"
	echo "$p: backup failed" >&2
	exit 1
done
echo "BACKUP_OK: saved ${#PARTS[@]} partition(s) to stock/"
