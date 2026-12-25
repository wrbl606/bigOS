# egui / eframe sample

`com.bigos.sample.egui` — immediate-mode Rust UI on winit/Wayland with the
glow (OpenGL ES/GL) renderer.

- Capabilities: `display.window`.
- `eframe`/`egui` 0.38 with `default-features = false` and the
  `default_fonts`, `glow` and `wayland` features. Picking `glow` avoids wgpu
  and targets the S9's Panfrost GLES stack directly.
- Window title, undecorated flag and `with_app_id("com.bigos.sample.egui")`
  are set through `ViewportBuilder`.
- The progress shimmer and a `request_repaint_after(16 ms)` loop exercise
  continuous redraws; scrolling uses `ScrollArea`.

## Build

Packages are the winit/Wayland/OpenGL set: Rust + `pkgconf`, `libwayland-dev`,
`libxkbcommon-dev`, `libgl1-mesa-dev`, `libegl1-mesa-dev`,
`libfontconfig1-dev` on Debian/Ubuntu; `wayland`, `libxkbcommon`, `mesa`,
`fontconfig`, `rust`, `pkgconf` on Arch. eframe 0.38 requires recent stable
Rust (edition 2024 dependencies).

```sh
apps/samples/build.sh egui
# or:
cargo build --release --manifest-path apps/samples/egui/Cargo.toml
```

The staged bundle is `build/ui-samples/com.bigos.sample.egui/`.

## Run and measure

```sh
BIGOS_SAMPLE_FPS=1 ./apps/samples/egui/target/release/bigos-sample-egui
```

With `BIGOS_SAMPLE_FPS=1`, each `update` increments a frame counter and logs
`sample-fps framework=egui ...` once per second. This measures app update
cadence, not necessarily compositor presentation; combine it with ztMETRO
first-frame logs or `WAYLAND_DEBUG=1` for a complete picture.

## Notes

- egui is excellent for developer tools, quick settings panels and internal
  utilities: tiny code, immediate iteration, no DSL/codegen.
- It is not a full system UI toolkit: widget styling is immediate-mode,
  accessibility is basic, IME/OSK integration is limited, and building a
  polished touch UI with kinetic scrolling takes custom work.
- Good fallback if bigOS keeps a small native Rust layer for internal tools
  while choosing Qt/GTK/Slint for user-facing apps.
