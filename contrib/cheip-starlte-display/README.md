# Galaxy S9 (starlte) display series for Cheip OS

This is the display half of the Exynos 9810 port, packaged as plain kernel
patches for `cheipstudio-cmyk/cheip-os#335`. It is the same code that runs on
the working bigOS/ztOS Galaxy S9, converted out of the ztOS packaging
(`patch-decon-*.py`) into a numbered `git am`/`git apply` series against
Linux **v7.1**.

## What is in the series

| Patch | What it does | Author / source |
|---|---|---|
| `0001-drm-s9p-add-DECON-scanout-takeover-driver-for-Exynos.patch` | Adds `drivers/gpu/drm/s9p/s9p-decon.c`: KMS scanout takeover for the bootloader-configured DECON0/DSIM0 panel (`drm_simple_display_pipe`, driver name `exynos` for Panfrost kmsro). | SheroAbi, `galaxy-s9plus-mainline-linux` (`bcee601`), GPL-2.0-only |
| `0002-drm-s9p-add-panel-backlight-device-to-s9p-decon.patch` | Adds `/sys/class/backlight/s9p-panel` (573 AOR levels over DSIM0), trigger masking around panel commands, self-mask off. | Ometh Abeyrathne / ztOS `kernel/s9p-decon-backlight.patch`, GPL-2.0-only |
| `0003-drm-s9p-wake-panel-without-static.patch` | Sleep-out, let a frame reach panel memory, restore brightness, then display-on. | Ometh Abeyrathne / ztOS `kernel/patch-decon-wake.py`, GPL-2.0-only |
| `0004-drm-s9p-complete-page-flips-in-one-refresh.patch` | Reports a flip at the TE latch instead of the next vblank (60 fps instead of ~30 fps). | Ometh Abeyrathne / ztOS `kernel/patch-decon-flip.py`, GPL-2.0-only |
| `0005-drm-s9p-serialize-flips-and-panel-commands.patch` | One mutex between flips, brightness writes and enable/blank so a brightness ramp cannot starve a flip. | Ometh Abeyrathne / ztOS `kernel/patch-decon-panel-lock.py`, GPL-2.0-only |
| `0006-drm-s9p-add-panel-reads-raw-panel-commands-and-bl_ta.patch` | Adds root-only `panel_read`, `panel_cmd`, `bl_table` sysfs nodes for the full S6E3HA8 brightness table computed from factory MTP calibration. | Ometh Abeyrathne / ztOS `kernel/patch-decon-panel-io.py`, GPL-2.0-only |
| `0007-arm64-dts-exynos-enable-DECON-scanout-on-starlte.patch` | Adds the `decon@16030000` node and a 320 MiB CMA pool below 4 GB to `exynos9810-starlte.dts`. | bigOS/ztOS `kernel/make-dts.py` + SheroAbi S9+ DT, GPL-2.0-only |

All seven patches apply cleanly, in order, to a pristine Linux `v7.1` tree
(`git apply --check` passes for every one; the same series also applies cleanly to Linux v6.16.12). They contain no ztOS packaging or
userspace code. The userspace brightness-table generator from the same code
is `kernel/s9p-bl-table.py` in this repository, if you want the 512-level
calibrated table instead of the built-in 573-level AOR fallback.

## Important scope: what "DECON + DSI + backlight" actually is

`0001` is **not** a full DSI host or panel-init driver, and the panel is not
reinitialised by Linux. Samsung's bootloader (and, in bigOS, uniLoader) leaves
DECON0 scanning out `0xcc000000` through DSIM0, with the S6E3HA8 panel already
initialised in command (TE) mode. `s9p-decon` adopts that live pipeline:

- it identifies the active fullscreen window from the inherited DECON
  registers (window 5, channel 0 on this phone);
- it writes only the IDMA base address on flips plus the shadow update and
  hardware trigger handshake;
- it sends a few DCS commands (`display on/off`, `sleep in/out`, brightness)
  through the already-running DSIM0.

So the display path assumes the boot chain hands over a lit, configured panel.
If Cheip boots starlte in a way that resets/powers down the panel or DSIM0
before the kernel, these patches alone will not bring it back up — a real
panel/DSIM driver would be needed on top of this.

Also note: these patches give the KMS card (`/dev/dri/cardN`, `DSI-1`) and
backlight. To get `/dev/dri/renderD128`, Panfrost additionally needs the GPU
DT node and the G3D clock/power-domain (plus ACPM BUCK6 rail) drivers from the
SheroAbi S9+ tree, which are outside this display slice. On bigOS both are
present, which is why the evidence below shows both nodes.

## Evidence on hardware

The reference phone is the **SM-G960F** (`samsung,starlte`,
`samsung,exynos9810`). The running DT still reports `SM-G960N` because the
ztOS DT model string was hard-coded that way; that bug is fixed in
`kernel/make-dts.py`. Kernel: mainline `7.1.0-zboot` built from the same
source + series. Raw captures are in `evidence/`:

- `evidence/dmesg-display.txt` — `s9p-decon` takes over window 5/channel 0 in
  command mode at 0.82 s, registers `exynos` DRM on minor 2, `fb0:
  exynosdrmfb`, `DECON scanout 1440x2960 on window 5`, brightness table
  loaded.
- `evidence/dev-dri.txt` — `/dev/dri/by-path/platform-16030000.decon-card ->
  card2` (driver `s9p-decon`), `platform-17500000.gpu-render -> renderD128`
  (driver `panfrost`), `card2-DSI-1`, backlight `s9p-panel` max 511.
- `evidence/modetest-exynos.txt` — connector `DSI-1` `connected`, mode
  `1440x2960` at 59.99 Hz.

The phone running this is an SM-G960F; the `SM-G960N` model string in the
raw captures is the ztOS reporting bug, not the hardware.

## Licence

The series is offered under **GPL-2.0-only**, compatible with upstream
Linux/exynos-linux. The base driver carries `SPDX-License-Identifier:
GPL-2.0` from `SheroAbi/galaxy-s9plus-mainline-linux` (its `LICENSE` says
GPL-2.0-only). The ztOS/bigOS kernel and driver material is kept under
GPL-2.0 in bigOS (`kernel/LICENSE`), not the GPL-3.0 that covers the outer
ztOS build/packaging tree; every patch header records author, source and
licence. The vendor tables in the backlight code are derived from Samsung's
GPL Exynos 9810 kernel sources, as noted in the original file headers.

## Config and build notes

```sh
# On a clean Linux v7.1 tree:
git am /path/to/kernel/000*.patch
```

Kconfig needed:

```
CONFIG_DRM=y
CONFIG_DRM_S9P_DECON=y          # selects APERTURE_HELPERS, DRM_CLIENT_SELECTION, GEM_DMA/KMS helpers
CONFIG_DRM_FBDEV_EMULATION=y    # for exynosdrmfb/fbcon handover
CONFIG_BACKLIGHT_CLASS_DEVICE=y
CONFIG_DMA_CMA=y                # CMA pool is in the patched DT (320 MiB)
```

The DT patch's CMA region is the one validated on the 4 GB S9 in bigOS; the
comment explains why 320 MiB is used (each 1440x2960 XRGB8888 frame is
16.3 MiB and the DECON fetch address is 32-bit).

## Not included

Touch (S6SY761), USB gadget, UFS, GPU clock/power, Wi-Fi, audio, modem and the
rest of the bigOS/ztOS port stay out of this slice. The display series is the
piece pham-noah asked to hand over in issue #335; if useful, the GPU
clock/power + ACPM pieces can be packaged the same way next.
