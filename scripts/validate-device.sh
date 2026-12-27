#!/bin/bash
# Validate a device's packaging metadata, patch queue, kernel config and boot
# manifest. Usage: scripts/validate-device.sh <codename|device-dir> [--kernel-tree DIR] [--warn-only]
# With no device argument, validates every devices/*/device.toml.
set -euo pipefail
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
export PYTHONPATH=$ROOT${PYTHONPATH:+:$PYTHONPATH}
if [ $# -eq 0 ]; then
	rc=0
	for toml in "$ROOT"/devices/*/device.toml; do
		codename=$(basename "$(dirname "$toml")")
		python3 -m bigos.tools.device_packaging "$codename" || rc=1
	done
	exit "$rc"
fi
exec python3 -m bigos.tools.device_packaging "$@"
