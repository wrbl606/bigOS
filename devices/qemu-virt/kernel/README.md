# qemu-virt kernel metadata

qemu-virt uses the distribution kernel in the emulator image. The empty
patch queue and minimal config file keep the same device packaging contract
as hardware ports; `scripts/build-device.sh` delegates qemu builds to the
installer/emulator path.

Licence: GPL-2.0-only.
