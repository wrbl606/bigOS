#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless media worker entrypoint (sandboxed, own app UID, no GPU/Wayland)."""
import os
import signal
import socket
import sys

sys.path.insert(0, "/usr/local/lib")
from bigos import worker  # noqa: E402


def main() -> int:
    socket_path = os.environ.get("BIGOS_WORKER_SOCKET", "/run/bigos/app/media.sock")
    ipc = worker.WorkerIPC(socket_path)
    ipc.bind()
    stop = {"flag": False}

    def shutdown(*_):
        stop["flag"] = True
        if ipc.server is not None:
            try:
                ipc.server.close()
            except OSError:
                pass

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    assert ipc.server is not None
    ipc.server.settimeout(0.5)
    while not stop["flag"]:
        try:
            conn, _ = ipc.server.accept()
        except socket.timeout:
            continue
        except OSError:
            break
        ipc.handle_conn(conn)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
