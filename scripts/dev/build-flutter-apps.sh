#!/bin/bash
# Build and sign one or more sandboxed Flutter apps for the current host arch.
# Flutter 3.47 cannot cross-build Linux x64 -> arm64, so run this on an arm64
# builder (or on the phone itself) for starlte, and on x64 for dev/nested.
#
# Requires: Flutter 3.47.x, minisign, and build/dev/app_ed25519 (or
# BIGOS_APP_SIGNING_KEY). Private signing keys stay gitignored in build/.
set -euo pipefail
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
FLUTTER=${FLUTTER:-$(command -v flutter || true)}
[ -n "$FLUTTER" ] || { echo "build-flutter-apps: flutter not found (set FLUTTER=)" >&2; exit 1; }
MINISIGN=${MINISIGN:-$(command -v minisign || true)}
[ -n "$MINISIGN" ] || MINISIGN=$ROOT/build/dev/minisign
[ -x "$MINISIGN" ] || { echo "build-flutter-apps: minisign not found (set MINISIGN=)" >&2; exit 1; }
KEY=${BIGOS_APP_SIGNING_KEY:-$ROOT/build/dev/app_ed25519}
[ -s "$KEY" ] || { echo "build-flutter-apps: missing signing key $KEY" >&2; exit 1; }

APPS=("$@")
[ "${#APPS[@]}" -gt 0 ] || APPS=(updater)

for app in "${APPS[@]}"; do
	dir="$ROOT/apps/$app"
	[ -f "$dir/pubspec.yaml" ] || { echo "missing Flutter app: $dir" >&2; exit 1; }
	(cd "$dir" && "$FLUTTER" pub get && "$FLUTTER" build linux --release --no-tree-shake-icons)
	bundle=$(find "$dir/build/linux" -maxdepth 4 -type d -path '*/release/bundle' -print -quit)
	[ -d "$bundle" ] || { echo "build produced no release bundle for $app" >&2; exit 1; }
	read -r app_id entrypoint < <(python3 - "$dir/manifest.json" <<'PY'
import json, sys
m = json.load(open(sys.argv[1]))
print(m["app_id"], m["entrypoint"])
PY
)
	out="$ROOT/build/bigos-apps/$app_id"
	rm -rf "$out"
	mkdir -p "$out"
	cp -a "$bundle/." "$out/"
	cp "$dir/manifest.json" "$out/manifest.json"
	[ -d "$dir/share" ] && cp -a "$dir/share" "$out/share"
	[ -x "$out/$entrypoint" ] || chmod 755 "$out/$entrypoint"
	"$MINISIGN" -S -W -s "$KEY" -m "$out/manifest.json" -x "$out/manifest.json.minisig" >/dev/null
	echo "signed bundle: $out"
done
