# starlte boot chain

- `boot-image.json` — machine-readable boot layout: uniLoader shim, Samsung
  partitions (`BOOT`, `RECOVERY` fallback, `USERDATA` rootfs), load
  addresses/page size copied from `deviceinfo`, built-in initramfs mode,
  fallback INFORM3 values and watchdog settings. `scripts/build-boot.sh` and
  `scripts/boot_image.py` read this manifest.
- `uniloader/` — patches/build inputs only; the uniLoader source stays pinned
  in `third_party/s9plus/bootloader/uniLoader` and no prebuilt binaries are
  committed.
- `prepare-aports.sh` — compatibility symlink to
  `../build/prepare-aports.sh`.

The stock TWRP image (`stock/RECOVERY.img`) is only used locally as the
Samsung header/DTB template and is never committed.
