# bigOS hardware packaging plan: adopting postmarketOS/Nura conventions

Status: **proposal**, not applied yet. This plan covers the hardware/device and
kernel packaging layer only. It does **not** replace bigOS's Arch Linux ARM
rootfs, systemd services, glibc userspace, Denial/Phosh session or security
spine.

Related documents: [`FORK_MAP.md`](FORK_MAP.md),
[`IMPLEMENTATION.md`](IMPLEMENTATION.md), and the starlte device contract in
[`devices/samsung-starlte/device.toml`](../devices/samsung-starlte/device.toml).

## 1. Goal

Make bigOS's device port material follow the same layout and metadata
conventions as postmarketOS/Nura, so that:

- the Galaxy S9 kernel, device tree, patches and boot metadata are reusable by
  both bigOS (Arch userspace) and postmarketOS/Nura/Cheip builds;
- adding a second phone does not require writing a new kernel/build/flashing
  system from scratch;
- kernel source, kernel config, patches, device tree and boot layout have one
  canonical description instead of being spread across Python mutation scripts,
  shell scripts and generated `out/` files;
- every artefact can be checked before flashing: patch application, kernel
  config, DTB build, boot image layout, device metadata consistency and
  licensing headers.

## 2. Non-goals for this plan

- **Not** migrating the bigOS rootfs from Arch Linux ARM/glibc/systemd to
  Alpine/musl/OpenRC. That is a separate decision; this plan keeps the current
  bigOS image and installer working.
- **Not** making bigOS depend on `pmbootstrap` or `abuild` at build time on the
  Arch path. The new files are pmOS/Nura-compatible, but bigOS's unprivileged
  kernel/boot builder remains available.
- **Not** replacing `device.toml` (bigOS's runtime/security contract) with
  `deviceinfo` (postmarketOS/Nura's build/flash metadata). They describe
  different things and will be kept consistent by a validator.
- **Not** changing the security model, app sandbox, fscrypt layout, IAL
  backends or shell.

## 3. Current state

The S9 port currently has two overlapping descriptions of the device:

| Area | Where it lives now | Problem for reuse |
|---|---|---|
| Runtime/security contract | `devices/samsung-starlte/device.toml` | Good for bigOS only; no standard pmOS fields |
| Kernel source | `third_party/s9plus/src/` + `third_party/s9plus/scripts/build/{apply_drivers.sh,patch_tree.py}` | Upstream source is a submodule with Python tree-mutation scripts, not a plain package |
| Kernel patches | `kernel/*.py` scripts and occasional `.patch` files | Some patches are Python mutations; headers are inconsistent; not a numbered series |
| Kernel config | Generated/mutated inside `scripts/build-boot.sh` + `out/ztos-boot.config` | Not committed as a canonical config; build script changes defconfig on every run |
| Device tree | `kernel/make-dts.py` generates `exynos9810-starlte-zt.dts` from the S9+ DT at build time | Derived at build time; not a reviewable DTS/patch in the device folder |
| Boot image | `scripts/build-boot.sh`, `third_party/s9plus/scripts/build/mkboot.py`, uniLoader in `third_party/s9plus/bootloader/uniLoader`, reference `stock/RECOVERY.img` | Works for bigOS, but the layout is not described in `deviceinfo`; boot chain is not packaged for reuse |
| Device package | `devices/samsung-starlte/{layer.sh,overlay,vendor,packages.txt}` | bigOS-specific; no pmOS `device-samsung-starlte` package |
| Extra modules | `prebuilts/modules/*.ko`, `power/`, `audio/`, `modem/`, `sensors/`, `haptics/`, `leds/`, `score/` | Not represented in a kernel package manifest |
| Install/flash metadata | `installer/ztos_installer/targets.py`, `scripts/flash*.sh` | No `install.json`-style device metadata |
| CI/gates | `tests/`, `bigos/tools/gates.py`, `bigos/tools/verify_floors.py` | No check that kernel patches apply to a clean tag or that metadata agrees |

The Cheip PR (`devices/samsung-starlte/kernel/0001..0007-*.patch`) already
demonstrates the desired plain-patch format and has a reusable 7-patch display
series. The rest of the port still uses the ztOS/SheroAbi packaging style.

## 4. Target conventions

### 4.1 Directory layout

Per-device hardware files live under `devices/<codename>/`:

```text
devices/samsung-starlte/
  device.toml                      # bigOS runtime/policy contract (existing)
  device-samsung-starlte/          # pmOS/Nura-style device package (new)
    APKBUILD
    deviceinfo                     # standard pmOS/Nura deviceinfo
    kernel-cmdline.conf            # optional extra cmdline fragments
    modules-initfs                 # optional modules for initramfs
  kernel/
    APKBUILD                       # pmOS/Nura-compatible kernel package recipe
    config-postmarketos-exynos9810.aarch64
    config-additions               # small local deltas, applied last
    patches/
      0001-...patch                # plain, ordered, header + licence
      0002-...patch
    dts/                           # DTB source/patch/derivation inputs
  boot/                            # device boot-chain material (new)
    README.md
    uniloader/                     # patches/build inputs only; binaries not committed
    boot-image.json                # machine-readable boot layout/manifest
  overlay/                         # bigOS runtime files (existing)
  vendor/                          # bigOS IAL/vendor files (existing)
  packages.txt                     # bigOS Arch package additions (existing)
  layer.sh                         # bigOS installer device layer (existing)
  driver-guards.toml               # bigOS hwguard policy (existing)
  graphics-quirks.env              # bigOS graphics env (existing)
  install.json                     # optional Cheip/Nura-style install steps (new)
```

Shared, non-device kernel helpers stay at the repo root only where they are
truly generic:

```text
kernel/
  s9p-bl-table.py                  # userspace S9 panel brightness helper (kept)
  README.md                        # explains legacy scripts during migration
scripts/
  build-device.sh                  # standard device build entry point (new)
  validate-device.sh               # metadata/patch/config checks (new)
  export-kernel-config.sh          # deterministic savedefconfig helper (new)
```

### 4.2 `device.toml` stays the bigOS contract

`device.toml` remains the source of truth for bigOS-specific runtime and
security policy:

- `[device]` identity/status/security tier
- `[kernel]` mainline version, SoC, GPU driver, **and references to the new
  packaging**:
  ```toml
  [kernel]
  mainline = true
  version = "7.1.0"
  soc = "exynos9810"
  gpu_driver = "panfrost"
  pmos_flavor = "postmarketos-exynos9810"
  pmos_config = "kernel/config-postmarketos-exynos9810.aarch64"
  patches = "kernel/patches"
  ```
- `[boot]` bigOS installer behaviour and references to the boot manifest
- `[graphics]`, `[display]`, `[power]`, `[audio]`, `[storage]`, `[ial]`,
  `[hwguard]`, `[vendor]`, `[android]`

`bigos/device.py` keeps validating it as today; new optional fields are
additive and older device folders remain loadable during migration.

### 4.3 `deviceinfo` is the pmOS/Nura-compatible metadata

Add a standard `deviceinfo` in `device-<codename>/`, based on the archived
pmaports starlte one but corrected for mainline and bigOS:

```sh
deviceinfo_format_version="0"
deviceinfo_name="Samsung Galaxy S9"
deviceinfo_manufacturer="Samsung"
deviceinfo_codename="samsung-starlte"
deviceinfo_year="2018"
deviceinfo_arch="aarch64"

# Device
deviceinfo_chassis="handset"
deviceinfo_external_storage="true"
deviceinfo_screen_width="1440"
deviceinfo_screen_height="2960"
deviceinfo_drm="true"

# Bootloader (Samsung S-Boot / heimdall-bootimg family)
deviceinfo_flash_method="heimdall-bootimg"
deviceinfo_generate_bootimg="true"
deviceinfo_bootimg_qcdt="true"
deviceinfo_bootimg_qcdt_type="exynos"
deviceinfo_flash_pagesize="2048"
deviceinfo_flash_offset_base="0x10000000"
deviceinfo_flash_offset_kernel="0x00008000"
deviceinfo_flash_offset_ramdisk="0x01000000"
deviceinfo_flash_offset_tags="0x00000100"
deviceinfo_flash_heimdall_partition_kernel="BOOT"
deviceinfo_flash_sparse="true"

# Kernel
deviceinfo_dtb="exynos/exynos9810-starlte"
```

Rules:

- Standard pmOS/Nura keys must keep their standard meaning. Do not overload
  them.
- bigOS-only boot quirks (uniLoader shim, TWRP fallback target, initramfs
  embedding strategy) live in `device.toml` and `boot/boot-image.json`, not in
  custom `deviceinfo_*` keys, so the file remains accepted by pmOS/Nura tools.
- `deviceinfo_codename` must equal the folder name and `device.toml`'s
  `[device].codename`; screen size, arch, DTB and SoC/kernel version are
  validated against `device.toml` by a new check.

### 4.4 Kernel packaging conventions

The kernel inputs become a plain, reviewable package definition:

- `devices/<codename>/kernel/APKBUILD`
  - `pkgname=linux-postmarketos-exynos9810` (new name; avoids the archived
    downstream `linux-samsung-starlte` name)
  - pinned source tarball/commit or a documented local source tree
  - `source` lists the config and every patch in order
  - `prepare()` applies patches to a clean Linux tag, copies/merges the
    canonical config, and runs `olddefconfig`
  - `build()` builds Image/dtbs/modules; `package()` installs
    `/boot/vmlinuz`, DTBs, modules and `kernel.release`
- `kernel/config-<flavor>.<arch>` is committed and generated deterministically
  from a `defconfig`/`savedefconfig` plus explicit `config-additions`; no
  per-run symbol stripping hidden inside a shell script.
- `kernel/patches/NNNN-*.patch` are ordered plain patches with the same header
  standard as the Cheip display series:
  ```text
  From: Author <email>
  Subject: [PATCH N/M] subsystem: what changes

  What and why, including the hardware evidence and any known limitations.

  Source: repository/commit (if imported)
  Licence: GPL-2.0-only
  ---
  diff --git ...
  ```
- Python mutation scripts (`patch-decon-*.py`, `patch-*.py`) are deprecated as
  inputs and converted to patches. Temporary comparison wrappers may remain
  during migration, but CI must fail if the build uses a `.py` patch entry.
- The external SheroAbi/ztOS driver material (`third_party/s9plus/src/`) is
  either:
  1. imported as a pinned source snapshot with provenance + `GPL-2.0-only`
     headers, or
  2. converted into a numbered patch series against a clean mainline tag.
     Use one mechanism per driver and record which in the kernel `README.md`.
- Out-of-tree bigOS modules (`modem/`, `audio/`, `sensors/`, `haptics/`,
  `leds/`, `power/`, `score/`) are listed in the kernel manifest with their
  build dirs, config symbols and load policies. First milestone only requires
  the modules needed for boot/display/touch/USB/charging; the rest can follow.

### 4.5 Boot-chain convention

Boot images get a single device-side manifest and a standard builder output:

- `devices/<codename>/boot/boot-image.json` (or generated from `device.toml` +
  `deviceinfo`) records:
  - boot loader type (`uniloader` for starlte, `fastboot`, `lk2nd`, ...)
  - partition targets (`BOOT`, `RECOVERY` fallback, `USERDATA` rootfs)
  - load addresses/offsets/page size from `deviceinfo`
  - kernel image mode (built-in initramfs vs external ramdisk)
  - fallback target and watchdog values
  - required external reference image, if any (e.g. TWRP header template)
- `scripts/build-boot.sh` is refactored to consume the manifest and the
  numbered patch/config layout instead of hard-coding file paths and Python
  patchers. The existing `third_party/s9plus/scripts/build/mkboot.py` logic
  can be moved behind a small `boot-image` helper shared by all devices.
- For starlte, the Samsung S-Boot path stays wrapped by **uniLoader** until a
  direct `heimdall-bootimg` boot is proven on hardware. The uniLoader source /
  patch is kept in `boot/` or referenced by pinned commit and built by
  `scripts/build-boot.sh`; no prebuilt binaries are committed.
- Standard output contract for any device build:
  ```text
  out/<codename>/boot.img
  out/<codename>/<codename>.img        # rootfs image (or .img.zst)
  out/<codename>/SHA256SUMS
  out/<codename>/manifest.json         # kernel tag, config hash, patch hashes, DTB hash, tool versions
  ```

### 4.6 pmOS/Nura device package and Cheip interoperability

For each device, add a pmOS/Nura-compatible package directory (same content
can be copied to pmaports or used by Cheip's `devices/<codename>/`):

```text
devices/samsung-starlte/device-samsung-starlte/
  APKBUILD
  deviceinfo
  modules-initfs
  kernel-cmdline.conf
```

Rules:

- Package name is `device-<codename>`; kernel package is
  `linux-postmarketos-<soc>` (or another non-conflicting name).
- Add `build/prepare-aports.sh` for devices whose names collide with archived
  pmaports packages (starlte's archived `device-samsung-starlte` and
  `linux-samsung-starlte` must be removed from the pmaports copy before a
  pmOS/Nura/Cheip build, as `samsung-gtowifi` does).
- Do not copy the bigOS `layer.sh`/overlay/vendor files into the pmOS package.
  Keep bigOS runtime files separate; a pmOS/Nura build gets the generic
  postmarketOS userland and can reuse the same kernel/deviceinfo/boot inputs.
- `install.json` (optional at first) describes manual flashing for
  non-fastboot devices; bigOS's installer guide can later read the same steps
  or keep its own scripted flow.

### 4.7 Metadata consistency and gates

New checks (Python, in `bigos/tools/` or `scripts/validate-device.sh`):

1. `device.toml` validates as before.
2. `deviceinfo`/`device.toml` agreement:
   - matching codename, arch, screen width/height
   - `deviceinfo_dtb` corresponds to a real DTS/DTB produced by the kernel build
   - refs in `device.toml` (`pmos_flavor`, config path, patch dir) exist
3. Patch queue check:
   - every file in `kernel/patches/` matches `NNNN-name.patch`
   - no Python mutation scripts in the active queue
   - every patch carries `From:`, `Subject:`, `Source:` (where imported) and a
     licence/SPDX note
   - `git apply --check` passes on the pinned mainline tag (and on the
     Cheip/Nura baseline tag if one is declared)
4. Kernel config check:
   - `config-<flavor>.<arch>` exists, is committed and is used by both the
     bigOS build and the `APKBUILD`
   - key required symbols are present (e.g. `DRM_S9P_DECON`, UFS, USB gadget,
     touch, ext4, fscrypt)
5. Boot manifest check:
   - offsets/partition names match `deviceinfo`
   - kernel/DTB/ramdisk inputs exist after build
   - fallback target is explicitly set
6. License/provenance check:
   - imported patches/source files have licence headers; GPL-2.0 kernel
     material stays under `kernel/LICENSE`/`GPL-2.0-only`
   - no vendor blobs or signing keys inside the device folder

Add these to `bigos/tools/gates.py` and run them in CI and in the device build
path.

## 5. Migration plan

### Phase 0 — Conventions and validation scaffolding (no behaviour change)

- Add this plan, plus a `devices/<codename>/README.md` template describing the
  expected layout.
- Add validators that understand both old and new layouts (warning mode first).
- Add `devices/samsung-starlte/kernel/patches/` as the destination directory
  and copy the existing Cheip display series there as the first numbered
  patches.
- Snapshot the current working 7.1 kernel config from a clean build into
  `devices/samsung-starlte/kernel/config-postmarketos-exynos9810.aarch64`
  (generated from `scripts/export-kernel-config.sh`, not hand-edited).
- Acceptance: `validate-device.sh samsung-starlte` reports no layout/header
  errors for the new files; existing build still passes.

### Phase 1 — Convert starlte kernel to plain patches + canonical config

- Convert the remaining active `kernel/*.py` mutations and `.patch` files into
  numbered `devices/samsung-starlte/kernel/patches/` entries:
  - display/backlight/wake/flip/panel-lock/panel-io (from PR #465)
  - PCIe suspend/resume/retry
  - UFS/touch/pinctrl/suspend-MPIDR fixes
  - starlte DTS/uniLoader/SheroAbi driver integration as documented patches or
    pinned source snapshot
- Move `kernel/make-dts.py` from a build-time mutator to either:
  - a committed `dts/` source/derivation script, or
  - a numbered DT patch against the pinned mainline DTS;
  chosen mechanism must still assert the S9 vs S9+ differences (memory bank,
  battery, fallback magic, enabled blocks).
- Make `scripts/build-boot.sh` consume `kernel/patches/` + canonical config;
  keep the old script path working via a compatibility flag during transition.
- Add `devices/samsung-starlte/kernel/APKBUILD` as the pmOS/Nura recipe for the
  same inputs; test `abuild`/`pmbootstrap` in a throwaway container (or at
  least validate `prepare`/`build` commands against a clean v7.1 tree).
- Acceptance:
  - clean `git apply --check` on the pinned mainline tag for every patch
  - `scripts/build-boot.sh` produces a boot image with identical DT/kernel
    behaviour on the SM-G960F; compare config hash, DTB diff and boot logs
  - `pmbootstrap build` (or equivalent APKBUILD build) produces the same
    kernel revision/config in a container
  - no `.py` patch mutation remains in the active bigOS queue.

### Phase 2 — Add deviceinfo, device package and boot manifest

- Add `device-samsung-starlte/{APKBUILD,deviceinfo,modules-initfs}`.
- Add `boot/boot-image.json` and move the S-Boot/uniLoader/TWRP fallback
  details there; update `scripts/build-boot.sh` to read it.
- Add `build/prepare-aports.sh` that removes archived pmaports starlte
  packages and copies the new device/kernel packages into a pmaports checkout
  (for Cheip/Nura/CI use).
- Add `install.json` only when the flashing path is stable; until then keep
  the bigOS installer as the primary flow.
- Acceptance:
  - `tools/device_check.py devices/samsung-starlte` remains green
  - a plain postmarketOS/Nura console image can be built from the copied
    device/kernel packages in a container (boot test on S9 is the next gate)
  - `device.toml` and `deviceinfo` consistency check passes.

### Phase 3 — Shared build entry point and artifacts

- Introduce `scripts/build-device.sh <codename>`:
  - builds kernel + DTBs using the numbered patches/config
  - builds the boot image using the device manifest
  - builds/validates the device layer/rootfs on the Arch path
  - writes `out/<codename>/{boot.img,<codename>.img,SHA256SUMS,manifest.json}`
- Update `installer/ztos_installer` to call the shared device hook while
  keeping the existing TWRP provisioning and zero-default logic unchanged.
- Add CI jobs:
  - metadata/patch/config validation (fast)
  - QEMU regression build (existing)
  - starlte kernel/boot-image reproducibility build (no device write)
  - optional pmOS/Nura dry build in a container
- Acceptance:
  - `scripts/build-device.sh samsung-starlte` succeeds from a clean checkout
  - boot image hash is reproducible with pinned toolchain/source
  - existing installer flow still flashes/ boots the S9 using the new
    artefacts.

### Phase 4 — Optional pmOS/Nura build experiment

- On a branch (not the shipping image), use the same device/kernel packages
  with `pmbootstrap` to build a plain postmarketOS/Nura console image for
  starlte using uniLoader/heimdall boot chain.
- Measure what a future rootfs migration would need: musl rebuilds of
  Denial/Flutter/Phosh, service/init differences, security spine gaps.
- Keep this as an opt-in matrix job; do not switch bigOS's Arch rootfs unless
  that separate decision is made.

### Phase 5 — Cleanup and deprecation

- Remove/relocate legacy global `kernel/*.py` patch scripts once all active
  patches live under device folders; keep only device-independent helpers
  (e.g. `s9p-bl-table.py`).
- Update `docs/FORK_MAP.md`, `docs/IMPLEMENTATION.md`, `README.md` and
  `installer/README.md` to point at the new layout.
- Convert `qemu-virt` to the same metadata contract (minimal `deviceinfo` +
  empty patch/config conventions) so the layout is the default for every
  device.

## 6. Concrete starlte file mapping (current -> target)

| Current | Target |
|---|---|
| `devices/samsung-starlte/device.toml` | Keep; add references to `pmos_flavor`, config, patches, boot manifest |
| `devices/samsung-starlte/kernel-patches.txt` | Replace with `kernel/patches/` lexical order + optional manifest; update `device.toml` |
| `kernel/patch-decon-*.py`, `kernel/s9p-decon-backlight.patch` | `devices/samsung-starlte/kernel/patches/0001..0006-*.patch` (already in PR #465) |
| `kernel/s9p-pcie-pm.patch`, `kernel/s9p-pcie-resume-retry.patch` | Numbered patches under `devices/samsung-starlte/kernel/patches/` |
| `kernel/patch-suspend-mpidr.py`, `patch-ufs-suspend.py`, `patch-touch-suspend.py`, `patch-pinctrl-resume.py` | Numbered patches under `devices/samsung-starlte/kernel/patches/` |
| `kernel/make-dts.py` + `third_party/s9plus/src/mainline-dts/exynos9810-star2lte.dts` | Device `kernel/dts/` source/derivation or numbered DT patch; asserts starlte differences |
| `out/ztos-boot.config` (generated) | `devices/samsung-starlte/kernel/config-postmarketos-exynos9810.aarch64` (committed, generated by script) + `config-additions` |
| `third_party/s9plus/src/*` | Pinned source snapshot/provenance or plain patch series; `kernel/APKBUILD` | 
| `third_party/s9plus/bootloader/uniLoader` + `scripts/build-boot.sh` boot logic | `devices/samsung-starlte/boot/` inputs + `boot-image.json`; shared builder |
| `prebuilts/modules`, `audio/`, `modem/`, `sensors/`, etc. | Kernel module manifest / optional APKBUILD subpackages; keep bigOS overlay install for now |
| `installer/.../targets.py` PHONE_GUIDE + `scripts/flash*.sh` | Continue as bigOS flow; add `devices/samsung-starlte/install.json` for Cheip/Nura reuse |
| `devices/samsung-starlte/device-samsung-starlte/*` (does not exist) | New pmOS/Nura device package |
| `devices/samsung-starlte/boot/prepare-aports.sh` (does not exist) | New archived-package cleanup for pmaports |

## 7. Validation and acceptance matrix

| Check | Phase | Owner |
|---|---|---|
| `python3 -m unittest discover -s tests -v` | all | CI |
| `python3 bigos/tools/gates.py device` + new device validator | 0+ | CI |
| `git apply --check` all patches on pinned Linux tag | 1+ | CI/build |
| config hash reproducible, no unsaved config mutations | 1+ | CI/build |
| kernel/DTB/boot image builds cleanly | 1+ | CI/build |
| boot image boots SM-G960F; display/touch/USB/UFS/Panfrost checks | 1+ | hardware |
| `scripts/build-boot.sh` and `build-device.sh` produce identical boot artefacts | 1-3 | build |
| Cheip `tools/device_check.py devices/samsung-starlte` passes | 2+ | CI |
| plain pmOS/Nura console build (optional) | 4 | CI/container |
| bigOS QEMU prod image/gates unaffected | all | CI |

## 8. Open decisions

1. **Kernel source strategy:** import the SheroAbi S9+ driver sources as a
   pinned tarball + provenance, or convert all of them to numbered patches
   against a clean mainline tag. Recommendation: pinned source tarball for the
   full driver set, plus numbered patches for our local changes; this keeps the
   package small while remaining auditable.
2. **Kernel package name:** use `linux-postmarketos-exynos9810` now; revisit
   if postmarketOS/Nura adds an official exynos9810 package. Avoid
   `linux-samsung-starlte` to prevent colliding with the archived downstream
   package.
3. **Canonical config location:** commit `config-postmarketos-exynos9810.aarch64`
   and derive any per-build tweaks from `config-additions`; do not keep a
   second hand-maintained config in `out/`.
4. **Boot image implementation:** keep uniLoader for starlte (proven on
   hardware) and wrap `mkboot.py` as a device hook; test direct
   `heimdall-bootimg` separately before considering a switch.
5. **Out-of-tree modules:** in Phase 1 list and build only boot-critical ones
   (if any); later decide whether they are `APKBUILD` subpackages or stay in
   bigOS's device layer.
6. **pmOS/Nura rootfs migration:** explicitly out of scope here; Phase 4 only
   measures feasibility.
