# Shared kernel directory

Only device-independent kernel helpers live here:

- `s9p-bl-table.py` — userspace S9 panel brightness-table generator (the
  kernel side consumes its table through the `bl_table` sysfs file from
  patch `0006`).
- `LICENSE` — GPL-2.0 licence covering kernel/driver material.

Device-specific kernel packaging has moved to `devices/<codename>/kernel/`:

- `devices/samsung-starlte/kernel/patches/` — ordered plain patches that
  replace the legacy `kernel/patch-*.py`, `kernel/make-dts.py`,
  `kernel/uniloader-failsafe.py` and `kernel/*.patch` mutation scripts/files.
- `devices/samsung-starlte/kernel/dts/make-dts.py` — the starlte DT
  derivation, with all S9-vs-S9+ differences asserted.
- `devices/samsung-starlte/boot/uniloader/` — the uniLoader failsafe as a
  plain patch instead of a Python mutator.
- `devices/samsung-starlte/kernel/tests/test-suspend-mpidr.py` — moved
  suspend-hash test.

Validate with `scripts/validate-device.sh samsung-starlte`; CI fails if an
active patch queue contains a `.py` mutation script.
