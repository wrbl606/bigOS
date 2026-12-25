# Slint sample

`com.bigos.sample.slint` — declarative Slint UI with a Rust host.

- Capabilities: `display.window`.
- Backend: `backend-winit-wayland` + `renderer-femtovg` (OpenGL via glutin).
  It is deliberately limited to Wayland for the bigOS target; add
  `backend-winit-x11` if you also want X11 desktop testing.
- App ID: `slint::set_xdg_app_id("com.bigos.sample.slint")` before showing
  the window, so the winit Wayland backend sets `xdg_toplevel.app_id`.
- Uses custom `Rectangle`/`TouchArea` controls to avoid depending on a
  particular `std-widgets` style for the visual design; a `ScrollView` handles
  the release notes.

## Build

Packages: Rust + `pkgconf`/`cmake` and the usual winit/Wayland/Mesa dev
libraries (`libwayland-dev`, `libxkbcommon-dev`, `libgl1-mesa-dev`,
`libegl1-mesa-dev`, `libfontconfig1-dev` on Debian/Ubuntu; often already
present on Arch). Slint 1.19 requires recent stable Rust.

```sh
apps/samples/build.sh slint
# or:
cargo build --release --manifest-path apps/samples/slint/Cargo.toml
```

The staged bundle is `build/ui-samples/com.bigos.sample.slint/`.

## Run and measure

```sh
BIGOS_SAMPLE_FPS=1 ./apps/samples/slint/target/release/bigos-sample-slint
```

The Rust `slint::Timer` updates the shimmer every 16 ms; with
`BIGOS_SAMPLE_FPS=1` it logs `sample-fps framework=slint ...` once per second.
That counts timer-driven redraws, so also verify actual frame pacing with
`WAYLAND_DEBUG=1` or a compositor frame probe when comparing to native
frame-clock backends.

## Notes

- Slint is the smallest and most embedded-oriented candidate. Its declarative
  language maps cleanly to a small app runtime and cross-compiles well.
- Widget ecosystem, accessibility, IME/OSK integration and desktop service
  integration are smaller than Qt or GTK. You will build or vendor more
  controls for a full mobile shell.
- FemtoVG is a good GLES path for Panfrost; the software renderer
  (`renderer-software`) is available as a fallback but is not expected to hit
  60 fps at full phone resolution.
