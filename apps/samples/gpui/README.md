# GPUI sample

`com.bigos.sample.gpui` — GPUI (Zed's Rust UI framework) with a Wayland-native
winit-style platform backend and the wgpu renderer.

- Capabilities: `display.window`.
- Uses `gpui`/`gpui_platform` 0.3 with `default-features = false` and the
  `wayland` feature (no X11 dependency on the target).
- The window requests server-side decorations and passes
  `app_id = "com.bigos.sample.gpui"` so ztMETRO can identify it.
- UI is built from GPUI's flexbox/Tailwind-like `div` styling; buttons use
  `on_click(cx.listener(...))`, notes use `overflow_y_scroll`, and a background
  loop updates the shimmer at ~60 Hz.

## Build

GPUI tracks recent stable Rust and pulls in wgpu, Wayland, XKB, fontconfig
and accesskit dependencies. Arch packages: `rust`, `pkgconf`, `clang`,
`libxkbcommon`, `wayland`, `fontconfig`, `vulkan-icd-loader`, `mesa`, plus the
usual X11 fallback headers if you also enable `x11`. Debian/Ubuntu:
`libwayland-dev`, `libxkbcommon-dev`, `libvulkan-dev`, `libfontconfig1-dev`,
`libfreetype-dev`, `libgl1-mesa-dev`, `libegl1-mesa-dev`, `clang`,
`libclang-dev`, `pkg-config` and recent Rust.

```sh
apps/samples/build.sh gpui
# or:
cargo build --release --manifest-path apps/samples/gpui/Cargo.toml
```

The staged bundle is `build/ui-samples/com.bigos.sample.gpui/`.

## Run and measure

```sh
BIGOS_SAMPLE_FPS=1 ./apps/samples/gpui/target/release/bigos-sample-gpui
# If Vulkan/PanVK is unavailable or unstable, try wgpu's GL backend:
WGPU_BACKEND=gl BIGOS_SAMPLE_FPS=1 ./apps/samples/gpui/target/release/bigos-sample-gpui
```

`BIGOS_SAMPLE_FPS=1` counts GPUI `Render` calls and logs
`sample-fps framework=gpui ...`. On the S9, watch for PanVK/Vulkan failures,
Mailbox present-mode behavior and wgpu fallback warnings. The sample was
smoke-tested under Weston with `WGPU_BACKEND=gl`; GPUI requires the compositor
to expose a `wl_seat` (ztMETRO does; bare headless Weston does not). A crash
at startup or a black surface is a result to record, not something to hide.

## Notes

- GPUI is pre-1.0 and API-unstable; it is optimized for Zed's desktop
  workflow, not a mobile Linux shell.
- Its ecosystem of reusable widgets/themes is much smaller than Qt/GTK/Web.
  Accessibility, IME and virtual-keyboard integration depend on upstream
  AccessKit/winit work.
- It is still useful as a benchmark of a modern GPU-native Rust UI path on
  Panfrost/PanVK; try it once, but treat it as experimental.
