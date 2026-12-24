# SPDX-License-Identifier: GPL-3.0-or-later
"""bigos-mediad daemon: trusted MPRIS broker over a host-only socket.

Runs as the shell user (UID 1000) in a user service.  It never accepts raw
artwork paths from widgets, blocks Raise/OpenUri while locked, and pauses on
Bluetooth/default-sink loss.  MPRIS inspection uses playerctl when present;
the security decisions live in bigos.mediad.MediaPolicy.
"""
from __future__ import annotations

import argparse
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

from .mediad import DEFAULT_SOCKET, MediadIPC, MediaPolicy, validate_player_name

LOCK_MARKER = os.path.join(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"), "bigos-locked")


def _run(cmd: list[str], timeout: float = 2.0) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout.strip()
    except Exception:
        return ""


class MediadDaemon:
    def __init__(self, socket_path: str = DEFAULT_SOCKET, lock_marker: str = LOCK_MARKER) -> None:
        self.policy = MediaPolicy()
        self.ipc = MediadIPC(socket_path, self.policy)
        self.lock_marker = Path(lock_marker)
        self.stop = threading.Event()
        self._last_players = ""
        self._last_sinks = ""
        self._last_bt = ""

    def refresh_lock(self) -> None:
        locked = self.lock_marker.exists()
        if locked != self.policy.state.locked:
            self.policy.set_locked(locked)

    def poll_players(self) -> None:
        players = [p for p in _run(["playerctl", "--list-all"]).splitlines() if p.strip()]
        valid = [p for p in players if validate_player_name(p)]
        if valid != self._last_players:
            self._last_players = valid
            if self.policy.state.active_player not in valid:
                self.policy.set_active_player(valid[0] if valid else None)
        if self.policy.state.active_player:
            status = _run(["playerctl", "--player", self.policy.state.active_player, "status"])
            if status and status != self.policy.state.playback_status:
                self.policy.update_player(status)

    def poll_sinks(self) -> None:
        # Detect default-sink loss / BT disconnect.  WirePlumber notifies here in
        # production; polling keeps the security policy testable on QEMU.
        default_sink = _run(["wpctl", "get-default"]).strip()
        sinks = _run(["pactl", "list", "short", "sinks"])
        if self._last_sinks and not sinks.strip():
            self.policy.on_sink_lost()
        elif default_sink and self._last_sinks and default_sink != self._last_sinks:
            self.policy.on_sink_lost("default-sink-changed")
        self._last_sinks = default_sink
        bt = _run(["bluetoothctl", "devices", "Connected"])
        if self._last_bt and not bt.strip():
            self.policy.on_bt_disconnect()
        elif bt.strip():
            self.policy.on_bt_connect()
        self._last_bt = bt
        if any(action["event"] == "auto-pause" for action in self.policy.events[-1:]):
            player = self.policy.state.active_player
            if player:
                _run(["playerctl", "--player", player, "pause"])

    def serve(self) -> None:
        self.ipc.bind()
        sock = self.ipc.sock
        assert sock is not None
        sock.settimeout(0.5)
        shell_uid = os.getuid()
        seen_events = 0
        try:
            while not self.stop.is_set():
                try:
                    conn, _ = sock.accept()
                    creds = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
                    pid, uid, gid = __import__("struct").unpack("3i", creds)
                    self.ipc.handle_client(conn, uid, shell_uid)
                except socket.timeout:
                    pass
                except OSError:
                    if self.stop.is_set():
                        break
                self.refresh_lock()
                self.poll_players()
                self.poll_sinks()
                if len(self.policy.events) != seen_events:
                    seen_events = len(self.policy.events)
        finally:
            self.ipc.close()

    def shutdown(self, *_args) -> None:
        self.stop.set()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="bigos-mediad")
    parser.add_argument("--socket", default=DEFAULT_SOCKET)
    parser.add_argument("--lock-marker", default=LOCK_MARKER)
    ns = parser.parse_args(argv)
    daemon = MediadDaemon(ns.socket, ns.lock_marker)
    signal.signal(signal.SIGTERM, daemon.shutdown)
    signal.signal(signal.SIGINT, daemon.shutdown)
    daemon.serve()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
