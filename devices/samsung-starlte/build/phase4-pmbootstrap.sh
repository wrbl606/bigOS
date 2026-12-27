#!/bin/bash
# Phase 4 experiment: build a plain postmarketOS/Nura console image for
# samsung-starlte from the same device/kernel packages used by bigOS.
#
# Usage:
#   PMBOOTSTRAP=/path/to/pmbootstrap PMAPORTS=/path/to/pmaports WORK=/path/to/work \
#     devices/samsung-starlte/build/phase4-pmbootstrap.sh [--print-config]
#
# This script is intentionally separate from the shipping bigOS build. It:
#   1. copies the device + kernel packages into a pmaports checkout with
#      prepare-aports.sh (removing the archived starlte packages);
#   2. writes an isolated pmbootstrap config for device=samsung-starlte,
#      UI=console, OpenRC, 4 jobs;
#   3. builds linux-postmarketos-exynos9810 and device-samsung-starlte;
#   4. creates a split console image (`pmbootstrap install --split --no-fde`).
#
# It defaults to normal host pmbootstrap behaviour. If you are running inside
# an unprivileged container, see docs/PHASE4-EXPERIMENT.md for the binfmt and
# device-node notes used for the recorded run.
set -euo pipefail
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)
DEVICE_DIR=$ROOT/devices/samsung-starlte
PMAPORTS=${PMAPORTS:?set PMAPORTS to a pmaports checkout}
WORK=${WORK:?set WORK to a pmbootstrap work directory}
PMBOOTSTRAP=${PMBOOTSTRAP:?set PMBOOTSTRAP to pmbootstrap.py or the pmbootstrap command}
CONFIG=${PMB_CONFIG:-$WORK/phase4-pmbootstrap.cfg}
JOBS=${JOBS:-4}
PRINT_CONFIG=

while [ $# -gt 0 ]; do
	case "$1" in
	--print-config) PRINT_CONFIG=1 ;;
	-h|--help) sed -n '2,25p' "$0"; exit 0 ;;
	*) echo "unknown option: $1" >&2; exit 2 ;;
	esac
	shift
done

"$DEVICE_DIR/build/prepare-aports.sh" "$PMAPORTS"

cat > "$CONFIG" <<EOF
[pmbootstrap]
device = samsung-starlte
aports = $PMAPORTS
work = $WORK
ui = console
user = user
hostname = starlte
timezone = UTC
locale = en_US.UTF-8
service_manager = openrc
build_pkgs_on_install = True
jobs = $JOBS
extra_packages = none
ssh_keys = False
build_default_device_arch = True
kernel = stable
[providers]
[mirrors]
EOF

if [ -n "$PRINT_CONFIG" ]; then
	echo "$CONFIG"
	exit 0
fi

if [ "$PMBOOTSTRAP" = "${PMBOOTSTRAP%.py}" ] && [ -x "$PMBOOTSTRAP" ]; then
	pmb=("$PMBOOTSTRAP")
else
	pmb=(python3 "$PMBOOTSTRAP")
fi
common=(-c "$CONFIG" -w "$WORK" -p "$PMAPORTS")
install_args=${PMB_INSTALL_ARGS:---split --no-fde}
password=${PMB_PASSWORD:-phase4}

"${pmb[@]}" "${common[@]}" build --force \
	linux-postmarketos-exynos9810 device-samsung-starlte
# shellcheck disable=SC2086
"${pmb[@]}" "${common[@]}" install $install_args --password "$password"
echo "Phase 4 console image built in $WORK/chroot_native/home/pmos/rootfs/"
