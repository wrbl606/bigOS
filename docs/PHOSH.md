# Phosh migration

Status: **Phosh is the default bigOS session; ztMETRO is retired from images.**
The default greetd command is `/usr/local/bin/bigos-phosh-session` (Phoc +
Phosh + Stevia + GNOME session daemons). The ztMETRO compositor/shell and its
Metro-only apps are no longer installed, built, or started by the image.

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
- **bigos-phosh-session** — dev/prod wrapper started by greetd: log rotation,
  session identity, Panfrost quirk defaults, boot-splash handoff and launch of
  `/usr/bin/phosh-session`.

Phoc uses `/etc/phosh/phoc.ini` from the starlte device overlay: DSI-1,
scale 4 (360x740 logical, matching ztMETRO's automatic phone density),
XWayland off.

Phosh packages are listed in `os/packages/phosh` and installed in both dev and
prod images. `os/packages/phosh-apps` adds the curated daily-driver set
(Text Editor, Console, Calculator, Clocks, Calendar, Weather, Maps, Music,
Loupe, System Monitor). Dev GUI tools (`cmake-gui`, `qv4l2`, `qvidcap`,
`lstopo`, `vim`, IBus setup) are shadowed with `NoDisplay=true` entries under
`/usr/local/share/applications` so they stay out of the app grid. Phosh 0.59 provides its own built-in Polkit authentication agent
(`phosh-polkit-auth-agent`); no external polkit-gnome agent is required.

## Lock screen / first boot

The shell user has no Unix password by design. Phosh's lock screen calls PAM
service `phosh`; `/etc/pam.d/phosh` uses `pam_zrnpasscode.so`, which asks the
session conversation for the passcode and verifies it against
`zrn-passcoded` over `/run/zrn-passcoded.sock`. `zrn-passcoded` allows that
request only from `/usr/lib/phosh/phosh` (or root). The first-boot PIN/seed
(dev seed `2137`) therefore unlocks Phosh exactly as it unlocked ztMETRO.

The PAM module is compiled from `ztmetro/passcoded/pam_zrnpasscode.c` by
`make install-system` and installed as `/usr/lib/security/pam_zrnpasscode.so`.
No ztMETRO binary is allowlisted by `zrn-passcoded` anymore.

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
- [x] Phosh is the default greetd session in both templates; ztMETRO shell,
  session wrapper and Metro apps are removed from the image build.
- [x] Lock screen authenticates the bigOS passcode vault via PAM
  (`pam_zrnpasscode.so`); wrong passcodes fail and correct PIN `2137`
  authenticates in a PAM test.
- [x] Packages are included in prod and dev; `zboot-session` accepts only
  `phosh` (no ztMETRO fallback).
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
- [ ] **Apps/UX:** decide whether Metro-era apps stay out or return as ordinary
  Wayland apps; ensure all bigOS app `.desktop` entries are easy to find in
  Phosh's app grid.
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
