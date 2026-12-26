#!/bin/bash
# Build and sign the simple sandboxed bigOS Music app bundle.
#
# Usage:
#   scripts/dev/build-music-bundle.sh
#
# Output: build/bigos-apps/com.bigos.music/ ready for bigos-appctl install.
set -euo pipefail
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
OUT_ROOT=${BIGOS_APP_OUT:-$ROOT/build/bigos-apps}
MINISIGN=${MINISIGN:-$(command -v minisign || true)}
[ -n "$MINISIGN" ] || MINISIGN=$ROOT/build/dev/minisign
[ -x "$MINISIGN" ] || { echo "build-music-bundle: minisign not found (set MINISIGN=)" >&2; exit 1; }
KEY=${BIGOS_APP_SIGNING_KEY:-$ROOT/build/dev/app_ed25519}
[ -s "$KEY" ] || { echo "build-music-bundle: missing signing key $KEY" >&2; exit 1; }
SRC=$ROOT/apps/music
APP_ID=com.bigos.music
OUT=$OUT_ROOT/$APP_ID

rm -rf "$OUT"
mkdir -p "$OUT"
cp -a "$SRC/manifest.json" "$SRC/main.py" "$SRC/share" "$OUT/"
chmod 755 "$OUT/main.py"
python3 - "$OUT/main.py" <<'PY'
import sys
from pathlib import Path
source = Path(sys.argv[1]).read_text()
compile(source, sys.argv[1], "exec")
PY
"$MINISIGN" -S -W -s "$KEY" -m "$OUT/manifest.json" -x "$OUT/manifest.json.minisig" >/dev/null
echo "signed bundle: $OUT"
