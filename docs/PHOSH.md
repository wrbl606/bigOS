# Phosh parallel session migration plan

Status: **Phase 1 — parallel session scaffold in progress**. ztMETRO remains
the default session. Phosh is a dev-only alternative session that can be
selected on a dev image or live dev phone; it is not yet a production shell.

## Goal

Replace ztMETRO's compositor + shell with **Phoc + Phosh** while keeping
bigOS's device layer (mainline kernel, `s9p-decon`, Panfrost, sensors, modem),
three-tier accounts, signed updater, and per-app sandbox contract.

A Phosh migration is a session-stack migration, not a package swap:

- **Phoc** is the wlroots Wayland compositor (DRM/KMS, libinput, outputs,
  layer-shell, screen capture).
- **Phosh** is a separate GTK3 Wayland shell client (top bar, home bar,
  lockscreen, notifications, app switcher, quick settings).
- **Stevia** is the on-screen keyboard provider.
- **gnome-session + GNOME settings daemons + portals** fill out the session.

## Parallel session

The default greetd session stays `ztmetro-session`. A dev-only Phosh session
is installed alongside it:

```text
greetd
 ├─ /usr/local/bin/ztmetro-session        default
 └─ /usr/local/bin/bigos-phosh-session    experimental
```

On a dev phone:

```sh
# switch and restart the graphical session (root; ends the shell user's session)
sudo zboot-session phosh
sudo zboot-session ztmetro

# inspect the active command
zboot-session
```

The wrapper is `/usr/local/bin/bigos-phosh-session`. It:

- rotates `/home/bigos/.local/state/phosh.log` and captures Phoc/Phosh logs;
- exports the session identity and Panfrost-safe defaults
  (`PAN_MAX_AFBC_PACKING_RATIO=0`, `WLR_RENDERER=gles2`);
- hands the boot splash over once the Phoc Wayland socket exists;
- execs `/usr/bin/phosh-session` (which starts `phoc` and
  `gnome-session --session=phosh`).

The packaged Arch Linux ARM `phosh` session entry stays package-owned; the
bigOS wrapper is selected directly by greetd. Phoc output configuration lives
in `/etc/phosh/phoc.ini` from the starlte device overlay (DSI-1, scale 4 = 360x740 logical, XWayland off for the first
bring-up). Phosh packages are installed only for `--profile=dev` builds via
`os/packages/phosh`; prod image builds do not carry them.

On an already-built dev phone (not rebuilt from the new package list), install
the same packages from the official Arch Linux ARM `extra` repository first:

```sh
sudo pacman -Sy --needed phosh phoc phosh-mobile-settings phosh-tour \
    stevia xdg-desktop-portal-phosh gnome-session gnome-settings-daemon \
    gnome-shell upower iio-sensor-proxy
```

Then install the session wrapper/config (or patch the image with
`scripts/dev/make-starlte-dev-image.sh`) before calling `zboot-session phosh`.

## Phases and status

### Phase 0 — scaffold (this change)

- [x] Add `docs/PHOSH.md` with scope, risks and runbook.
- [x] Add dev-only `os/packages/phosh` package list.
- [x] Add `bigos-phosh-session` wrapper and `/etc/phosh/phoc.ini`.
- [x] Restore `zboot-session` session switching for `ztmetro | phosh`.
- [x] Add dev-image patching and tests.
- [ ] Boot Phosh on the S9 and capture logs/screenshot.
- [ ] Resolve the known Phosh home-bar layer-shell failure if it still occurs
      with Arch Linux ARM `phoc 0.59` (see Risks).

### Phase 1 — bring-up on S9

- [ ] Verify DRM/KMS modeset at 1440x2960, fractional/integer scale, touch and
  rotation.
- [ ] Verify `phoc` starts on Panfrost GLES 3.1 with
  `PAN_MAX_AFBC_PACKING_RATIO=0` and does not leave black patches.
- [ ] Verify Phosh top/home bars, app launcher, recents, quick settings,
  lockscreen and Stevia OSK.
- [ ] Verify Wi-Fi (NetworkManager), audio/volume, battery/UPower and basic
  settings.
- [ ] Verify the Flutter updater and bigOS sandboxed apps launch from Phosh
  through `bigos-app-launch` while `/run/user/1000/wayland-0` exists.
- [ ] Verify boot splash handoff and panel blank/wake (`s9p_decon`).

### Phase 2 — bigOS integration

- [ ] **Lock/PIN/firstboot:** add a PAM module or helper backed by
  `zrn-passcoded`/`bigos-firstboot`, or patch Phosh unlock. Phosh currently
  starts unlocked via greetd autologin; this must be closed before any
  non-dev/default switch. Preserve dev seed PIN `2137`.
- [ ] **`ztmetro.ctl` consumers:** replace or bridge rotation
  (`ztoscsf-sensord`), notifications (`ztnotifyd`), settings (`ztsettings`),
  app list (`ztapps`), sound (`ztos-soundd`), polkit agent, splash, modem
  status and DemoLoop tooling. Prefer Phosh/GNOME equivalents where they
  exist; keep a thin compatibility bridge only where needed.
- [ ] **Modem/telephony:** Phosh expects NetworkManager + ModemManager or
  droidmail-like service; bigOS uses `ztoscorenetworkingd`. Decide between a
  status bridge and introducing ModemManager without conflicting with the
  existing modem daemon.
- [ ] **Rotation/power:** map bigOS sensor hub readings to
  `iio-sensor-proxy` or equivalent; disable unsupported suspend modes on S9
  (`c2-idle`), wire Phosh/UPower/logind idle and lock behavior.
- [ ] **Apps/UX:** decide which Metro-era native apps remain as ordinary
  Wayland clients and which are replaced by Phosh/GNOME apps; ensure icons and
  `.desktop` entries appear in Phosh's app grid.
- [ ] **Security:** preserve per-app UID/bubblewrap/seccomp/D-Bus proxy and
  signed app manifests. Phoc does not currently implement bigOS's planned
  `wp_security_context_v1` global stripping; add a Phoc patch/proxy if that
  contract is required at Wayland level.
- [ ] **Gates/tests/docs:** update image build, dev-image script, gates,
  screenshot/demoloop tooling and user docs.

### Phase 3 — default switch (when ready)

- [ ] Soak test on the S9 (boot, lock/unlock, calls/SMS, Wi-Fi/BT, audio,
  battery idle, suspend/blank, OTA updater, sandboxed app launch).
- [ ] Switch `zboot-session`/greetd default to Phosh, keep ztmetro as fallback
  session for at least one release.
- [ ] Once parity is proven, remove ztMETRO-only pieces only where they have
  no remaining consumers.

## Known risks

1. **Phosh layer-shell height 0 on Phoc.** Earlier ztOS tests on the S9 saw
   phoc reject Phosh's home bar:
   `height 0 requested without setting top and bottom anchors`, after which
   phoc ended the connection. This is upstream Phosh issue #422; Phoc carries
   a wlroots patch reverting "layer-shell: error on 0 dimension without
   anchors". The Arch Linux ARM `phoc 0.59.0-2` PKGBUILD includes that revert
   against its embedded wlroots, so verify the current package on the S9. If
   the failure still occurs, fix/pin the Phoc build rather than working around
   it in Phosh.
2. **Panfrost stability.** Plasma Mobile logs Panfrost job faults on the S9;
   Phosh/Phoc uses GLES via Mesa Panfrost. Keep `PAN_MAX_AFBC_PACKING_RATIO=0`,
   `WLR_RENDERER=gles2`, avoid `LIBGL_ALWAYS_SOFTWARE`, and measure GPU faults
   and battery.
3. **Authentication mismatch.** Phosh/PAM and `zrn-passcoded` are different
   lock systems. A production switch requires a deliberate PIN bridge and
   review; the dev Phosh session starts unlocked and must not be treated as
   having a working lock yet (avoid locking it / expect a PAM unlock failure
   until Phase 2 lands).
4. **Service mismatch.** Phosh expects ModemManager, UPower, GNOME settings
   daemons, portals and a notification daemon; bigOS has its own modem,
   sensor, audio and polkit/notification helpers. Port or bridge deliberately.
5. **No Metro shell.** Phosh replaces bigOS's custom Start/action
   centre/nav bar/keyboard with GTK/GNOME UI. Keeping Metro would require a
   separate shell implementation; this migration explicitly trades Metro UX
   for a maintained mobile stack.

## Useful checks

```sh
# on the phone
cat /etc/bigos/profile
cat /etc/greetd/config.toml
zboot-session
journalctl -b -u greetd --no-pager -n 80
tail -100 ~bigos/.local/state/phosh.log
pgrep -a -f 'phoc|phosh|gnome-session'
ls -l /run/user/1000/wayland-0
```

```sh
# from the repository
python3 -m unittest discover -s tests
python3 bigos/tools/gates.py device
python3 bigos/tools/gates.py profile --profile prod
```
