# GTK4 + Rust sample

`com.bigos.sample.gtk4` — native GTK4 UI built with `gtk4-rs`.

- Capabilities: `display.window`.
- Uses GTK4 widgets and a `DrawingArea` with Cairo for the animated progress
  bar. Animation is driven by `GtkWidget::add_tick_callback`, so it follows
  GTK's Wayland `GdkFrameClock` instead of a free-running timer.
- The window is undecorated (`set_decorated(false)`); ztMETRO negotiates
  server-side decoration and supplies the full app area.
- GTK CSS supplies the dark theme; no external theme or icon package is
  required.

## Build

Packages: `gtk4` (4.12+) + `pkgconf` + Rust (Arch), or `libgtk-4-dev` (4.12+)
+ `pkg-config` + Rust (Debian/Ubuntu). Current `gtk4` crates track recent
stable Rust.

```sh
apps/samples/build.sh gtk4-rust
# or:
cargo build --release --manifest-path apps/samples/gtk4-rust/Cargo.toml
```

The staged bundle is `build/ui-samples/com.bigos.sample.gtk4/`.

## Run and measure

```sh
BIGOS_SAMPLE_FPS=1 ./apps/samples/gtk4-rust/target/release/bigos-sample-gtk4
```

`BIGOS_SAMPLE_FPS=1` logs `sample-fps framework=gtk4 ...` once per second from
the frame-clock tick callback. This is the most direct way to check whether
the compositor is delivering 60 Hz ticks while the app animates.

## Notes

- Best fit if the priority is a compact native Linux UI layer with memory
  safety and low runtime overhead. `gtk4-rs` + `glib` integrate naturally with
  the existing Unix-socket/D-Bus services.
- GTK4 is not a mobile toolkit: touch scrolling works, but animations, touch
  target sizing, virtual-keyboard control and custom widgets are more work
  than in Qt Quick.
- libadwaita (`libadwaita` crate) can supply modern controls, but it adds
  desktop-oriented styling and dependencies; this sample stays on plain GTK4
  to measure the base stack.
