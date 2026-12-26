# Application launch policy

bigOS only exposes **signed sandboxed bigOS application bundles** in the user
application menu. In the `dev` profile only, the terminal app
`org.gnome.Console.desktop` is additionally allowed to launch unsandboxed.

## How it works

`bigos-app-policy` keeps `/usr/local/share/applications` as a policy overlay:

- Every desktop entry shipped by an installed signed bundle under
  `/usr/lib/bigos/apps/<app_id>/share/applications/` is copied to
  `/usr/local/share/applications` and kept visible.
- Every other desktop entry under `/usr/share/applications` (and any local
  unsandboxed entry) gets a same-ID copy in `/usr/local/share/applications`
  with `NoDisplay=true` added to `[Desktop Entry]`. The rest of the file,
  including `Exec`, is preserved so shell components can still resolve their
  internal system apps by desktop ID if needed.
- In the `dev` profile the local override for `org.gnome.Console.desktop` is
  removed so the system terminal entry stays visible. In `prod` it is hidden
  like every other unsandboxed entry.

The policy is applied by `bigos-app-policy.service` before `greetd.service`
starts, and by `bigos-appctl install` after installing a bundle. A manual sync
is available for testing or recovery:

```sh
sudo bigos-app-policy sync
sudo bigos-app-policy sync --root /path/to/root --profile dev
```

## Package policy

Unsandboxed user-level apps are not installed from package lists:

- `os/packages/phosh-apps` keeps only the upstream packages whose binaries and
  assets are bundled into the signed sandboxed GNOME pilot apps (Calculator,
  Clocks, Text Editor, Image Viewer, Weather). Their unsandboxed desktop
  entries are hidden by the policy unless replaced by an installed bundle.
- `gnome-console` lives in `os/packages/dev` only.
- `gnome-calendar`, `gnome-maps`, `gnome-music`, `gnome-system-monitor`,
  `gnome-terminal`, `mpv` and the legacy `superscan` browser are removed.
- `gtk4` is a base dependency for the sandboxed `com.bigos.music` player.

The sandboxed Music app (`apps/music`) is the supported music player. Its
files are added through the user-level `bigos-app-files` CLI—no sudo needed.
