# bigOS Music

A small sandboxed music player for bigOS (Denial).

- App ID: `com.bigos.music`
- Capabilities: `display.window`, `audio.playback`, `media.player` (MPRIS2 on the filtered session bus)
- File slot: `music` → read-only `/music` inside the sandbox
- Accepted files: audio MIME types and `.mp3`, `.flac`, `.ogg`, `.oga`,
  `.opus`, `.wav`, `.m4a`, `.aac`
- UI: GTK4 + GStreamer `playbin` with native `pipewiresink`

The app ships no host filesystem access. Add tracks from the host with:

```sh
bigos-app-files add com.bigos.music ~/Music/SomeTrack.ogg
# or zero-copy hard link (same filesystem, source readable by the app UID):
bigos-app-files add --mode link com.bigos.music ~/Music/SomeTrack.flac
```

Build and install the signed bundle:

```sh
scripts/dev/build-music-bundle.sh
sudo bigos-appctl install \
  --bundle build/bigos-apps/com.bigos.music \
  --manifest build/bigos-apps/com.bigos.music/manifest.json \
  --pubkey-dir /etc/bigos/trusted-keys
```

See [`docs/SANDBOX_FILES.md`](../../docs/SANDBOX_FILES.md) for the manifest
contract and storage layout.
