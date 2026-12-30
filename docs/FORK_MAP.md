# bigOS Fork Map (Phase 0)

This apply map documents what was kept, refactored or dropped when forking
`Zerone-Laboratories/ztOS` at `0f58fea` into bigOS. Licensing boundaries are
preserved: `LICENSE` (GPL-3.0) for core/build, `ial/LICENSE`
(LGPL-2.1-or-later) for `ztos-ial` and its specs, and `kernel/LICENSE`
(GPL-2.0) for kernel/driver material.

## Keep (hardware and boot path)
- `kernel/`, `initramfs/`, `audio/`, `haptics/`, `leds/`, `power/`,
  `sensors/`, `modem/`, `firmware/`, `score/`, `bluetooth/`, `camera/`,
  `media/`, `prebuilts/` — S9 bring-up material kept in the device tree and
  never hardcoded into core.
- `devices/qemu-virt/` and `devices/samsung-starlte/` — Track A/B device
  layers, now with `device.toml` slots (Section 6 contract).
- `services/system/` — hardware and session daemons retained from the retired
  shell tree (`zrnperfd`, `zrn-passcoded`, keyring, sensors, modem, COR-U,
  splash, pinpad and the PAM bridge); built into bigOS images by the installer.
- `os/overlay/`, `rootfs/overlay/` — system services and runtime helpers.

## Refactor & harden
- `ial/` — `ztos-iald` now checks kernel peer credentials and per-app
  symbolic `ial.<Interface>.read/write` capabilities (`ztos_ial/policy.py`);
  app UIDs >= 20000 are denied by default and require cgroup tagging.
- `installer/ztos_installer/build.py` — zero-default provisioning, three-tier
  UID model (`bigos` UID 1000 no sudo/wheel/docker, `admin` UID 1001 key-only,
  app UIDs 20000+), `--profile=prod|dev`, CVE package floor enforcement,
  image security gates before packing.
- `installer/ztos_installer/cli.py` — `--profile`, `--admin-key[file]`,
  `--admin-user`, dev-only `--password` / `--firstboot-seed`; default user
  `bigos` and no default password.
- `rootfs/overlay/usr/lib/ztos/user-templates/etc/polkit-1/rules.d/` —
  action-specific polkit rules scoped to the active local shell user; broad
  `wheel` rules removed.
- `initramfs/init` — USB NCM/ACM and unauthenticated telnet on
  `172.16.42.1:23` are strictly dev-profile only (`bigos.profile=dev`);
  production defaults to no rescue network/telnet.
- `devices/*/device.toml` + `driver-guards.toml`, `graphics-quirks.env` —
  every S9 quirk is declarative and consumed by generic components
  (`bigos-hwguard`, `bigos-vendor-daemon@.service`, `bigos-storage`,
  `bigos/device.py`). Device kernel packaging now follows postmarketOS/Nura
  conventions under `devices/samsung-starlte/{kernel,device-samsung-starlte,boot}/`
  with numbered plain patches, canonical config and `boot-image.json`; see
  `docs/NURA-PACKAGING-PLAN.md`.
- New `bigos/` security spine:
  - `manifest.py`, `launcher.py`, `sandbox.py`, `seccomp.py`, `appctl.py` —
    signed `manifest.json` + `.minisig` default-deny launcher with bwrap,
    baseline seccomp (keyrings/nested userns blocked), xdg-dbus-proxy filters,
    per-app UIDs and private state.
  - `portal.py` — document portal defaults and live
    `org.freedesktop.portal.Documents.RevokePermissions`.
  - `mediad.py`, `mediad_daemon.py`, `artwork.py`, `worker.py` —
    trusted `bigos-mediad` broker, lock-screen transport policy, noisy
    auto-pause, sealed-memfd artwork helper, headless playback worker.
  - `firstboot.py` — forced first-boot passcode wizard before greetd.
  - `hwguard.py`, `storage.py`, `device.py` — generic hardware guards,
    pre-aligned per-app state/fscrypt wiring, device contract loader.
  - `tools/verify_floors.py`, `tools/audit_credentials.py`, `tools/gates.py`
    and `.github/workflows/bigos-security-gates.yml` — CI/QEMU gates.

## Delete / drop
- `android/atl/`, `android/waydroid/`, `android/push/` and
  `prebuilts/ztOSAndroidRuntimeV1/` — Waydroid/ATL/push bloat dropped.
- The old single-file wlroots 0.20 Metro shell, toolkit, bundled apps and
  App Store were retired; only the useful backend daemons moved to
  `services/system/`.
- The alternate Wayland shell fallback (its submodule, package list,
  documentation, session wrapper, PAM service, device config and profiling
  scripts) was dropped; Denial is the only shell and GNOME app asset packages
  live in `os/packages/gnome-apps`.
- `os/overlay/etc/polkit-1/rules.d/50-ztos-update.rules`,
  `50-ztstore.rules`, `rootfs/overlay/etc/polkit-1/rules.d/50-ztos-devices.rules`
  — broad/wheel rules replaced by scoped templates.
- `rootfs/overlay/etc/sudoers.d/10-wheel`, `99-ztos-alarm`,
  `usr/lib/ztos/user-templates/etc/sudoers.d/*` — default/wheel/NOPASSWD
  grants removed; only generated `10-admin` remains.
- `sdk/` (PySide6 + shared `ztos-zygote`) and `os/apps/`, `apps/music/`
  — Qt-for-Python bloat dropped; Level 1 targets the official Flutter Linux
  GTK embedder.
- `rootfs/home-alarm/`, `devices/samsung-starlte/migrate-beta1.sh` — legacy
  default-account plumbing removed.
- `scripts/psh.py`, `scripts/ssh-pw.py` — moved to `scripts/dev/` with a
  `BIGOS_PROFILE=dev` runtime guard; never installed by the image build.
- `os/overlay/usr/local/sbin/ztos-update` and update/ztstore units/services —
  pacman-coupled updater and store helper dropped from the image pipeline.

## Files added for gates
- `packaging/floors.toml` — CVE floors: `xdg-dbus-proxy >= 0.1.9`,
  `xdg-desktop-portal >= 1.22.1`, `pipewire >= 1.6.6`, `wlroots0.20 0.20.x`,
  `bubblewrap >= 0.8.0`; PipeWire `pulse.allow-module-loading = false`.
- `devices/qemu-virt/device.toml`, `devices/samsung-starlte/device.toml` —
  Section 6 schema aligned with upstream `ztos-devices` (`overlay/`,
  `packages.txt`, `[ial]`, `[android]`).
- `tests/` — 63+ unit tests and QEMU boot-gate script.
- `.github/workflows/bigos-security-gates.yml` — CI static, floors, profile,
  and QEMU prod-image gates.
