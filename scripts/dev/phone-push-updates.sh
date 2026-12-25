#!/bin/bash
# Dev real-phone build/deploy for the Updates app + updater daemon.
# Builds arm64 natively on the S9's aarch64 Flutter SDK, signs on the host
# (private keys never go to the phone), deploys the root service and installs
# the signed app with bigos-appctl.
#
# Requires the arm64 Flutter SDK at /home/bigos/flutter on the phone (or
# PHONE_FLUTTER=...), and build/dev/{app,update}_ed25519 keys.
set -euo pipefail
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
SSH="$ROOT/scripts/dev/phone-ssh.sh"
PHONE_FLUTTER=${PHONE_FLUTTER:-/home/bigos/flutter/bin/flutter}
REMOTE_SRC=${REMOTE_SRC:-/home/bigos/bigos-dev/updates-src}
MINISIGN=${MINISIGN:-$(command -v minisign || true)}
[ -n "$MINISIGN" ] || MINISIGN=$ROOT/build/dev/minisign
[ -x "$MINISIGN" ] || { echo "phone-push-updates: minisign not found (set MINISIGN=)" >&2; exit 1; }
APP_KEY=${BIGOS_APP_SIGNING_KEY:-$ROOT/build/dev/app_ed25519}
UPDATE_PUB=${BIGOS_UPDATE_PUBKEY:-$ROOT/build/dev/update_ed25519.pub}
APP_PUB=${BIGOS_APP_PUBKEY:-$ROOT/build/dev/app_ed25519.pub}
[ -s "$APP_KEY" ] && [ -s "$UPDATE_PUB" ] && [ -s "$APP_PUB" ] || {
	echo "phone-push-updates: missing dev keys under build/dev/" >&2; exit 1; }

echo "==> push sources to $REMOTE_SRC"
tar -cf - -C "$ROOT" --exclude='.dart_tool' --exclude='.idea' --exclude='build' \
	--exclude='*.iml' --exclude='linux/flutter/ephemeral' \
	apps/updater sdk/flutter/plugins/bigos_update |
	"$SSH" --root "set -eu; rm -rf '$REMOTE_SRC'; mkdir -p '$REMOTE_SRC'; tar -xf - -C '$REMOTE_SRC'; chown -R bigos:bigos '$REMOTE_SRC'"

echo "==> build arm64 Flutter bundle on the phone"
"$SSH" --root "set -eu
nmcli radio wifi on >/dev/null 2>&1 || true
rm -rf '$REMOTE_SRC/apps/updater/.dart_tool' '$REMOTE_SRC/apps/updater/build' '$REMOTE_SRC/sdk/flutter/plugins/bigos_update/.dart_tool'
chown -R bigos:bigos '$REMOTE_SRC'
sudo -n -u bigos env HOME=/home/bigos CI=true PATH=/home/bigos/flutter/bin:/usr/local/bin:/usr/bin:/bin sh -c \"cd '$REMOTE_SRC/apps/updater' && '$PHONE_FLUTTER' pub get && '$PHONE_FLUTTER' build linux --release --no-tree-shake-icons\" 2>&1 | tail -40"

OUT="$ROOT/build/bigos-apps/com.bigos.updates"
rm -rf "$OUT"
mkdir -p "$OUT"
"$SSH" --root "tar -C '$REMOTE_SRC/apps/updater/build/linux/arm64/release/bundle' -cf - ." |
	tar -C "$OUT" -xf -
cp "$ROOT/apps/updater/manifest.json" "$OUT/manifest.json"
cp -a "$ROOT/apps/updater/share" "$OUT/share"
chmod 755 "$OUT/bigos_updates"
"$MINISIGN" -S -W -s "$APP_KEY" -m "$OUT/manifest.json" -x "$OUT/manifest.json.minisig" >/dev/null
echo "==> signed bundle: $OUT"

echo "==> deploy updater daemon and app"
DEPLOY=$(mktemp -d)
trap 'rm -rf "$DEPLOY"' EXIT
mkdir -p "$DEPLOY/bigos" "$DEPLOY/rootfs/overlay/usr/local/bin" \
	"$DEPLOY/rootfs/overlay/etc/systemd/system" "$DEPLOY/rootfs/overlay/etc/bigos" \
	"$DEPLOY/rootfs/overlay/etc/tmpfiles.d" "$DEPLOY/keys"
cp "$ROOT"/bigos/{manifest,sandbox,launcher,appctl,accounts,updater,updater_daemon}.py "$DEPLOY/bigos/"
cp "$ROOT"/rootfs/overlay/usr/local/bin/{bigos-updated,bigos-app-launch} "$DEPLOY/rootfs/overlay/usr/local/bin/"
cp "$ROOT"/rootfs/overlay/etc/systemd/system/{bigos-updated.service,bigos-app@.service} "$DEPLOY/rootfs/overlay/etc/systemd/system/"
cp "$ROOT/rootfs/overlay/etc/bigos/update.conf" "$DEPLOY/rootfs/overlay/etc/bigos/"
cp "$ROOT/rootfs/overlay/etc/tmpfiles.d/50-bigos-updates.conf" "$DEPLOY/rootfs/overlay/etc/tmpfiles.d/"
cp "$UPDATE_PUB" "$DEPLOY/keys/update.pub"
cp "$APP_PUB" "$DEPLOY/keys/app.pub"
printf 'samsung-starlte\n' > "$DEPLOY/device"
tr -d ' \n' < "$ROOT/VERSION" > "$DEPLOY/version"; printf '\n' >> "$DEPLOY/version"

tar -cf - -C "$DEPLOY" . | "$SSH" --root "set -eu
T=\$(mktemp -d); trap 'rm -rf \"\$T\"' EXIT
tar -xf - -C \"\$T\"
install -Dm644 \"\$T\"/bigos/*.py -t /usr/local/lib/bigos/
install -Dm755 \"\$T\"/rootfs/overlay/usr/local/bin/bigos-updated /usr/local/bin/bigos-updated
install -Dm755 \"\$T\"/rootfs/overlay/usr/local/bin/bigos-app-launch /usr/local/bin/bigos-app-launch
install -Dm644 \"\$T\"/rootfs/overlay/etc/systemd/system/bigos-updated.service /etc/systemd/system/bigos-updated.service
install -Dm644 \"\$T\"/rootfs/overlay/etc/systemd/system/bigos-app@.service /etc/systemd/system/bigos-app@.service
[ -f /etc/bigos/update.conf ] || install -Dm644 \"\$T\"/rootfs/overlay/etc/bigos/update.conf /etc/bigos/update.conf
install -Dm644 \"\$T\"/rootfs/overlay/etc/tmpfiles.d/50-bigos-updates.conf /etc/tmpfiles.d/50-bigos-updates.conf
install -Dm644 \"\$T\"/keys/update.pub /etc/bigos/update-keys/bigos.pub
install -Dm644 \"\$T\"/keys/app.pub /etc/bigos/trusted-keys/bigos.pub
install -Dm644 \"\$T\"/device /etc/bigos/device
install -Dm644 \"\$T\"/version /etc/bigos/version
install -d -m755 /run/bigos-updates /var/lib/bigos/updates
install -d -m711 /var/lib/bigos/apps
systemctl daemon-reload
systemctl enable --now bigos-updated.service >/dev/null
systemctl restart bigos-updated.service
"

tar -cf - -C "$OUT" . | "$SSH" --root "set -eu
rm -rf /tmp/com.bigos.updates; mkdir -p /tmp/com.bigos.updates
tar -xf - -C /tmp/com.bigos.updates
systemctl stop bigos-app@com.bigos.updates.service 2>/dev/null || true
bigos-appctl install --bundle /tmp/com.bigos.updates --manifest /tmp/com.bigos.updates/manifest.json --pubkey-dir /etc/bigos/trusted-keys >/dev/null
rm -rf /tmp/com.bigos.updates
systemctl daemon-reload
systemctl reset-failed bigos-app@com.bigos.updates.service 2>/dev/null || true
systemctl start bigos-app@com.bigos.updates.service || true
"
"$SSH" --root 'systemctl is-active bigos-updated.service bigos-app@com.bigos.updates.service || true'
