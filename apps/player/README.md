# bigOS Player (Level 1)

See [`docs/MILESTONE_AUDIO_PLAYER.md`](../../docs/MILESTONE_AUDIO_PLAYER.md)
for the active milestone definition, broker wiring and reusable Flutter SDK
plugin requirements.

Flutter UI built with the official Flutter Linux GTK embedder over Wayland.
Do not use `flutter-pi` (exclusive DRM/GBM) or `sony/flutter-embedded-linux`.

- UI capabilities: `display.window`, `media.control`, `portal.filechooser`,
  `notifications`. No audio capability and no playback state.
- Playback: `apps/media-worker` in its own app UID (20000+) sandbox, so audio
  survives UI teardown and screen blank with no idle GTK/GPU wakeups.
- Broker: `bigos-mediad` exposes MPRIS metadata over `/run/bigos/mediad.sock`;
  lock screen allows only PlayPause/Next/Previous/Seek and blocks Raise/OpenUri.
- Build with the Flutter Linux GTK embedder on the build host, sign
  `manifest.json` with `minisign` (`manifest.json.minisig`), and install with
  `bigos-appctl install --bundle ... --manifest ...`.

Mesa/Impeller gotchas to test early (documented in the blueprint):
`--no-enable-impeller` / device `graphics-quirks.env` when Panfrost streaks,
GTK3 + Mesa 26.3.1 `EGL_BAD_MATCH` on Wayland, fixed 60 Hz fallback vsync,
and the `im-wayland` first-tap OSK bug.
