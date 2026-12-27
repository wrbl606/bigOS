# Phase 4 experiment: pmOS/Nura console image for starlte

This document records the optional Phase 4 interoperability experiment from
[`NURA-PACKAGING-PLAN.md`](NURA-PACKAGING-PLAN.md). The goal is to prove that
the device/kernel packaging produced for bigOS can drive a plain
postmarketOS/Nura build on a throwaway path, without switching bigOS's Arch
Linux ARM rootfs.

## Scope and result

- **Inputs reused:** `devices/samsung-starlte/device-samsung-starlte/` and
  `devices/samsung-starlte/kernel/` (canonical config, config-additions,
  25-patch plain series, module manifest), plus the deviceinfo/boot layout.
- **Build tool:** pmbootstrap 3.13.1 against Nura pmaports (`main`, channel
  `edge`).
- **Target:** `samsung-starlte`, UI `console`, OpenRC, kernel
  `linux-postmarketos-exynos9810`, 4 parallel jobs.
- **Status:** completed (build/package interoperability proven; the finalized
  shared kernel/config/DT also boots on SM-G960F via the bigOS uniLoader boot
  image, see [`HARDWARE-BOOT-VERIFICATION.md`](HARDWARE-BOOT-VERIFICATION.md);
  direct Nura/Cheip boot-deploy hardware boot remains the next gate).

The experiment is separate from the shipping bigOS build. The reproducible
entry point is
[`devices/samsung-starlte/build/phase4-pmbootstrap.sh`](../devices/samsung-starlte/build/phase4-pmbootstrap.sh).

## Commands used

```sh
# prepare a pmaports checkout:
devices/samsung-starlte/build/prepare-aports.sh /path/to/pmaports

# create an isolated pmbootstrap config:
PMBOOTSTRAP=... PMAPORTS=... WORK=... \
    devices/samsung-starlte/build/phase4-pmbootstrap.sh --print-config

# build the kernel + device packages and a console rootfs:
PMBOOTSTRAP=... PMAPORTS=... WORK=... \
    devices/samsung-starlte/build/phase4-pmbootstrap.sh

# for a loop-device-free environment, obtain the rootfs chroot with:
PMB_INSTALL_ARGS=--no-image \
    devices/samsung-starlte/build/phase4-pmbootstrap.sh
# (equivalent to: pmbootstrap install --no-image --password phase4)
```

## Recorded run

This run used an unprivileged rootless podman container as root with
`--as-root`, because the host has no passwordless sudo. The container needed
three environment adaptations that are unrelated to the packaging itself:

1. `binfmt_misc` mounted in the container mount namespace and `qemu-aarch64`
   registered for aarch64 execution (the host cannot register binfmt).
2. a `mknod` wrapper that bind-mounts existing container device nodes (char
   device creation is restricted in user namespaces).
3. a `chmod` wrapper that accepts the already-correct 0666 mode on those
   bind-mounted device nodes.

The pmaports checkout was prepared with `prepare-aports.sh`: the archived
`device-samsung-starlte` and `linux-samsung-starlte` packages under
`device/archived/` were removed and the new packages were copied under
`device/samsung/`.

### Package builds

- `linux-postmarketos-exynos9810`: built with `abuild` in cross-native mode
  (`aarch64-alpine-linux-musl-gcc`), applying patches `0001`–`0025` and the
  canonical config + `config-additions` (`34m 36s`, `7.1.0-r0`).
  Package: `linux-postmarketos-exynos9810-7.1.0-r0.apk` (~12 MB compressed,
  33.5 MB installed; kernel release `7.1.0-zboot`; includes `/boot/vmlinuz`,
  `/boot/dtbs/exynos/exynos9810-starlte.dtb`, modules and
  `/usr/share/kernel/postmarketos-exynos9810/kernel.release`).
- `device-samsung-starlte`: built with `devicepkg-dev`
  (`devicepkg_build`/`devicepkg_package`), installing deviceinfo,
  `machine-info`, initramfs module list and kernel cmdline fragment
  (`5s`, `0.1-r0`).

Two packaging fixes came out of the real build:

1. `CONFIG_EXTRA_FIRMWARE`/`CONFIG_EXTRA_FIRMWARE_DIR` must not contain
   build-host paths in the canonical config; `scripts/export-kernel-config.sh`
   now normalizes both to empty strings (bigOS sets embedded firmware at boot
   image build time; pmOS/Nura needs a firmware package). Before this fix the
   kernel build failed with `No rule to make target '/brcm/...'`.
2. The archived downstream starlte deviceinfo had `bootimg_qcdt="true"`, but
   mainline `exynos9810-starlte.dtb` has no Samsung `model_info-chip`
   properties, so `dtbTool-exynos` failed with
   `model_info-chip ... invalid size` and `unable to locate any dtbs`.
   The deviceinfo now uses the mainline Samsung pattern:
   `deviceinfo_bootimg_qcdt="false"`, `deviceinfo_append_dtb="true"` and
   `deviceinfo_bootimg_append_seandroidenforce="true"`.

### Console image

- Rootfs built successfully with `pmbootstrap install --no-image`:
  - **399 packages**, 546.6 MiB installed (603 MB on disk), Nura edge
    (`ID=nura`, `ID_LIKE=alpine`), OpenRC (`/sbin/openrc`, `/sbin/init ->
    busybox`), `postmarketos-base`, `postmarketos-ui-console`,
    `device-samsung-starlte`, `linux-postmarketos-exynos9810`.
  - mkinitfs generated `/boot/initramfs` (9.0 MB) and boot-deploy generated
    `/boot/boot.img` (29.5 MB) with the appended `exynos9810-starlte.dtb`,
    `SEANDROIDENFORCE`, and the bigOS starlte kernel cmdline
    (`console=tty0 console=ramoops-1 ... s9p_vendor_m3_defaults ...`).
  - Ext4 rootfs image created with `mke2fs -d` from the rootfs chroot
    (1.4 GiB raw, 188 MB zstd) because the rootless container cannot attach
    host loop devices.
- Artifacts (gitignored) recorded under `out/phase4/`:
  - `samsung-starlte-console-boot.img`
  - `samsung-starlte-console-initramfs`
  - `samsung-starlte-console-rootfs.img.zst`
  - `linux-postmarketos-exynos9810-7.1.0-r0.apk` and
    `device-samsung-starlte-0.1-r0.apk`
  - `SHA256SUMS` / `manifest.json` (package hashes, config hash, patch hashes)
- Verified boot image header: `ANDROID!`, page size 2048, kernel 21,417,250
  bytes (appended FDT at offset 14,497,024), ramdisk 9,472,865 bytes,
  `SEANDROIDENFORCE` trailer, cmdline preserved.

**Follow-up sharing structure (after the Phase 4 run):** the canonical config
now keeps `CONFIG_CMDLINE=""`, `CONFIG_LOCALVERSION=""` and
`CMDLINE_FORCE` off (bigOS sets them in `scripts/build-boot.sh`), patch `0025`
installs the full starlte DTB, and `firmware-samsung-starlte` +
`build/prepare-cheip.sh`/`SHARING.md` complete the reusable package layer.
The Phase 4 artifacts under `out/phase4/` predate those follow-ups.

**Result:** the same deviceinfo/config/patch/package inputs drive both bigOS's
unprivileged builder and a plain Nura/pmbootstrap console image. The remaining
gaps are hardware boot testing and the rootfs/app/security porting items
listed below; no bigOS shipping path was switched.

## What a future musl/OpenRC rootfs migration would need

Collected while preparing/running this experiment (not implemented here):

- **Shell/session stack.** Phosh is only in Nura's `extra-repos/systemd/phosh`
  and no `phoc`/`squeekboard` port was found in the console/openrc tree; a
  Phosh image therefore implies selecting the systemd extra repo rather than
  OpenRC, plus porting/testing `phoc`, squeekboard, and the bigOS session
  integration. The console experiment deliberately uses UI `console` and
  OpenRC, so it validates packaging without claiming a graphical session.
- **Denial/Flutter prebuilts are glibc Arch packages.** `prebuilts/denial/`
  contains `denial-0.7.12-1-aarch64.pkg.tar.zst` and
  `denial-flutter-engine-1.0.7.12-1-aarch64.pkg.tar.zst`; they cannot be
  installed by apk/musl. A musl rebuild (or a musl-compatible Flutter Linux
  embedder) and APKBUILDs are required. No Flutter/Denial package exists in
  the checked-out Nura pmaports tree.
- **Systemd services.** The bigOS overlays carry 41 systemd service/timer units
  (`bigos-*`, `zrn-*`, `ztos-*`, `zboot-*`). An OpenRC image needs equivalent
  init scripts/service definitions or a deliberate decision to keep systemd
  through Nura's systemd extra repo.
- **Security spine.** The bigOS Python spine (~5.8k lines) must run on musl
  Python 3 and its runtime dependencies (`bwrap`/bubblewrap, seccomp/Landlock,
  D-Bus policy, PAM module `pam_zrnpasscode`, `zrn-passcode`/`zrn-passcoded`,
  IAL daemon/client libs) need Alpine/musl builds and test coverage. The
  kernel already enables `FS_ENCRYPTION=y`; `fscrypt` userspace tooling and
  initramfs/unlock integration still need packaging/porting.
- **Out-of-tree modules.** Boot/display/touch/USB/charging are built in (=y)
  in the canonical config, but bigOS's extra modules (`modem/`, `audio/`,
  `sensors/`, `haptics/`, `leds/`, `power/`, `score/`, `prebuilts/modules`)
  are not built by the kernel APKBUILD yet; they need source APKBUILDs or
  subpackages before they can be installed in a pmOS/Nura rootfs. The
  `kernel/modules.toml` manifest records their build dirs and load policies.
- **Firmware.** The canonical config's `CONFIG_EXTRA_FIRMWARE` is now empty
  (build-host path-independent); bigOS embeds the tracked `firmware/` blobs at
  boot-image build time. A pmOS/Nura image needs a firmware package (or
  device nonfree-firmware subpackage) installing the BCM4361 firmware/nvram/clm
  and Bluetooth patchram under `/lib/firmware`, plus the regulatory database.
- **Boot chain.** pmbootstrap's boot-deploy path appends
  `exynos/exynos9810-starlte.dtb` to `/boot/vmlinuz` and produces an Android
  boot image with the initramfs and `SEANDROIDENFORCE`. Hardware still requires
  the uniLoader shim (or a separate direct-S-Boot proof) and a boot test on
  SM-G960F; this experiment is build-only and does not claim a hardware boot.
- **Vendor daemons.** `cbd`/`lhd` stock Android vendor daemons and the vendor
  IAL backend (`/vendor/ztos/ial/starlte.py`) depend on the stock
  `SYSTEM`/`VENDOR` partitions; a pmOS/Nura image without bigOS's vendor
  layer needs a documented decision on mounting/binding those interfaces.
