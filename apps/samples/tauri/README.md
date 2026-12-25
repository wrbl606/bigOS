# Tauri 2 sample

`com.bigos.sample.tauri` — Rust Tauri host with a static HTML/CSS/JS UI.

- Capabilities: `display.window` (the frontend needs no IPC commands, no
  network and no Tauri plugins for this sample).
- Frontend: `src/index.html`, `styles.css`, `main.js`, embedded into the
  binary from `build.frontendDist` (`../src` relative to `src-tauri`). No npm
  install or Tauri CLI is needed for this static sample; plain
  `cargo build --release` works.
- Linux runtime: Tauri 2 uses WRY with WebKitGTK (`webkit2gtk-4.1` on Arch,
  `libwebkit2gtk-4.1-dev` on Debian/Ubuntu), not the WPEWebKit stack bigOS
  already ships for the browser.
- Wayland/sandbox: WebKitGTK spawns a WebProcess sandboxed by nested
  bubblewrap/user namespaces. bigOS's outer sandbox disables user namespaces
  and seccomp blocks them, so `src-tauri/src/main.rs` sets
  `WEBKIT_DISABLE_SANDBOX_THIS_IS_DANGEROUS=1` only when `BIGOS_SANDBOX=1`.
  **This means relying solely on the outer bigOS sandbox for this app; it
  needs an explicit security review before any web-tech runtime is shipped.**
  Standalone development runs keep WebKitGTK's inner sandbox enabled.

## Build

Packages (Arch): `rust`, `webkit2gtk-4.1`, `gtk3`, `libsoup3`, `pkgconf`.
Debian/Ubuntu: `libwebkit2gtk-4.1-dev`, `libgtk-3-dev`, `libsoup-3.0-dev`,
`pkg-config`, Rust. Tauri 2 and its `wry`/`tao` dependencies need recent
stable Rust.

```sh
apps/samples/build.sh tauri
# or:
cargo build --release --manifest-path apps/samples/tauri/src-tauri/Cargo.toml
```

The staged bundle is `build/ui-samples/com.bigos.sample.tauri/`.

## Run and measure

```sh
./apps/samples/tauri/src-tauri/target/release/bigos-sample-tauri
```

The sample animates the progress-bar shimmer in CSS (`@keyframes`) and renders
the same Updates screen as the other samples. There is no built-in FPS logger;
use `WAYLAND_DEBUG=1`, ztMETRO's frame logs, or `perf`/`sysprof` to compare
frame pacing and WebProcess/UI-process memory on the S9. Expect the highest
resident memory and two processes (Rust host + WebKit web process) of the
samples here.

## Notes

- Strongest choice if web UI reuse (React/Svelte/Vue/CSS) matters more than
  runtime size or security simplicity. Tauri's Rust IPC/plugin ecosystem is
  healthy.
- On bigOS, stock Tauri is a poor fit because it adds a second web engine
  (WebKitGTK) alongside WPEWebKit and clashes with the outer sandbox's
  namespace policy. A WPEWebKit-based app host would fit bigOS better, but
  requires a custom renderer/host integration and is not included here.
- WebKitGTK on Panfrost/Wayland is another variable: test whether accelerated
  compositing works or whether `WEBKIT_DISABLE_DMABUF_RENDERER=1` is needed.
