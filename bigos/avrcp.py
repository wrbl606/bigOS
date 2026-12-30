# SPDX-License-Identifier: GPL-3.0-or-later
"""AVRCP target bridge for the active MPRIS player.

BlueZ exposes remote AVRCP controls by calling the methods and properties of
an MPRIS2 Player object registered with each adapter through
``org.bluez.Media1.RegisterPlayer``.  bigos-mediad exports that object on the
system bus and forwards transport calls to the active session player, keeping
the lock policy in one trusted place instead of running BlueZ's mpris-proxy.
"""
from __future__ import annotations

import sys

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

BLUEZ_SERVICE = "org.bluez"
BLUEZ_MEDIA_IFACE = "org.bluez.Media1"
MPRIS_PLAYER_IFACE = "org.mpris.MediaPlayer2.Player"
AVRCP_OBJECT_PATH = "/org/bigos/mediad/Player"
DBUS_OBJECT_MANAGER = "org.freedesktop.DBus.ObjectManager"
DBUS_PROPERTIES = "org.freedesktop.DBus.Properties"

AVRCP_XML = """<node>
  <interface name="org.mpris.MediaPlayer2.Player">
    <method name="Play"/>
    <method name="Pause"/>
    <method name="PlayPause"/>
    <method name="Stop"/>
    <method name="Next"/>
    <method name="Previous"/>
    <method name="Seek">
      <arg name="Offset" type="x" direction="in"/>
    </method>
    <method name="SetPosition">
      <arg name="TrackId" type="o" direction="in"/>
      <arg name="Position" type="x" direction="in"/>
    </method>
    <property name="PlaybackStatus" type="s" access="read"/>
    <property name="LoopStatus" type="s" access="read"/>
    <property name="Rate" type="d" access="read"/>
    <property name="Shuffle" type="b" access="read"/>
    <property name="Metadata" type="a{sv}" access="read"/>
    <property name="Volume" type="d" access="read"/>
    <property name="Position" type="x" access="read"/>
    <property name="MinimumRate" type="d" access="read"/>
    <property name="MaximumRate" type="d" access="read"/>
    <property name="CanGoNext" type="b" access="read"/>
    <property name="CanGoPrevious" type="b" access="read"/>
    <property name="CanPlay" type="b" access="read"/>
    <property name="CanPause" type="b" access="read"/>
    <property name="CanSeek" type="b" access="read"/>
    <property name="CanControl" type="b" access="read"/>
    <property name="Identity" type="s" access="read"/>
  </interface>
</node>"""


class AvrcpBridge:
    """Export one MPRIS player on the system bus and register it with BlueZ."""

    def __init__(self, bus, dispatch, properties) -> None:
        self._bus = bus
        self._dispatch = dispatch
        self._properties = properties
        self._info = None
        self._started = False
        self._subscriptions: list[int] = []
        self._registered_adapters: set[str] = set()
        self._bluez_owner: str | None = None
        self._retry_id: int | None = None

    def start(self) -> bool:
        if not HAVE_GIO or self._bus is None or self._started:
            return False
        try:
            self._info = Gio.DBusNodeInfo.new_for_xml(AVRCP_XML).interfaces[0]
            self._bus.register_object(
                AVRCP_OBJECT_PATH, self._info, self._on_method_call,
                self._on_get_property, None,
            )
        except Exception as exc:
            print(f"bigos-mediad: avrcp export failed: {exc}", file=sys.stderr, flush=True)
            return False
        self._subscriptions.append(self._bus.signal_subscribe(
            "org.freedesktop.DBus", "org.freedesktop.DBus", "NameOwnerChanged",
            "/org/freedesktop/DBus", BLUEZ_SERVICE, Gio.DBusSignalFlags.NONE,
            self._on_name_owner_changed,
        ))
        self._started = True
        self._lookup_owner_and_register()
        return True

    def stop(self) -> None:
        if not self._started:
            return
        self._started = False
        if self._retry_id is not None:
            try:
                GLib.source_remove(self._retry_id)
            except Exception:
                pass
            self._retry_id = None
        for adapter in list(self._registered_adapters):
            try:
                self._bus.call_sync(
                    BLUEZ_SERVICE, adapter, BLUEZ_MEDIA_IFACE, "UnregisterPlayer",
                    GLib.Variant("(o)", (AVRCP_OBJECT_PATH,)), None,
                    Gio.DBusCallFlags.NONE, 500, None,
                )
            except Exception:
                pass
        self._registered_adapters.clear()
        for subscription in self._subscriptions:
            try:
                self._bus.signal_unsubscribe(subscription)
            except Exception:
                pass
        self._subscriptions.clear()
        try:
            self._bus.unregister_object(AVRCP_OBJECT_PATH)
        except Exception:
            pass
        self._bluez_owner = None

    def emit_changed(self, names: list[str]) -> None:
        if not self._started or not HAVE_GIO:
            return
        props = self._properties()
        changed = {name: props[name] for name in names if name in props}
        if not changed:
            return
        try:
            self._bus.emit_signal(
                None, AVRCP_OBJECT_PATH, DBUS_PROPERTIES, "PropertiesChanged",
                GLib.Variant("(sa{sv}as)", (MPRIS_PLAYER_IFACE, changed, [])),
            )
        except Exception:
            pass

    # ---- BlueZ registration ------------------------------------------------
    def _get_name_owner(self, name: str) -> str | None:
        try:
            reply = self._bus.call_sync(
                "org.freedesktop.DBus", "/org/freedesktop/DBus",
                "org.freedesktop.DBus", "GetNameOwner",
                GLib.Variant("(s)", (name,)), GLib.VariantType.new("(s)"),
                Gio.DBusCallFlags.NONE, 1000, None,
            )
        except Exception:
            return None
        owner = reply.unpack()[0]
        return owner if isinstance(owner, str) and owner else None

    def _lookup_owner_and_register(self) -> None:
        self._bluez_owner = self._get_name_owner(BLUEZ_SERVICE)
        if self._bluez_owner is not None:
            self._register_players()

    def _adapters(self) -> list[str]:
        try:
            reply = self._bus.call_sync(
                BLUEZ_SERVICE, "/", DBUS_OBJECT_MANAGER, "GetManagedObjects",
                None, GLib.VariantType.new("(a{oa{sa{sv}}})"),
                Gio.DBusCallFlags.NONE, 1000, None,
            )
        except Exception:
            return []
        objects = reply.unpack()[0]
        if not isinstance(objects, dict):
            return []
        adapters: list[str] = []
        for path, interfaces in objects.items():
            if not isinstance(interfaces, dict):
                continue
            if "org.bluez.Adapter1" in interfaces:
                adapters.append(str(path))
        return sorted(adapters)

    def _register_players(self) -> None:
        if not self._started or self._bluez_owner is None:
            return
        adapters = self._adapters()
        if not adapters:
            self._schedule_retry()
            return
        try:
            props = self._properties()
        except Exception as exc:
            print(f"bigos-mediad: avrcp properties failed: {exc}", file=sys.stderr, flush=True)
            return
        for adapter in adapters:
            if adapter in self._registered_adapters:
                continue
            try:
                self._bus.call_sync(
                    BLUEZ_SERVICE, adapter, BLUEZ_MEDIA_IFACE, "RegisterPlayer",
                    GLib.Variant("(oa{sv})", (AVRCP_OBJECT_PATH, props)), None,
                    Gio.DBusCallFlags.NONE, 1000, None,
                )
                self._registered_adapters.add(adapter)
            except Exception as exc:
                if "AlreadyExists" in str(exc) or "Already Exists" in str(exc):
                    self._registered_adapters.add(adapter)
                    continue
                print(
                    f"bigos-mediad: avrcp RegisterPlayer {adapter}: {exc}",
                    file=sys.stderr, flush=True,
                )

    def _schedule_retry(self) -> None:
        if self._retry_id is not None or not self._started:
            return
        self._retry_id = GLib.timeout_add_seconds(2, self._retry_register)

    def _retry_register(self) -> bool:
        self._retry_id = None
        if not self._started or self._registered_adapters:
            return False
        if self._bluez_owner is None:
            self._lookup_owner_and_register()
        else:
            self._register_players()
        return not bool(self._registered_adapters) and self._started

    def _on_name_owner_changed(self, _conn, _sender, _path, _iface, _signal, params) -> None:
        try:
            _name, _old, new = params.unpack()
        except Exception:
            return
        self._registered_adapters.clear()
        self._bluez_owner = new if isinstance(new, str) and new else None
        if self._bluez_owner is not None:
            self._register_players()
        else:
            self._schedule_retry()

    # ---- exported MPRIS Player object ------------------------------------
    def _on_get_property(self, _conn, _sender, _path, _iface, name: str):
        props = self._properties()
        if name in props:
            return props[name]
        return GLib.Variant("s", "")

    def _on_method_call(
        self, _conn, sender, _path, _iface, method: str, parameters, invocation
    ) -> None:
        if self._bluez_owner is None or sender != self._bluez_owner:
            invocation.return_dbus_error(
                "org.freedesktop.DBus.Error.AccessDenied", "untrusted caller"
            )
            return
        try:
            args = parameters.unpack() if parameters is not None else ()
        except Exception:
            invocation.return_dbus_error(
                "org.freedesktop.DBus.Error.InvalidArgs", "invalid arguments"
            )
            return
        if not isinstance(args, tuple):
            args = (args,)
        call_args = None
        event_arg = None
        if method in ("Play", "Pause", "PlayPause", "Stop", "Next", "Previous"):
            pass
        elif method == "Seek":
            if len(args) != 1:
                invocation.return_dbus_error(
                    "org.freedesktop.DBus.Error.InvalidArgs", "expected offset"
                )
                return
            offset = int(args[0])
            call_args = GLib.Variant("(x)", (offset,))
            event_arg = offset
        elif method == "SetPosition":
            if len(args) != 2:
                invocation.return_dbus_error(
                    "org.freedesktop.DBus.Error.InvalidArgs", "expected track and position"
                )
                return
            track_id = str(args[0])
            position = int(args[1])
            call_args = GLib.Variant("(ox)", (track_id, position))
            event_arg = (track_id, position)
        else:
            invocation.return_dbus_error(
                "org.freedesktop.DBus.Error.UnknownMethod", "unsupported method"
            )
            return
        try:
            handled = bool(self._dispatch(method, call_args, event_arg))
        except Exception:
            handled = False
        if handled:
            invocation.return_value(GLib.Variant("()", ()))
        else:
            invocation.return_dbus_error(
                "org.mpris.MediaPlayer2.Error.NotSupported", "operation unavailable"
            )
