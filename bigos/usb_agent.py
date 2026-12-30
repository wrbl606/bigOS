# SPDX-License-Identifier: GPL-3.0-or-later
"""User-session USB mode prompt using desktop notifications.

``bigos-usbd`` stays the only component that switches gadget profiles.  This
small shell-user service watches the daemon's connection state and, when a
USB host (not just a charger) appears, sends an MTP-style notification with
actions for the allowlisted profiles.  The chosen action is sent back to
``bigos-usbd`` through its Unix socket.

It deliberately uses the standard ``org.freedesktop.Notifications`` interface
(including ``ActionInvoked``) rather than a private Denial modal API: the
shipped Denial notification server supports action buttons, and this works
without patching the preinstalled shell.  Locked sessions are not prompted
and cannot apply a profile choice until they unlock.
"""
from __future__ import annotations

import argparse
import logging
import os
import signal
import threading
import time
from pathlib import Path

from . import session_lock, usbmode

log = logging.getLogger("bigos-usb-agent")

NOTIFY_NAME = "org.freedesktop.Notifications"
NOTIFY_PATH = "/org/freedesktop/Notifications"
NOTIFY_IFACE = "org.freedesktop.Notifications"

ACTIONS = (
    ("default", "File transfer + network"),
    ("mtp", "File transfer only"),
    ("rescue", "Network + serial only"),
    ("keep", "Keep current"),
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


class GioNotifier:
    """Standard org.freedesktop.Notifications client with action signals."""

    def __init__(self, bus_address: str | None = None):
        if not HAVE_GIO:
            raise RuntimeError("PyGObject (Gio/GLib) is required for notifications")
        address = bus_address or os.environ.get("DBUS_SESSION_BUS_ADDRESS")
        if not address:
            runtime = os.environ.get(
                "XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"
            )
            address = f"unix:path={runtime}/bus"
        flags = (
            Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
            | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION
        )
        self.connection = Gio.DBusConnection.new_for_address_sync(
            address, flags, None, None,
        )
        self._lock = threading.Lock()
        self._action_cb = None
        self._closed_cb = None
        self._action_sub = self.connection.signal_subscribe(
            None, NOTIFY_IFACE, "ActionInvoked", NOTIFY_PATH, None,
            Gio.DBusSignalFlags.NONE, self._on_action_signal,
        )
        self._closed_sub = self.connection.signal_subscribe(
            None, NOTIFY_IFACE, "NotificationClosed", NOTIFY_PATH, None,
            Gio.DBusSignalFlags.NONE, self._on_closed_signal,
        )
        self._loop = GLib.MainLoop()
        self._loop_thread = threading.Thread(
            target=self._loop.run, name="bigos-usb-agent-dbus", daemon=True,
        )
        self._loop_thread.start()

    def set_callbacks(self, on_action, on_closed) -> None:
        with self._lock:
            self._action_cb = on_action
            self._closed_cb = on_closed

    def _on_action_signal(self, _conn, _sender, _path, _iface, _signal, params) -> None:
        try:
            notification_id, action = params.unpack()
        except Exception:
            return
        with self._lock:
            callback = self._action_cb
        if callback is not None:
            try:
                callback(int(notification_id), str(action))
            except Exception as exc:  # noqa: BLE001 - never kill the bus thread
                log.warning("notification action callback failed: %s", exc)

    def _on_closed_signal(self, _conn, _sender, _path, _iface, _signal, params) -> None:
        try:
            notification_id, reason = params.unpack()
        except Exception:
            return
        with self._lock:
            callback = self._closed_cb
        if callback is not None:
            try:
                callback(int(notification_id), int(reason))
            except Exception as exc:  # noqa: BLE001
                log.warning("notification close callback failed: %s", exc)

    def notify(self, summary: str, body: str, actions: list[tuple[str, str]] | tuple[tuple[str, str], ...],
               *, app_name: str = "bigOS USB",
               app_icon: str = "drive-removable-media",
               expire_timeout: int = 30000) -> int:
        flat: list[str] = []
        for key, label in actions:
            flat.extend((key, label))
        hints = {
            "urgency": GLib.Variant("y", 1),
            "category": GLib.Variant("s", "device"),
        }
        params = GLib.Variant(
            "(susssasa{sv}i)",
            (app_name, 0, app_icon, summary, body, flat, hints, int(expire_timeout)),
        )
        reply = self.connection.call_sync(
            NOTIFY_NAME, NOTIFY_PATH, NOTIFY_IFACE, "Notify", params,
            GLib.VariantType.new("(u)"), Gio.DBusCallFlags.NONE, 3000, None,
        )
        return int(reply.unpack()[0])

    def close(self, notification_id: int) -> None:
        try:
            self.connection.call_sync(
                NOTIFY_NAME, NOTIFY_PATH, NOTIFY_IFACE, "CloseNotification",
                GLib.Variant("(u)", (int(notification_id),)), None,
                Gio.DBusCallFlags.NONE, 1000, None,
            )
        except Exception:
            pass

    def shutdown(self) -> None:
        try:
            self.connection.signal_unsubscribe(self._action_sub)
            self.connection.signal_unsubscribe(self._closed_sub)
        except Exception:
            pass
        try:
            self._loop.quit()
            self.connection.close_sync(None)
        except Exception:
            pass
        self._loop_thread.join(timeout=1.0)


def socket_status(socket_path: str | Path) -> dict:
    response = usbmode._socket_request(socket_path, {"op": "get"})
    if not response.get("ok", False):
        raise usbmode.UsbModeError(response.get("error", "USB mode daemon error"))
    return response


def socket_set_profile(socket_path: str | Path, profile: str) -> bool:
    response = usbmode._socket_request(socket_path, {"op": "set", "profile": profile})
    if not response.get("ok", False):
        log.warning("USB profile %s rejected: %s", profile, response.get("error"))
        return False
    return True


def session_locked(runtime_dir: str | Path | None = None) -> bool:
    """True when the shell session is locked (fail closed on unknown state)."""
    runtime = runtime_dir if runtime_dir is not None else (
        os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    )
    return session_lock.session_locked(uid=os.getuid(), runtime_dir=runtime)


class UsbAgent:
    """State machine that prompts once per physical host connection."""

    def __init__(
        self,
        notifier,
        *,
        socket_path: str | Path = usbmode.SOCKET_PATH,
        status_fn=None,
        set_profile_fn=None,
        is_locked=None,
        clock=time.monotonic,
        poll_interval: float = 2.0,
        suppress_seconds: float = 15.0,
        expire_timeout: int = 30000,
    ):
        self.notifier = notifier
        self.socket_path = Path(socket_path)
        self._status_fn = status_fn or (lambda: socket_status(self.socket_path))
        self._set_profile_fn = set_profile_fn or (
            lambda profile: socket_set_profile(self.socket_path, profile)
        )
        self._is_locked = is_locked or session_locked
        self._clock = clock
        self.poll_interval = poll_interval
        self.suppress_seconds = suppress_seconds
        self.expire_timeout = expire_timeout
        self._lock = threading.RLock()
        self._was_host = False
        self._pending = False
        self._prompted_for_attach = False
        self._active_id: int | None = None
        self._suppress_until = 0.0
        if hasattr(notifier, "set_callbacks"):
            notifier.set_callbacks(self.handle_action, self.handle_closed)

    def _close_active(self) -> None:
        with self._lock:
            nid = self._active_id
            self._active_id = None
        if nid is not None:
            try:
                self.notifier.close(nid)
            except Exception:
                pass

    def poll_once(self) -> bool:
        """Poll connection state once. Returns True if a notification was sent."""
        try:
            status = self._status_fn()
        except Exception as exc:  # noqa: BLE001
            log.debug("cannot read USB mode status: %s", exc)
            return False
        if not isinstance(status, dict) or not status.get("ok", True):
            return False
        connection = status.get("connection") or {}
        host = bool(connection.get("host"))
        now = self._clock()
        close_nid: int | None = None
        should_notify = False
        with self._lock:
            if host and not self._was_host:
                self._pending = True
                self._prompted_for_attach = False
            elif not host:
                if self._was_host or self._pending:
                    self._pending = False
                    self._prompted_for_attach = False
                    close_nid = self._active_id
                    self._active_id = None
                self._was_host = False
                if close_nid is not None:
                    try:
                        self.notifier.close(close_nid)
                    except Exception:
                        pass
                return False
            self._was_host = host
            if (self._pending and not self._prompted_for_attach
                    and now >= self._suppress_until
                    and not self._is_locked()):
                # Reserve the prompt before the blocking D-Bus call.
                self._prompted_for_attach = True
                should_notify = True
        if not should_notify:
            return False
        try:
            nid = self.notifier.notify(
                "USB connected",
                "Choose how this phone connects to the computer.",
                list(ACTIONS),
                expire_timeout=self.expire_timeout,
            )
        except Exception as exc:  # noqa: BLE001
            log.debug("USB notification failed: %s", exc)
            with self._lock:
                self._prompted_for_attach = False
                self._suppress_until = now + 5.0
            return False
        with self._lock:
            self._active_id = int(nid)
        log.info("USB mode prompt sent as notification %d", int(nid))
        return True

    def handle_action(self, notification_id: int, action: str) -> bool:
        close_nid: int | None = None
        locked = False
        with self._lock:
            if self._active_id is None or int(notification_id) != self._active_id:
                return False
            self._active_id = None
            close_nid = int(notification_id)
            if action not in usbmode.PROFILES:
                if action != "keep":
                    log.debug("ignoring unknown USB notification action %r", action)
                return self._close_after_action(close_nid)
            if self._is_locked():
                locked = True
                # Keep the attach pending so the prompt can return after
                # unlocking if the notification is still around.
                self._prompted_for_attach = False
            else:
                self._suppress_until = self._clock() + self.suppress_seconds
                self._prompted_for_attach = True
        if locked:
            log.info("ignoring USB mode action while screen is locked")
            self._close_after_action(close_nid)
            return False
        try:
            ok = bool(self._set_profile_fn(action))
        except Exception as exc:  # noqa: BLE001
            log.warning("USB profile action %s failed: %s", action, exc)
            self._close_after_action(close_nid)
            return False
        if not ok:
            log.warning("USB profile action %s was rejected", action)
        self._close_after_action(close_nid)
        return ok

    def _close_after_action(self, notification_id: int | None) -> bool:
        if notification_id is not None:
            try:
                self.notifier.close(notification_id)
            except Exception:
                pass
        return False

    def handle_closed(self, notification_id: int, _reason: int = 0) -> None:
        with self._lock:
            if self._active_id == int(notification_id):
                self._active_id = None
                if self._pending:
                    # Timeout/dismiss must not re-open the same notification.
                    self._prompted_for_attach = True

    def run(self, stop_event: threading.Event) -> None:
        while not stop_event.is_set():
            self.poll_once()
            stop_event.wait(self.poll_interval)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="bigos-usb-agent",
        description="Prompt for a USB mode with a notification when a host connects",
    )
    parser.add_argument("--socket", default=usbmode.SOCKET_PATH,
                        help=f"bigos-usbd control socket (default {usbmode.SOCKET_PATH})")
    parser.add_argument("--poll-interval", type=float, default=2.0)
    parser.add_argument("--suppress-seconds", type=float, default=15.0)
    parser.add_argument("--expire-timeout", type=int, default=30000)
    parser.add_argument("--log-level", default="INFO")
    ns = parser.parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, ns.log_level.upper(), logging.INFO),
        format="bigos-usb-agent: %(levelname)s %(message)s",
    )
    try:
        notifier = GioNotifier()
    except Exception as exc:  # noqa: BLE001
        log.error("cannot connect to the session notification bus: %s", exc)
        return 1
    agent = UsbAgent(
        notifier, socket_path=ns.socket,
        poll_interval=ns.poll_interval,
        suppress_seconds=ns.suppress_seconds,
        expire_timeout=ns.expire_timeout,
    )
    stop = threading.Event()

    def _stop_handler(_signum, _frame):
        stop.set()

    signal.signal(signal.SIGTERM, _stop_handler)
    signal.signal(signal.SIGINT, _stop_handler)
    try:
        agent.run(stop)
    finally:
        notifier.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
