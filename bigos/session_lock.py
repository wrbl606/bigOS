# SPDX-License-Identifier: GPL-3.0-or-later
"""Session lock queries shared by USB profile policy and the user agent.

Denial publishes the session lock state through logind's ``LockedHint``.  The
legacy ``$XDG_RUNTIME_DIR/bigos-locked`` marker is still honoured as an
additional lock signal.  Both helpers fail closed: if logind cannot be queried
(or the user has no session yet), the session is treated as locked.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path

from . import accounts

log = logging.getLogger("bigos-session-lock")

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


def _logind_sessions(uid: int) -> list[tuple[str, bool]]:
    if not HAVE_GIO:
        raise RuntimeError("PyGObject (Gio/GLib) is unavailable")
    bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
    reply = bus.call_sync(
        "org.freedesktop.login1", "/org/freedesktop/login1",
        "org.freedesktop.login1.Manager", "ListSessions", None,
        GLib.VariantType.new("(a(susso))"), Gio.DBusCallFlags.NONE, 1000, None,
    )
    sessions = reply.unpack()[0] or []
    result: list[tuple[str, bool]] = []
    for _sid, session_uid, _user, _seat, path in sessions:
        if int(session_uid) != int(uid) or not isinstance(path, str) or not path:
            continue
        prop = bus.call_sync(
            "org.freedesktop.login1", path,
            "org.freedesktop.DBus.Properties", "Get",
            GLib.Variant("(ss)", ("org.freedesktop.login1.Session", "LockedHint")),
            GLib.VariantType.new("(v)"), Gio.DBusCallFlags.NONE, 1000, None,
        )
        value = prop.unpack()[0]
        if isinstance(value, GLib.Variant):
            value = value.unpack()
        result.append((path, bool(value)))
    return result


def session_locked(uid: int | None = None,
                   runtime_dir: str | Path | None = None) -> bool:
    """Return True unless the given user has an unlocked logind session.

    Missing logind, an error, no session, or an unreadable state all count as
    locked.  The marker is still honoured when present.
    """
    uid = os.getuid() if uid is None else int(uid)
    runtime = Path(
        runtime_dir
        if runtime_dir is not None
        else os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{uid}")
    )
    try:
        if (runtime / "bigos-locked").exists():
            return True
    except OSError:
        return True
    if not HAVE_GIO:
        return True
    try:
        sessions = _logind_sessions(uid)
    except Exception as exc:  # noqa: BLE001 - fail closed
        log.debug("logind session state unavailable: %s", exc)
        return True
    if not sessions:
        return True
    # Any one unlocked session for this user (there is normally exactly one:
    # the Denial session) is enough.
    return not any(not locked for _path, locked in sessions)


def session_unlocked(uid: int | None = None,
                     runtime_dir: str | Path | None = None) -> bool:
    return not session_locked(uid=uid, runtime_dir=runtime_dir)


def shell_session_unlocked(root: str | Path = "/", uid: int | None = None) -> bool:
    """Policy query for the root USB manager.

    A shell session is usable for locked-sensitive USB functions only after
    first-boot provisioning has completed and logind reports an unlocked
    session for the shell user.
    """
    rootp = Path(root)
    if not (rootp / "var/lib/bigos/provisioned").exists():
        return False
    shell_uid = accounts.shell_uid(rootp) if uid is None else int(uid)
    runtime = rootp / f"run/user/{shell_uid}"
    return session_unlocked(uid=shell_uid, runtime_dir=runtime)
