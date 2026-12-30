# Sandbox file slots and `bigos-app-files`

Sandboxed apps can ask the system layer for read-only file directories that
are populated from the host. The app chooses which files it accepts and the
in-sandbox path where they should appear; the system owns the host storage and
the read-only bind mount.

## Manifest contract

A signed manifest may declare one or more `files` slots:

```json
{
  "app_id": "com.bigos.music",
  "files": [
    {
      "id": "music",
      "directory": "/music",
      "access": "read-only",
      "accept": ["audio/*", ".mp3", ".flac", ".ogg", ".oga", ".opus", ".wav"]
    }
  ]
}
```

- `id` is a stable slot identifier used by the CLI and host storage.
- `directory` is the absolute in-sandbox directory the app reads. It must be
  normalized and may not overlap `/app`, `/usr`, `/lib`, `/lib64`, `/bin`,
  `/etc`, `/proc`, `/dev`, `/sys`, `/tmp`, `/run`, or the writable `/data`
  state mount. The music app uses `/music`.
- `access` is currently `read-only`. It is enforced by a read-only bind mount.
- `accept` is a non-empty list of MIME patterns (`audio/*`) and filename or
  extension patterns (`.mp3` or `*.flac`). `bigos-app-files` rejects sources
  that match none of them.

The installed manifest is signature-verified before the launcher or CLI trusts
these declarations.

## Host storage and sandbox mount

Files live in a storage tree outside the app's writable `/data` tree:

```text
/var/lib/bigos/app-files/<app_id>/<slot_id>/
```

The storage root `/var/lib/bigos/app-files` is root-owned so users cannot
invent app slots. `bigos-appctl install` creates each per-app and per-slot
directory owned by the shell user (mode 0755), so `bigos-app-files` is a
regular user-level CLI and needs no sudo. Files are copied as 0444 owned by
the shell user, or hard-linked from a shell-user-readable source; the sandbox
still sees only the read-only mount.
`sandbox.plan_sandbox()` mounts it inside the sandbox read-only at the
manifest's `directory`:

```text
--ro-bind /var/lib/bigos/app-files/com.bigos.music/music /music
```

The sandbox never receives a bind to `/var/lib/bigos/app-files`, and the files
do not appear under `/data`, so the app cannot modify, rename, or delete them.
The app has no host path access; only the read-only mount is visible.

## CLI: `bigos-app-files`

Run as the normal shell user (no sudo needed):

```sh
# Copy files (default). Source may be any regular file accepted by the slot.
bigos-app-files add com.bigos.music ~/Music/01\ -\ BigOS\ Dawn.ogg

# Zero-copy hard link. Requires the same filesystem and a source readable by
# the app UID (world-read bit; typical 0644 files work).
bigos-app-files add --mode link com.bigos.music ~/Music/02\ -\ BigOS\ Pulse.flac

# Choose a slot when an app declares several; overwrite an existing name.
bigos-app-files add --slot music --replace com.bigos.music song.wav

# Inspect slots and files, or remove imported names.
bigos-app-files list com.bigos.music
bigos-app-files remove com.bigos.music song.wav
```

Safety rules:

- The CLI verifies the installed manifest against `/etc/bigos/trusted-keys`.
- Sources must be regular files; symlinks are rejected.
- File names are basenames only; duplicates need `--replace`.
- `copy` writes atomically through a temporary file and sets mode 0444.
- `link` creates an atomic hard link, checks the source is readable by the
  sandbox UID (`S_IROTH`), and reports a clear error on cross-filesystem links.
- Content is checked against the slot's `accept` rules before anything is
  written.

## Music app

`apps/music` (`com.bigos.music`) uses one read-only `/music` slot with
`display.window`, `audio.playback`, GTK4, and GStreamer's `pipewiresink`.
The bundled `org.gnome.Music.desktop` entry shadows the unsandboxed package
entry and launches the signed app through `bigos-app-launch`.

```sh
scripts/dev/build-music-bundle.sh
sudo bigos-appctl install \
  --bundle build/bigos-apps/com.bigos.music \
  --manifest build/bigos-apps/com.bigos.music/manifest.json \
  --pubkey-dir /etc/bigos/trusted-keys
```

## MTP over USB

The phone's USB gadget includes an MTP responder (`bigos-mtpd`, module
`bigos/mtp.py`) alongside the NCM network and ACM serial console. It exposes
one storage, `Internal storage`, with two top-level folders:

```text
Internal storage/
  Downloads/                  → the shell user's ~/Downloads (read-write)
  Apps/
    Music/                    → app display name from the signed manifest
      music/                  → slot "music" of com.bigos.music
```

`Apps/` is virtual and generated from the installed signed manifests, so it
needs no per-app MTP code:

- uploading a file into `Apps/<App>/<slot>` runs the same signature,
  MIME/extension `accept`, symlink rejection and atomic `0444` import as
  `bigos-app-files`;
- existing slot files are listed read-only in the same virtual directory;
- the sandbox still only gets the read-only bind mount declared by the
  manifest, and MTP never exposes `/var/lib/bigos/app-files` directly;
- `Downloads` is scoped to the shell user's Downloads directory; symlinks are
  not followed and file names are restricted to safe basenames.

For example, plugging the S9 into a computer, opening the MTP device and
copying `.ogg`/`.flac` files into `Internal storage > Apps > Music > music`
(`Apps/Music/music`) makes them appear in the Music app's `/music` slot after
it refreshes or restarts. The implementation lives in `bigos/mtp.py`;
`bigos-usbd` starts the MTP responder as part of a USB mode profile (the
`default` and `mtp` profiles include it) and handles FunctionFS readiness
before binding the UDC. See `docs/USB_MODES.md`.

This interface is CLI- and MTP-based. Portals and cross-app sharing can later
call the same storage and manifest contract without changing the app sandbox
model.
