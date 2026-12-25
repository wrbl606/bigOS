#!/bin/bash
# Reboot a dev-profile phone into TWRP over SSH (no key combo):
# systemd's reboot argument reaches syscon-reboot-mode, which leaves INFORM3
# set to recovery, so the bootloader starts TWRP from RECOVERY.
set -euo pipefail
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
"$ROOT/scripts/dev/phone-ssh.sh" --root 'sync; systemctl reboot --reboot-argument=recovery'
echo "reboot recovery requested; wait for adb/TWRP"
