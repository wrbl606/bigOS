#!/bin/bash
# Profile Phosh/Phoc stutter and touch input on a dev-profile S9.
#
#   scripts/dev/phone-profile-phosh.sh all [SECONDS]        CPU perf + thread/GPU telemetry + touch
#   scripts/dev/phone-profile-phosh.sh perf [SECONDS]       perf record stacks for phosh+phoc
#   scripts/dev/phone-profile-phosh.sh telemetry [SECONDS]  per-thread CPU, CPU/GPU freq, DRM clients
#   scripts/dev/phone-profile-phosh.sh touch [SECONDS]      live libinput touch events + raw record
#   scripts/dev/phone-profile-phosh.sh gdb                  all-thread backtraces of phosh/phoc
#
# Default duration: 8 seconds. Artifacts go to build/phosh-profile/<timestamp>-<mode>/.
set -euo pipefail
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
SSH="$ROOT/scripts/dev/phone-ssh.sh"
MODE=${1:-all}
SECONDS_ARG=${2:-8}
case "$MODE" in
	all|perf|telemetry|touch)
		if ! [[ "$SECONDS_ARG" =~ ^[0-9]+$ ]] || [ "$SECONDS_ARG" -lt 1 ]; then
			echo "phone-profile-phosh: duration must be a positive integer" >&2; exit 2
		fi
		;;
	gdb) ;;
	-h|--help) sed -n '2,12p' "$0"; exit 0 ;;
	*) echo "usage: scripts/dev/phone-profile-phosh.sh {all|perf|telemetry|touch|gdb} [SECONDS]" >&2; exit 2 ;;
esac

OUTBASE=${PHOSH_PROFILE_OUT:-$ROOT/build/phosh-profile}
mkdir -p "$OUTBASE"
OUT="$OUTBASE/$(date +%Y%m%d-%H%M%S)-$MODE"
mkdir -p "$OUT"
echo "==> artifacts: $OUT"

upload_telemetry() {
	"$SSH" 'cat > /tmp/bigos-phosh-telemetry.py' < "$ROOT/scripts/dev/phosh-telemetry.py"
}

fetch_root() { # remote local
	"$SSH" --root "cat '$1'" > "$2"
}

fetch_many() { # remote-path... -- all are /tmp files copied into $OUT
	local paths=("$@")
	"$SSH" --root "tar -C /tmp -cf - ${paths[*]}" | tar -C "$OUT" -xf -
}

touch_dev_snippet='
dev=$(libinput list-devices 2>/dev/null | awk "/^Device:/{kernel=\"\"} /^Kernel:/{kernel=\$2} /^Capabilities:/{if (\$0 ~ /touch/ && !found) {print kernel; found=1}}")
[ -n "$dev" ] || { echo "no touchscreen device found" >&2; exit 1; }
'

case "$MODE" in
telemetry)
	upload_telemetry
	echo "==> sampling telemetry for ${SECONDS_ARG}s; reproduce the stutter/gesture now"
	"$SSH" --root "rm -f /tmp/bigos-phosh-telemetry.json; python3 /tmp/bigos-phosh-telemetry.py $SECONDS_ARG /tmp/bigos-phosh-telemetry.json" | tee "$OUT/telemetry.txt"
	fetch_many bigos-phosh-telemetry.json
	mv "$OUT/bigos-phosh-telemetry.json" "$OUT/telemetry.json"
	"$SSH" --root 'rm -f /tmp/bigos-phosh-telemetry.json'
	;;
perf)
	echo "==> perf sampling phosh+phoc for ${SECONDS_ARG}s; reproduce the stutter now"
	"$SSH" --root "set -eu
pids=\$(for n in phosh phoc; do pgrep -u bigos -x \"\$n\" || true; done | paste -sd, -)
[ -n \"\$pids\" ] || { echo 'phosh or phoc is not running' >&2; exit 1; }
rm -f /tmp/bigos-phosh-perf.data /tmp/bigos-phosh-perf.txt
perf record -q -F 99 -g --call-graph dwarf,16384 -e cycles -p \"\$pids\" -o /tmp/bigos-phosh-perf.data -- sleep $SECONDS_ARG
perf report -i /tmp/bigos-phosh-perf.data --stdio --no-children --sort comm,pid,symbol,dso --percent-limit 1 > /tmp/bigos-phosh-perf.txt 2>&1 || true"
	fetch_many bigos-phosh-perf.data bigos-phosh-perf.txt
	"$SSH" --root 'rm -f /tmp/bigos-phosh-perf.data /tmp/bigos-phosh-perf.txt'
	head -100 "$OUT/perf.txt"
	echo "==> full data: $OUT/perf.data"
	;;
touch)
	echo "==> capturing touch events for ${SECONDS_ARG}s; touch/swipe the screen now"
	"$SSH" --root "set -u
$touch_dev_snippet
rm -f /tmp/bigos-touch.yml
libinput record --output-file /tmp/bigos-touch.yml \"\$dev\" >/tmp/bigos-touch-rec.log 2>&1 &
rp=\$!
for i in \$(seq 1 40); do [ -e /tmp/bigos-touch.yml ] && break; sleep 0.05; done
trap 'kill -INT \$rp 2>/dev/null || true; wait \$rp 2>/dev/null || true' EXIT
stdbuf -oL timeout -s TERM $SECONDS_ARG libinput debug-events --device \"\$dev\" --verbose 2>&1 || true
kill -INT \$rp 2>/dev/null || true
wait \$rp 2>/dev/null || true" | tee "$OUT/touch-events.txt"
	fetch_root /tmp/bigos-touch.yml "$OUT/touch-raw.yml"
	"$SSH" --root 'rm -f /tmp/bigos-touch.yml /tmp/bigos-touch-rec.log'
	echo "==> raw evdev recording: $OUT/touch-raw.yml"
	echo "    (replay with: libinput replay $OUT/touch-raw.yml on the phone)"
	;;
all)
	upload_telemetry
	echo "==> capturing ${SECONDS_ARG}s: perf + thread/GPU telemetry + touch; reproduce the stutter now"
	"$SSH" --root "set -eu
$touch_dev_snippet
start=\$(date +%s)
pids=\$(for n in phosh phoc; do pgrep -u bigos -x \"\$n\" || true; done | paste -sd, -)
[ -n \"\$pids\" ] || { echo 'phosh or phoc is not running' >&2; exit 1; }
rm -f /tmp/bigos-phosh-perf.data /tmp/bigos-phosh-telemetry.txt /tmp/bigos-phosh-telemetry.json \
      /tmp/bigos-phosh-perf.txt /tmp/bigos-touch.yml /tmp/bigos-touch-events.txt \
      /tmp/bigos-touch-rec.log /tmp/bigos-profile-journal.txt
python3 /tmp/bigos-phosh-telemetry.py $SECONDS_ARG /tmp/bigos-phosh-telemetry.json > /tmp/bigos-phosh-telemetry.txt 2>&1 &
tp=\$!
libinput record --output-file /tmp/bigos-touch.yml \"\$dev\" >/tmp/bigos-touch-rec.log 2>&1 &
rp=\$!
for i in \$(seq 1 40); do [ -e /tmp/bigos-touch.yml ] && break; sleep 0.05; done
stdbuf -oL timeout -s TERM $SECONDS_ARG libinput debug-events --device \"\$dev\" --verbose > /tmp/bigos-touch-events.txt 2>&1 &
dp=\$!
perf record -q -F 99 -g --call-graph dwarf,16384 -e cycles -p \"\$pids\" -o /tmp/bigos-phosh-perf.data -- sleep $SECONDS_ARG
wait \$tp || true
kill -INT \$rp 2>/dev/null || true
wait \$rp 2>/dev/null || true
wait \$dp || true
perf report -i /tmp/bigos-phosh-perf.data --stdio --no-children --sort comm,pid,symbol,dso --percent-limit 1 > /tmp/bigos-phosh-perf.txt 2>&1 || true
journalctl -b _UID=1000 --since \"@\$start\" --no-pager -o short-iso 2>/dev/null | grep -iE 'libinput|wl_touch|gesture|configures|timeout' > /tmp/bigos-profile-journal.txt || true"
	fetch_many bigos-phosh-perf.data bigos-phosh-perf.txt bigos-phosh-telemetry.txt \
		bigos-phosh-telemetry.json bigos-touch.yml bigos-touch-events.txt \
		bigos-profile-journal.txt
	mv "$OUT/bigos-phosh-perf.data" "$OUT/perf.data"
	mv "$OUT/bigos-phosh-perf.txt" "$OUT/perf.txt"
	mv "$OUT/bigos-phosh-telemetry.txt" "$OUT/telemetry.txt"
	mv "$OUT/bigos-phosh-telemetry.json" "$OUT/telemetry.json"
	mv "$OUT/bigos-touch.yml" "$OUT/touch-raw.yml"
	mv "$OUT/bigos-touch-events.txt" "$OUT/touch-events.txt"
	mv "$OUT/bigos-profile-journal.txt" "$OUT/journal.txt"
	"$SSH" --root 'rm -f /tmp/bigos-phosh-perf.data /tmp/bigos-phosh-telemetry.txt \
		/tmp/bigos-phosh-telemetry.json /tmp/bigos-phosh-perf.txt /tmp/bigos-touch.yml \
		/tmp/bigos-touch-events.txt /tmp/bigos-touch-rec.log /tmp/bigos-profile-journal.txt'
	echo
	cat "$OUT/telemetry.txt"
	echo
	echo "==> perf (CPU stacks)"
	head -100 "$OUT/perf.txt"
	echo
	echo "==> touch: $(wc -l < "$OUT/touch-events.txt") libinput event lines, raw in touch-raw.yml"
	if [ -s "$OUT/journal.txt" ]; then
		echo "==> journal input/stutter lines"
		cat "$OUT/journal.txt"
	fi
	;;
gdb)
	echo "==> gdb all-thread backtraces"
	"$SSH" --root 'for name in phosh phoc; do
	pid=$(pgrep -u bigos -x "$name" | head -1 || true)
	echo "==== $name (${pid:-not running}) ===="
	[ -n "$pid" ] || continue
	timeout 20 gdb -q -batch -p "$pid" \
		-ex "set pagination off" \
		-ex "info threads" \
		-ex "thread apply all bt 12" 2>&1 || true
done' | tee "$OUT/gdb.txt"
	;;
esac

if [ -x "$ROOT/scripts/dev/phosh-profile-report.py" ]; then
	python3 "$ROOT/scripts/dev/phosh-profile-report.py" "$OUT" >/dev/null && \
		echo "==> visual report: $OUT/report.html"
fi
