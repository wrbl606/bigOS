# Milestone 1 — Audio Player OS (Level 1)

Status: **active milestone** for agent work. This is the concrete definition of
"Level 1 — Audio Player" from `overview.md`; it narrows that blueprint to
playback only. Calls, microphones and the 3.5 mm jack are explicitly out of
scope for this milestone and belong to later work.

The goal is a real, usable, security-preserving audio player experience in
bigOS: a polished sandboxed Flutter UI, headless background playback in its own
sandboxed app UID, and the `bigos-mediad` broker as the trusted media-control
and lock-screen boundary.

## Scope

### In scope

- Local audio playback on the Galaxy S9 (`starlte`) and QEMU:
  - speakers through the existing ABOX/MAX98512 PipeWire path;
  - Bluetooth A2DP playback through the existing BlueZ/WirePlumber stack;
  - format support: FLAC, MP3, OGG Vorbis, Opus, WAV/AIFF, AAC/M4A;
  - local library import, playlists, queue, shuffle/repeat, seek, volume,
    metadata and cover art (playback speed is optional and not a gate).
- A **sandboxed Flutter media player** app (`com.bigos.player`) using the
  official Flutter Linux GTK embedder over Wayland. It must be installed as a
  signed bundle with a dedicated app UID and rendered inside the sandbox.
- A **sandboxed headless media worker** (`com.bigos.media.worker`) owning
  actual audio playback, queue and session state. Audio must survive UI
  teardown, screen lock and screen blank.
- **`bigos-mediad`** wiring for authenticated UI/worker access, state/event
  delivery, transport forwarding, lock-screen policy, artwork handling and
  noisy-pause behavior.
- Reusable Flutter bridges as plugins under `sdk/` (described below), with
  FFI preferred over method channels.
- Signed bundle build + install pipeline, preinstallation in QEMU and S9
  images (dev and prod paths must keep the existing security gates), and a
  fast dev deploy path for the real phone.
- Shell integration: Denial media panel / lock-screen transport / volume
  panel must consume broker state and send allowed commands through
  `bigos-mediad` for this player; legacy MPRIS players (ZroovMusic) must keep
  working.

### Explicitly out of scope

- Microphone capture, recording, call audio, HFP/Bluetooth call profiles.
- Bluetooth Low Energy peripherals and LE Audio. For this milestone,
  `/etc/bluetooth/main.conf` sets `ControllerMode = bredr` to hide dual-mode
  LE advertisements that confuse Denial's pairing list (see
  `bluetooth/README.md`); classic BR/EDR A2DP remains in scope.
- 3.5 mm jack, CS47L93 HPOUT routing, wired-headset detection/buttons.
- Online streaming services, radio, podcast discovery, video playback (network
  capability is not granted to the UI or worker in this milestone; local
  files only).
- Camera, fingerprint, Waydroid, updater, speaker-protection/DSM calibration,
  and changes to the camera/sensor/modem domains.
- Migrating legacy native apps (ZroovMusic, Files, etc.) into the sandbox.

## App identities, capabilities and manifests

Final manifests must use exact app IDs and minimum capabilities:

| App | ID | UID | Capabilities | State/runtime |
|---|---|---|---|---|
| Flutter UI | `com.bigos.player` | dedicated ≥20000, allocated by `bigos-appctl` | `display.window`, `media.control`, `portal.filechooser`, `portal.documents`/`filesystem.document.read` as needed, `notifications` only if used | own `/var/lib/bigos/apps/com.bigos.player`; no audio capability; no network |
| Headless worker | `com.bigos.media.worker` | dedicated ≥20000 | `audio.playback`, `media.player` | own `/var/lib/bigos/apps/com.bigos.media.worker`; no display, no portal, no network; `worker: true` |

- The UI **must not** receive `audio.playback`, a PipeWire socket, host
  filesystem paths, or access to the worker's `/data`. It communicates only
  through the broker contract and documented portal/plugin bridges.
- The worker gets the native PipeWire socket through its declared
  `audio.playback` capability (never the PulseAudio compatibility socket) and
  owns the exact MPRIS name `org.mpris.MediaPlayer2.com.bigos.media.worker`
  through its filtered session-bus proxy (`media.player`).
- Both apps must be signed with `manifest.json.minisig`; private signing keys
  never enter the repository. The image carries the corresponding trusted
  public key under `/etc/bigos/trusted-keys/`.
- The Player must appear in Denial's app list with an icon and be launchable
  from Start via the sandbox launch path (`bigos-app@com.bigos.player.service`
  / `bigos-launch`), never by direct execution of the bundle binary.
- The existing `apps/player/manifest.json` entrypoint is x86-64-specific and
  the placeholder UI calls the host-only socket directly; both must be fixed
  as part of this milestone. Both QEMU and starlte images are aarch64, so the
  shipped bundle uses the arm64 Flutter Linux release artifact.

## Runtime and sandbox prerequisites

The existing sandbox planner already enforces namespaces, `--cap-drop ALL`,
no-new-privileges, read-only `/usr`, private `/tmp` and `/run`, seccomp, and
D-Bus proxy filters. This milestone must make the real launch path work
end-to-end under app UIDs:

- `bigos-app@.service` runs `bigos-launch` as the app UID. `/run/bigos` is
  currently `0770 root:bigos`, and `bigos-launch` currently tries to create
  proxy sockets under `/run/bigos/proxies`; app UIDs cannot traverse or write
  there. Fix runtime directory/socket creation so sandboxed apps actually
  launch, with a private per-app runtime directory (e.g. under
  `/run/bigos/app/<app_id>` or systemd `RuntimeDirectory=`) and no access to
  the shell user's runtime directory or control socket.
- `bigos-mediad` must expose a **separate app-facing broker endpoint** in
  addition to the shell-only socket:
  - the shell socket remains host-only (`/run/bigos/mediad.sock`, mode 0600,
    UID 1000 only);
  - sandboxed apps with `media.control` (UI) or `media.player` (worker)
    receive only the broker endpoint mounted into the sandbox (for example at
    `/run/bigos/mediad.sock` inside the sandbox) — never the whole
    `/run/bigos` tree, `/var/lib/bigos/mediad`, or sibling app state;
  - every app connection is authenticated by `SO_PEERCRED` and resolved via
    `/etc/bigos/apps.toml`; unknown UIDs, missing capabilities, wrong
    `app_id`/role, or a worker claiming another app's identity are rejected
    immediately. Do not rely on directory permissions alone for
    authorization.
- App UID state directories remain `0700` owned by the app UID. The broker
  retains `/var/lib/bigos/mediad` and the shell runtime directory.
- `bigos-appctl install` remains root-only and verifies signatures before
  installing; add the systemd `User=<uid>` drop-in, and ensure app bundles
  include the `.desktop` entry/icon metadata needed for app-list display
  without allowing direct unsandboxed `Exec` launch.
- Any new broker socket, artwork cache, or runtime directory must be covered
  by `bigos-mediad.service` hardening (`ReadWritePaths`, `AF_UNIX` only, no
  network) and tmpfiles creation.
- The broker starts/stops the worker sandbox unit on demand (or another
  documented trusted lifecycle) such that killing/restarting the Flutter UI
  never stops playback; worker must also run with no UI process present.

## `bigos-mediad` wiring

`bigos-mediad` is the trusted broker (shell user UID 1000, never root). It is
not a sandboxed app. The daemon is implemented in Rust in `services/mediad`
(prebuilt for the image at `prebuilts/mediad/bigos-mediad`; the original
Python policy/daemon modules remain as a fallback and reference). The current
implementation covers the shell socket (UID 1000 only, line-JSON snapshot and
lock-gated commands), event-driven MPRIS discovery/metadata over D-Bus,
logind `LockedHint` plus marker fallback, persistent `pactl subscribe`
default-sink watching, BlueZ disconnect auto-pause, evdev hardware volume
keys while locked, and the system-bus AVRCP Player registered with BlueZ.
The remaining milestone gaps are the authenticated app-facing/worker broker
endpoint, push event stream, queue/import/artwork service, and Denial UI
wiring. The milestone requires the following wiring.

### Protocol and roles

- Use newline-framed JSON over Unix stream sockets, versioned (`hello` /
  protocol version), with strict size limits and explicit error responses.
  Preserve the existing shell snapshot/transport command names for
  compatibility where practical.
- Support file-descriptor transfer with `SCM_RIGHTS` for imported audio files
  and sealed artwork descriptors; validate fd types/sizes and never accept raw
  host paths from sandboxed apps.
- Three client roles:
  1. **shell** (UID 1000, existing `/run/bigos/mediad.sock`): snapshot,
     subscribe/events, and lock-gated transport commands from Denial.
  2. **UI** (`com.bigos.player` with `media.control`, app-facing socket):
     commands to the paired worker, queue/library mutation, file import via
     portal-provided fd, artwork retrieval, snapshot and subscription stream.
  3. **worker** (`com.bigos.media.worker` with `media.player` + `audio.playback`,
     app-facing socket): registers, publishes authoritative playback state,
     metadata, queue/position/volume/loop/shuffle changes, accepts transport
     and import commands, and serves/requests artwork bytes.
- For this milestone, pair `com.bigos.player` with
  `com.bigos.media.worker` by explicit broker mapping (validated against both
  manifests). Do not allow an arbitrary app UID to control another app's
  worker; design the registry so later players can be added without wildcard
  privileges.

### State, events and commands

- Worker pushes authoritative state updates; the broker must not rely solely
  on `playerctl` polling for the sandboxed player. Retain the legacy
  `playerctl`/MPRIS observation path only as a fallback for native MPRIS
  players such as ZroovMusic.
- State snapshot must include at least: active player/worker, playback status,
  track metadata (title, artist, album, track/duration), playback position
  with timestamp, queue (tracks/order), volume, shuffle, repeat/loop, and
  allowed methods for the current lock state.
- Commands must cover: `PlayPause`, `Play`, `Pause`, `Stop`, `Next`, `Previous`,
  `Seek`, `SetPosition`, `SetVolume`, queue load/enqueue/remove/reorder,
  shuffle/repeat, and library import. Broker forwards allowed commands to the
  active worker and returns a correlated result.
- Emit a push event stream to subscribers (state/metadata/artwork/track/error)
  so Denial's media panel, lock screen and the UI do not need fast polling.
  Position may be rate-limited; snapshots/reconnect must restore full state.
- Preserve policy boundaries: locked state comes from logind's session
  `LockedHint` (published by Denial), with the session's host-only
  `bigos-locked` marker kept as a fallback. While locked, only transport methods
  (`PlayPause`, `Play`, `Pause`, `Stop`, `Next`, `Previous`, `Seek` — as in
  `LOCKED_ALLOWED`) are allowed from shell/remote surfaces; `Raise`,
  `OpenUri`, `Quit`, `Fullscreen`, `SetPosition` remain blocked. Transport
  allowed while locked must actually reach the worker. Hardware volume keys
  read the gpio-keys evdev node without grabbing it and adjust the default
  sink while locked with Denial's 5% step, since Denial's native lock-screen
  volume path reserves those keys for call/ring volume.
- Auto-pause ("becoming noisy"): on default-sink loss/change and Bluetooth
  disconnect, the broker must send a real pause command to the active worker
  (and retain the existing legacy behavior for native players), record the
  reason, and continue updating state. Ensure sink/BT monitoring is
  event-driven where practical, with the existing polling fallback kept
  testable.
- MPRIS compatibility: the worker owns the exact MPRIS name through its
  filtered session bus; the broker keeps tracking/metadata compatibility for
  notifications and external clients. Denial's lock screen and volume media
  controls must use the broker's gated interface for the sandboxed player, not
  bypass it with direct `playerctl` calls. Do not run BlueZ's `mpris-proxy`,
  and keep WirePlumber's `bluez5.dummy-avrcp-player` disabled; `bigos-mediad`
  exports an MPRIS Player on the system bus and registers it with BlueZ
  (`org.bluez.Media1.RegisterPlayer`) so headphone AVRCP controls route
  through the broker's lock policy. Headset volume keys continue to use
  BlueZ/WirePlumber A2DP hardware volume.

### Artwork

- Never expose raw `mpris:artUrl` paths to Denial widgets or app sandboxes.
  The worker/UI may provide cover bytes/fd from trusted local library files,
  but the broker validates magic, type, size limits and dimensions, downscales
  as needed, and returns a read-only sealed `memfd` (reuse/extend
  `bigos/artwork.py`). Cache validated art under a broker-owned restricted
  directory (for example `/var/lib/bigos/mediad/art`) with bounded size and
  cleanup.
- Serve artwork through the authenticated broker connection or the documented
  artwork socket (`artwork_socket` in snapshots); support a UI request path
  that yields bytes/fd through the reusable FFI plugin. Handle missing/corrupt
  art with a placeholder, never a crash.

### Shell and notification integration

- Wire Denial's media panel/volume panel/lock-screen controls to broker
  snapshot/events and gated commands (at minimum PlayPause/Next/Previous/Seek
  while locked, and Raise/OpenUri restrictions).
- Keep ztnotifyd/MPRIS media metadata working for the sandboxed worker; if it
  consumes broker events instead of `playerctl`, preserve safe metadata
  stripping and notification behavior. Ensure `media.role=Music` is used and
  `Communication`/`Alarm` remain reserved for trusted daemons.

## Flutter bridge plugins under `sdk/`

All Flutter-specific native/system bridges must live as reusable plugins in
the repository under `sdk/`, not inside `apps/player`. Prefer `dart:ffi` over
platform channels; a platform-channel plugin is allowed only with a
documented reason and must still live under `sdk/`.

Proposed layout:

```
sdk/
  flutter/
    README.md
    plugins/
      bigos_mediad/
        pubspec.yaml
        lib/                 # typed Dart API, models, event stream
        native/              # C ABI shim(s) for Unix socket JSON + SCM_RIGHTS
        test/                # Dart + C tests
      bigos_portal/
        pubspec.yaml
        lib/                 # file chooser / document portal bridge
        native/              # libgio/GDBus FFI shim if needed
        test/
      bigos_notifications/   # only if the player surfaces notifications
```

Requirements:

- **`bigos_mediad` plugin**: reusable FFI client for the broker protocol:
  connect/authenticate handshake, framed JSON requests/responses, event
  subscription, typed snapshots/commands, `SCM_RIGHTS` fd send/receive for
  import and artwork. API/ABI versioned, no hard-coded host-only socket
  assumptions beyond the sandbox contract; usable by future Flutter media
  apps. Native shim may be a small C library built per target and loaded with
  `DynamicLibrary`; document how it is bundled/installed and test both x86-64
  and aarch64 builds.
- **`bigos_portal` plugin**: reusable FFI wrapper for the portal file chooser
  / document portal paths needed to import audio files and covers. It must
  return an fd or sandbox-approved handle, never grant raw host filesystem
  traversal; respect portal revocation; test with the QEMU portal mock and
  under the sandbox capability filter.
- **`bigos_notifications`** (only if needed): notifications via the portal
  session bus, same rules.
- No inline `MethodChannel`/FFI bindings/native C in `apps/player/lib` for
  these bridges. Add widget/unit tests and an example/README per plugin so
  other apps can reuse them.
- The player's `pubspec.yaml` uses path dependencies to these SDK plugins.
  Pin Flutter/Dart SDK/toolchain versions in build documentation; do not
  install the Flutter toolchain into the phone image.

## Flutter Player UI requirements

The app should feel like a first-class bigOS audio app, not a demo
scaffold:

- Official Flutter Linux GTK embedder over Wayland, arm64 release build for
  target images; respect device graphics quirks from
  `devices/samsung-starlte/graphics-quirks.env` (e.g. Impeller/no-AFBC flags)
  without hardcoding S9 quirks in core.
- Polished phone UI aligned with Denial's visual language: custom theme,
  smooth transitions, responsive layout, large touch targets, no default
  Material demo look.
- Screens/features:
  - Library: scan/import local audio (files chosen through the portal plugin,
    or library already in worker state), browse by track/album/artist,
    search/filter, cover art, empty/loading/error states.
  - Now Playing: large artwork, title/artist/album, seek bar with
    elapsed/remaining, play/pause/previous/next, volume, shuffle/repeat,
    output/device indicator, queue access, background-safe state.
  - Queue: view, reorder/remove, play selected track; playlist creation/edit
    persisted in worker state.
  - Import flow: pick files/folders through portal, show progress/errors,
    never display raw host paths.
  - Reconnect behavior: if UI restarts while worker is playing, it restores
    full state and artwork from broker snapshot/events; if worker is absent,
    it shows an actionable empty/starting state.
- UI is a thin controller/view: no audio playback, no queue state that must
  survive UI teardown, no network capability, no worker `/data` access.
- Optional but desirable: media notification/metadata surfaced via
  the session notification service, Bluetooth AVRCP controls, lock-screen transport.

## Worker playback requirements

- Replace/extend the `apps/media-worker` scaffold with a real headless playback
  worker in its own sandboxed UID:
  - decode and play local FLAC/MP3/OGG/Opus/WAV/AIFF/AAC/M4A files through
    PipeWire using the native PipeWire socket (existing `mpv`/libmpv +
    `--ao=pipewire` is an acceptable implementation; alternatively a native
    audio backend). No GStreamer/PulseAudio compatibility socket dependency
    required unless already reviewed and available in the sandbox.
  - own the queue, current track, playback position/status, volume,
    shuffle/repeat, playlists, library metadata/cache and MPRIS object.
  - tag/cover extraction: read metadata and embedded/local cover art safely;
    send validated art bytes/fd to broker; never read host paths outside its
    own `/data` and received fds.
  - queue/library persistence: write private state atomically under
    `/var/lib/bigos/apps/com.bigos.media.worker/`; survive UI kill and reboot
    (do not auto-play on reboot).
  - playback lifecycle: continue while UI gone, screen locked/off; when
    stopped or paused beyond a documented idle grace, release audio streams so
    ABOX/ALSA does not stay open and idle CPU/GPU wakeups stay low. Handle
    corrupted/unsupported tracks by skipping with an error to the broker.
  - import: receive portal-selected audio files/fds from broker, validate
    type/size, copy into worker library atomically; no direct access to UI
    state or host documents.
  - robust against broker restarts: reconnect/republish state; worker itself
    must not crash the phone or hold unsafe privileges.
- Verify playback on both QEMU and S9; Bluetooth A2DP is required on S9 for
  this milestone (pair a headset, confirm audio, codec negotiation, sink
  switching, AVRCP and pause on disconnect). 3.5 mm/mic/call playback are not
  acceptance gates.

## Build, signing, packaging and preinstallation

- Add a reproducible build path (container/build-host documented) for:
  - building the SDK FFI native shims for arm64 (and x86-64 for dev/nested);
  - building `apps/player` Flutter Linux GTK release bundle;
  - assembling signed bundles (`manifest.json` + `.minisig`) for
    `com.bigos.player` and `com.bigos.media.worker`;
  - installing with `bigos-appctl` into QEMU/S9 images and generating the
    trusted-key/public-key configuration via a root-owned build input (never
    commit private keys).
- Integrate bundle installation into the image build so QEMU and starlte dev
  images preinstall both apps as sandboxed signed bundles; keep
  `--profile=prod` security gates intact (no NOPASSWD/sshd/rescue leaks).
- Add a fast dev deploy path for the real S9 (document in `docs/DEV_LOOP.md` if
  useful): push/rebuild app bundle + FFI plugin, install/update signed bundle
  via `bigos-appctl`, restart only the affected app unit/broker as needed.
- Make sure bundle metadata supplies app-list icon/desktop entry and launch
  integration through `bigos-app@`/`bigos-launch`; do not add an unsandboxed
  direct launcher shortcut.

## Verification and exit gates

The milestone is complete only when all of these pass and evidence is recorded
(tests, QEMU logs, S9 logs/screenshots):

1. **Security gates:** `python3 -m unittest discover -s tests`,
   `python3 bigos/tools/verify_floors.py`,
   `python3 bigos/tools/audit_credentials.py`,
   `python3 bigos/tools/gates.py device`,
   `python3 bigos/tools/gates.py profile --profile prod`, plus new tests for
   broker roles/auth, sandbox socket mounts, manifest capabilities, artwork
   validation, portal fd import and launch/runtime dirs.
2. **Sandbox proof:** UI and worker run under distinct app UIDs inside
   bwrap/seccomp/D-Bus filters; UI cannot open worker state, host home,
   `/run/user/1000/denial/control.sock`, PulseAudio compat socket, network, or raw
   host files; worker has only its sandbox mounts, native PipeWire socket,
   filtered bus (exact MPRIS name) and broker socket; foreign UID connections
   to broker are rejected.
3. **Playback proof:** on QEMU and S9, play FLAC and MP3/OGG test files
   through speakers and (S9) paired Bluetooth A2DP; verify underruns/errors
   in PipeWire logs are acceptable/zero for reference tone; pause/stop
   releases the stream after idle grace; audio continues when Flutter UI
   process is killed/restarted and while screen is off/locked; no sustained
   idle CPU/GPU wakeups.
4. **Broker proof:** snapshot + event stream update metadata/position/queue;
   commands from UI and shell reach worker; locked policy allows only
   PlayPause/Next/Previous/Seek and blocks Raise/OpenUri/Quit/SetPosition;
   auto-pause fires on sink loss/BT disconnect with real pause; artwork is
   served as validated sealed memfd with no raw `mpris:artUrl`; MPRIS fallback
   for ZroovMusic still works; Denial media controls use broker.
5. **UI/plugin proof:** `flutter test` and plugin native tests pass; player UI
   includes the full feature set (library/import, now playing, seek/volume,
   queue/playlists, artwork, search) and runs at acceptable frame rate on S9;
   plugins are reusable path packages under `sdk/flutter/plugins/` and contain
   no app-specific hardcoding.
6. **Image/install proof:** signed QEMU and starlte dev images preinstall the
   two bundles; `bigos-appctl` verification and app-list launch work; real S9
   dev install can be updated without full image rebuild; prod gates remain
   clean.
7. **Hardware checks:** speaker playback verified by ear and logs; Bluetooth
   A2DP playback/AVRCP/auto-pause verified with a real headset. Explicitly
   note 3.5 mm, microphone, call audio and camera remain out of scope.

## Ordered work plan for agents

1. **Broker + worker foundation:** define/implement broker protocol and
   role auth; implement real playback backend/queue/metadata/MPRIS in worker;
   add broker shell/UI/worker state, commands, events, lock gate, noisy pause
   and artwork; unit tests.
2. **Sandbox/runtime + install plumbing:** fix `bigos-launch`/`bigos-app@`
   runtime dirs and broker socket mount/proxy; extend manifest capabilities
   for media broker socket; implement signing/bundle build and
   `bigos-appctl` preinstall integration; prove a minimal sandboxed app runs
   on QEMU.
3. **SDK FFI plugins:** implement `sdk/flutter/plugins/bigos_mediad` and
   `bigos_portal` with C shims, tests and docs; add a minimal Dart smoke app
   or plugin tests against a mock broker.
4. **Flutter Player UI:** implement the full app against the plugins/broker;
   build arm64 bundle; integrate device graphics flags; test under sandbox.
5. **Shell/media integration:** route Denial media panel/lock-screen/volume
   controls through broker; preserve notifyd/legacy MPRIS behavior.
6. **QEMU verification:** full sandbox playback + UI kill/screen blank/lock
   policy/auto-pause test using QEMU audio/mock sink.
7. **S9 hardware verification:** deploy via dev loop; verify speakers,
   Bluetooth A2DP (and AVRCP/auto-pause), UI kickoff/performance, soak test;
   document evidence and any follow-up gaps.
