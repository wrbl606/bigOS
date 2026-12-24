# SPDX-License-Identifier: LGPL-2.1-or-later
"""Peer credential + per-app capability authorization for ztos-iald.

Only ztos-iald touches hardware.  Every D-Bus property read and method call is
checked against the kernel-reported sender identity (org.freedesktop.DBus
GetConnectionUnixUser/GetConnectionUnixProcessID -> /proc/<pid>/cgroup), plus
the app's root-owned manifest capabilities.  Untrusted app UIDs are denied by
default.
"""
from __future__ import annotations

import json
import os
import pathlib
import tomllib

DEFAULT_SHELL_UID = 1000
APP_UID_BASE = 20000


class PeerPolicy:
    def __init__(self, accounts: str | None = None, apps_registry: str | None = None,
                 apps_root: str | None = None, user_conf: str | None = None,
                 require_cgroup: bool = True, extra_trusted_uids: set[int] | None = None):
        self.accounts_path = pathlib.Path(accounts or os.environ.get("BIGOS_ACCOUNTS", "/etc/bigos/accounts.toml"))
        self.apps_registry = pathlib.Path(apps_registry or os.environ.get("BIGOS_APPS_REGISTRY", "/etc/bigos/apps.toml"))
        self.apps_root = pathlib.Path(apps_root or os.environ.get("BIGOS_APPS_ROOT", "/usr/lib/bigos/apps"))
        self.user_conf = pathlib.Path(user_conf or os.environ.get("ZTOS_USER_CONF", "/etc/ztos/user.conf"))
        self.require_cgroup = require_cgroup
        self.extra_trusted = set(extra_trusted_uids or set())
        env_trusted = os.environ.get("BIGOS_TRUSTED_UIDS", "")
        for item in env_trusted.split(","):
            if item.strip().isdigit():
                self.extra_trusted.add(int(item.strip()))

    # ---- identity tables --------------------------------------------------
    def shell_uid(self) -> int:
        try:
            with open(self.accounts_path, "rb") as stream:
                return int(tomllib.load(stream)["shell"]["uid"])
        except Exception:
            try:
                for line in self.user_conf.read_text().splitlines():
                    if line.startswith("ZTOS_UID="):
                        return int(line.split("=", 1)[1].strip())
            except Exception:
                pass
        return DEFAULT_SHELL_UID

    def apps(self) -> dict[int, str]:
        try:
            with open(self.apps_registry, "rb") as stream:
                data = tomllib.load(stream)
        except Exception:
            return {}
        result: dict[int, str] = {}
        for app_id, uid in (data.get("ids") or {}).items():
            try:
                result[int(uid)] = str(app_id)
            except (TypeError, ValueError):
                continue
        return result

    def capabilities(self, app_id: str) -> list[str]:
        path = self.apps_root / app_id / "manifest.json"
        try:
            data = json.loads(path.read_text())
        except Exception:
            return []
        caps = data.get("capabilities", [])
        return [c for c in caps if isinstance(c, str)]

    # ---- authorization ----------------------------------------------------
    def cgroup_ok(self, cgroup: str | None) -> bool:
        if not self.require_cgroup:
            return True
        if not cgroup:
            return False
        return "bigos-app" in cgroup

    def authorize(self, uid: int, interface: str, member: str, *, is_property: bool,
                  cgroup: str | None = None) -> bool:
        if uid == 0 or uid in self.extra_trusted:
            return True
        if uid == self.shell_uid():
            return True
        if uid < APP_UID_BASE:
            return False
        app_id = self.apps().get(uid)
        if not app_id:
            return False
        if not self.cgroup_ok(cgroup):
            return False
        caps = set(self.capabilities(app_id))
        read_cap = f"ial.{interface}.read"
        write_cap = f"ial.{interface}.write"
        if is_property:
            return read_cap in caps or write_cap in caps
        # Methods change hardware state; require the explicit write capability.
        return write_cap in caps

    def authorize_sender(self, connection, sender: str | None, interface: str, member: str,
                         *, is_property: bool) -> bool:
        if not sender:
            return False
        try:
            import gi
            gi.require_version("Gio", "2.0")
            from gi.repository import Gio, GLib
        except Exception:
            return False
        try:
            uid_reply = connection.call_sync(
                "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                "GetConnectionUnixUser", GLib.Variant("(s)", (sender,)), None,
                Gio.DBusCallFlags.NONE, 2000, None)
            uid = int(uid_reply.unpack()[0])
        except Exception:
            return False
        # Root/shell/trusted need no cgroup lookup.
        if uid == 0 or uid == self.shell_uid() or uid in self.extra_trusted:
            return True
        if uid < APP_UID_BASE or uid not in self.apps():
            return False
        cgroup = None
        try:
            pid_reply = connection.call_sync(
                "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                "GetConnectionUnixProcessID", GLib.Variant("(s)", (sender,)), None,
                Gio.DBusCallFlags.NONE, 2000, None)
            pid = int(pid_reply.unpack()[0])
            cgroup = pathlib.Path(f"/proc/{pid}/cgroup").read_text()
        except Exception:
            cgroup = None
        return self.authorize(uid, interface, member, is_property=is_property, cgroup=cgroup)
