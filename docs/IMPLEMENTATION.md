# bigOS Implementation Notes

## Phase 0 — Fork hygiene & floors
- Upstream inspected (`0f58fea`), `audio/` history audited for S9 mic work
  (CS47L93/ABOX commits retained as device material).
- Keep/refactor/delete map: `docs/FORK_MAP.md`.
- `bigos/tools/audit_credentials.py` reports `credential audit: clean` for
  shipping/build code (zero `zerone`/`toor`, no `NOPASSWD`, no `%wheel`,
  no password-enabled sshd, no bundled default accounts, no password SDK
  scripts outside `scripts/dev/`).
- CVE floors are declared in `packaging/floors.toml`, checked statically in
  CI and inside the build namespace with `pacman -Q` + `vercmp`; the image
  build fails closed if any floor is unmet.
- PipeWire compat hardening: `pulse.allow-module-loading = false` in
  `/etc/pipewire/pipewire-pulse.conf.d/10-bigos-no-modules.conf`; sandbox
  planner never binds `/run/user/*/pulse/native` and never sets
  `PULSE_SERVER`.

## Phase 1 — Zero-default provisioning
- `Settings` has no default password; `--profile=prod` rejects `--password`
  and `--firstboot-seed`.
- Build creates `bigos` shell user UID 1000 (`video,audio,input` only, no
  sudo/wheel/docker) and a separate `admin` UID 1001 maintenance account;
  both passwords are locked (`!` in `/etc/shadow`), root is `passwd -l`.
- Admin SSH is key-only (`PasswordAuthentication no`, `PermitRootLogin no`);
  `sshd` is enabled only for `--profile=dev` with an explicit public key, and
  disabled + masked (`/etc/systemd/system/sshd.service -> /dev/null`) in prod.
- `bigos-firstboot.service` orders before `greetd.service` and completes only
  after the passcode vault is set via `zrn-passcode` (stdin only), writing
  `/var/lib/bigos/provisioned`. Denial's lockscreen authenticates against the
  passcode vault through `pam_zrnpasscode` and starts locked.
- Polkit rules are action-specific and shell-user scoped; no wheel bypass.
- `initramfs/init` defaults to `prod`; USB NCM/ACM and unauthenticated telnet
  port 23 are armed only with `bigos.profile=dev`/`zboot.profile=dev`.
- Dev rescue/password scripts moved to `scripts/dev/` with runtime
  `BIGOS_PROFILE=dev` checks; `verify_floors.check_image` and
  `tests/qemu/boot-gates.sh` enforce their absence in prod images and close
  port 23.

## Phase 2 — Sandbox & IPC spine
- Signed format: `manifest.json` + `manifest.json.minisig`; `minisign`
  verification is fail-closed if signature, keys, or verifier are absent.
- Capabilities are symbolic enums only (`manifest.CAPABILITIES`); manifests
  containing `--talk=`, `--call=`, `--own=` or raw bus addresses are rejected.
- `bigos-launch` / `bigos-appctl` allocate dedicated UIDs from 20000+ and
  private state `/var/lib/bigos/apps/<app_id>/` (0700).
- Mandatory bwrap wrapper: `--unshare-all`, `--cap-drop ALL`,
  `--disable-userns`, `--die-with-parent`, `--new-session`, scrubbed env,
  RO `/usr` + app bundle, private tmpfs `/tmp`, own state at `/data`, no host
  `$HOME`, no shell control pipes; no network unless `network.client`.
- Mandatory baseline seccomp-BPF (`bigos/seccomp.py`) blocks kernel keyrings
  (`add_key`/`request_key`/`keyctl`), `unshare`/`setns`, `clone(CLONE_NEWUSER)`
  (clone3 returns ENOSYS to force filtered clone), mounting, ptrace, bpf,
  modules and handle syscalls.
- Per-sandbox `xdg-dbus-proxy --filter` is generated only from symbolic
  capabilities; systemd1, NetworkManager, PermissionStore and PolicyKit are
  never granted. The per-user session bus rejects app UIDs, so the filtered
  proxy runs as the shell user in `bigos-dbus-proxy@<app>.service` and systemd
  binds only its socket into the app's private runtime directory.
- `ztos-iald` enforces peer identity via D-Bus credentials and
  `/proc/<pid>/cgroup` app-unit tagging, and only allows declared
  `ial.<Interface>.read/write` capabilities (default deny for app UIDs).
- Portals: `bigos/portal.py` config prefers reviewed backends and blocks
  ScreenCast/RemoteDesktop/InputCapture; `bigos portal-revoke` calls
  `org.freedesktop.portal.Documents.RevokePermissions(ays)` directly for live
  revocation.
- Wayland security-context tagging is documented in `bigos/sandbox.py`
  (`BIGOS_SECURITY_CONTEXT=bigos-app:<id>`); Denial is the only compositor.

## Phase 3 — Media & Flutter (Level 1)
- `bigos-mediad` (`services/mediad`, Rust `zbus`/Tokio; Python reference
  fallback in `bigos/mediad*.py`) runs as the trusted shell user, exposes a
  host-only `/run/bigos/mediad.sock`, tracks MPRIS players with exact-name
  ownership, allows `PlayPause/Play/Pause/Stop/Next/Previous/Seek` while locked
  (blocks `Raise`/`OpenUri`/`Quit`/`SetPosition`), auto-pauses on BT
  disconnect/default-sink loss, and strips raw `mpris:artUrl` from widget
  metadata. Lock state comes from logind's session `LockedHint` with the
  `bigos-locked` marker as fallback; hardware volume keys adjust the default
  sink while locked without grabbing evdev, and the starlte Bixby key
  (`KEY_CAMERA`) toggles PlayPause for an active player or launches the signed
  Music app when nothing is active.
- Artwork helper validates local paths against allowed roots, size/magic
  limits and sends a sealed memfd (never a raw path to compositor/widgets).
- Headless worker (`bigos/worker.py`) owns queue/playback state in a
  dedicated UID sandbox and exposes a private socket so UI teardown/screen
  blank does not stop audio.
- WirePlumber config sets `bluez5.dummy-avrcp-player = false` (no BlueZ
  mpris-proxy), masks `bluetooth-mpris-proxy.service`, and reserves
  `Communication`/`Alarm` media roles for trusted daemons. `bigos-mediad`
  exports an MPRIS Player on the system bus and registers it with each BlueZ
  adapter (`org.bluez.Media1.RegisterPlayer`) for AVRCP control.
- Flutter integration uses the official Flutter Linux GTK embedder over
  Wayland (no `flutter-pi` / `flutter-embedded-linux`); the UI process is
  separate from the headless worker.
- Denial is the only session (`prebuilts/denial`, `bigos-denial-session`);
  the old Metro shell and its apps are removed. Lock screen PAM
  authentication uses `pam_zrnpasscode.so` against the zrn-passcoded vault.
- Hardware/system services were migrated from the retired shell tree into
  `services/system/` and are built by the image installer. `bigos-perf-bridge`
  forwards screen, shell and focus state to `zrnperfd`; `bigos-wwan-bridge`
  exposes the modem status file over ModemManager1 D-Bus for session clients.

## Track B — Device generalization (starlte)
- `devices/samsung-starlte/device.toml` encodes display modes
  (`compositor-quad`/`shader`), graphics env (`PAN_MAX_AFBC_PACKING_RATIO=0`),
  Flutter render scale and separate UI-thread settings in `graphics-quirks.env`,
  references to the new pmOS/Nura-style kernel config/patches/boot manifest,
  `suspend_mode=c2-idle`, `hotplug_requires_helper=true`,
  `has_persistent_rtc=false`, vendor daemons (`cbd`, `lhd` via
  `bigos-vendor-daemon@.service`), `driver-guards.toml` for crash-loop marks
  + no-rmmod, `max_safe_gain_db`, `CS47L93`/`HPOUT` and Madera HPDET metadata,
  and storage/fscrypt/physical-access threat metadata.
- Hardware packaging follows postmarketOS/Nura conventions:
  `devices/samsung-starlte/kernel/` has `APKBUILD`, canonical
  `config-postmarketos-exynos9810.aarch64`, `config-additions`, ordered plain
  `patches/0001..0024-*.patch`, `dts/` derivation and `modules.toml`;
  `device-samsung-starlte/` carries `APKBUILD`, `deviceinfo`, `modules-initfs`
  and `kernel-cmdline.conf`; `boot/boot-image.json` + `boot/uniloader/` cover
  the uniLoader/S-Boot chain. `scripts/build-device.sh` is the shared entry
  point and `scripts/validate-device.sh` / `bigos/tools/device_packaging.py`
  validate metadata, patch headers/application, config symbols, boot manifest
  and licence rules in CI (`bigos/tools/gates.py device`).
- `bigos-hwguard` consumes `driver-guards.toml` generically; no S9 paths in
  core.
- `bigos-storage` pre-aligns per-app state for fscrypt and produces fscrypt
  plans from device storage policy.
- Phase 4 pmOS/Nura interoperability experiment:
  [`docs/PHASE4-EXPERIMENT.md`](PHASE4-EXPERIMENT.md) and
  `devices/samsung-starlte/build/phase4-pmbootstrap.sh` reuse the same
  starlte device/kernel packages with pmbootstrap to build a plain
  console image and record what a musl/OpenRC rootfs migration would need.

## Verification
Run in a code-on-incus container:

```sh
python3 -m unittest discover -s tests -v
python3 bigos/tools/verify_floors.py
python3 bigos/tools/audit_credentials.py
python3 bigos/tools/gates.py device
python3 bigos/tools/gates.py profile --profile prod
scripts/validate-device.sh samsung-starlte
scripts/validate-device.sh qemu-virt
```


## Build prerequisites verified on this machine (Ubuntu 26.04)
- Debian/Ubuntu packages: `uidmap libarchive-tools mtools dosfstools e2fsprogs qemu-user-static binfmt-support xz-utils zstd cpio`.
- aarch64 binfmt must exist at `/proc/sys/fs/binfmt_misc/qemu-aarch64`; in a container
  without systemd PID 1 mount `binfmt_misc` and run `sudo scripts/dev/setup-binfmt-aarch64.sh`.
- Ubuntu 24.04+ AppArmor may restrict unprivileged user namespaces
  (`kernel.apparmor_restrict_unprivileged_userns=1`); set it to 0 via
  `/etc/sysctl.d/90-bigos-userns.conf` or run the build as root.
- The starting guides (`README.md`, `installer/README.md`) document all of the
  above and `installer/ztos doctor` checks and reports them.


## Verified QEMU build
- A clean `--fresh --target qemu --profile=prod` build was run on this machine
  (Ubuntu 26.04 host, inside code-on-incus with Ubuntu 24.04 container) and
  completed successfully in ~48 minutes, producing
  `build/ztos/qemu/ztos-qemu.img` (10 GB disk image, ~4.8 GB allocated).
- Package floors passed inside the Arch Linux ARM chroot:
  `xdg-dbus-proxy 0.1.9-1`, `xdg-desktop-portal 1.22.2-1`,
  `pipewire 1:1.6.12-1`, `wlroots0.20 0.20.3-2`, `bubblewrap 0.13.1-1`.
- Image gates passed: locked root (`!` in `/etc/shadow`), zero default
  accounts, shell user UID 1000 without sudo/wheel/docker, disabled/masked
  sshd, no dev rescue scripts, and the dev-only `psh.py`/`ssh-pw.py` helpers
  rejected in prod.
- Build fixes applied while bringing the build up:
  - Arch package name for libcryptsetup is `cryptsetup`.
  - Overlay/device-layer copies normalize ownership so root-run container
    builds do not leak the checkout UID into `/etc` or `/vendor`.
  - Floor version comparison handles Arch epochs (`1:1.6.12-1`).
  - Prod rootfs gate rejects the removed dev-only SDK/password helpers.
