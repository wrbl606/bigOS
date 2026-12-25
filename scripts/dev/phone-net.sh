#!/bin/bash
# Bring up the host side of the phone's USB networking link: host
# 172.16.42.2/24, phone 172.16.42.1/24 (set by zboot-usb-gadget on the phone).
# Needs sudo once. The interface is the one with MAC 02:5a:42:00:00:02.
set -euo pipefail
IFACE=${1:-}
if [ -z "$IFACE" ]; then
	for f in /sys/class/net/*/address; do
		if [ "$(cat "$f" 2>/dev/null)" = "02:5a:42:00:00:02" ]; then
			IFACE=$(basename "$(dirname "$f")")
			break
		fi
	done
fi
[ -n "$IFACE" ] || { echo "phone USB network interface not found (is the phone connected and booted?)" >&2; exit 1; }
if ip -4 addr show dev "$IFACE" | grep -q 'inet 172\.16\.42\.2/24'; then
	echo "$IFACE already has 172.16.42.2/24"
else
	sudo ip link set "$IFACE" up
	sudo ip addr replace 172.16.42.2/24 dev "$IFACE"
	echo "configured $IFACE: 172.16.42.2/24"
fi
ping -c 1 -W 2 172.16.42.1 >/dev/null && echo "phone answers at 172.16.42.1"
