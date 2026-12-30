# SPDX-License-Identifier: GPL-3.0-or-later
"""Per-app filtered session-bus proxy service for sandboxed apps.

The session bus rejects connections from app UIDs and /run/user/<shell> is
0700, so xdg-dbus-proxy cannot run in the application service (which runs as
the app UID). This systemd template instead runs as the shell user, creates a
manifest-filtered proxy socket in its private runtime directory, and signals
READY once the socket exists so the app service can bind-mount it before exec.
"""
from __future__ import annotations

import os
import signal
import socket
import stat
import subprocess
import sys
import time
from pathlib import Path

from . import accounts, manifest as manifest_mod, paths, sandbox

APP_BUNDLES = paths.APP_BUNDLES


def runtime_dir(app_id: str) -> Path:
    return Path(f"/run/bigos-proxy-{app_id}")


def notify_systemd(message: str) -> None:
    address = os.environ.get("NOTIFY_SOCKET")
    if not address:
        return
    if address.startswith("@"):
        address = "\0" + address[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.sendto(message.encode(), address)
    except OSError:
        pass


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 1 or not manifest_mod.APP_ID_RE.fullmatch(args[0]):
        print("usage: bigos-dbus-proxy APP_ID", file=sys.stderr)
        return 2
    app_id = args[0]
    bundle = Path(APP_BUNDLES) / app_id
    manifest_path = bundle / "manifest.json"
    bus_socket = Path(f"/run/user/{accounts.shell_uid()}/bus")
    proxy_dir = runtime_dir(app_id)
    proxy_socket = proxy_dir / "session.sock"
    try:
        man = manifest_mod.load_manifest(manifest_path, bundle_dir=bundle)
    except (OSError, manifest_mod.ManifestError) as exc:
        print(f"bigos-dbus-proxy: {exc}", file=sys.stderr)
        return 1
    if not (man.dbus_session_talk or man.own_names):
        print(f"bigos-dbus-proxy: {app_id} has no session-bus capability", file=sys.stderr)
        return 1
    proxy_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        proxy_socket.unlink()
    except FileNotFoundError:
        pass
    # Wait for the shell user's session bus during session startup.
    deadline = time.monotonic() + 30.0
    while not bus_socket.exists():
        if time.monotonic() >= deadline:
            print(f"bigos-dbus-proxy: {bus_socket} is not available", file=sys.stderr)
            return 1
        time.sleep(0.1)
    proxy_argv = sandbox.session_bus_proxy_argv(man, proxy_socket, bus_socket)
    proc: subprocess.Popen | None = None
    stopping = False

    def stop(_signum, _frame):
        nonlocal stopping
        stopping = True
        if proc is not None and proc.poll() is None:
            proc.terminate()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        proc = subprocess.Popen(proxy_argv)
    except OSError as exc:
        print(f"bigos-dbus-proxy: cannot start xdg-dbus-proxy: {exc}", file=sys.stderr)
        return 1
    if stopping:
        proc.terminate()
    deadline = time.monotonic() + 5.0
    while True:
        if proc.poll() is not None:
            return proc.returncode or 1
        try:
            if stat.S_ISSOCK(proxy_socket.stat().st_mode):
                break
        except OSError:
            pass
        if time.monotonic() >= deadline:
            print("bigos-dbus-proxy: filtered socket was not created", file=sys.stderr)
            proc.terminate()
            proc.wait(timeout=2)
            return 1
        time.sleep(0.02)
    # xdg-dbus-proxy creates the socket before serving; make it reachable
    # through the bind mount regardless of the service umask.
    try:
        os.chmod(proxy_socket, 0o777)
    except OSError:
        pass
    notify_systemd("READY=1")
    while proc.poll() is None:
        try:
            proc.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            continue
    if stopping:
        return 0
    return proc.returncode or 0


if __name__ == "__main__":
    raise SystemExit(main())
