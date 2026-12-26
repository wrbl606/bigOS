#!/bin/bash
# Build and sign the starter GNOME sandbox bundle pilot (apps/gnome/*).
#
# The app binaries come from the matching Arch Linux ARM packages (installed
# on the phone or staged in a directory). Shared libraries, GSettings schemas,
# icons and translations stay in read-only /usr inside the bigOS sandbox.
#
# Usage:
#   GNOME_BIN_DIR=build/gnome-bins scripts/dev/build-gnome-bundles.sh [bin_dir]
#   scripts/dev/build-gnome-bundles.sh /path/to/binaries
#
# Output: build/bigos-apps/<app_id>/ ready for bigos-appctl install.
set -euo pipefail
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
BIN_DIR=${1:-${GNOME_BIN_DIR:-$ROOT/build/gnome-bins}}
OUT_ROOT=${BIGOS_APP_OUT:-$ROOT/build/bigos-apps}
MINISIGN=${MINISIGN:-$(command -v minisign || true)}
[ -n "$MINISIGN" ] || MINISIGN=$ROOT/build/dev/minisign
[ -x "$MINISIGN" ] || { echo "build-gnome-bundles: minisign not found (set MINISIGN=)" >&2; exit 1; }
KEY=${BIGOS_APP_SIGNING_KEY:-$ROOT/build/dev/app_ed25519}
[ -s "$KEY" ] || { echo "build-gnome-bundles: missing signing key $KEY" >&2; exit 1; }
[ -d "$BIN_DIR" ] || { echo "build-gnome-bundles: missing binary directory $BIN_DIR" >&2; exit 1; }

# slug:binary-name
APPS=(
	calculator:gnome-calculator
	clocks:gnome-clocks
	text-editor:gnome-text-editor
	loupe:loupe
	weather:gnome-weather
)

for spec in "${APPS[@]}"; do
	slug=${spec%%:*}
	bin=${spec#*:}
	src="$ROOT/apps/gnome/$slug"
	[ -f "$src/manifest.json" ] || { echo "missing $src/manifest.json" >&2; exit 1; }
	[ -x "$BIN_DIR/$bin" ] || { echo "missing executable $BIN_DIR/$bin (copy from /usr/bin/$bin)" >&2; exit 1; }
	app_id=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["app_id"])' "$src/manifest.json")
	out="$OUT_ROOT/$app_id"
	rm -rf "$out"
	mkdir -p "$out/bin" "$out/share"
	cp -a "$src/." "$out/"
	# Resolve symlinks (e.g. /usr/bin/gnome-weather) and keep the app inside
	# the signed bundle.
	cp -L "$BIN_DIR/$bin" "$out/bin/$bin"
	chmod 755 "$out/bin/launch" "$out/bin/$bin"
	"$MINISIGN" -S -W -s "$KEY" -m "$out/manifest.json" -x "$out/manifest.json.minisig" >/dev/null
	echo "signed bundle: $out ($bin)"
done
