#!/bin/bash
# Collect a device-investigation snapshot over the dev phone's admin SSH.
#   scripts/dev/phone-diag.sh [output-file]
set -euo pipefail
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
OUT=${1:-$ROOT/build/dev/diag-$(date +%Y%m%d-%H%M%S).txt}
mkdir -p "$(dirname "$OUT")"
SSH="$ROOT/scripts/dev/phone-ssh.sh"
{
	echo "=== bigOS phone diagnostic $(date -u +%FT%TZ) ==="
	"$SSH" --root '
echo "--- identity"; uname -a; cat /etc/os-release | head -3; cat /etc/bigos/profile; timedatectl 2>/dev/null | head -8
echo "--- failed units"; systemctl --failed --no-pager
echo "--- modules"; lsmod
echo "--- leds/input/power"; ls -l /sys/class/leds /dev/input /sys/class/power_supply 2>&1
echo "--- device nodes"; for p in /sys/class/leds/white:torch /dev/video0 /dev/umts_ipc0 /proc/asound/ZrnAbox /sys/class/backlight/s9p-panel /sys/class/bluetooth/hci0; do [ -e "$p" ] && echo "OK $p" || echo "MISSING $p"; done
echo "--- warnings since boot"; journalctl -b -p warning --no-pager -o short-iso | tail -120
echo "--- dmesg tail"; dmesg | tail -160
'
} | tee "$OUT"
echo "saved: $OUT"
