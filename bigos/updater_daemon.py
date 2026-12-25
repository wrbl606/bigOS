# SPDX-License-Identifier: GPL-3.0-or-later
"""bigos-updated: root update daemon over a peer-credential-checked Unix socket.

The UI (sandboxed Flutter app with updates.control) and the shell connect to
/run/bigos-updates/updates.sock with newline-framed JSON.  The socket mode is
not the authorization boundary: every connection is authenticated by
SO_PEERCRED and resolved through /etc/bigos/apps.toml + the installed signed
manifest's updates.control capability.  Only root, the shell user and that
explicit capability may use it.
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import struct
import sys
import threading
from pathlib import Path
from typing import Callable

from . import updater

MAX_REQUEST_BYTES = 64 * 1024
MAX_CONNECTIONS = 16


class UpdaterDaemon:
    def __init__(self, socket_path: str = updater.DEFAULT_SOCKET,
                 engine: updater.UpdateEngine | None = None,
                 root: str | os.PathLike[str] = "/",
                 authorize: Callable[[int, str | os.PathLike[str]], dict | None] = updater.authorize_peer) -> None:
        self.socket_path = Path(socket_path)
        self.root = root
        self.config = updater.load_update_config(root)
        self.engine = engine or updater.UpdateEngine(self.config)
        self.authorize = authorize
        self.stop = threading.Event()
        self.sock: socket.socket | None = None
        self._threads: set[threading.Thread] = set()
        self._threads_lock = threading.Lock()

    def bind(self) -> None:
        parent = self.socket_path.parent
        parent.mkdir(parents=True, exist_ok=True, mode=0o755)
        try:
            os.chmod(parent, 0o755)
        except OSError:
            pass
        try:
            self.socket_path.unlink()
        except FileNotFoundError:
            pass
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM | socket.SOCK_CLOEXEC)
        old = os.umask(0o000)
        try:
            s.bind(str(self.socket_path))
            # Any local UID may attempt connect so the root daemon can answer
            # with SO_PEERCRED authorization; unauthorized peers are rejected
            # immediately after accept and never reach the engine.
            os.chmod(self.socket_path, 0o666)
            s.listen(16)
            s.settimeout(0.5)
        finally:
            os.umask(old)
        self.sock = s

    @staticmethod
    def _send(conn: socket.socket, obj: dict) -> bool:
        try:
            conn.sendall((json.dumps(obj, separators=(",", ":")) + "\n").encode("utf-8"))
            return True
        except OSError:
            return False

    def handle_conn(self, conn: socket.socket, uid: int) -> None:
        with conn:
            auth = self.authorize(uid, self.root)
            if auth is None:
                self._send(conn, updater._response(False, error="denied"))
                return
            buf = bytearray()
            while not self.stop.is_set():
                try:
                    chunk = conn.recv(4096)
                except OSError:
                    return
                if not chunk:
                    return
                buf.extend(chunk)
                if len(buf) > MAX_REQUEST_BYTES and b"\n" not in buf:
                    self._send(conn, updater._response(False, error="request-too-large"))
                    return
                while b"\n" in buf:
                    raw, _, rest = bytes(buf).partition(b"\n")
                    buf = bytearray(rest)
                    if len(raw) > MAX_REQUEST_BYTES:
                        self._send(conn, updater._response(False, error="request-too-large"))
                        return
                    try:
                        request = json.loads(raw.decode("utf-8"))
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        self._send(conn, updater._response(False, error="bad-json"))
                        continue
                    response = updater.dispatch_request(request, self.engine, auth)
                    if not self._send(conn, response):
                        return

    def _serve_conn(self, conn: socket.socket, uid: int) -> None:
        try:
            self.handle_conn(conn, uid)
        except Exception as exc:  # noqa: BLE001
            print(f"bigos-updated: connection error: {exc}", file=sys.stderr, flush=True)
            try:
                conn.close()
            except OSError:
                pass
        finally:
            with self._threads_lock:
                self._threads.discard(threading.current_thread())

    def serve(self) -> None:
        self.bind()
        sock = self.sock
        assert sock is not None
        try:
            while not self.stop.is_set():
                try:
                    conn, _ = sock.accept()
                except socket.timeout:
                    continue
                except OSError:
                    if self.stop.is_set():
                        break
                    continue
                try:
                    creds = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
                    _pid, uid, _gid = struct.unpack("3i", creds)
                except OSError:
                    conn.close()
                    continue
                with self._threads_lock:
                    active = {t for t in self._threads if t.is_alive()}
                    self._threads = active
                    if len(active) >= MAX_CONNECTIONS:
                        self._send(conn, updater._response(False, error="busy"))
                        conn.close()
                        continue
                    t = threading.Thread(target=self._serve_conn, args=(conn, uid), daemon=True)
                    self._threads.add(t)
                    t.start()
        finally:
            self.close()

    def close(self) -> None:
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None
        try:
            self.socket_path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass

    def shutdown(self, *_args) -> None:
        self.stop.set()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="bigos-updated")
    parser.add_argument("--socket", default=os.environ.get("BIGOS_UPDATER_SOCKET", updater.DEFAULT_SOCKET))
    parser.add_argument("--root", default="/")
    ns = parser.parse_args(argv)
    daemon = UpdaterDaemon(ns.socket, root=ns.root)
    signal.signal(signal.SIGTERM, daemon.shutdown)
    signal.signal(signal.SIGINT, daemon.shutdown)
    daemon.serve()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
