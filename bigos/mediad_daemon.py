# SPDX-License-Identifier: GPL-3.0-or-later
"""bigos-mediad daemon: trusted MPRIS broker over a host-only socket.

Runs as the shell user (UID 1000) in a user service.  It never accepts raw
artwork paths from widgets, blocks Raise/OpenUri while locked, and pauses on
Bluetooth/default-sink loss.  Player state and BlueZ state are read over the
session/system D-Bus and PipeWire changes arrive through one persistent
`pactl subscribe` watcher; the steady-state loop spawns no subprocesses.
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

from .avrcp import AvrcpBridge
from .media_keys import (
    BIXBY_LAUNCH,
    BIXBY_PLAYPAUSE,
    BIXBY_RAISE,
    VolumeKeyWatcher,
    adjust_default_sink,
    bixby_action,
    launch_music_app,
)
from .mediad import (
    DEFAULT_SOCKET, MediadIPC, MediaPolicy, avrcp_metadata_fields,
    validate_player_name,
)

try:
    import gi
    gi.require_version("Gio", "2.0")
    gi.require_version("GLib", "2.0")
    from gi.repository import Gio, GLib
    HAVE_GIO = True
except Exception:  # pragma: no cover - minimal hosts without PyGObject
    Gio = None
    GLib = None
    HAVE_GIO = False

LOCK_MARKER = os.path.join(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"), "bigos-locked")
MPRIS_PREFIX = "org.mpris.MediaPlayer2."
MPRIS_PATH = "/org/mpris/MediaPlayer2"
MPRIS_PLAYER_IFACE = "org.mpris.MediaPlayer2.Player"
LOGIN1_SERVICE = "org.freedesktop.login1"
LOGIN1_PATH = "/org/freedesktop/login1"
LOGIN1_MANAGER_IFACE = "org.freedesktop.login1.Manager"
LOGIN1_SESSION_IFACE = "org.freedesktop.login1.Session"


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
        self._last_players: list[str] = []
        self._last_sinks = ""
        self._last_bt: bool | None = None
        self._bus = None
        self._sys_bus = None
        self._loop = None
        self._avrcp: AvrcpBridge | None = None
        self._volume_keys: VolumeKeyWatcher | None = None
        self._logind_path: str | None = None
        self._logind_locked: bool | None = None
        self._logind_subscription = 0
        self._logind_retry_at = 0.0
        self._sink_proc: subprocess.Popen | None = None
        self._client_threads: list[threading.Thread] = []
        self._active_pending = False
        self._sink_pending = False

    def refresh_lock(self) -> None:
        locked = self.lock_marker.exists()
        if self._logind_locked is not None:
            locked = locked or self._logind_locked
        if locked != self.policy.state.locked:
            self.policy.set_locked(locked)

    # ---- lock state: logind LockedHint, with the marker as a fallback ------
    def _setup_logind(self) -> None:
        if self._sys_bus is None or not HAVE_GIO or self._logind_path is not None:
            return
        try:
            reply = self._sys_bus.call_sync(
                LOGIN1_SERVICE, LOGIN1_PATH, LOGIN1_MANAGER_IFACE, "ListSessions",
                None, GLib.VariantType.new("(a(susso))"),
                Gio.DBusCallFlags.NONE, 1000, None,
            )
            sessions = reply.unpack()[0]
        except Exception:
            return
        chosen = None
        fallback = None
        for session in sessions if isinstance(sessions, list) else []:
            try:
                _sid, uid, _user, seat, path = session
            except (TypeError, ValueError):
                continue
            if uid != os.getuid():
                continue
            if isinstance(seat, str) and seat:
                chosen = path
                break
            if fallback is None:
                fallback = path
        path = chosen or fallback
        if not isinstance(path, str) or not path:
            return
        self._logind_path = path
        self._logind_subscription = self._sys_bus.signal_subscribe(
            None, "org.freedesktop.DBus.Properties", "PropertiesChanged",
            path, LOGIN1_SESSION_IFACE, Gio.DBusSignalFlags.NONE,
            self._on_logind_properties_changed,
        )
        self._read_logind_locked()

    def _read_logind_locked(self) -> bool | None:
        if self._sys_bus is None or self._logind_path is None:
            return None
        try:
            reply = self._sys_bus.call_sync(
                LOGIN1_SERVICE, self._logind_path, "org.freedesktop.DBus.Properties",
                "Get", GLib.Variant("(ss)", (LOGIN1_SESSION_IFACE, "LockedHint")),
                GLib.VariantType.new("(v)"), Gio.DBusCallFlags.NONE, 1000, None,
            )
        except Exception:
            return None
        value = reply.unpack()[0]
        if isinstance(value, GLib.Variant):
            value = value.unpack()
        self._set_logind_locked(bool(value))
        return bool(value)

    def _set_logind_locked(self, locked: bool) -> None:
        self._logind_locked = bool(locked)
        self.refresh_lock()

    def _on_logind_properties_changed(
        self, _conn, _sender, _path, _iface, _signal, params
    ) -> None:
        try:
            interface, changed, invalidated = params.unpack()
        except Exception:
            return
        if interface != LOGIN1_SESSION_IFACE:
            return
        if isinstance(changed, dict) and "LockedHint" in changed:
            value = changed["LockedHint"]
            if isinstance(value, GLib.Variant):
                value = value.unpack()
            self._set_logind_locked(bool(value))
        elif isinstance(invalidated, list) and "LockedHint" in invalidated:
            self._read_logind_locked()

    def _logind_tick(self) -> bool:
        if self.stop.is_set():
            return False
        if self._logind_path is None:
            now = time.monotonic()
            if now >= self._logind_retry_at:
                self._logind_retry_at = now + 2.0
                self._setup_logind()
        else:
            self._read_logind_locked()
        return True

    # ---- AVRCP: active player exported to BlueZ on the system bus --------
    def _avrcp_properties(self) -> dict:
        if not HAVE_GIO:
            return {}
        state = self.policy.state
        metadata = {
            key: GLib.Variant(signature, value)
            for key, signature, value in avrcp_metadata_fields(state.metadata)
        }
        status = state.playback_status
        if status not in ("Playing", "Paused", "Stopped"):
            status = "Stopped"
        loop = state.loop_status if state.loop_status in ("None", "Track", "Playlist") else "None"
        return {
            "PlaybackStatus": GLib.Variant("s", status),
            "LoopStatus": GLib.Variant("s", loop),
            "Rate": GLib.Variant("d", 1.0),
            "Shuffle": GLib.Variant("b", False),
            "Metadata": GLib.Variant("a{sv}", metadata),
            "Volume": GLib.Variant("d", float(state.volume)),
            "Position": GLib.Variant("x", 0),
            "MinimumRate": GLib.Variant("d", 1.0),
            "MaximumRate": GLib.Variant("d", 1.0),
            "CanGoNext": GLib.Variant("b", True),
            "CanGoPrevious": GLib.Variant("b", True),
            "CanPlay": GLib.Variant("b", True),
            "CanPause": GLib.Variant("b", True),
            "CanSeek": GLib.Variant("b", True),
            "CanControl": GLib.Variant("b", True),
            "Identity": GLib.Variant("s", "bigOS Media"),
        }

    def _call_active(self, method: str, params=None) -> bool:
        player = self.policy.state.active_player
        if not player or self._bus is None:
            return False
        try:
            self._bus.call_sync(
                player, MPRIS_PATH, MPRIS_PLAYER_IFACE, method, params, None,
                Gio.DBusCallFlags.NONE, 1000, None,
            )
            return True
        except Exception:
            return False

    def _avrcp_dispatch(self, method: str, params, event_arg) -> bool:
        try:
            self.policy.dispatch(method, event_arg)
        except PermissionError:
            return False
        return self._call_active(method, params)

    def _avrcp_changed(self, names: list[str]) -> None:
        if self._avrcp is not None:
            self._avrcp.emit_changed(names)

    # ---- MPRIS over the session bus --------------------------------------
    def _list_players(self) -> list[str]:
        try:
            reply = self._bus.call_sync(
                "org.freedesktop.DBus", "/org/freedesktop/DBus",
                "org.freedesktop.DBus", "ListNames", None,
                GLib.VariantType.new("(as)"), Gio.DBusCallFlags.NONE, 1000, None,
            )
        except Exception:
            return self._last_players
        names = reply.unpack()[0]
        return sorted(
            name for name in names
            if name.startswith(MPRIS_PREFIX) and validate_player_name(name)
        )[:16]

    def _refresh_players(self) -> None:
        valid = self._list_players()
        if valid != self._last_players:
            self._last_players = valid
            old_status = self.policy.state.playback_status
            old_metadata = self.policy.state.metadata
            if self.policy.state.active_player not in valid:
                self.policy.set_active_player(valid[0] if valid else None)
            changed = []
            if self.policy.state.playback_status != old_status:
                changed.append("PlaybackStatus")
            if self.policy.state.metadata != old_metadata:
                changed.append("Metadata")
            if changed:
                self._avrcp_changed(changed)
        if self.policy.state.active_player:
            self._refresh_active_player()

    def _refresh_active_player(self) -> None:
        player = self.policy.state.active_player
        if not player or self._bus is None:
            return
        try:
            reply = self._bus.call_sync(
                player, MPRIS_PATH, "org.freedesktop.DBus.Properties", "GetAll",
                GLib.Variant("(s)", (MPRIS_PLAYER_IFACE,)),
                GLib.VariantType.new("(a{sv})"), Gio.DBusCallFlags.NONE, 1000, None,
            )
        except Exception:
            return
        props = reply.unpack()[0]
        if not isinstance(props, dict):
            return
        status = str(props.get("PlaybackStatus", ""))
        metadata = props.get("Metadata")
        if not isinstance(metadata, dict):
            metadata = {}
        old_status = self.policy.state.playback_status
        old_metadata = self.policy.state.metadata
        if (status and status != old_status) or metadata != old_metadata:
            if status:
                self.policy.update_player(status, metadata)
            elif metadata:
                self.policy.state.metadata = dict(metadata)
            changed = []
            if self.policy.state.playback_status != old_status:
                changed.append("PlaybackStatus")
            if self.policy.state.metadata != old_metadata:
                changed.append("Metadata")
            if changed:
                self._avrcp_changed(changed)

    def _schedule_active_refresh(self) -> None:
        if self._active_pending or self._loop is None:
            return
        self._active_pending = True
        GLib.idle_add(self._idle_active_refresh)

    def _idle_active_refresh(self):
        self._active_pending = False
        self._refresh_active_player()
        return False

    def _pause_active(self) -> None:
        self._call_active("Pause")

    def _on_bixby(self) -> None:
        state = self.policy.state
        action = bixby_action(state.active_player, state.playback_status, state.locked)
        if action == BIXBY_PLAYPAUSE:
            try:
                self.policy.dispatch("PlayPause")
            except PermissionError:
                pass
            else:
                if self._call_active("PlayPause"):
                    return
        elif action == BIXBY_RAISE:
            try:
                self.policy.dispatch("Raise")
            except PermissionError:
                pass
            else:
                if self._call_active("Raise"):
                    return
        launch_music_app()

    def _on_name_owner_changed(self, _conn, _sender, _path, _iface, _signal, params) -> None:
        try:
            name = params.unpack()[0]
        except Exception:
            return
        if not isinstance(name, str) or not name.startswith(MPRIS_PREFIX):
            return
        self._refresh_players()

    def _on_properties_changed(self, _conn, _sender, _path, _iface, _signal, params) -> None:
        try:
            interface_name = params.unpack()[0]
        except Exception:
            return
        if interface_name == MPRIS_PLAYER_IFACE:
            self._schedule_active_refresh()

    def _subscribe_bus(self) -> None:
        self._bus.signal_subscribe(
            "org.freedesktop.DBus", "org.freedesktop.DBus", "NameOwnerChanged",
            "/org/freedesktop/DBus", None, Gio.DBusSignalFlags.NONE,
            self._on_name_owner_changed,
        )
        self._bus.signal_subscribe(
            None, "org.freedesktop.DBus.Properties", "PropertiesChanged",
            MPRIS_PATH, None, Gio.DBusSignalFlags.NONE,
            self._on_properties_changed,
        )

    # ---- default sink / Bluetooth (no steady-state subprocess polling) ----
    def _poll_sinks_once(self) -> None:
        default_sink = _run(["wpctl", "get-default"]).strip()
        sinks = _run(["pactl", "list", "short", "sinks"])
        lost = False
        if self._last_sinks and not sinks.strip():
            lost = self.policy.on_sink_lost()
        elif default_sink and self._last_sinks and default_sink != self._last_sinks:
            lost = self.policy.on_sink_lost("default-sink-changed")
        self._last_sinks = default_sink
        if lost:
            self._pause_active()

    def _sink_event(self):
        self._sink_pending = False
        if self.stop.is_set():
            return False
        self._poll_sinks_once()
        return False

    def _start_sink_watcher(self) -> None:
        try:
            self._sink_proc = subprocess.Popen(
                ["pactl", "subscribe"],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                bufsize=1,
            )
        except OSError:
            self._sink_proc = None
            return
        threading.Thread(
            target=self._sink_reader, args=(self._sink_proc,), daemon=True
        ).start()

    def _sink_reader(self, proc: subprocess.Popen) -> None:
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                if self.stop.is_set():
                    break
                if "on sink" in line or "on server" in line:
                    if not self._sink_pending and self._loop is not None:
                        self._sink_pending = True
                        GLib.idle_add(self._sink_event)
        finally:
            if not self.stop.is_set() and self._loop is not None:
                GLib.timeout_add(1000, self._restart_sink_watcher)

    def _restart_sink_watcher(self):
        if not self.stop.is_set():
            self._start_sink_watcher()
        return False

    def _bluez_connected(self) -> bool | None:
        if self._sys_bus is None:
            return None
        try:
            reply = self._sys_bus.call_sync(
                "org.bluez", "/", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects",
                None, GLib.VariantType.new("(a{oa{sa{sv}}})"),
                Gio.DBusCallFlags.NONE, 1000, None,
            )
        except Exception:
            return None
        objects = reply.unpack()[0]
        if not isinstance(objects, dict):
            return None
        for interfaces in objects.values():
            if not isinstance(interfaces, dict):
                continue
            props = interfaces.get("org.bluez.Device1")
            if isinstance(props, dict) and props.get("Connected") is True:
                return True
        return False

    def _bt_tick(self):
        if self.stop.is_set():
            if self._loop is not None:
                self._loop.quit()
            return False
        if self.policy.state.playback_status != "Playing":
            return True
        connected = self._bluez_connected()
        if connected is None:
            return True
        if self._last_bt is not None:
            if self._last_bt and not connected:
                if self.policy.on_bt_disconnect():
                    self._pause_active()
            elif connected and not self._last_bt:
                self.policy.on_bt_connect()
        self._last_bt = connected
        return True

    def _lock_tick(self):
        if self.stop.is_set():
            if self._loop is not None:
                self._loop.quit()
            return False
        self.refresh_lock()
        return True

    # ---- IPC and lifecycle ------------------------------------------------
    def _client_thread(self, conn: socket.socket, uid: int) -> None:
        try:
            self.ipc.handle_client(conn, uid, os.getuid())
        except OSError:
            pass

    def _accept_loop(self) -> None:
        sock = self.ipc.sock
        if sock is None:
            return
        sock.settimeout(0.5)
        while not self.stop.is_set():
            try:
                conn, _ = sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                creds = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
                pid, uid, gid = __import__("struct").unpack("3i", creds)
                thread = threading.Thread(
                    target=self._client_thread, args=(conn, uid), daemon=True
                )
                self._client_threads = [t for t in self._client_threads if t.is_alive()]
                self._client_threads.append(thread)
                thread.start()
            except OSError:
                try:
                    conn.close()
                except OSError:
                    pass

    def _start_volume_keys(self) -> None:
        if self._volume_keys is None:
            self._volume_keys = VolumeKeyWatcher(
                is_locked=lambda: self.policy.state.locked,
                adjust=adjust_default_sink,
                on_bixby=self._on_bixby,
            )
        self._volume_keys.start()

    def serve(self) -> None:
        self.ipc.bind()
        try:
            if not HAVE_GIO:
                self.refresh_lock()
                self._start_volume_keys()
                threading.Thread(target=self._accept_loop, daemon=True).start()
                self._serve_fallback()
                return
            self._loop = GLib.MainLoop()
            self._bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            try:
                self._sys_bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
            except Exception:
                self._sys_bus = None
            if self._sys_bus is not None:
                self._setup_logind()
            self.refresh_lock()
            self._start_volume_keys()
            threading.Thread(target=self._accept_loop, daemon=True).start()
            self._subscribe_bus()
            if self._sys_bus is not None:
                self._avrcp = AvrcpBridge(
                    self._sys_bus, self._avrcp_dispatch, self._avrcp_properties
                )
                self._avrcp.start()
                GLib.timeout_add_seconds(5, self._logind_tick)
            self._refresh_players()
            self._poll_sinks_once()
            self._start_sink_watcher()
            GLib.timeout_add(500, self._lock_tick)
            GLib.timeout_add_seconds(5, self._bt_tick)
            self._loop.run()
        finally:
            self.shutdown()

    def _serve_fallback(self) -> None:
        """Slow fallback for hosts without PyGObject."""
        while not self.stop.is_set():
            self.refresh_lock()
            players = [p for p in _run(["playerctl", "--list-all"]).splitlines() if p.strip()]
            valid = sorted(p for p in players if validate_player_name(p))
            if valid != self._last_players:
                self._last_players = valid
                self.policy.set_active_player(valid[0] if valid else None)
            if self.policy.state.active_player:
                status = _run(["playerctl", "--player", self.policy.state.active_player, "status"])
                if status and status != self.policy.state.playback_status:
                    self.policy.update_player(status)
            self._poll_sinks_once()
            self.stop.wait(2.0)

    def shutdown(self, *_args) -> None:
        self.stop.set()
        if self._loop is not None:
            try:
                self._loop.quit()
            except Exception:
                pass
        if self._volume_keys is not None:
            self._volume_keys.stop()
            self._volume_keys = None
        if self._avrcp is not None:
            self._avrcp.stop()
            self._avrcp = None
        if self._sys_bus is not None and self._logind_subscription:
            try:
                self._sys_bus.signal_unsubscribe(self._logind_subscription)
            except Exception:
                pass
            self._logind_subscription = 0
        if self._sink_proc is not None and self._sink_proc.poll() is None:
            self._sink_proc.terminate()
            try:
                self._sink_proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self._sink_proc.kill()
        self._sink_proc = None
        self.ipc.close()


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
