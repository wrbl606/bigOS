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
# Prefer a persistent NetworkManager profile, so replugging/rebooting the
# phone reconnects automatically. Ubuntu ships enx* unmanaged by default
# (10-globally-managed-devices.conf); except only our phone's gadget MAC.
if command -v nmcli >/dev/null 2>&1 && systemctl is-active --quiet NetworkManager; then
	sudo tee /etc/NetworkManager/conf.d/90-bigos-phone.conf >/dev/null <<'EOF'
[keyfile]
unmanaged-devices=*,except:type:wifi,except:type:gsm,except:type:cdma,except:interface-name:enx025a42000002
EOF
	sudo nmcli general reload
	sleep 1
	if ! sudo nmcli -g connection.id connection show bigos-phone >/dev/null 2>&1; then
		sudo nmcli connection add type ethernet con-name bigos-phone ifname enx025a42000002 \
			ipv4.method manual ipv4.addresses 172.16.42.2/24 ipv6.method link-local \
			autoconnect yes >/dev/null
	else
		sudo nmcli connection modify bigos-phone ipv4.method manual \
			ipv4.addresses 172.16.42.2/24 ipv6.method link-local autoconnect yes >/dev/null
	fi
	sudo nmcli device set "$IFACE" managed yes >/dev/null 2>&1 || true
	sudo nmcli connection up bigos-phone >/dev/null 2>&1 || true
fi
if ! ip -4 addr show dev "$IFACE" | grep -q 'inet 172\.16\.42\.2/24'; then
	sudo ip link set "$IFACE" up
	sudo ip addr replace 172.16.42.2/24 dev "$IFACE"
fi
ip -4 addr show dev "$IFACE" | grep -q 'inet 172\.16\.42\.2/24' &&
	echo "configured $IFACE: 172.16.42.2/24"
ping -c 1 -W 2 172.16.42.1 >/dev/null && echo "phone answers at 172.16.42.1"
