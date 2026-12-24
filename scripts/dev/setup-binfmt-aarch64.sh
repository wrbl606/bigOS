#!/bin/sh
# Register qemu-aarch64 binfmt so the multiarch (aarch64) build can chroot-run
# Arch Linux ARM tools on an x86-64 host. Safe to run repeatedly; needs root.
#
#   sudo scripts/dev/setup-binfmt-aarch64.sh
set -eu
if [ "$(id -u)" != 0 ]; then
	echo "run as root: sudo $0" >&2
	exit 2
fi
if [ -e /proc/sys/fs/binfmt_misc/qemu-aarch64 ]; then
	echo "qemu-aarch64 binfmt is already registered"
	exit 0
fi
if [ ! -e /proc/sys/fs/binfmt_misc/status ]; then
	mkdir -p /proc/sys/fs/binfmt_misc
	mount -t binfmt_misc binfmt_misc /proc/sys/fs/binfmt_misc || true
fi
if [ -r /usr/lib/binfmt.d/qemu-aarch64.conf ]; then
	python3 - <<'PYBINFMT'
import os
line = open("/usr/lib/binfmt.d/qemu-aarch64.conf", "rb").read().strip()
# binfmt_misc accepts the escaped \xNN form used by systemd binfmt.d;
# write it literally (binary NUL bytes truncate/misparse the registration).
fd = os.open("/proc/sys/fs/binfmt_misc/register", os.O_WRONLY)
try:
    os.write(fd, line + b"\n")
finally:
    os.close(fd)
PYBINFMT
else
	# Fallback for hosts without the systemd binfmt.d snippet.
	interpreter=$(command -v qemu-aarch64-static || command -v qemu-aarch64 || true)
	if [ -z "$interpreter" ]; then
		echo "qemu-aarch64-static is not installed (install qemu-user-static)" >&2
		exit 1
	fi
	python3 - "$interpreter" <<'PYBINFMT'
import os, sys
interp = sys.argv[1]
magic = r"\x7f\x45\x4c\x46\x02\x01\x01\x00\x00\x00\x00\x00\x00\x00\x00\x00\x02\x00\xb7\x00"
mask = r"\xff\xff\xff\xff\xff\xff\xff\x00\xff\xff\xff\xff\xff\xff\xff\xff\xfe\xff\xff\xff"
line = f":qemu-aarch64:M::{magic}:{mask}:{interp}:F\n".encode()
fd = os.open("/proc/sys/fs/binfmt_misc/register", os.O_WRONLY)
try:
    os.write(fd, line)
finally:
    os.close(fd)
PYBINFMT
fi
if [ ! -e /proc/sys/fs/binfmt_misc/qemu-aarch64 ]; then
	echo "binfmt registration failed: /proc/sys/fs/binfmt_misc/qemu-aarch64 missing" >&2
	exit 1
fi
echo "qemu-aarch64 binfmt registered:"
cat /proc/sys/fs/binfmt_misc/qemu-aarch64
