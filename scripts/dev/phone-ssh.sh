#!/bin/bash
# SSH to a dev-profile starlte phone over the USB link as the key-only admin
# account.   scripts/dev/phone-ssh.sh [--root] [command...]
# --root runs the command through sudo -n (dev image: admin has NOPASSWD).
set -euo pipefail
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
KEY=${BIGOS_DEV_KEY:-$ROOT/build/dev/admin_ed25519}
PHONE=${PHONE:-172.16.42.1}
USER=${BIGOS_DEV_USER:-admin}
[ -s "$KEY" ] || { echo "missing dev key $KEY" >&2; exit 1; }
if [ "${1:-}" = "--root" ]; then
	shift
	if [ "$#" -gt 0 ]; then
		# One root shell for the whole command: `sudo -n cmd; other` would
		# leave everything after the separator running as admin.
		cmd=$*
		quoted=${cmd//\'/\'\\\'\'}
		set -- "sudo -n sh -c '$quoted'"
	else
		set -- "sudo -n -i"
	fi
fi
exec ssh -i "$KEY" -o IdentitiesOnly=yes -o StrictHostKeyChecking=no \
	-o UserKnownHostsFile=/dev/null -o ConnectTimeout=5 \
	"$USER@$PHONE" "$@"
