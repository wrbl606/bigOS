# bigOS Updater (first sandboxed Flutter app)

Status: initial implementation (Phase 1 updater slice).

The updater is the first signed sandboxed Flutter application in bigOS:

| Part | Path | Role |
|---|---|---|
| UI app | `apps/updater/` (`com.bigos.updates`) | `metro_ui` UI; sandboxed UID; capabilities `display.window`, `updates.control`; no network/root/pacman |
| FFI plugin | `sdk/flutter/plugins/bigos_update/` | Reusable Dart `dart:ffi` client + C Unix-socket JSON shim |
| Root daemon | `bigos/updater_daemon.py`, `rootfs/overlay/usr/local/bin/bigos-updated` | `bigos-updated.service`; verifies signed manifests, downloads/stages artifacts, applies packages/boot images |
| Update core | `bigos/updater.py` | Manifest schema/validation, minisign verification, state machine, peer authorization |
| Launcher/runtime | `bigos/launcher.py`, `bigos/sandbox.py`, `bigos-app@.service` | Per-app runtime directory, private D-Bus proxies, Wayland/UPDATES socket bind, device graphics quirks, executable/descriptor metadata |

## Update flow

1. `Updates` app connects to `/run/bigos-updates/updates.sock` through `bigos_update`
   (no MethodChannel, no network access).
2. `bigos-updated` authenticates every connection with `SO_PEERCRED` and resolves
   the UID through `/etc/bigos/apps.toml` plus the installed signed manifest's
   `updates.control` capability. Root, shell UID 1000 and the explicitly
   installed updater app are allowed; arbitrary UIDs are denied.
3. `check` fetches `manifest.json` + `manifest.json.minisig`, verifies minisign
   against `/etc/bigos/update-keys/*.pub`, validates target/version/artifacts
   and refuses downgrades or unsupported `min_version`.
4. `download` fetches each artifact to `/var/lib/bigos/updates/staged/<version>/`,
   checks exact size and SHA-256, and persists progress/status atomically.
5. `apply` re-checks staged hashes, installs `package` artifacts with
   `pacman -U --noconfirm --needed`, writes optional `boot` `.img` artifacts to
   the configured `boot_device`, updates `/etc/bigos/version`, and marks whether
   a reboot is required. Failed verification or pacman transactions keep the
   old version and staged files; automatic rollback of a partially applied
   package transaction is not implemented yet.
6. `reboot` asks `systemctl reboot` only when the installed release requires it.
   Reboot is expected for OS/base/kernel updates; app updates remain separate.

## Configuration and manifest

`/etc/bigos/update.conf` (key = value, comments with `#`):

```ini
channel_url = https://updates.example/stable/samsung-starlte/manifest.json
# or file:///var/lib/bigos/updates/dev-channel/manifest.json for local tests
pubkey_dir = /etc/bigos/update-keys
# boot_device = /dev/disk/by-name/BOOT
# pacman = pacman
```

Manifest (`schema: 1`):

```json
{
  "schema": 1,
  "target": "samsung-starlte",
  "channel": "stable",
  "version": "0.2.4",
  "min_version": "0.2.3-BETA-1.3",
  "notes": "Release notes shown in the app",
  "created_at": "2026-12-25T10:00:00Z",
  "reboot_required": true,
  "artifacts": [
    {
      "kind": "package",
      "name": "bigos-updates",
      "url": "artifacts/bigos-updates-0.2.4-1-aarch64.pkg.tar.zst",
      "sha256": "<64 hex>",
      "size": 12345,
      "filename": "bigos-updates-0.2.4-1-aarch64.pkg.tar.zst"
    }
  ]
}
```

Artifact kinds: `package` (Arch `.pkg.tar.zst/.xz/.gz`, applied in one pacman
transaction) and `boot` (raw `.img`, written to `boot_device`, requires a
reboot). Manifest signature is validated with `minisign -Vm`; public keys live
in `/etc/bigos/update-keys/` and are separate from app signer keys in
`/etc/bigos/trusted-keys/`. Private keys never enter the repository or image.

## Hosting and CI

No application server is required for the first version. Immutable versioned
artifacts and manifests live on static HTTPS storage/CDN or GitHub Releases.
`.github/workflows/signed-release.yml` builds the starlte prod image and boot
artifact, packages the kernel modules as an Arch package, signs every artifact
and the update manifest with minisign, verifies all signatures, and publishes a
GitHub release. Run it with `workflow_dispatch` supplying the trusted signing
key via the `MINISIGN_SECRET_KEY` repository secret (preferred) or the
`signing_key` input (raw or base64); an optional `trusted_public_key` input is
compared with the key and used for verification. A scheduled CI job can rebuild from pinned
updates and promote after tests; the app (and a future check timer) refreshes
status periodically. A dynamic service is only needed later for staged
rollouts/telemetry/per-device targeting.

Driver `.ko` updates are supported through the signed `package` artifact kind:
the release workflow packages `/usr/lib/modules/7.1.0-zboot/extra/*.ko` as
`bigos-kernel-modules-<...>.pkg.tar.zst` and the updater applies it with
`pacman -U` (the 60-depmod hook refreshes module dependencies). A loose `.ko`
artifact kind is not accepted directly; modules should stay versioned with the
matching kernel/boot image and require a restart when the kernel or boot image
changes.

## Development and verification

- `flutter test` in `sdk/flutter/plugins/bigos_update` and `apps/updater`.
- `python3 sdk/flutter/plugins/bigos_update/test/native_test.py` - compiles the C
  shim and exercises the Unix socket protocol/error handling.
- `python3 -m unittest discover -s tests` - covers manifest/signature, staging,
  apply failure recovery, peer auth, sandbox mounts and launcher metadata.
- Build app: `scripts/dev/build-flutter-apps.sh updater` on a host matching the
  target architecture (Flutter 3.47 refuses x64 -> arm64 Linux cross-builds).
- Dev S9 deploy: `scripts/dev/phone-push-updates.sh` builds the arm64 Flutter
  bundle natively on the phone using `/home/bigos/flutter`, signs on the host,
  installs the daemon/service and signed app via `bigos-appctl`.
- On S9, the sandbox binds `/run/bigos-updates` (socket auth is by peer
  credentials), `/run/user/0/wayland-0` through a private app runtime BindPath,
  `/dev/dri`, read-only `/sys` and `/dev/shm` for `display.window`, and merges
  `/vendor/ztos/graphics-quirks.env`. Read-only sysfs is required for Mesa's
  DRM device discovery; without it Panfrost is skipped and Flutter falls back
  to llvmpipe software rendering. The shell runtime directory stays 0700;
  only the Wayland socket inode is made connectable for its bind-mounted app.
- The app runner honors `BIGOS_FLUTTER_IMPELLER=0` from the device quirks via
  `fl_dart_project_set_enable_impeller(project, FALSE)`: Flutter release builds
  ignore `FLUTTER_ENGINE_SWITCH_*` environment flags.
- For 60 fps on starlte, the device quirks use `PAN_MAX_AFBC_PACKING_RATIO=0`
  (without `PAN_MESA_DEBUG=noafbc`, which costs ~12x on desktop GL),
  `BIGOS_FLUTTER_BUFFER_SCALE=2` (the runner caps GTK's `wl_output.scale` at 2,
  rendering 720x1344 and letting ztMETRO upscale to 1440x2960), and
  `BIGOS_FLUTTER_SEPARATE_UI_THREAD=1` (Dart UI isolate off GTK's main thread).
  The optional `BIGOS_FRAME_STATS=true` Dart define logs per-second frame
  timings to the journal for diagnostics.
- `bigos-app-launch <app_id>` starts `bigos-app@<id>.service` via the existing
  active-local-session polkit rule; `bigos-launch` refuses to run outside the
  app's dedicated UID. Each app gets a locked passwd/group entry
  (`bigos-app-<uid>`) because systemd requires one even for numeric `User=`.

## Future immutable base and rebootless updates

The current implementation keeps the mutable ext4 Arch root and updates it
transactionally via signed packages/boot artifacts. The next major step, if
adopted, is a read-only image root (EROFS/SquashFS) with persistent `/etc`/`/var`
overlay and A/B slots + boot-success rollback; that requires enabling EROFS/
SquashFS/fs-verity (currently off), adapting the custom initramfs/BOOT flow and
preserving `/home`/app state. App/extension updates can be rebootless; base,
compositor, PipeWire, kernel and boot-image updates should stage and reboot.
