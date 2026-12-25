# bigOS Updates

The first sandboxed Flutter app in bigOS (`com.bigos.updates`). It uses
[`metro_ui`](https://pub.dev/packages/metro_ui) for its UI and talks only to
the root `bigos-updated` service through the reusable `bigos_update` FFI
plugin under `sdk/flutter/plugins/`.

- Capabilities: `display.window`, `updates.control` (no network, no audio).
- It never runs pacman, never receives root and never sees host filesystem
  paths. Check/download/install requests go through the typed FFI client.
- Build host needs Flutter 3.47.x (Dart 3.13). The target bundle is the Linux
  GTK release bundle built for the device architecture; run
  `scripts/dev/build-flutter-apps.sh` on a host of that architecture, sign
  `manifest.json` with minisign, and install with `bigos-appctl install`.
- Dev S9 rebuild/deploy: `scripts/dev/phone-push-updates.sh` (pushes the
  sources/plugin to the phone, builds natively, signs and installs with
  `bigos-appctl`).

## Development notes

Do not run `flutter build linux` on an x86-64 host with `--target-platform=linux-arm64`:
Flutter 3.47 still refuses cross Linux desktop builds. Build arm64 on the S9
or an arm64 builder, and x64 on a desktop for nested/QEMU development.
The device layer's `/vendor/ztos/graphics-quirks.env` is merged into the
sandbox environment by `bigos-launch` so Impeller/Panfrost workarounds stay in
the device contract, never in this app. The runner maps
`BIGOS_FLUTTER_IMPELLER=0` to `fl_dart_project_set_enable_impeller(project,
FALSE)` because Flutter release builds ignore `FLUTTER_ENGINE_SWITCH_*` env
flags. The runner can map `BIGOS_FLUTTER_BUFFER_SCALE` to a Wayland
`wl_output.scale` cap; it is disabled in the starlte quirks for now because the
cap makes GTK/Flutter appear vertically flipped under Phoc (re-enable only
with a Phoc-compatible fix). `BIGOS_FLUTTER_SEPARATE_UI_THREAD=1` runs the
Dart UI isolate off GTK's main thread. The sandbox also mounts `/sys`
read-only for `display.window` because Mesa's DRM loader needs sysfs to select
Panfrost instead of llvmpipe.
`--dart-define=BIGOS_FRAME_STATS=true` enables per-second frame timing logs.
