# SPDX-License-Identifier: GPL-3.0-or-later
"""bigos-mediad policy core: MPRIS ownership, lock-screen gating, noisy pause.

The daemon itself runs as the trusted shell user (UID 1000) and relays
metadata to the host-only session socket.  This module keeps the security
decisions pure so tests can exercise them without a session bus.
"""
from __future__ import annotations

import json
import os
import socket
from dataclasses import asdict, dataclass, field
from typing import Any

TRUSTED_MPRIS_PREFIX = "org.mpris.MediaPlayer2."
# While locked only transport controls are exposed; Raise/OpenUri/Quit are blocked.
# Play/Pause/Stop are needed because AVRCP sends those separately, not only PlayPause.
LOCKED_ALLOWED = frozenset({"PlayPause", "Play", "Pause", "Stop", "Next", "Previous", "Seek"})
LOCKED_BLOCKED = frozenset({"Raise", "OpenUri", "Quit", "Fullscreen", "SetPosition"})
UNLOCKED_ALLOWED = frozenset({
    "PlayPause", "Play", "Pause", "Stop", "Next", "Previous", "Seek",
    "SetPosition", "Raise", "OpenUri", "Quit", "Fullscreen", "SetVolume",
})
TRUSTED_ROLES = frozenset({"Communication", "Alarm"})
DEFAULT_SOCKET = "/run/bigos/mediad.sock"


def validate_player_name(name: str) -> bool:
    """MPRIS ownership must be exact; wildcard or other apps are rejected."""
    if not name.startswith(TRUSTED_MPRIS_PREFIX) or "*" in name:
        return False
    suffix = name[len(TRUSTED_MPRIS_PREFIX):]
    return bool(suffix) and all(ch.isalnum() or ch in "._-" for ch in suffix)


def avrcp_metadata_fields(metadata: dict[str, Any]) -> list[tuple[str, str, Any]]:
    """MPRIS metadata fields BlueZ's AVRCP bridge accepts, with DBus signatures.

    Only bounded text and numeric tags are exposed; artwork URLs and arbitrary
    MPRIS keys never cross onto the system bus.
    """
    if not isinstance(metadata, dict):
        return []
    fields: list[tuple[str, str, Any]] = []
    title = metadata.get("xesam:title")
    if isinstance(title, str):
        fields.append(("xesam:title", "s", title[:512]))
    artist = metadata.get("xesam:artist")
    if isinstance(artist, str):
        artists = [artist]
    elif isinstance(artist, (list, tuple)):
        artists = [str(item) for item in artist if isinstance(item, (str, int, float))]
    else:
        artists = []
    if artists:
        fields.append(("xesam:artist", "as", [item[:256] for item in artists[:8]]))
    album = metadata.get("xesam:album")
    if isinstance(album, str):
        fields.append(("xesam:album", "s", album[:512]))
    genre = metadata.get("xesam:genre")
    if isinstance(genre, str):
        genres = [genre]
    elif isinstance(genre, (list, tuple)):
        genres = [str(item) for item in genre if isinstance(item, (str, int, float))]
    else:
        genres = []
    if genres:
        fields.append(("xesam:genre", "as", [item[:128] for item in genres[:8]]))
    length = metadata.get("mpris:length")
    if isinstance(length, (int, float)) and not isinstance(length, bool):
        fields.append(("mpris:length", "x", int(length)))
    track = metadata.get("xesam:trackNumber")
    if isinstance(track, int) and not isinstance(track, bool):
        fields.append(("xesam:trackNumber", "i", track))
    return fields


@dataclass
class MediaState:
    locked: bool = True
    active_player: str | None = None
    playback_status: str = "Stopped"
    metadata: dict[str, Any] = field(default_factory=dict)
    volume: float = 1.0
    sink_present: bool = True
    bt_connected: bool = True
    artist: str = ""
    loop_status: str = "None"

    def allowed_methods(self) -> set[str]:
        return set(LOCKED_ALLOWED if self.locked else UNLOCKED_ALLOWED)

    def method_allowed(self, method: str) -> bool:
        if self.locked and method in LOCKED_BLOCKED:
            return False
        return method in self.allowed_methods()

    def safe_metadata(self, art_socket: str | None = None) -> dict[str, Any]:
        """Metadata exposed to the locked compositor: never raw file:// artUrl."""
        out = dict(self.metadata)
        out.pop("mpris:artUrl", None)
        if art_socket:
            out["artwork_socket"] = art_socket
        return out


class MediaPolicy:
    """State machine for the trusted broker and its locked-screen policy."""

    def __init__(self) -> None:
        self.state = MediaState()
        self.events: list[dict[str, Any]] = []
        self.auto_paused: list[str] = []

    # ---- player selection -------------------------------------------------
    def set_active_player(self, name: str | None) -> bool:
        if name is None:
            self.state.active_player = None
            self.state.playback_status = "Stopped"
            return True
        if not validate_player_name(name):
            return False
        self.state.active_player = name
        return True

    def update_player(self, status: str, metadata: dict[str, Any] | None = None) -> None:
        self.state.playback_status = status
        if metadata is not None:
            self.state.metadata = dict(metadata)
        self.events.append({"event": "metadata", "player": self.state.active_player,
                            "status": status, "title": self.state.metadata.get("xesam:title", "")})

    # ---- lock gating ------------------------------------------------------
    def set_locked(self, locked: bool) -> None:
        self.state.locked = bool(locked)
        self.events.append({"event": "lock", "locked": self.state.locked})

    def dispatch(self, method: str, arg: Any = None) -> bool:
        """Return True if the method is allowed; raise PermissionError if not."""
        if not self.state.method_allowed(method):
            raise PermissionError(f"{method} is blocked while the screen is locked")
        self.events.append({"event": "method", "method": method, "arg": arg})
        return True

    # ---- becoming noisy ---------------------------------------------------
    def on_sink_lost(self, reason: str = "default-sink-lost") -> bool:
        return self._auto_pause(reason)

    def on_bt_disconnect(self) -> bool:
        self.state.bt_connected = False
        return self._auto_pause("bluetooth-disconnected")

    def on_bt_connect(self) -> None:
        self.state.bt_connected = True

    def on_sink_available(self) -> None:
        self.state.sink_present = True

    def _auto_pause(self, reason: str) -> bool:
        if self.state.playback_status == "Playing" and self.state.active_player:
            self.state.playback_status = "Paused"
            self.auto_paused.append(reason)
            self.events.append({"event": "auto-pause", "reason": reason,
                                "player": self.state.active_player})
            return True
        return False

    # ---- media.role enforcement ------------------------------------------
    @staticmethod
    def role_allowed(role: str, client_uid: int, shell_uid: int, trusted_uid: int | None = None) -> bool:
        """Reserve Communication/Alarm roles for trusted daemons only."""
        if role not in TRUSTED_ROLES:
            return True
        return client_uid in (0, shell_uid) or (trusted_uid is not None and client_uid == trusted_uid)

    # ---- IPC snapshot -----------------------------------------------------
    def snapshot(self, art_socket: str | None = None) -> dict[str, Any]:
        data = asdict(self.state)
        data["metadata"] = self.state.safe_metadata(art_socket)
        data["allowed_methods"] = sorted(self.state.allowed_methods())
        return data


class MediadIPC:
    """Host-only UNIX socket server (line JSON protocol) for session widgets."""

    def __init__(self, path: str = DEFAULT_SOCKET, policy: MediaPolicy | None = None) -> None:
        self.path = path
        self.policy = policy or MediaPolicy()
        self.sock: socket.socket | None = None

    def bind(self) -> None:
        os.makedirs(os.path.dirname(self.path), mode=0o700, exist_ok=True)
        try:
            os.unlink(self.path)
        except FileNotFoundError:
            pass
        old = os.umask(0o177)
        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.bind(self.path)
            os.chmod(self.path, 0o600)
            s.listen(8)
            self.sock = s
        finally:
            os.umask(old)

    def handle_client(self, conn: socket.socket, uid: int, shell_uid: int) -> None:
        # Host-only: only the shell user may connect.
        if uid != shell_uid:
            conn.sendall(b'{"error":"denied"}\n')
            return
        with conn:
            file = conn.makefile("rwb", buffering=0)
            for raw in file:
                try:
                    req = json.loads(raw.decode())
                except Exception:
                    file.write(b'{"error":"bad-request"}\n')
                    continue
                cmd = req.get("cmd")
                if cmd == "snapshot":
                    file.write((json.dumps(self.policy.snapshot()) + "\n").encode())
                elif cmd in ("PlayPause", "Next", "Previous", "Seek", "Raise", "OpenUri"):
                    try:
                        self.policy.dispatch(cmd, req.get("arg"))
                        file.write(b'{"ok":true}\n')
                    except PermissionError as exc:
                        file.write((json.dumps({"ok": False, "error": str(exc)}) + "\n").encode())
                else:
                    file.write(b'{"error":"unknown"}\n')

    def close(self) -> None:
        if self.sock is not None:
            self.sock.close()
            self.sock = None
            try:
                os.unlink(self.path)
            except FileNotFoundError:
                pass
