# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless media playback worker (Level 1).

Playback runs in its own dedicated app UID (>= 20000) sandbox, separate from
the Flutter UI, so audio survives UI teardown and screen blank.  The UI talks
over a private /run/bigos/app/<app_id>.sock; the worker never imports GTK or
Wayland and therefore has no 60 Hz idle wakeups.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import accounts, mediad


@dataclass
class Track:
    uri: str
    title: str = ""
    artist: str = ""
    duration: float = 0.0


@dataclass
class QueueState:
    tracks: list[Track] = field(default_factory=list)
    index: int = -1
    status: str = "Stopped"
    volume: int = 100
    shuffle: bool = False
    repeat: str = "off"

    def current(self) -> Track | None:
        if 0 <= self.index < len(self.tracks):
            return self.tracks[self.index]
        return None


class WorkerEngine:
    """Pure playlist state machine; backend commands are injected for tests."""

    def __init__(self, backend: Callable[[str, dict], None] | None = None) -> None:
        self.state = QueueState()
        self.backend = backend or (lambda cmd, payload: None)

    def handle(self, request: dict) -> dict:
        cmd = request.get("cmd")
        if cmd == "play":
            tracks = [Track(**t) if isinstance(t, dict) else Track(str(t)) for t in request.get("tracks", [])]
            if tracks:
                self.state.tracks = tracks
            idx = request.get("index")
            if idx is not None:
                if not 0 <= int(idx) < len(self.state.tracks):
                    return {"ok": False, "error": "bad index"}
                self.state.index = int(idx)
            elif self.state.index < 0 and self.state.tracks:
                self.state.index = 0
            if self.state.current() is None:
                return {"ok": False, "error": "empty queue"}
            self.state.status = "Playing"
            self.backend("play", {"uri": self.state.current().uri, "index": self.state.index})
            return {"ok": True, "state": self.snapshot()}
        if cmd in ("pause", "resume", "toggle", "stop"):
            if cmd == "pause":
                self.state.status = "Paused"
            elif cmd == "resume":
                self.state.status = "Playing"
            elif cmd == "toggle":
                self.state.status = "Paused" if self.state.status == "Playing" else "Playing"
            elif cmd == "stop":
                self.state.status = "Stopped"
            self.backend(cmd, {})
            return {"ok": True, "state": self.snapshot()}
        if cmd in ("next", "previous"):
            if not self.state.tracks:
                return {"ok": False, "error": "empty queue"}
            delta = 1 if cmd == "next" else -1
            self.state.index = (self.state.index + delta) % len(self.state.tracks)
            self.state.status = "Playing"
            self.backend("play", {"uri": self.state.current().uri, "index": self.state.index})
            return {"ok": True, "state": self.snapshot()}
        if cmd == "seek":
            self.backend("seek", {"pos": request.get("pos", 0), "rel": request.get("rel")})
            return {"ok": True}
        if cmd == "volume":
            level = int(request.get("level", self.state.volume))
            self.state.volume = max(0, min(100, level))
            self.backend("volume", {"level": self.state.volume})
            return {"ok": True, "state": self.snapshot()}
        if cmd == "get":
            return {"ok": True, "state": self.snapshot()}
        if cmd == "shuffle":
            self.state.shuffle = bool(request.get("on", not self.state.shuffle))
            return {"ok": True, "state": self.snapshot()}
        if cmd == "repeat":
            mode = request.get("mode")
            if mode not in ("off", "one", "all"):
                return {"ok": False, "error": "bad repeat mode"}
            self.state.repeat = mode
            return {"ok": True, "state": self.snapshot()}
        if cmd == "enqueue":
            tracks = [Track(**t) if isinstance(t, dict) else Track(str(t)) for t in request.get("tracks", [])]
            if request.get("next") and 0 <= self.state.index < len(self.state.tracks):
                self.state.tracks[self.state.index + 1:self.state.index + 1] = tracks
            else:
                self.state.tracks.extend(tracks)
            return {"ok": True, "state": self.snapshot()}
        return {"ok": False, "error": "unknown command"}

    def snapshot(self) -> dict:
        cur = self.state.current()
        return {
            "state": self.state.status, "index": self.state.index,
            "track": cur.__dict__ if cur else None,
            "queue": [t.__dict__ for t in self.state.tracks],
            "volume": self.state.volume, "shuffle": self.state.shuffle,
            "repeat": self.state.repeat,
        }


class WorkerIPC:
    def __init__(self, path: str, engine: WorkerEngine | None = None) -> None:
        self.path = path
        self.engine = engine or WorkerEngine()
        self.server: socket.socket | None = None
        self.thread: threading.Thread | None = None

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
            s.listen(4)
            self.server = s
        finally:
            os.umask(old)

    def handle_conn(self, conn: socket.socket) -> None:
        with conn:
            f = conn.makefile("rwb", buffering=0)
            for raw in f:
                try:
                    req = json.loads(raw.decode())
                    f.write((json.dumps(self.engine.handle(req)) + "\n").encode())
                except Exception as exc:  # noqa: BLE001
                    f.write((json.dumps({"ok": False, "error": str(exc)}) + "\n").encode())
