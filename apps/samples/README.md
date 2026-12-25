# bigOS UI toolkit comparison samples

Small, sandboxed reference apps for evaluating alternatives to Flutter for
bigOS. Each sample renders the same Updates screen (header, update card,
animated progress bar, three actions, scrollable release notes) and asks for
the same single capability: `display.window`. No network, audio, root or
portal access is requested.

| Directory | App ID | Toolkit / rendering path | Language | Suggested role |
|---|---|---|---|---|
| [`qtquick/`](qtquick/) | `com.bigos.sample.qtquick` | Qt Quick 6 / QML, OpenGL RHI scene graph over Wayland | C++ + QML | Best broad ecosystem and touch polish |
| [`gtk4-rust/`](gtk4-rust/) | `com.bigos.sample.gtk4` | GTK4 (`gtk4-rs`), native Wayland frame clock and GL renderer | Rust | Leanest native Linux/Rust option |
| [`slint/`](slint/) | `com.bigos.sample.slint` | Slint declarative UI, winit/Wayland, FemtoVG GL renderer | Slint + Rust | Small embedded-friendly toolkit |
| [`tauri/`](tauri/) | `com.bigos.sample.tauri` | Tauri 2 Rust host + static web UI in WebKitGTK (GTK3) | Rust + HTML/CSS/JS | Web ecosystem, heavy runtime |
| [`gpui/`](gpui/) | `com.bigos.sample.gpui` | GPUI (Zed) over Wayland, wgpu renderer | Rust | Experimental GPU-native Rust UI |
| [`egui/`](egui/) | `com.bigos.sample.egui` | egui/eframe immediate mode, winit/Wayland, glow (OpenGL ES) | Rust | Fast tools/settings prototypes |

These are comparison samples, not replacements for the shipped Updates app.
They are not preinstalled into images.

## What to measure on the S9

Use the same workload on each sample: open from ztMETRO, wait for first frame,
continuously scroll the release notes, tap the buttons, and observe the
animated progress bar. Record:

- FPS and frame pacing while scrolling/animating (`BIGOS_SAMPLE_FPS=1` where
  supported; see each sample's README), plus ztMETRO's `app '…': first frame`
  log line for buffer size and scale.
- Cold start time, resident memory (`smem`/`/proc/<pid>/status`), binary and
  shared-library footprint on the root filesystem.
- Touch latency, kinetic scrolling, virtual-keyboard/IME behavior, and
  accessibility.
- Wayland output scale handling (does it render 4x or 2x on the S9?).
- arm64 cross-build effort, sandbox requirements, and crash behavior under
  Panfrost.

Quick FPS probe on the phone (the runner logs once per second while enabled;
launch the app with the variable exported via a debug wrapper, or add
`BIGOS_SAMPLE_FPS=1` to the sandbox environment temporarily for testing):

```sh
timeout 20 ./scripts/dev/phone-ssh.sh --root \
  'journalctl -b -u bigos-app@com.bigos.sample.qtquick.service --no-pager -o cat | tail -40'
```

Samples that implement the probe print lines shaped like:

```text
sample-fps framework=qtquick frames=60 seconds=1.00 fps=60.0
```

`qtquick`, `gtk4-rust`, `slint`, `gpui` and `egui` implement the probe.
`tauri` relies on the CSS animation and external frame probes for now. See
`build/perf-probe.sh` / `build/perf2-probe.sh` in local build scratch if
present, or use `WAYLAND_DEBUG=1` on the phone.

## Build and stage bundles

Build natively for the target architecture. The host cannot cross-build
Flutter Linux apps and these toolkits likewise expect a target sysroot for
cross builds; the simplest path for the S9 is to install the target build
dependencies and build on the phone (or an arm64 container).

```sh
apps/samples/build.sh --list
apps/samples/build.sh qtquick gtk4-rust slint tauri gpui egui
```

Without extra flags each bundle is staged under `build/ui-samples/<app-id>/`
and signed with `build/dev/app_ed25519` when `minisign` is available (override
with `MINISIGN=` and `BIGOS_APP_SIGNING_KEY=`). Build outputs under
`target/`/`build/` are gitignored. Shared libraries used by Qt/GTK/WebKit/
Wayland are expected from the system; only the executable, manifest and
`.desktop`/icon metadata are staged.

Build one sample at a time while iterating:

```sh
apps/samples/build.sh --no-sign qtquick
apps/samples/build.sh --no-sign gtk4-rust
apps/samples/build.sh --no-sign slint
apps/samples/build.sh --no-sign tauri
apps/samples/build.sh --no-sign gpui
apps/samples/build.sh --no-sign egui
```

## Install and run on bigOS

Signed bundles install through the normal root app installer, get a dedicated
UID >= 20000 and private state under `/var/lib/bigos/apps/<id>/`:

```sh
sudo bigos-appctl install \
  --bundle build/ui-samples/com.bigos.sample.qtquick \
  --manifest build/ui-samples/com.bigos.sample.qtquick/manifest.json \
  --pubkey-dir /etc/bigos/trusted-keys
```

Then launch from ztMETRO's app list (the bundle's `.desktop` entry is
installed by `bigos-appctl`), or start the sandboxed unit directly:

```sh
sudo systemctl start bigos-app@com.bigos.sample.qtquick.service
```

For the phone dev loop, build on the phone and install there:

```sh
./scripts/dev/phone-ssh.sh "cd ~/bigos-dev && ..."   # build sample natively
./scripts/dev/phone-ssh.sh --root \
  'bigos-appctl install --bundle /tmp/com.bigos.sample.qtquick \
   --manifest /tmp/com.bigos.sample.qtquick/manifest.json \
   --pubkey-dir /etc/bigos/trusted-keys'
```

To run on a desktop Wayland session for quick visual checks, run the built
binary directly (without the bigOS sandbox) with a Wayland compositor active:

```sh
WAYLAND_DISPLAY=wayland-0 ./apps/samples/qtquick/build/bigos-sample-qtquick
```

## Host build packages

Arch Linux / Arch Linux ARM (names vary slightly for Qt's QML modules):

```sh
# Qt Quick 6
sudo pacman -S --needed qt6-base qt6-declarative qt6-wayland cmake ninja gcc
# GTK4 + Rust, Slint, egui, GPUI, Tauri
sudo pacman -S --needed rust pkgconf gcc cmake ninja \
  gtk4 wayland libxkbcommon mesa fontconfig \
  webkit2gtk-4.1 gtk3 libsoup3 \
  vulkan-icd-loader libx11 libxcb libxrandr libxi libxcursor
```

Ubuntu/Debian 24.04 equivalents for CI/containers:

```sh
sudo apt-get install -y build-essential pkg-config curl \
  qt6-base-dev qt6-declarative-dev qt6-wayland-dev \
  qml6-module-qtquick qml6-module-qtquick-controls qml6-module-qtquick-layouts \
  qml6-module-qtquick-window qml6-module-qtquick-templates \
  libgtk-4-dev libgtk-3-dev libwebkit2gtk-4.1-dev libsoup-3.0-dev \
  libwayland-dev libxkbcommon-dev libx11-dev libxi-dev libxcursor-dev \
  libxrandr-dev libgl1-mesa-dev libegl1-mesa-dev libvulkan-dev libfontconfig1-dev
```

Install Rust with rustup (or a current distro package) because current
`gtk4`, `slint`, `eframe` and `gpui` crates track recent stable Rust. Qt 6.4+
is sufficient for the Qt sample; Qt 6.5+ is recommended.

## Sandbox and Wayland compatibility notes

The sandbox already provides everything a normal Wayland client needs:
private `XDG_RUNTIME_DIR` with the compositor socket bound, `/dev/dri`,
read-only `/sys`, `/dev/shm`, `/etc/fonts`, `/etc/gtk-3.0`, and a scrubbed
environment with `GDK_BACKEND=wayland`. The device
`/vendor/ztos/graphics-quirks.env` is merged into the environment; Flutter
variables are ignored by the other toolkits, while
`PAN_MAX_AFBC_PACKING_RATIO=0` is useful for all Mesa clients on the S9.

Important caveats uncovered by these samples:

- **Tauri / WebKitGTK** normally sandboxes its WebProcess with nested
  bubblewrap/user namespaces. bigOS's seccomp filter blocks user namespaces
  and `unshare`, so the inner sandbox cannot start. The Tauri sample sets
  `WEBKIT_DISABLE_SANDBOX_THIS_IS_DANGEROUS=1` only when `BIGOS_SANDBOX` is
  present, relying entirely on the outer bigOS sandbox. That trade-off needs
  explicit security review; bigOS currently ships WPEWebKit, not WebKitGTK.
- **GPUI** renders through `wgpu` and prefers Vulkan/mailbox presentation.
  Test on Panfrost/PanVK and try `WGPU_BACKEND=gl` if Vulkan is unavailable
  or unstable. It targets desktop Wayland/X11 windows, not a mobile shell.
- **Slint** here uses winit + FemtoVG (OpenGL). The winit backend sets the
  Wayland app ID from `set_xdg_app_id`; its standard widgets and IME/OSK
  support are still narrower than Qt/GTK.
- **GTK4** gives a real compositor frame clock and low memory use, but heavy
  touch/animation polish and mobile-friendly controls are left to the app.
- **Qt Quick** has the largest widget/control ecosystem, but adds the biggest
  shared-library stack and LGPL/GPL compliance obligations.

The Flutter alternative remains valuable for app code reuse, but the system
runtime comparison should be decided from measured S9 results, not only
desktop impressions.

## Validation performed

All six samples were built in an Ubuntu 24.04 container with Rust 1.101,
Qt 6.4.2, GTK 4.14, Slint 1.19.1, eframe/egui 0.38.1, Tauri 2.13.1 and GPUI
0.3.0:

- `qtquick`: built and launched under Xvfb/llvmpipe at 62-63 fps frame-swap
  callbacks; no QML load errors.
- `gtk4-rust`: built and launched under Xvfb/llvmpipe at ~60 frame-clock
  ticks/s; no CSS parser warnings.
- `slint`: built and ran under headless Weston/llvmpipe at 38-42 timer-driven
  redraws/s (software renderer, not representative of Panfrost).
- `tauri`: built and stayed running under Xvfb/WebKitGTK with its static
  frontend embedded; no FPS logger in this sample.
- `gpui`: built and ran under Weston (X11 backend with a seat) using
  `WGPU_BACKEND=gl` at 58-59 fps in software. A bare headless Weston without a
  `wl_seat` makes GPUI panic; real compositors such as ztMETRO provide one.
- `egui`: built and ran under headless Weston/llvmpipe at 36-39 updates/s.

These software-rendered results only prove the samples build, link and render
on Wayland/X11; they are not S9 GPU measurements.
