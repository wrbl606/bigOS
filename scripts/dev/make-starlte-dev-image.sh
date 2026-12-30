#!/bin/bash
# Make a fast developer copy of an already-built starlte root image:
#   - profile=dev
#   - key-only admin SSH (authorized_keys from build/dev/admin_ed25519.pub)
#   - dev-only passwordless sudo for admin (never written to prod images)
#   - first-boot PIN seed, so the phone comes up provisioned without a keypad
#   - latest hwguard/firstboot/splash unit fixes and ztos-pinpad
#
# Usage: scripts/dev/make-starlte-dev-image.sh [source.img] [output.img]
# Then flash root-dev.img to USERDATA from TWRP (or patch a live phone from TWRP).
set -euo pipefail
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
SRC=${1:-$ROOT/build/ztos/starlte/root.img}
OUT=${2:-$ROOT/build/ztos/starlte/root-dev.img}
KEY=${BIGOS_DEV_KEY:-$ROOT/build/dev/admin_ed25519}
PUB=${KEY}.pub
SEED=${BIGOS_DEV_SEED:-$ROOT/build/dev/firstboot.seed}

[ -s "$SRC" ] || { echo "missing source image: $SRC" >&2; exit 1; }
[ -s "$PUB" ] || { echo "missing dev public key: $PUB (generate: ssh-keygen -t ed25519 -N '' -f $KEY)" >&2; exit 1; }
[ -s "$SEED" ] || { echo "missing first-boot seed: $SEED (e.g. printf 'pin:2137\\n' > $SEED; chmod 600 $SEED)" >&2; exit 1; }

TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
printf 'dev\n' > "$TMP/profile"
printf 'Defaults tty_tickets\nDefaults timestamp_timeout=5\nadmin ALL=(ALL:ALL) NOPASSWD: ALL\n' > "$TMP/sudoers"
printf 'AllowUsers admin\n' > "$TMP/sshd-allow"
python3 - "$ROOT" "$TMP/accounts.toml" <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from bigos import accounts
Path(sys.argv[2]).write_text(accounts.render_accounts_toml("bigos", "admin", True))
PY

if [ "$(readlink -f "$SRC")" = "$(readlink -f "$OUT" 2>/dev/null || true)" ]; then
	echo "output must differ from source" >&2; exit 1
fi
echo "copying $SRC -> $OUT"
cp --sparse=always --reflink=auto "$SRC" "$OUT"

exists() { debugfs -R "stat $1" "$OUT" 2>/dev/null | grep -q '^Inode:'; }
is_dir() { debugfs -R "stat $1" "$OUT" 2>/dev/null | grep -q 'Type: directory'; }
CMDS=$TMP/debugfs.cmds
: > "$CMDS"
printf 'samsung-starlte\n' > "$TMP/device"
tr -d ' \n' < "$ROOT/VERSION" > "$TMP/version"
printf '\n' >> "$TMP/version"
put() { # remote local mode uid gid
	local remote=$1 local=$2 mode=$3 uid=$4 gid=$5
	{ exists "$remote" && echo "rm $remote" >> "$CMDS"; } || true
	printf 'write %s %s\nsif %s mode %s\nsif %s uid %s\nsif %s gid %s\n' \
		"$local" "$remote" "$remote" "$mode" "$remote" "$uid" "$remote" "$gid" >> "$CMDS"
}
rmfile() { { exists "$1" && echo "rm $1" >> "$CMDS"; } || true; }

# Latest fixes developed after root.img was built.
put /usr/local/lib/bigos/firstboot.py "$ROOT/bigos/firstboot.py" 0100644 0 0
# Updater service, media fallback modules, client modules and device identity.
for mod in manifest.py sandbox.py launcher.py appctl.py accounts.py updater.py updater_daemon.py wwan_bridge.py perf_bridge.py appfiles.py appdesktop.py busproxy.py mediad.py mediad_daemon.py avrcp.py media_keys.py mtp.py usbmode.py usb_agent.py session_lock.py; do
	put "/usr/local/lib/bigos/$mod" "$ROOT/bigos/$mod" 0100644 0 0
done
if ! is_dir /usr/local/lib/bigos/bin; then
	printf 'mkdir /usr/local/lib/bigos/bin\nsif /usr/local/lib/bigos/bin mode 040755\nsif /usr/local/lib/bigos/bin uid 0\nsif /usr/local/lib/bigos/bin gid 0\n' >> "$CMDS"
fi
put /usr/local/lib/bigos/bin/bigos-mediad "$ROOT/prebuilts/mediad/bigos-mediad" 0100755 0 0
put /usr/local/bin/bigos-mediad "$ROOT/rootfs/overlay/usr/local/bin/bigos-mediad" 0100755 0 0
put /etc/systemd/user/bigos-mediad.service "$ROOT/rootfs/overlay/etc/systemd/user/bigos-mediad.service" 0100644 0 0
put /etc/wireplumber/wireplumber.conf.d/60-bigos-bluetooth.conf "$ROOT/rootfs/overlay/etc/wireplumber/wireplumber.conf.d/60-bigos-bluetooth.conf" 0100644 0 0
put /usr/local/bin/bigos-updated "$ROOT/rootfs/overlay/usr/local/bin/bigos-updated" 0100755 0 0
put /usr/local/bin/bigos-app-launch "$ROOT/rootfs/overlay/usr/local/bin/bigos-app-launch" 0100755 0 0
put /usr/local/bin/bigos-app-files "$ROOT/rootfs/overlay/usr/local/bin/bigos-app-files" 0100755 0 0
put /usr/local/bin/bigos-app-policy "$ROOT/rootfs/overlay/usr/local/bin/bigos-app-policy" 0100755 0 0
put /etc/systemd/system/bigos-app-policy.service \
	"$ROOT/rootfs/overlay/etc/systemd/system/bigos-app-policy.service" 0100644 0 0
put /usr/local/bin/bigos-mtpd "$ROOT/rootfs/overlay/usr/local/bin/bigos-mtpd" 0100755 0 0
put /usr/local/bin/bigos-usbd "$ROOT/rootfs/overlay/usr/local/bin/bigos-usbd" 0100755 0 0
put /usr/local/bin/bigos-usb-mode "$ROOT/rootfs/overlay/usr/local/bin/bigos-usb-mode" 0100755 0 0
put /usr/local/bin/bigos-usb-agent "$ROOT/rootfs/overlay/usr/local/bin/bigos-usb-agent" 0100755 0 0
put /etc/systemd/system/bigos-usbd.service \
	"$ROOT/rootfs/overlay/etc/systemd/system/bigos-usbd.service" 0100644 0 0
put /etc/systemd/user/bigos-usb-agent.service \
	"$ROOT/rootfs/overlay/etc/systemd/user/bigos-usb-agent.service" 0100644 0 0
put /usr/local/sbin/zboot-usb-gadget \
	"$ROOT/rootfs/overlay/usr/local/sbin/zboot-usb-gadget" 0100755 0 0
put /usr/local/bin/bigos-wwan-bridge "$ROOT/rootfs/overlay/usr/local/bin/bigos-wwan-bridge" 0100755 0 0
put /etc/systemd/system/bigos-wwan-bridge.service \
	"$ROOT/rootfs/overlay/etc/systemd/system/bigos-wwan-bridge.service" 0100644 0 0
put /usr/local/bin/bigos-perf-bridge "$ROOT/rootfs/overlay/usr/local/bin/bigos-perf-bridge" 0100755 0 0
put /etc/systemd/system/bigos-perf-bridge.service \
	"$ROOT/rootfs/overlay/etc/systemd/system/bigos-perf-bridge.service" 0100644 0 0
put /usr/share/dbus-1/system.d/org.freedesktop.ModemManager1.conf \
	"$ROOT/rootfs/overlay/usr/share/dbus-1/system.d/org.freedesktop.ModemManager1.conf" 0100644 0 0
put /usr/local/bin/bigos-denial-session "$ROOT/rootfs/overlay/usr/local/bin/bigos-denial-session" 0100755 0 0
put /usr/local/sbin/zboot-session "$ROOT/rootfs/overlay/usr/local/sbin/zboot-session" 0100755 0 0
put /etc/systemd/system/bigos-updated.service \
	"$ROOT/rootfs/overlay/etc/systemd/system/bigos-updated.service" 0100644 0 0
put /etc/systemd/system/bigos-app@.service \
	"$ROOT/rootfs/overlay/etc/systemd/system/bigos-app@.service" 0100644 0 0
put /usr/local/bin/bigos-dbus-proxy "$ROOT/rootfs/overlay/usr/local/bin/bigos-dbus-proxy" 0100755 0 0
put "/etc/systemd/system/bigos-dbus-proxy@.service" \
	"$ROOT/rootfs/overlay/etc/systemd/system/bigos-dbus-proxy@.service" 0100644 0 0
put /etc/tmpfiles.d/50-bigos-updates.conf \
	"$ROOT/rootfs/overlay/etc/tmpfiles.d/50-bigos-updates.conf" 0100644 0 0
put /etc/bigos/update.conf "$ROOT/rootfs/overlay/etc/bigos/update.conf" 0100644 0 0
put /etc/bigos/device "$TMP/device" 0100644 0 0
put /etc/bigos/version "$TMP/version" 0100644 0 0
if [ -s "${BIGOS_UPDATE_PUBKEY:-$ROOT/build/dev/update_ed25519.pub}" ]; then
	put /etc/bigos/update-keys/bigos.pub "${BIGOS_UPDATE_PUBKEY:-$ROOT/build/dev/update_ed25519.pub}" 0100644 0 0
fi
if [ -s "${BIGOS_APP_PUBKEY:-$ROOT/build/dev/app_ed25519.pub}" ]; then
	put /etc/bigos/trusted-keys/bigos.pub "${BIGOS_APP_PUBKEY:-$ROOT/build/dev/app_ed25519.pub}" 0100644 0 0
fi
put /usr/local/bin/ztos-soundd "$ROOT/rootfs/overlay/usr/local/bin/ztos-soundd" 0100755 0 0
exists /usr/local/bin/zboot-osk && echo "sif /usr/local/bin/zboot-osk mode 0100755" >> "$CMDS"
put /etc/systemd/system/bigos-firstboot.service \
	"$ROOT/rootfs/overlay/etc/systemd/system/bigos-firstboot.service" 0100644 0 0
put /etc/systemd/system/ztos-splash.service \
	"$ROOT/rootfs/overlay/etc/systemd/system/ztos-splash.service" 0100644 0 0
put /etc/systemd/system/bigos-hwguard.service \
	"$ROOT/rootfs/overlay/etc/systemd/system/bigos-hwguard.service" 0100644 0 0
if [ -x "$ROOT/build/ztos-pinpad" ]; then
	put /usr/local/bin/ztos-pinpad "$ROOT/build/ztos-pinpad" 0100755 0 0
fi
# Deploy the current per-core idle module: the old prebuilt left MCT broadcast
# deadlines missed and could strand CPUs in tick_check_broadcast_expired.
put /usr/lib/modules/7.1.0-zboot/extra/zrn-cpuidle.ko \
	"$ROOT/prebuilts/modules/zrn-cpuidle.ko" 0100644 0 0
# Current sensor-hub transport: keeps the hub enable pin high, parks the SPI
# and handshake lines and resets a hub left running by a warm reboot.
put /usr/lib/modules/7.1.0-zboot/extra/zrn-bbd.ko \
	"$ROOT/prebuilts/modules/zrn-bbd.ko" 0100644 0 0
# chown in the image build clears setuid bits; restore the helpers.
for f in /usr/bin/sudo /usr/bin/su /usr/lib/polkit-1/polkit-agent-helper-1 /usr/lib/dbus-1.0/dbus-daemon-launch-helper; do
	exists "$f" && echo "sif $f mode 0104755" >> "$CMDS"
done
if ! is_dir /var/lib/bigos/mediad; then
	printf 'mkdir /var/lib/bigos/mediad\nsif /var/lib/bigos/mediad mode 040700\nsif /var/lib/bigos/mediad uid 1000\nsif /var/lib/bigos/mediad gid 1000\n' >> "$CMDS"
fi
if ! is_dir /etc/bigos/update-keys; then
	printf 'mkdir /etc/bigos/update-keys\n' >> "$CMDS"
fi
if ! is_dir /var/lib/bigos/updates; then
	printf 'mkdir /var/lib/bigos/updates\nsif /var/lib/bigos/updates mode 040755\nsif /var/lib/bigos/updates uid 0\nsif /var/lib/bigos/updates gid 0\n' >> "$CMDS"
fi
# Preserve the existing tmpfiles lines and add updater/mediad directories.
debugfs -R 'dump /etc/tmpfiles.d/bigos.conf' "$OUT" "$TMP/tmpfiles" >/dev/null 2>&1 ||
	printf 'd /run/bigos 0770 root bigos -\nd /run/bigos/app 0770 root bigos -\nd /var/lib/bigos 0755 root root -\nd /var/lib/bigos/apps 0711 root root -\n' > "$TMP/tmpfiles"
grep -q '/var/lib/bigos/mediad' "$TMP/tmpfiles" ||
	printf 'd /var/lib/bigos/mediad 0700 bigos bigos -\n' >> "$TMP/tmpfiles"
grep -q '/run/bigos-updates' "$TMP/tmpfiles" ||
	printf 'd /run/bigos-updates 0755 root root -\n' >> "$TMP/tmpfiles"
grep -q '/var/lib/bigos/updates' "$TMP/tmpfiles" ||
	printf 'd /var/lib/bigos/updates 0755 root root -\n' >> "$TMP/tmpfiles"
put /etc/tmpfiles.d/bigos.conf "$TMP/tmpfiles" 0100644 0 0
# Enable the root updater and cellular status bridge services.
rmfile /etc/systemd/system/multi-user.target.wants/bigos-updated.service
printf 'symlink /etc/systemd/system/multi-user.target.wants/bigos-updated.service /etc/systemd/system/bigos-updated.service\nsif /etc/systemd/system/multi-user.target.wants/bigos-updated.service uid 0\nsif /etc/systemd/system/multi-user.target.wants/bigos-updated.service gid 0\n' >> "$CMDS"
rmfile /etc/systemd/system/multi-user.target.wants/bigos-wwan-bridge.service
printf 'symlink /etc/systemd/system/multi-user.target.wants/bigos-wwan-bridge.service /etc/systemd/system/bigos-wwan-bridge.service\nsif /etc/systemd/system/multi-user.target.wants/bigos-wwan-bridge.service uid 0\nsif /etc/systemd/system/multi-user.target.wants/bigos-wwan-bridge.service gid 0\n' >> "$CMDS"
rmfile /etc/systemd/system/multi-user.target.wants/bigos-perf-bridge.service
printf 'symlink /etc/systemd/system/multi-user.target.wants/bigos-perf-bridge.service /etc/systemd/system/bigos-perf-bridge.service\nsif /etc/systemd/system/multi-user.target.wants/bigos-perf-bridge.service uid 0\nsif /etc/systemd/system/multi-user.target.wants/bigos-perf-bridge.service gid 0\n' >> "$CMDS"
rmfile /etc/systemd/system/multi-user.target.wants/bigos-app-policy.service
printf 'symlink /etc/systemd/system/multi-user.target.wants/bigos-app-policy.service /etc/systemd/system/bigos-app-policy.service\nsif /etc/systemd/system/multi-user.target.wants/bigos-app-policy.service uid 0\nsif /etc/systemd/system/multi-user.target.wants/bigos-app-policy.service gid 0\n' >> "$CMDS"
# The USB gadget is owned by bigos-usbd now.
rmfile /etc/systemd/system/multi-user.target.wants/zboot-usb-gadget.service
rmfile /etc/systemd/system/zboot-usb-gadget.service
rmfile /etc/systemd/system/multi-user.target.wants/bigos-mtpd.service
rmfile /etc/systemd/system/bigos-mtpd.service
rmfile /etc/systemd/system/multi-user.target.wants/bigos-usbd.service
printf 'symlink /etc/systemd/system/multi-user.target.wants/bigos-usbd.service /etc/systemd/system/bigos-usbd.service\nsif /etc/systemd/system/multi-user.target.wants/bigos-usbd.service uid 0\nsif /etc/systemd/system/multi-user.target.wants/bigos-usbd.service gid 0\n' >> "$CMDS"

# bigOS never enables Arch Linux ARM's [alarm]/[aur] repositories.
debugfs -R 'dump /etc/pacman.conf' "$OUT" "$TMP/pacman.conf" >/dev/null 2>&1 || true
if [ -s "$TMP/pacman.conf" ]; then
	python3 - "$TMP/pacman.conf" <<'PYSTRIP'
import re, sys
from pathlib import Path
p = Path(sys.argv[1])
text = p.read_text()
for repo in ("alarm", "aur"):
    text = re.sub(rf"(?ms)^\[{repo}\]\s*$(?:.*?)(?=^\[|\Z)", "", text)
p.write_text(text)
PYSTRIP
	put /etc/pacman.conf "$TMP/pacman.conf" 0100644 0 0
fi
# Development profile and admin access.
put /etc/bigos/profile "$TMP/profile" 0100644 0 0
put /etc/bigos/firstboot.seed "$SEED" 0100600 0 0
put /etc/bigos/accounts.toml "$TMP/accounts.toml" 0100644 0 0
put /etc/sudoers.d/10-admin "$TMP/sudoers" 0100440 0 0
put /etc/ssh/sshd_config.d/20-bigos-allow.conf "$TMP/sshd-allow" 0100644 0 0
if ! is_dir /home/admin/.ssh; then
	printf 'mkdir /home/admin/.ssh\nsif /home/admin/.ssh mode 040700\nsif /home/admin/.ssh uid 1001\nsif /home/admin/.ssh gid 1001\n' >> "$CMDS"
fi
put /home/admin/.ssh/authorized_keys "$PUB" 0100600 1001 1001
rmfile /var/lib/bigos/provisioned

# Enable the shell user's media broker and sound-effects chain, scoped to the
# shell user so admin's user manager does not start a duplicate.
for unit in bigos-mediad ztos-soundd; do
	printf '[Unit]\nConditionUser=bigos\n' > "$TMP/$unit.conf"
	if ! is_dir "/etc/systemd/user/$unit.service.d"; then
		printf 'mkdir /etc/systemd/user/%s.service.d\n' "$unit" >> "$CMDS"
	fi
	put "/etc/systemd/user/$unit.service.d/10-user.conf" "$TMP/$unit.conf" 0100644 0 0
	rmfile "/etc/systemd/user/default.target.wants/$unit.service"
	printf 'symlink /etc/systemd/user/default.target.wants/%s.service /etc/systemd/user/%s.service\nsif /etc/systemd/user/default.target.wants/%s.service uid 0\nsif /etc/systemd/user/default.target.wants/%s.service gid 0\n' \
		"$unit" "$unit" "$unit" "$unit" >> "$CMDS"
done
# USB mode prompt notification agent (shell user only).
for unit in bigos-usb-agent; do
	printf '[Unit]\nConditionUser=bigos\n' > "$TMP/$unit.conf"
	if ! is_dir "/etc/systemd/user/$unit.service.d"; then
		printf 'mkdir /etc/systemd/user/%s.service.d\n' "$unit" >> "$CMDS"
	fi
	put "/etc/systemd/user/$unit.service.d/10-user.conf" "$TMP/$unit.conf" 0100644 0 0
	rmfile "/etc/systemd/user/default.target.wants/$unit.service"
	printf 'symlink /etc/systemd/user/default.target.wants/%s.service /etc/systemd/user/%s.service\nsif /etc/systemd/user/default.target.wants/%s.service uid 0\nsif /etc/systemd/user/default.target.wants/%s.service gid 0\n' \
		"$unit" "$unit" "$unit" "$unit" >> "$CMDS"
done

# Prod masks sshd by symlinking it to /dev/null; dev unmasks and enables it.
rmfile /etc/systemd/system/sshd.service
rmfile /etc/systemd/system/multi-user.target.wants/sshd.service
printf 'symlink /etc/systemd/system/multi-user.target.wants/sshd.service /usr/lib/systemd/system/sshd.service\nsif /etc/systemd/system/multi-user.target.wants/sshd.service uid 0\nsif /etc/systemd/system/multi-user.target.wants/sshd.service gid 0\n' >> "$CMDS"

debugfs -w -f "$CMDS" "$OUT" > "$TMP/debugfs.log" 2>&1 || {
	tail -40 "$TMP/debugfs.log" >&2; exit 1
}
e2fsck -fy "$OUT" > "$TMP/fsck.log" 2>&1 || { tail -20 "$TMP/fsck.log" >&2; exit 1; }
e2fsck -fn "$OUT" > /dev/null 2>&1

echo "dev image ready: $OUT"
echo "  profile: $(debugfs -R 'cat /etc/bigos/profile' "$OUT" 2>/dev/null | tr -d '\r\n')"
echo "  admin key: $(debugfs -R 'cat /home/admin/.ssh/authorized_keys' "$OUT" 2>/dev/null | cut -d' ' -f1-2)"
echo "  first-boot PIN seed: $(cat "$SEED")"
echo "  flash: ./scripts/flash-root-adb.sh \"$OUT\" (phone in TWRP)"
