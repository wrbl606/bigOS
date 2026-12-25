# bigos_update

Reusable Flutter FFI client for the bigOS updater daemon (`bigos-updated`).

- No MethodChannel: Dart calls a small C shim (`src/bigos_update.c`) through
  `dart:ffi`.
- The C shim opens `/run/bigos-updates/updates.sock` (or
  `BIGOS_UPDATER_SOCKET`) and exchanges one newline-framed JSON object per
  request. Authorization is by `SO_PEERCRED` plus the `updates.control`
  capability of the installed signed app manifest.
- `BigosUpdateClient` returns typed `UpdateStatus` / `UpdateRelease` models
  and exposes `status()`, `check()`, `download()`, `apply()` and `reboot()`.
- `UpdateTransport` can be replaced in widget/unit tests without loading the
  native library.

Build/test from a Flutter SDK:

```sh
flutter test
```

When bundled into a Flutter Linux app, Flutter's `ffiPlugin: true` CMake
support builds `libbigos_update.so` for the target architecture and installs
it into the app bundle's `lib/` directory (loaded via the runner's
`$ORIGIN/lib` rpath).
