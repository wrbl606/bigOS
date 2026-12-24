# SPDX-License-Identifier: GPL-3.0-or-later
"""Portal helpers: default-deny document exports and live revocation.

File access is granted only as one-shot FileChooser or AddFull directory
exports through xdg-document-portal (never raw :rw bind mounts). Settings and
document UIs call org.freedesktop.portal.Documents.RevokePermissions directly
so revocation takes effect immediately for an active app.
"""
from __future__ import annotations

import subprocess

DOCUMENTS_BUS = "org.freedesktop.portal.Desktop"
DOCUMENTS_PATH = "/org/freedesktop/portal/desktop"
DOCUMENTS_IFACE = "org.freedesktop.portal.Documents"
PERM_READ = "read"
PERM_WRITE = "write"
PERM_DEFAULT = "read,write"
ALLOWED_PERMISSIONS = {"read", "write", "delete", "trash", "grant-permissions"}


class PortalError(RuntimeError):
    pass


def revoke_call_spec(doc_id: bytes, permissions: str = PERM_DEFAULT) -> dict:
    """Typed call description for Documents.RevokePermissions(ay, s)."""
    if not isinstance(doc_id, (bytes, bytearray)) or len(doc_id) == 0:
        raise ValueError("document id must be a non-empty byte array")
    parts = [p for p in permissions.replace("+", ",").split(",") if p]
    if not parts or not set(parts).issubset(ALLOWED_PERMISSIONS):
        raise ValueError(f"invalid document permissions {permissions!r}")
    return {
        "bus_name": DOCUMENTS_BUS,
        "object_path": DOCUMENTS_PATH,
        "interface": DOCUMENTS_IFACE,
        "method": "RevokePermissions",
        "signature": "(ays)",
        "args": [bytes(doc_id), ",".join(parts)],
    }


def _gdbus_argv(doc_id: bytes, permissions: str, bus_address: str | None) -> list[str]:
    ay = "[" + ", ".join(f"0x{b:02x}" for b in doc_id) + "]"
    argv = ["gdbus", "call"]
    argv += (["--address", bus_address] if bus_address else ["--session"])
    argv += [
        "--dest", DOCUMENTS_BUS, "--object-path", DOCUMENTS_PATH,
        "--method", f"{DOCUMENTS_IFACE}.RevokePermissions", ay, permissions,
    ]
    return argv


def revoke_permissions(doc_id: bytes, permissions: str = PERM_DEFAULT,
                       bus_address: str | None = None) -> None:
    """Call Documents.RevokePermissions on the session bus right now."""
    spec = revoke_call_spec(doc_id, permissions)
    perms = spec["args"][1]
    try:
        import gi  # type: ignore
        gi.require_version("Gio", "2.0")
        from gi.repository import Gio, GLib  # type: ignore
    except ImportError:
        gi = None
    if gi is not None:
        try:
            flags = (Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT |
                     Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION)
            connection = (Gio.DBusConnection.new_for_address_sync(bus_address, flags, None, None)
                          if bus_address else Gio.bus_get_sync(Gio.BusType.SESSION, None))
            connection.call_sync(DOCUMENTS_BUS, DOCUMENTS_PATH, DOCUMENTS_IFACE,
                                 "RevokePermissions",
                                 GLib.Variant("(ays)", (bytes(doc_id), perms)),
                                 None, Gio.DBusCallFlags.NONE, 5000, None)
            return
        except Exception as exc:  # noqa: BLE001 - propagate as typed portal error
            raise PortalError(f"Documents.RevokePermissions failed: {exc}") from exc
    res = subprocess.run(_gdbus_argv(bytes(doc_id), perms, bus_address),
                         capture_output=True, text=True, timeout=10)
    if res.returncode != 0:
        raise PortalError(f"RevokePermissions failed ({bytes(doc_id).hex()}): {res.stderr.strip()}")


def render_portals_conf(backend: str = "gtk") -> str:
    """portal configuration: only the reviewed backends for bigOS."""
    return "\n".join([
        "[preferred]",
        f"default={backend}",
        "org.freedesktop.impl.portal.FileChooser=gtk",
        "org.freedesktop.impl.portal.Document=gtk",
        "org.freedesktop.impl.portal.Access=gtk",
        "org.freedesktop.impl.portal.ScreenCast=none",
        "org.freedesktop.impl.portal.RemoteDesktop=none",
        "org.freedesktop.impl.portal.InputCapture=none",
        "",
    ])
