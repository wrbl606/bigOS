# Session migration: Denial default, Phosh fallback

Status: **Denial is the default bigOS session; Phosh remains installed as a
fallback; ztMETRO is retired from images.** The default greetd command is
`/usr/local/bin/bigos-denial-session`, which launches Denial locked through
`pam_zrnpasscode`. `zboot-session phosh` still switches cleanly to the Phosh
session (Phoc + Phosh + Stevia + GNOME session daemons) where needed. The
ztMETRO compositor/shell and its Metro-only apps are no longer installed,
built, or started by the image.

Denial's system defaults in `/etc/xdg/denial/settings.json` use a solid
overlay: `appearance.transparencyMode` is `off`, `appsRealGlass` is `false`,
and the lock screen `blurRadius` is `0`, so the shell spends no GPU time on
frost, glass or blur by default. The starlte device overlay provides the
DSI-1 output configuration (`scale=DSI-1,3`). Denial packages are pinned signed
aarch64 prebuilts in `prebuilts/denial` and installed by the device layer.

The `ztmetro/` source directory is retained for hardware and system services
that still live there (`zrn-passcoded`, `zrnperfd`, sensors, modem, COR-U,
splash, pinpad, keyring, PAM bridge). The ztMETRO shell binary,
`ztmetro-session`, its `.desktop` entry, ztapps/ztsettings/ztfiles/ztdevices
and the other Metro-era apps are cut from the image.

## Session stack

- **Phoc** — wlroots Wayland compositor (DRM/KMS, libinput, outputs,
  layer-shell, screen capture).
- **Phosh** — GTK3 mobile shell client (top/home bars, lock screen, launcher,
  notifications, app switcher, quick settings).
- **Stevia** — on-screen keyboard provider.
- **gnome-session + GNOME settings daemons + portals** — session services.
- **Denial** — the default mobile shell (`deniald`, the Flutter UI and
  `denial-session`), started locked by **bigos-denial-session**: log rotation,
  session identity, Panfrost quirk defaults, boot-splash handoff, the
  `wayland-0` sandbox socket and `/run/ztos-splash/done`.
- **bigos-phosh-session** — the fallback wrapper for Phosh: log rotation,
  session identity, Panfrost quirk defaults, boot-splash handoff and launch of
  `/usr/bin/phosh-session`.

Phoc uses `/etc/phosh/phoc.ini` from the starlte device overlay: DSI-1,
scale 4 (360x740 logical, matching ztMETRO's automatic phone density),
XWayland off.

Phosh packages are listed in `os/packages/phosh` and installed in both dev and
prod images. `os/packages/phosh-apps` keeps only the upstream packages whose
binaries/assets feed the signed sandboxed bigOS bundles (Calculator, Clocks,
Text Editor, Image Viewer, Weather); unsandboxed user-level apps are not
installed. Only signed bigOS app bundles are visible in the launcher, plus
`org.gnome.Console.desktop` in the dev profile; see `docs/APP_POLICY.md`.
Phosh 0.59 provides its own built-in Polkit authentication agent
(`phosh-polkit-auth-agent`); no external polkit-gnome agent is required.

## Lock screen / first boot

The shell user has no Unix password by design. Denial's lock screen calls PAM
service `denial`; `/etc/pam.d/denial` uses `pam_zrnpasscode.so`, which asks the
session conversation for the passcode and verifies it against
`zrn-passcoded` over `/run/zrn-passcoded.sock`. Phosh uses
`/etc/pam.d/phosh` in the same way. `zrn-passcoded` allows those requests from
`/usr/bin/deniald` (added by the `10-denial.conf` drop-in) and
`/usr/lib/phosh/phosh` (the built-in default) or root. The first-boot PIN/seed
(dev seed `2137`) therefore unlocks either shell exactly as it unlocked
ztMETRO.

The PAM module is compiled from `ztmetro/passcoded/pam_zrnpasscode.c` by
`make install-system` and installed as `/usr/lib/security/pam_zrnpasscode.so`.
No ztMETRO binary is allowlisted by `zrn-passcoded` anymore.

## Phosh fork, quick iteration and profiling

bigOS builds Phosh from the fork at `third_party/phosh` (GitHub
`wrbl606/phosh`, branch `bigos`, based on upstream v0.59.0) and installs it
over the packaged `phosh` during every image build. The package is kept for
its dependencies and non-fork files. Set `BIGOS_PHOSH_SRC=/path/to/phosh` to
build an image from another checkout, or update the submodule commit after
pushing fork changes:

```sh
# edit ../phosh or third_party/phosh, commit and push origin/bigos
git -C third_party/phosh fetch origin && git -C third_party/phosh checkout origin/bigos
git add third_party/phosh && git commit -m "phosh: bump fork"
```

### Fast iteration loop

`scripts/dev/phone-push-phosh.sh` syncs the fork to the phone, builds it
natively with meson/ninja (`debugoptimized`, symbols kept), installs it with
`meson install`, and restarts the Phosh session with `zboot-session phosh`.
The first build takes several minutes; later edits rebuild incrementally.

```sh
scripts/dev/phone-push-phosh.sh                # build/install/restart
scripts/dev/phone-push-phosh.sh --no-restart   # install only
PHOSH_SRC=/path/to/phosh scripts/dev/phone-push-phosh.sh
```

The default source is the sibling checkout `../phosh` when present (the
standalone fork directory), otherwise `third_party/phosh`.

The native phone build keeps symbols (`debugoptimized`, not stripped), so
`perf` and `gdb` resolve Phosh functions and source lines.

### Profiling stutter, GPU/CPU and touch

Dev images include `gdb`, `perf`, `strace`, `sysprof`, `libinput-tools`,
`evtest` and `evemu` (`os/packages/dev`); `meson` and `glib2-devel` are in
`os/packages/phosh` because both profiles build the fork. The S9 kernel has
hardware PMU events for the A55 and Mongoose cores, but no ftrace/
tracepoints; `perf` stack sampling works. `sysprof` is available for
counters/D-Bus (`--no-perf`); its kernel perf sampler currently reports
`Operation not supported` on this kernel, so use `perf` for stack profiles.

```sh
scripts/dev/phone-profile-phosh.sh all 8        # perf + telemetry + touch
scripts/dev/phone-profile-phosh.sh perf 8       # CPU stacks (DWARF, phosh+phoc)
scripts/dev/phone-profile-phosh.sh telemetry 8  # threads, CPU/GPU freq, DRM
scripts/dev/phone-profile-phosh.sh touch 8      # live touch events + raw YAML
scripts/dev/phone-profile-phosh.sh gdb          # all-thread backtraces
```

Artifacts land in `build/phosh-profile/<timestamp>-<mode>/`. `telemetry`
writes both human-readable `telemetry.txt` and time-series `telemetry.json`
(per-thread CPU samples, CPU/GPU frequencies, DRM clients); `all`/`perf` save
`perf.data` and `perf.txt` (per-thread hot symbols/stacks); `touch` streams
normalized `libinput debug-events` lines while recording raw evdev to
`touch-raw.yml` (replay on the phone with `libinput replay`). `all` also saves
the raw recording, touch events, and recent journal lines matching
libinput/touch/timeout warnings.

### Session clock bridge (`bigos-perf-bridge`)

`zrnperfd` is still the owner of CPU/GPU clock safety, thermal and power
limits on the S9, but the retired ztMETRO shell used to send it the shell PID,
front-app PID, screen state and motion hints over `/run/zrnperfd.ctl`. Phosh
and Denial do not, so without a bridge `zrnperfd` stays in its `idle0`
resting state for the entire session: GPU capped at 260 MHz, little cores at
1.15 GHz and only cpu4 online at 400 MHz. That was the main reason the Phosh
profile capture showed those caps.

`bigos-perf-bridge` (root service enabled in the starlte device layer)
reconciles that state twice a second:

- reads the built-in panel's DRM DPMS state and sends `screen on/off`;
- finds the active shell (`deniald` or `phosh`) and sends `shell PID`, updating
  it after a session restart;
- sends `base nominal` so the screen-on resting floor is zrnperfd's nominal
  rung instead of idle0: little cores up to ~1.5 GHz, cpu4 up to ~1.07 GHz and
  GPU ceiling 572 MHz without waiting for the first touch;
- for Denial, reads the focused window from `deniald`'s control socket and
  sends `focus PID APP_ID` so the dynamic boost ladder follows app load. A
  touch still boosts to the interactive rung (second big core, 1.794 GHz big
  cluster ceiling), and sustained load can reach rapid (all four big cores at
  the ztOSIAL 1.794 GHz safety cap and little cores at 1.794 GHz).

zrnperfd's `base` command and touch-hold fix live in `ztmetro/perfd/zrnperfd.c`.
The safety caps from ztOSIAL `Perf1` (2.704 GHz with one big core, 2.314 GHz
with two, 1.794 GHz with three or four) are unchanged.

### Visualising a capture

```sh
scripts/dev/phosh-profile-report.py                    # newest capture
scripts/dev/phosh-profile-report.py build/phosh-profile/<dir> --open
```

`phone-profile-phosh.sh` also generates `<capture>/report.html` automatically
after each capture. The self-contained HTML report shows:

- summary cards and warnings (GPU cap, hottest thread/hotspot, touch lag)
- interactive CPU-usage-by-thread timeline with touch-down/up and journal
  warning markers overlaid
- CPU frequency timeline and GPU current/max/available frequency chart
- per-slot touch timeline and normalized touch path (down/motion/up, jumps,
  gaps) for separating touch-panel artifacts from compositor/software lag
- perf hotspot bar chart and sortable tables for threads, CPU/DRM state,
  touch events, journal lines and gdb output

Captures from before `telemetry.json` existed still render summary tables and
perf/touch sections; re-run `all` for time-series charts.

How to read it:

- **CPU/thread bottleneck:** `telemetry` shows which phosh/phoc thread burns
  CPU and whether the big core is at its cap; `perf.txt` shows the hot
  functions/stacks per thread (the fork build has debug symbols).
- **GPU bottleneck:** `telemetry` shows whether GPU `cur_freq` is stuck at
  `max_freq` and whether `max_freq` is capped below `available_frequencies`
  (on the current S9 image the GPU cap has been observed at 260 MHz while
  455/572 MHz are available); DRM fdinfo shows GPU memory/frequency per
  client. Panfrost debugfs does not expose a busy-percent counter.
- **Touch panel vs software:** `touch` shows `TOUCH_DOWN/MOTION/UP`
  coordinates/timestamps and gaps/jumps; `touch-raw.yml` preserves raw evdev
  for slot/SYN_DROPPED/firmware anomalies. Software lag appears as libinput
  `client bug: event processing lagging behind` warnings in the journal
  (already seen on the S9) and correlates with CPU stalls in `perf`/`gdb`.
- **Runtime debug logs:** edit `/home/bigos/.config/bigos/phosh.env` (for
  example `G_MESSAGES_DEBUG=phosh-shell phosh-animation`) before restarting,
  or change `LogDomains` live via `mobi.phosh.Shell.DebugControl`.

## Session switch / inspection

```sh
# inspect current greetd command
zboot-session

# restart the graphical session cleanly into Phosh
sudo zboot-session phosh
```

On an already-built dev phone without a rebuild, install the packages from the
official Arch Linux ARM `extra` repository first:

```sh
sudo pacman -Sy --needed phosh phoc phosh-mobile-settings phosh-tour \
    stevia xdg-desktop-portal-phosh gnome-session gnome-settings-daemon \
    gnome-shell upower iio-sensor-proxy
```

Then install the wrapper/PAM files and rebuild `zrn-passcoded` (or rebuild the
image). New dev/prod images do this automatically.

## Status and remaining work

Done:

- [x] Phoc + Phosh 0.59 boot on the S9 with Linux 7.1, Panfrost GLES 3.1 and
  DSI-1 1440x2960; Phosh home, launcher, quick settings, Mobile Settings and
  lockscreen render. The old layer-shell height-0 failure does not reproduce
  with Arch Linux ARM `phoc 0.59.0-2` (its embedded wlroots carries the
  required revert).
- [x] bigOS sandboxed apps launch under Phoc (verified with GTK4 sample and
  the Flutter updater through `bigos-app@` / `bigos-launch`); Phoc creates
  `/run/user/1000/wayland-0` as the sandbox expects.
- [x] Denial is the default greetd session in both templates; Phosh remains
  available as a fallback via `zboot-session phosh`, and the ztMETRO shell,
  session wrapper and Metro apps are removed from the image build.
- [x] Lock screen authenticates the bigOS passcode vault via PAM
  (`pam_zrnpasscode.so`) for both Denial (`denial`) and Phosh (`phosh`);
  wrong passcodes fail and correct PIN `2137` authenticates in a PAM test.
- [x] Packages are included in prod and dev; `zboot-session` accepts
  `denial` or `phosh` (no ztMETRO fallback).
- [x] Unit tests, device gates, prod profile gate, floors and credential audit
  pass.

GNOME sandbox bundle pilot (`apps/gnome/`, `scripts/dev/build-gnome-bundles.sh`):
five signed bundles replace the unsandboxed entries for Calculator, Clocks,
Text Editor, Image Viewer and Weather. They run under per-app UIDs and the
bigOS sandbox, use keyfile GSettings in private `/data`, and keep Weather
network access behind `network.client`. Verified on the phone: all five launch
under UIDs 20004-20008; Clocks gets a private session bus because libportal
aborts without any D-Bus connection. Portal file access/notifications remain
pending the session-bus proxy bridge.

Remaining integration work (tracked for follow-up commits):

- [ ] **Flutter updater orientation/performance under Phoc:** with
  `BIGOS_FLUTTER_BUFFER_SCALE=2` the Flutter updater appears vertically
  flipped under Phoc, while without the cap it is upright at full 4x buffer.
  The scale-cap interposer needs a Phoc-compatible path before re-enabling
  the 2x optimization. (`BIGOS_FLUTTER_BUFFER_SCALE` is disabled in the
  starlte quirks for now.)
- [ ] **Metro `.ctl` consumers:** `ztoscsf-sensord` rotation, `ztoscorenetworkingd`
  screen state, `ztoscoru`/`zrn-crash-notify` notifications and `ztos-fs-recovery-reset`
  should move from `ztmetro.ctl` pipes to Phosh/D-Bus/Phoc equivalents.
- [x] **Cellular indicators:** `bigos-wwan-bridge` mirrors ztOSIAL `Modem1`
  (ztoscorenetworkingd on the S9) into a read-only ModemManager1 D-Bus facade
  for Phosh: signal bars, operator, access technology, SIM/lock, radio
  enabled/disabled. Still open: mobile-data control through NetworkManager,
  calls/SMS UI, portal/session integration.
- [ ] **Rotation/power:** map bigOS sensor hub readings to `iio-sensor-proxy`;
  verify idle, blank/wake and C2-idle power behavior under Phosh/UPower/logind.
  `bigos-perf-bridge` now forwards panel DPMS state to zrnperfd; verify the
  screen-off Wi-Fi/modem/sensor paths end to end.
- [ ] **Apps/UX:** decide whether Metro-era apps stay out or return as ordinary
  Wayland apps; ensure all bigOS app `.desktop` entries are easy to find in
  Phosh's app grid. The sandboxed `com.bigos.music` player and read-only
  manifest file slots (`bigos-app-files`) are documented in
  `docs/SANDBOX_FILES.md`.
- [ ] **Wayland security contract:** Phoc does not implement bigOS's planned
  `wp_security_context_v1` global stripping; keep per-app bwrap/UID/seccomp
  sandbox as primary, add Phoc patch/proxy if global filtering is required.
- [ ] **Tooling/docs:** update DemoLoop/screenshot helpers that still write
  `ztmetro.ctl`; refresh user docs/screenshots for Phosh.

## Useful checks

```sh
# on the phone
cat /etc/greetd/config.toml
cat /etc/phosh/phoc.ini
journalctl -b -u greetd --no-pager -n 80
journalctl --user -b --no-pager -n 80
systemctl status bigos-wwan-bridge
gdbus call --system --dest org.freedesktop.ModemManager1 \
    --object-path /org/freedesktop/ModemManager1 \
    --method org.freedesktop.DBus.ObjectManager.GetManagedObjects
tail -100 ~bigos/.local/state/phosh.log
pgrep -a -f 'phoc|phosh|gnome-session|phosh-osk'
ls -l /run/user/1000/wayland-0 /run/zrn-passcoded.sock
```

```sh
# from the repository
python3 -m unittest discover -s tests
python3 bigos/tools/gates.py device
python3 bigos/tools/gates.py profile --profile prod
```
