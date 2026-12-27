# Samsung Galaxy S9 (`samsung-starlte`) device

Layout:

- `device.toml` — bigOS runtime/security contract (source of truth for bigOS).
- `device-samsung-starlte/` — pmOS/Nura/Cheip-compatible device package
  (`APKBUILD`, `deviceinfo`, `modules-initfs`, `kernel-cmdline.conf`).
- `kernel/` — kernel package (`APKBUILD`), canonical config, config-additions,
  numbered plain `patches/` series, `dts/` derivation inputs, module manifest.
- `boot/` — boot-chain manifest (`boot-image.json`), uniLoader patch inputs.
- `firmware-samsung-starlte/` — BCM4361 Wi-Fi/Bluetooth + regulatory firmware
  APKBUILD (blobs copied from repo top-level firmware/ by the prepare scripts).
- `install.json` — optional reusable manual flashing metadata for Cheip/Nura.
- `SHARING.md` / `build/prepare-cheip.sh` — split and export the reusable
  Nura/Cheip package layer from the bigOS-only runtime layer.
- `overlay/`, `vendor/`, `layer.sh`, `packages.txt`, `driver-guards.toml`,
  `graphics-quirks.env` — bigOS runtime layer (kept out of pmOS package).

Validation: `scripts/validate-device.sh samsung-starlte`.
Build: `scripts/build-device.sh samsung-starlte`.

Phase 4 pmOS/Nura experiment:
`devices/samsung-starlte/build/phase4-pmbootstrap.sh` and
[`docs/PHASE4-EXPERIMENT.md`](../../docs/PHASE4-EXPERIMENT.md).
