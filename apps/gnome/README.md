# GNOME sandbox bundle pilot

Starter bigOS sandbox bundles for five GTK4/libadwaita apps:

| Bundle | Upstream app | Capabilities |
|---|---|---|
| `com.bigos.gnome.calculator` | Calculator (`gnome-calculator`) | `display.window` |
| `com.bigos.gnome.clocks` | Clocks (`gnome-clocks`) | `display.window` |
| `com.bigos.gnome.text-editor` | Text Editor (`gnome-text-editor`) | `display.window` |
| `com.bigos.gnome.loupe` | Image Viewer (`loupe`) | `display.window` |
| `com.bigos.gnome.weather` | Weather (`gnome-weather`) | `display.window`, `network.client` |

Each bundle ships its binary, a small launch wrapper, the upstream-named
`.desktop` entry (so `/usr/local/share/applications` shadows the unsandboxed
package entry), and a signed `manifest.json`. The wrapper sets
`GSETTINGS_BACKEND=keyfile` and `GIO_USE_VFS=local`; settings and app state go
to the per-app `/data` directory, and the sandbox keeps its dedicated UID,
bubblewrap/seccomp/D-Bus isolation and private state.

The binaries are copied from the Arch Linux ARM packages installed for the
Denial session; shared libraries, GSettings schemas, icons and translations
remain in read-only `/usr`.

## Build and install

On a dev phone (or any machine with arm64 binaries staged in a directory):

```sh
# copy the installed binaries (gnome-weather is a symlink; cp -L resolves it)
mkdir -p build/gnome-bins
for b in gnome-calculator gnome-clocks gnome-text-editor loupe gnome-weather; do
    install -m755 "$(readlink -f /usr/bin/$b)" "build/gnome-bins/$b"
done

GNOME_BIN_DIR=build/gnome-bins scripts/dev/build-gnome-bundles.sh
```

That writes signed bundles to `build/bigos-apps/<app_id>/`. Install on the
phone with `bigos-appctl install --bundle ... --manifest ... --pubkey-dir
/etc/bigos/trusted-keys` (or include them in `BIGOS_PREINSTALL_APPS`).

## Verified

On the S9/Denial phone, all five bundles launch as their dedicated app UIDs
under bwrap/seccomp (UIDs 20004–20008) and their local `.desktop` entries
replace the system entries in `/usr/local/share/applications`.

## Pilot limitations

- **Portal file access is not wired yet.** Text Editor and Image Viewer
  currently use their private `/data` state only; opening host documents and
  photos needs the D-Bus proxy/document-portal bridge discussed in
  `docs/DEV_LOOP.md`.
- **No session-bus notifications yet.** Clocks can run and keep alarms while
  open; background notifications need the same session-bus bridge.
- Weather has `network.client`; location/GeoClue integration is not available
  in this pilot.
- The upstream Arch packages stay installed for the binary's shared assets
  and libraries, but their desktop entries are shadowed by the sandbox bundle
  entries under `/usr/local/share/applications`.
