# bigOS — Coding Agent Context & Fork Blueprint

> **Current milestone:** Audio Player OS (Level 1) — see
> [`docs/MILESTONE_AUDIO_PLAYER.md`](docs/MILESTONE_AUDIO_PLAYER.md) for the
> active scope, broker wiring, Flutter SDK plugin layout and exit gates.

## 1. Mission & Incremental Scope
Fork `Zerone-Laboratories/ztOS` (keeping `ztos-ial` separate) into **bigOS**, a security-first, minimal phone OS targeting Galaxy S9 (`starlte`, Exynos 9810, mainline Linux 7.1) with multi-device portability.
Build in strict levels—never add later-level features until earlier security gates pass:
- **Level 0 (Spine):** Zero-default identity, split UIDs, mandatory app sandbox, IPC/portal boundary, blank shell.
- **Level 1 (Audio Player):** Headless background playback + Flutter UI + lock-screen media broker (`bigos-mediad`).
- **Level 2 (Camera):** Portal contract + trusted LED/pill indicator (QEMU virtual/UVC first; S9 camera driver not started).
- **Level 3 (Calls & SMS):** Typed D-Bus daemons for Contacts/SMS/Call Logs + `CallAudio1` routing (S9 call audio not routed yet).

### Golden Architecture Rule
1. **Track A (`devices/qemu-virt`, SSH `localhost:2222`) first:** Build and verify all security, provisioning, IPC, portal, Flutter, and media components without S9 hardware quirks.
2. **Track B (`devices/samsung-starlte`) second:** Bring up Exynos 9810 hardware incrementally.
3. **Generalize every hardware fix:** NEVER hardcode S9 quirks into `bigos-core`, `Denial`, `bigos-mediad`, or apps. Encode them as reusable capabilities in `devices/<codename>/device.toml` (matching upstream `ztos-devices`: `overlay/`, `packages.txt`, `[ial]`, `[android]`), typed `ztos-ial` interfaces, or parameterized systemd/WirePlumber templates.

---

## 2. Repository Split, Licensing & What to Keep / Drop
- **Licensing (preserve boundaries):** `ztOS`, `ztos-core`, `ztos-build`, `ztconflo` = `GPL-3.0`; `ztos-ial` + interface specs = `LGPL-2.1-or-later`; kernel/drivers = `GPL-2.0`. Keep `ztos-ial` cleanly separable.
- **Fork as-is (hardware & boot):** `kernel/`, `initramfs/`, `audio/`, `haptics/`, `leds/`, `power/`, `sensors/`, `modem/`, `firmware/`, `devices/samsung-starlte/`, `devices/qemu-virt/`.
- **Fork & harden:**
  - `ztos-ial` (`libztos-ial`, `ztos-iald`, `Display1`/`Power1`/`Perf1`/`AudioDevice1`/`CallAudio1`/`Modem1`/`Sensors1`/`Lights1`): close upstream bypasses so *only* `ztos-iald` touches hardware, enforcing kernel peer creds (`SO_PEERCRED` / cgroup / proxy tag).
  - `Denial` (compositor + Flutter shell): the only bigOS shell, with S9 display/OLED quirks kept declarative in the device layer (`compositor-quad` dimming, `PAN_MAX_AFBC_PACKING_RATIO=0`, 360 pt scaling). `security-context-v1` tagging is documented in `bigos/sandbox.py`.
- **Drop:** `PySide6` + shared `ztos-zygote`, `ZrnMetroCore` bundled apps (Phone/Messaging/People/ZrnDevTest bloat), Waydroid/ATL, `ztos-apprepo`, default `alarm`/`zerone` account plumbing, `pacman`-coupled updater, broad `wheel` polkit rules.
- **Dev environment:** `nix develop` provides QEMU, `wlroots 0.20`, Wayland, GTK, Python, and kernel tools (host needs `aarch64` binfmt + `/etc/subuid`/`/etc/subgid`). Base rootfs candidates: Arch Linux ARM or Debian `forky` (both carry `wlroots 0.20`; Debian `trixie` ships `0.18`).

---

## 3. Non-Negotiable Security Invariants & Patch Floors

### Package Floors (verify in build/CI)
- `xdg-dbus-proxy >= 0.1.9` — fixes `CVE-2026-94422` (reply-serial bypass of `--filter`).
- `xdg-desktop-portal >= 1.22.1` — fixes `CVE-2026-55889` (predictable `GRand` PRNG in `FileTransfer.RetrieveFiles`).
- `PipeWire >= 1.6.6` — fixes `CVE-2026-5674` (PulseAudio compat `dlopen()` sandbox escape). Also set `pulse.allow-module-loading = false` and NEVER mount the PulseAudio compat socket into sandboxes.
- `wlroots 0.20.x` (API-breaking across minor versions).

### Provisioning & Split Identities
- **Zero default passwords:** Never create `zerone`/`toor` or retain Arch's `alarm`/`alarm` or `root`/`root`. Run `passwd -l root` (`!` in `/etc/shadow`) and remove all bundled `authorized_keys`. Note upstream user resolution lives in `/etc/ztos/user.conf` (`user.sh`, `ztos_user.py`, `services/system/ztos-user.h`, `ztos-user-dropins`).
- **Require explicit provisioning:** Build-time admin SSH pubkey (dev/personal) or extended `zboot-firstboot.service` wizard forcing passcode creation before launching the normal shell.
- **Three-tier UID model:**
  1. **Admin:** Separate maintenance account, SSH key-only (`PasswordAuthentication no`, `PermitRootLogin no`), `Defaults tty_tickets` + short `sudo` timeout, no `docker` group; `sshd` disabled in `--profile=prod`.
  2. **Shell user (UID 1000):** Runs Denial + trusted brokers (`bigos-mediad`), **NOT** in `wheel`, `sudo`, or `docker`. Replace `/etc/polkit-1/rules.d/50-zboot-nm.rules` with action-specific polkit rules.
  3. **Per-app UIDs (`20000+`):** Dedicated UID per app; private state under `/var/lib/bigos/apps/<app_id>/` (pre-aligned for future `fscrypt`). Plan read-only `/usr`.
- **Profile gating:** Gate unauthenticated initramfs USB `telnet 172.16.42.1` (`scripts/dev/psh.py`) and password SDK scripts (`$ZTOS_PASSWORD`, `$ZTOS_ROOT_PASSWORD`, `scripts/dev/ssh-pw.py`) strictly behind `--profile=dev`. Omit them from `--profile=prod`.
- **Lock-on-boot:** Keep `greetd` `[initial_session]` autologin (`zboot-session`) paired with Denial booting straight into the lock screen whenever a passcode is configured.

### App Sandbox & IPC Spine
- **One signed format:** `manifest.json` + `.minisig`. Default-deny; use symbolic capability enums (never raw D-Bus `--talk=`/`--call=` strings from manifests).
- **Mandatory launch wrapper:** `bubblewrap` (`--unshare-all --die-with-parent --cap-drop ALL --disable-userns`, `PR_SET_NO_NEW_PRIVS`, scrubbed env, RO `/usr` & app bundle, private tmpfs `/tmp`, no net unless declared) + mandatory baseline seccomp BPF filter (block kernel keyrings & nested userns) + systemd scope memory/PID caps. Optionally stack Landlock by runtime ABI syscall probing.
- **Display & D-Bus isolation:** Tag app Wayland sockets with `security-context-v1` (strip screencopy, virtual input, future `zwlr_layer_shell_v1`). Run separate per-sandbox `xdg-dbus-proxy --filter` instances (blocking `systemd1`, `NetworkManager`, `PermissionStore`, undeclared `ztos-ial`). Retire raw session control pipes from untrusted reach (host-only / authenticated D-Bus).
- **Portals & live revocation:** Default to one-shot `FileChooser` or `AddFull` directory exports via `xdg-document-portal` (never raw `:rw` bind mounts). Settings must call `org.freedesktop.portal.Documents.RevokePermissions` directly for live revocation (upstream loads DB once at startup).

---

## 4. Flutter & Level 1 Background Media Architecture
- **Flutter embedder:** Official Flutter Linux GTK embedder over Wayland. Do NOT use `sony/flutter-embedded-linux` (CLI lags) or `ardera/flutter-pi` (exclusive DRM/GBM). Consolidate future system widgets into **one** trusted Flutter host process (never one engine per widget).
- **Known Flutter/Mesa gotchas to test early:** Impeller GLES default vs `--no-enable-impeller` (+ `PAN_MESA_DEBUG=noafbc` if streaking); GTK3 + Mesa `26.3.1` `EGL_BAD_MATCH` regression on Wayland; fixed 60 Hz `VsyncWaiterFallback`; `im-wayland` first-tap OSK bug.
- **Headless media split:** Run playback (`media_kit` + `audio_service_mpris` or native C/Rust daemon) in its own UID `20000+` sandboxed worker, communicating with the Flutter UI over a private `/run/app/` socket so UI surfaces tear down when hidden/locked (no idle GPU/60 Hz GTK wakeups).
- **PipeWire/WirePlumber & MPRIS:**
  - Set `bluez5.dummy-avrcp-player = true` in `monitor.bluez.properties`; do NOT run BlueZ `mpris-proxy`.
  - Enforce `media.role` server-side (reserve `Communication`/`Alarm` for trusted daemons).
  - Exact MPRIS ownership only: `--own=org.mpris.MediaPlayer2.<app_id>.*` (never wildcard).
- **Trusted broker `bigos-mediad` (Rust, `services/mediad`):** Tracks active player over MPRIS, routes AVRCP/BlueZ media keys and hardware volume keys while locked, triggers "becoming noisy" auto-pause on BT disconnect/default-sink drop, relays metadata to host-only session controls. While locked: expose only `PlayPause`/`Play`/`Pause`/`Stop`/`Next`/`Previous`/`Seek` (block `Raise`/`OpenUri`/`SetPosition`). Never open raw `file://` `mpris:artUrl` paths in compositor/widgets—transfer via sealed memfd/RO fd validated and downscaled in a restricted helper.

---

## 5. Phased Execution Roadmap & Exit Gates

### Track A — Hardware-Agnostic (`qemu-virt`)
- **Phase 0 (Fork Hygiene & Floors):** Split repos cleanly, preserve licenses, drop bloat, run credential/privilege audit:
  `git grep -nE 'zerone|toor|alarm|NOPASSWD|sudoers|wheel|user\.conf|ztos-user|authorized_keys|ssh-pw|50-zboot'`
  *Gate:* Clean build boots stub shell in QEMU; CVE package floors verified in CI.
- **Phase 1 (Zero-Default Provisioning):** Locked `root`, split 3-tier UIDs, scoped polkit, `--profile=dev` rescue gate, boot-to-locked.
  *Gate:* In `--profile=prod`, `/etc/shadow` `root` starts with `!`, `sudo -n true` and `su -` fail from shell user, port `23` closed, reboot lands on lock screen.
- **Phase 2 (Sandbox & IPC Spine):** Signed manifest launcher, `bwrap`+seccomp+scopes, `security-context-v1`, `xdg-dbus-proxy --filter`, portals, `ztos-iald` peer-cred checks.
  *Gate:* Hostile test app cannot read sibling app dirs, `$HOME`, `/proc/1`, session control sockets, or undeclared `ztos-ial`; revoking a folder cuts off active reads immediately.
- **Phase 3 (Media & Flutter):** Headless worker + `bigos-mediad` + PipeWire/WirePlumber policy + Flutter UI rendering/OSK test.
  *Gate:* Audio survives UI kill and screen blank; lock screen blocks `Raise`/`OpenUri`; sink disconnect auto-pauses.

### Track B — Galaxy S9 (`starlte`, Mainline 7.1)
- **Phase 4 (Kernel, Boot & Vendor Containment):** Verify `CONFIG_USER_NS`, `CONFIG_SECCOMP_FILTER`, `CONFIG_SECURITY_LANDLOCK`, and `/sys/kernel/security/lsm`. Only write `BOOT`/`USERDATA` (stock `SYSTEM`/`VENDOR`/`EFS` untouched). Preserve crash-loop mark files (`/var/lib/ztoscorenetworking/modem-loading`, `/var/lib/ztoscsf-sensorhub/loading`, `/var/lib/ztoscirrusaudio/loading`), never `rmmod` hardware modules (reboot instead), load `zrn-hotplug.ko` before offlining cores, keep TWRP recovery pass-through note (`systemctl reboot --reboot-argument=recovery`). Confine proprietary `cbd` and `lhd` (off RO `zrn-android-root`) inside restricted systemd units.
  *Gate:* Phase 1–2 security checks pass on live `starlte` with 0 failed systemd units.
- **Phase 5 (Display, Power & Mali):** Port the DECON flip fixes (`devices/samsung-starlte/kernel/patches/0004-drm-s9p-complete-page-flips-in-one-refresh.patch`) and `PAN_MESA_DEBUG=noafbc` via device-layer env; verify `zrn-cpuidle` (C2) + `zrnperfd` idle power-down and speaker/BT playback soak.
  *Gate:* Multi-hour screen-off audio soak over speaker (`MAX98512`, capped volume) and paired BT with 60 fps UI and no streaking.
- **Phase 6 (3.5 mm Jack — `CS47L93`):** (1) Audit `audio/` commits + stock 4.9 DT and SPI probe (`CONFIG_MFD_MADERA`, `CONFIG_MFD_CS47L92`, `CONFIG_SND_SOC_CS47L92`); (2) manual `snd-zrn-abox` → `HPOUT` route (**SAFETY:** test with cheap disposable wired headphones at minimum gain, NOT in ears, until calibrated); (3) Madera `HPDET`/`MICD` auto-detect (distinct from Arizona `arizona-jack.c`), TRRS mic, buttons, WirePlumber switching + unplug auto-pause.
- **Phase 7 (Storage & Levels 2–3):** Wire `fscrypt` onto `/var/lib/bigos/apps/<app_id>/`; document physical TWRP/bootloader threat model per device. Prototype Level 2–3 portal contracts against QEMU mocks before S9 drivers.

---

## 6. S9-to-Generic Generalization Contract (`device.toml` / templates)
Encode every `starlte` quirk into reusable slots:
- No backlight/gamma sysfs → `backlight_mode = "sysfs" | "compositor-quad"`, `color_tone_mode = "gamma" | "shader"` (`Display1`)
- `PAN_MESA_DEBUG=noafbc` / Impeller flags → device `graphics-quirks.env` (never hardcoded in `bigos-core`)
- DECON flip patch → `devices/<id>/kernel/patches/` numbered series + 60 fps page-flip smoke test
- No true suspend (`zrn-cpuidle` C2 + `zrn-hotplug.ko`) → `suspend_mode = "c2-idle" | "s2idle" | "mem"`, `hotplug_requires_helper = bool` (`Power1`/`Perf1`)
- No persistent RTC → `has_persistent_rtc = false` (NTP wait/gate + monotonic timers)
- Stock `SYSTEM`/`VENDOR` daemons (`cbd`, `lhd`) → generic hardened `bigos-vendor-daemon@.service` template
- Crash-loop mark files & no-`rmmod` rule → declarative `driver-guards.toml` consumed by generic `bigos-hwguard`
- `MAX98512` cap / `CS47L93` `HPOUT` & jack → device WirePlumber/UCM profile (`max_safe_gain_db`, `jack_detect_mode`)
- Unlocked bootloader / TWRP physical access → shared `bigos-storage` `fscrypt` unlock + per-device `security_tier` (`verified_boot = false`)

---
## 7. Immediate First Actions (Start Here)
1. Inspect the repository layout, licenses, git history (check `audio/` for any recent S9 mic commits), and run the Phase 0 `git grep` credential/privilege audit.
2. Output a concrete keep/refactor/delete file map before making destructive edits.
3. Draft `devices/qemu-virt/device.toml` and `devices/samsung-starlte/device.toml` implementing the Section 6 schema (aligned with upstream `ztos-devices`).
4. Implement Phase 0 CI/QEMU checks enforcing the CVE package floors, locked `root`, non-`sudo` shell user, and `--profile=prod` rescue exclusion.