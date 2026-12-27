# starlte device tree derivation

`make-dts.py` derives the Galaxy S9 (`exynos9810-starlte-zt.dts`) tree from
the pinned S9+ source `exynos9810-star2lte.dts`. Every S9-vs-S9+ difference is
asserted (memory bank, 3000 mAh / 4.35 V battery, fallback INFORM3 magic,
and explicitly enabled UFS/power/touch/GPU/DECON/WLAN blocks), so upstream
source drift fails the build instead of silently producing an S9+ tree.

The display DTS node for the mainline `exynos9810-starlte.dts` is also in
`patches/0007-arm64-dts-exynos-enable-DECON-scanout-on-starlte.patch`.

Source: `third_party/s9plus/src/mainline-dts/exynos9810-star2lte.dts`
(SheroAbi/galaxy-s9plus-mainline-linux @ bcee601, GPL-2.0-only).
Licence: GPL-2.0-only.

`patches/0025-arm64-dts-exynos-use-full-starlte-device-tree.patch` is the
same full derivation (all blocks enabled, fallback recovery) packaged as a
plain patch so Nura/pmaports and Cheip install the complete
`exynos/exynos9810-starlte.dtb`. Regenerate it if the S9+ source or
`make-dts.py` changes.
