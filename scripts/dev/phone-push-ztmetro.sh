#!/bin/bash
# Fast native rebuild + install of ztmetro and its apps on a dev-profile
# starlte over the admin/key SSH link. No password, no image rebuild.
#   scripts/dev/phone-push-ztmetro.sh [--no-restart]
set -euo pipefail
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
SSH="$ROOT/scripts/dev/phone-ssh.sh"
RESTART=1
[ "${1:-}" = "--no-restart" ] && RESTART=0
tar cf - -C "$ROOT/ztmetro" --exclude=ref . | "$SSH" '
set -e
D=$HOME/bigos-dev/ztmetro
mkdir -p "$D"
tar xf - -C "$D"
cd "$D"
make -j"$(nproc)" 2>&1 | grep -E "error|Error|warning: " | head -60 || true
test -x ztmetro
sudo -n make install >/tmp/bigos-dev-install.log
tail -3 /tmp/bigos-dev-install.log
'
if [ "$RESTART" = 1 ]; then
	"$SSH" --root 'systemctl restart greetd'
	echo "ztmetro rebuilt and greetd restarted"
else
	echo "ztmetro rebuilt/installed (greetd not restarted)"
fi
