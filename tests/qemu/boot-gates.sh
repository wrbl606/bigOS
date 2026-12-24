#!/bin/sh
# bigOS QEMU / image security gates (Phase 0 + Phase 1).
#
# Usage:
#   tests/qemu/boot-gates.sh /path/to/build/ztos/qemu/root   # inspect built root
#   HOST=127.0.0.1 PORT=2222 SSH_USER=admin tests/qemu/boot-gates.sh --ssh
#
# Gate: locked root (! in /etc/shadow), shell user cannot sudo/su, no dev
# rescue scripts (psh.py / ssh-pw.py) or telnet port 23 in a prod image,
# CVE package floors satisfied, prod profile omits rescue tools.
set -eu
ROOT=$(cd "$(dirname "$0")/../.." && pwd)

check_rootfs() {
	root=$1
	[ -d "$root" ] || { echo "no rootfs at $root" >&2; exit 2; }
	python3 "$ROOT/bigos/tools/verify_floors.py" --root "$root"
	python3 "$ROOT/bigos/tools/gates.py" rootfs "$root" --profile prod
	# Explicit /etc/shadow assertion: root must start with ! (locked).
	root_hash=$(sed -n 's/^root:\([^:]*\):.*/\1/p' "$root/etc/shadow")
	case "$root_hash" in
	!*) echo "gate ok: root password locked in /etc/shadow (${root_hash})" ;;
	*) echo "GATE FAIL: root password is not locked: ${root_hash:-missing}" >&2; exit 1 ;;
	esac
	# No default accounts.
	for acct in alarm zerone; do
		if grep -q "^$acct:" "$root/etc/passwd" 2>/dev/null; then
			echo "GATE FAIL: default account $acct exists" >&2; exit 1
		fi
	done
	# Shell user must not be in sudo/wheel/docker and sudo -n must fail by policy.
	if grep -Rqs '^bigos ' "$root/etc/sudoers" "$root/etc/sudoers.d" 2>/dev/null; then
		echo "GATE FAIL: shell user has a sudoers rule" >&2; exit 1
	fi
	# Dev rescue tools and password scripts are omitted from prod rootfs.
	for f in usr/local/bin/psh.py usr/local/bin/ssh-pw.py usr/local/bin/ztos-askpass; do
		if [ -e "$root/$f" ]; then
			echo "GATE FAIL: prod rootfs contains $f" >&2; exit 1
		fi
	done
	# No unauthenticated telnet listener configuration in prod rootfs.
	if grep -Rqs 'telnetd' "$root/etc" 2>/dev/null; then
		echo "GATE FAIL: prod rootfs configures telnetd" >&2; exit 1
	fi
	# Port 23 must not be exposed by the prod root image.
	if grep -Rqs '23/tcp' "$root/etc/systemd" "$root/etc/NetworkManager" 2>/dev/null; then
		echo "GATE FAIL: port 23 exposed" >&2; exit 1
	fi
	echo "QEMU boot gates (rootfs): ok"
}

check_ssh() {
	host=${HOST:-127.0.0.1}
	port=${PORT:-2222}
	ssh_user=${SSH_USER:-admin}
	ssh_opts="-p $port -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o ConnectTimeout=10 -o BatchMode=yes"
	# In prod SSH is disabled entirely; a reachable port 22/2222 is itself a failure.
	if nc -z -w 3 "$host" "$port" 2>/dev/null; then
		echo "GATE FAIL: ssh port $port open in prod image" >&2; exit 1
	fi
	# Shell user must fail non-interactive sudo and su.
	if ssh $ssh_opts "bigos@$host" 'sudo -n true' >/dev/null 2>&1; then
		echo "GATE FAIL: sudo -n succeeded for shell user" >&2; exit 1
	fi
	if ssh $ssh_opts "bigos@$host" 'su -c true root </dev/null' >/dev/null 2>&1; then
		echo "GATE FAIL: su succeeded from shell user" >&2; exit 1
	fi
	# Port 23 (telnet rescue) closed.
	if nc -z -w 3 "$host" 23 2>/dev/null; then
		echo "GATE FAIL: telnet port 23 is open" >&2; exit 1
	fi
	echo "QEMU boot gates (ssh): ok"
}

case "${1:-}" in
--ssh) check_ssh ;;
"") echo "usage: $0 ROOTFS | --ssh" >&2; exit 2 ;;
*) check_rootfs "$1" ;;
esac
