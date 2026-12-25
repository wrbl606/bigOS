# Qt Quick 6 sample

`com.bigos.sample.qtquick` — QML UI with the Qt Quick OpenGL scene graph.

- Capabilities: `display.window`.
- Renderer: `QSGRendererInterface::OpenGL` (avoids relying on PanVK on the
  S9's Mali-G72/Panfrost).
- App ID: `QGuiApplication::setDesktopFileName("com.bigos.sample.qtquick")`,
  which Qt's Wayland platform plugin uses for `xdg_toplevel.app_id`.
- Controls use the `Basic` style so the look does not depend on a desktop
  theme; the sample styles its buttons/progress bar explicitly.

## Build

Packages: Qt 6.4+ (`qt6-base`, `qt6-declarative`, `qt6-wayland` on Arch;
`qt6-base-dev`, `qt6-declarative-dev`, `qt6-wayland-dev` and the Qt Quick
Controls/Layouts QML modules on Debian/Ubuntu), CMake, Ninja and a C++17
compiler.

```sh
apps/samples/build.sh qtquick
# or directly:
cmake -S apps/samples/qtquick -B apps/samples/qtquick/build -G Ninja \
  -DCMAKE_BUILD_TYPE=Release
cmake --build apps/samples/qtquick/build --parallel
```

The staged bundle is `build/ui-samples/com.bigos.sample.qtquick/`.

## Run and measure

```sh
# Desktop Wayland session (outside the sandbox):
BIGOS_SAMPLE_FPS=1 ./apps/samples/qtquick/build/bigos-sample-qtquick
```

`BIGOS_SAMPLE_FPS=1` counts `QQuickWindow::frameSwapped` signals once per
second and prints `sample-fps framework=qtquick ...` to stderr. For a fair S9
measurement, compare the first-frame buffer size in ztMETRO's log and scroll
the release-notes list continuously.

## Notes

- Qt Quick is the only proposed stack here with a mature, large controls,
  animation, virtual-keyboard and accessibility ecosystem on embedded
  Wayland.
- Packaging cost is the largest of the lightweight options: Qt Core, Gui,
  QML, Quick and the Wayland/EGL plugins must be present in the image.
- Keep QML/UI code in the app; keep privileged system integration in the
  existing Rust/Python bigOS services.
