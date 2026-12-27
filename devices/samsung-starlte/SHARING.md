# Sharing the starlte driver/device work with Nura and Cheip

This directory is split into a reusable package layer and a bigOS-only runtime
layer. Nura/pmaports and Cheip can consume the reusable layer without taking
bigOS's Arch rootfs, systemd services, Denial/Phosh session or security spine.

## Reusable package layer

- `device-samsung-starlte/` — pmOS/Nura device package (`devicepkg-dev`,
  `deviceinfo`, initramfs modules, kernel cmdline fragment). Depends on
  `linux-postmarketos-exynos9810`, `firmware-samsung-starlte`, `mkbootimg` and
  `postmarketos-base`.
- `kernel/` — `linux-postmarketos-exynos9810` APKBUILD, canonical neutral
  config (`config-postmarketos-exynos9810.aarch64`), `config-additions`,
  `patches/0001..0025-*.patch`, `dts/` derivation inputs and `modules.toml`.
  Patch `0025` installs the same full starlte DTB that bigOS boots, under the
  standard name `exynos/exynos9810-starlte.dtb`.
- `firmware-samsung-starlte/` — BCM4361 Wi-Fi/Bluetooth + regulatory database
  package. `APKBUILD` lives here; blobs are copied from the bigOS
  `firmware/` and `third_party/s9plus/firmware/` trees by
  `build/prepare-aports.sh` (so no blobs are duplicated in the device folder).
- `boot/uniloader/` — plain failsafe patch and boot-chain notes.
- `build/prepare-aports.sh` — copy the three packages into a pmaports
  checkout after deleting the archived `device-samsung-starlte` and
  `linux-samsung-starlte`.
- `build/prepare-cheip.sh` — copy the same shared package layer into a Cheip
  tree's `devices/samsung-starlte/` without the bigOS runtime files.

## bigOS-only layer (do not copy to Nura/Cheip)

- `device.toml`, `layer.sh`, `overlay/`, `vendor/`, `packages.txt`,
  `driver-guards.toml`, `graphics-quirks.env`, `install.json`
- bigOS's embedded firmware/cmdline/localversion setup in
  `scripts/build-boot.sh` (the shared canonical config is neutral so a
  Nura/Cheip bootloader cmdline and root= are honoured).

## Remaining shared-boot caveats

- The finalized 25-patch kernel/config/DT was verified booting on SM-G960F
  through the bigOS uniLoader boot image (see
  `docs/HARDWARE-BOOT-VERIFICATION.md`). Nura/Cheip boot-deploy produces an
  Android boot image with appended DTB and `SEANDROIDENFORCE`; hardware boot
  on SM-G960F with that direct boot-deploy path is still the next shared
  gate.
- `CONFIG_EXTRA_FIRMWARE` is deliberately empty in the canonical config; the
  `firmware-samsung-starlte` package installs the blobs under `/lib/firmware`.
- Out-of-tree bigOS modules (`modem/`, `audio/`, `sensors/`, `haptics/`,
  `leds/`, `power/`, `score/`) remain documented in `kernel/modules.toml` and
  are not part of the kernel APKBUILD yet.
