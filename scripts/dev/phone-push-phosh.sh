#!/bin/bash
# Fast native rebuild + install of the bigOS Phosh fork on a dev-profile S9.
# The source is synced to the phone, built incrementally there with meson/ninja
# (debugoptimized, symbols kept), installed to /usr and Phosh is restarted.
#
#   scripts/dev/phone-push-phosh.sh [--no-restart] [--source PATH]
#
# PHOSH_SRC overrides the source tree; by default the sibling fork checkout is
# used when present, otherwise the bigOS submodule third_party/phosh.
set -euo pipefail
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
SSH="$ROOT/scripts/dev/phone-ssh.sh"
RESTART=1
SRC=${PHOSH_SRC:-}
while [ "$#" -gt 0 ]; do
	case "$1" in
	--no-restart) RESTART=0; shift ;;
	--source) SRC=${2:?--source needs a path}; shift 2 ;;
	-h|--help) sed -n '2,12p' "$0"; exit 0 ;;
	*) echo "usage: scripts/dev/phone-push-phosh.sh [--no-restart] [--source PATH]" >&2; exit 2 ;;
	esac
done
if [ -z "$SRC" ]; then
	if [ -f "$ROOT/../phosh/meson.build" ]; then
		SRC=$(cd "$ROOT/../phosh" && pwd)
	else
		SRC="$ROOT/third_party/phosh"
	fi
fi
[ -f "$SRC/meson.build" ] || {
	echo "phone-push-phosh: no Phosh source at $SRC" >&2
	echo "  git submodule update --init third_party/phosh  (or set PHOSH_SRC)" >&2
	exit 1
}
echo "==> Phosh source: $SRC"

echo "==> sync source to phone"
tar -cf - -C "$SRC" --exclude=.git --exclude=build \
	--exclude=subprojects/libcall-ui --exclude=subprojects/gvc . |
	"$SSH" 'set -eu
D=$HOME/bigos-dev/phosh
mkdir -p "$D"
tar -xf - -C "$D"'

echo "==> build on phone"
"$SSH" 'set -eu
export PATH=/usr/local/bin:/usr/bin:/bin
D=$HOME/bigos-dev/phosh
cd "$D"
if [ ! -f build/build.ninja ]; then
	meson setup build --prefix=/usr --libexecdir=/usr/lib/phosh \
		--buildtype=debugoptimized -Dtests=false -Dphoc_tests=disabled \
		-Dman=false -Dtools=false
fi
ninja -C build
'

echo "==> install"
"$SSH" 'set -eu
D=$HOME/bigos-dev/phosh
rm -rf "$D/stage"
DESTDIR="$D/stage" meson install -C "$D/build" --no-rebuild >/dev/null
'
"$SSH" --root 'set -eu
D=/home/admin/bigos-dev/phosh
cp -a --no-preserve=ownership "$D/stage/usr/." /usr/
glib-compile-schemas /usr/share/glib-2.0/schemas
rm -rf "$D/stage"
'
"$SSH" --root 'file /usr/lib/phosh/phosh; readelf -S /usr/lib/phosh/phosh 2>/dev/null | grep -q "\.debug_info" && echo "debug symbols: present" || echo "debug symbols: missing"'

if [ "$RESTART" = 1 ]; then
	echo "==> restarting Phosh session"
	"$SSH" --root 'set -eu
old=$(pgrep -u bigos -x phosh | head -1 || true)
start=$(date +%s)
zboot-session phosh >/dev/null
for i in $(seq 1 80); do
	sleep 0.5
	new=$(pgrep -u bigos -x phosh | head -1 || true)
	if [ -n "$new" ] && [ "$new" != "$old" ] && \
	   journalctl -b _UID=1000 --since "@$start" --no-pager -o cat 2>/dev/null | grep -q "Phosh ready"; then
		echo "Phosh restarted: pid ${old:-?} -> $new"
		exit 0
	fi
done
echo "Phosh did not become ready; recent user journal:" >&2
journalctl -b _UID=1000 -n 40 --no-pager -o short-iso >&2 || true
exit 1'
else
	echo "Phosh rebuilt/installed (session not restarted)"
fi
