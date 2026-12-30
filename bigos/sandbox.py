# SPDX-License-Identifier: GPL-3.0-or-later
"""Mandatory application sandbox planner (bubblewrap + seccomp + bus proxies)."""
from __future__ import annotations

import json
import re
import shlex
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from . import accounts, paths, seccomp
from .manifest import Manifest, FORBIDDEN_BUS_NAMES

UPDATES_HOST_DIR = "/run/bigos-updates"
UPDATES_SOCKET = "/run/bigos-updates/updates.sock"
DEVICE_QUIRKS_ENV = "vendor/ztos/graphics-quirks.env"
PROTECTED_ENV = frozenset({
    "PATH", "HOME", "XDG_RUNTIME_DIR", "XDG_CONFIG_HOME", "XDG_CACHE_HOME",
    "XDG_DATA_HOME", "XDG_STATE_HOME", "TMPDIR", "LANG", "BIGOS_APP_ID",
    "BIGOS_SANDBOX", "BIGOS_SECURITY_CONTEXT", "GDK_BACKEND", "NO_AT_BRIDGE",
    "DBUS_SESSION_BUS_ADDRESS", "DBUS_SYSTEM_BUS_ADDRESS", "WAYLAND_DISPLAY",
    "PIPEWIRE_RUNTIME_DIR",
})


@dataclass
class SandboxPlan:
    app_id: str
    app_uid: int
    app_gid: int
    bundle: str
    state: str
    bwrap_argv_template: list[str]
    env: dict[str, str]
    session_proxy_argv: list[str] = field(default_factory=list)
    system_proxy_argv: list[str] = field(default_factory=list)
    seccomp_bytes: bytes = b""
    session_proxy_managed: bool = False
    scope_properties: dict[str, str] = field(default_factory=dict)
    security_context: str = ""
    extra_mounts: list[list[str]] = field(default_factory=list)

    def bwrap_argv(self, seccomp_fd: int = -1) -> list[str]:
        out = []
        for item in self.bwrap_argv_template:
            if item == "{seccomp_fd}":
                out.append(str(seccomp_fd))
            else:
                out.append(item)
        return out

    def to_json(self) -> str:
        data = asdict(self)
        data["seccomp_len"] = len(self.seccomp_bytes)
        data.pop("seccomp_bytes", None)
        data["bwrap_argv"] = self.bwrap_argv(3)
        data["security_context"] = self.security_context
        return json.dumps(data, indent=2, sort_keys=True)


def _proxy_argv(bus_address: str, socket_path: str, talk: tuple[str, ...], own: tuple[str, ...],
                forbidden: set[str] | None = None) -> list[str]:
    forbidden = forbidden if forbidden is not None else FORBIDDEN_BUS_NAMES
    argv = ["xdg-dbus-proxy", bus_address, socket_path, "--filter"]
    for name in talk:
        if name in forbidden:
            raise ValueError(f"refusing to grant forbidden bus name {name}")
        if not name or any(ch.isspace() for ch in name):
            raise ValueError(f"invalid bus name {name!r}")
        argv.append(f"--talk={name}")
    for name in own:
        if "*" in name:
            raise ValueError("wildcard D-Bus ownership is forbidden")
        if name in forbidden:
            raise ValueError(f"refusing to own forbidden bus name {name}")
        argv.append(f"--own={name}")
    return argv


def session_bus_proxy_argv(manifest: Manifest, socket_path: str | Path,
                           bus_socket: str | Path) -> list[str]:
    """Filtered xdg-dbus-proxy argv for a manifest's session-bus policy."""
    return _proxy_argv(f"unix:path={bus_socket}", str(socket_path),
                       manifest.dbus_session_talk, manifest.own_names)


def _device_quirks(root: Path) -> dict[str, str]:
    """Read the device layer's allow-listed graphics environment, if any."""
    path = root / DEVICE_QUIRKS_ENV
    out: dict[str, str] = {}
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return out
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if not re.fullmatch(r"[A-Z][A-Z0-9_]*", key) or key in PROTECTED_ENV:
            continue
        if len(value) > 256 or any(ch in value for ch in "\n\r\0"):
            continue
        out[key] = value
    return out


def plan_sandbox(manifest: Manifest, *, app_uid: int, app_gid: int | None = None,
                 bundle: str | Path | None = None, state: str | Path | None = None,
                 root: str | Path = "/", runtime_dir: str | Path | None = None,
                 app_runtime_dir: str | Path | None = None,
                 wayland_socket: str | Path | None = None,
                 pipewire_socket: str | Path | None = None,
                 bus_proxy_socket: str | Path | None = None,
                 session_proxy_managed: bool = False,
                 shell_uid: int | None = None,
                 bwrap: str = "bwrap") -> SandboxPlan:
    """Build the complete sandbox plan from a verified manifest.

    Nothing from the caller's environment is inherited. No PulseAudio compat
    socket is ever mounted. Only symbolic capability mappings may add D-Bus
    talk/own rules.
    """
    if app_uid == 0 or app_uid < accounts.APP_UID_BASE:
        raise ValueError("sandboxed app must use a dedicated UID >= 20000 (not root/shell)")
    if app_gid is None:
        app_gid = app_uid
    app_id = manifest.app_id
    rootp = Path(root)
    bundle_path = Path(bundle) if bundle is not None else paths.under(root, f"{paths.APP_BUNDLES}/{app_id}")
    state_path = Path(state) if state is not None else accounts.state_dir(app_id, root)
    shell_uid = accounts.shell_uid(root) if shell_uid is None else shell_uid
    runtime = Path(runtime_dir) if runtime_dir is not None else Path(f"/run/user/{shell_uid}")
    private_runtime = (Path(app_runtime_dir) if app_runtime_dir is not None
                       else Path(f"/run/bigos-app-{app_id}"))
    if bus_proxy_socket is None:
        bus_proxy_socket = private_runtime / "xdg-session.sock"
    bus_proxy_socket = Path(bus_proxy_socket)
    if wayland_socket is None:
        wayland_socket = runtime / "wayland-0"
    if pipewire_socket is None:
        pipewire_socket = runtime / "pipewire-0"

    session_talk = manifest.dbus_session_talk
    system_talk = manifest.dbus_system_talk
    own = manifest.own_names

    session_proxy: list[str] = []
    if session_talk or own:
        session_proxy = session_bus_proxy_argv(manifest, bus_proxy_socket, runtime / "bus")
    system_proxy: list[str] = []
    if system_talk:
        system_proxy = _proxy_argv("unix:path=/run/dbus/system_bus_socket",
                                   str(private_runtime / "xdg-system.sock"),
                                   system_talk, ())

    env: dict[str, str] = {
        "PATH": "/usr/bin:/bin",
        "HOME": "/data",
        "XDG_RUNTIME_DIR": "/run/user/0",
        "XDG_CONFIG_HOME": "/data/.config",
        "XDG_CACHE_HOME": "/data/.cache",
        "XDG_DATA_HOME": "/data/.local/share",
        "XDG_STATE_HOME": "/data/.local/state",
        "TMPDIR": "/tmp",
        "LANG": "C.UTF-8",
        "BIGOS_APP_ID": app_id,
        "BIGOS_SANDBOX": "1",
        "BIGOS_SECURITY_CONTEXT": f"bigos-app:{app_id}",
        "GDK_BACKEND": "wayland",
        "NO_AT_BRIDGE": "1",
    }
    # Device layer quirks (e.g. Panfrost/Impeller flags) are data, never
    # hardcoded in bigos-core. Protected keys cannot be overridden.
    for key, value in _device_quirks(rootp).items():
        env.setdefault(key, value)

    argv: list[str] = [
        bwrap,
        "--die-with-parent",
        "--new-session",
        "--unshare-all",
        "--unshare-user",
        "--cap-drop", "ALL",
        "--disable-userns",
        "--clearenv",
        "--uid", "0",
        "--gid", "0",
        "--proc", "/proc",
        "--dev", "/dev",
        "--tmpfs", "/tmp",
        "--tmpfs", "/run",
        "--ro-bind", "/usr", "/usr",
        "--symlink", "usr/bin", "/bin",
        "--symlink", "usr/lib", "/lib",
        "--symlink", "usr/lib", "/lib64",
        "--ro-bind-try", "/etc/ld.so.cache", "/etc/ld.so.cache",
        "--ro-bind-try", "/etc/localtime", "/etc/localtime",
        # GLib/libportal/GApplication read the machine id; without it Android/
        # GNOME libraries abort trying to find a session bus.
        "--ro-bind-try", "/etc/machine-id", "/etc/machine-id",
        "--ro-bind-try", "/etc/passwd", "/etc/passwd",
        "--ro-bind-try", "/etc/group", "/etc/group",
        "--ro-bind-try", "/etc/nsswitch.conf", "/etc/nsswitch.conf",
        "--ro-bind-try", "/etc/ssl", "/etc/ssl",
        "--ro-bind-try", "/etc/ca-certificates", "/etc/ca-certificates",
        "--ro-bind-try", "/etc/fonts", "/etc/fonts",
        "--ro-bind-try", "/etc/gtk-3.0", "/etc/gtk-3.0",
        "--ro-bind", str(bundle_path), "/app",
        "--bind", str(state_path), "/data",
        "--chdir", "/app",
    ]
    if manifest.network:
        argv.append("--share-net")
        argv += [
            "--ro-bind-try", "/etc/resolv.conf", "/etc/resolv.conf",
            "--ro-bind-try", "/etc/hosts", "/etc/hosts",
            "--ro-bind-try", "/etc/nsswitch.conf", "/etc/nsswitch.conf",
        ]
    if manifest.wayland:
        argv += ["--dir", "/run/user/0", "--bind", str(wayland_socket), "/run/user/0/wayland-0"]
        env["WAYLAND_DISPLAY"] = "wayland-0"
        # Flutter/GTK needs the GPU render node and shared memory for its
        # Wayland buffers. Mesa's DRM loader also resolves the device through
        # /sys/dev/char and /sys/devices; without read-only sysfs it falls back
        # to llvmpipe software rendering. Only display.window grants these.
        argv += ["--dev-bind-try", "/dev/dri", "/dev/dri",
                 "--ro-bind", "/sys", "/sys", "--tmpfs", "/dev/shm"]
    for slot in manifest.files:
        # Host-side root-owned import directory; always read-only in the
        # sandbox. bigos-app-files copies or hard-links accepted files there.
        import_dir = paths.under(root, f"{paths.APP_FILES}/{app_id}/{slot.id}")
        if import_dir.is_dir():
            argv += ["--ro-bind", str(import_dir), slot.directory]
        else:
            argv += ["--dir", slot.directory]
    if manifest.updates_control:
        # App-facing updater endpoint. The daemon authenticates peers by UID
        # and installed capability; the mount is only a convenience path.
        argv += ["--bind-try", UPDATES_HOST_DIR, UPDATES_HOST_DIR]
        env["BIGOS_UPDATER_SOCKET"] = UPDATES_SOCKET
    if manifest.pipewire:
        # Only the native PipeWire socket: NEVER the PulseAudio compat socket.
        argv += ["--dir", "/run/pipewire", "--bind", str(pipewire_socket), "/run/pipewire/pipewire-0"]
        env["PIPEWIRE_RUNTIME_DIR"] = "/run/pipewire"
    if session_proxy:
        argv += ["--dir", "/run/bigos", "--bind", str(bus_proxy_socket), "/run/bigos/bus"]
        env["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=/run/bigos/bus"
    if system_proxy:
        argv += ["--dir", "/run/bigos", "--dir", "/run/dbus",
                 "--bind", f"/run/bigos/proxies/{app_id}-system.sock", "/run/dbus/system_bus_socket"]
        env["DBUS_SYSTEM_BUS_ADDRESS"] = "unix:path=/run/dbus/system_bus_socket"
    # Environment is explicit allow-list only.
    for key in sorted(env):
        argv += ["--setenv", key, env[key]]
    # Mandatory seccomp filter is passed as an inherited fd.
    argv += ["--seccomp", "{seccomp_fd}"]
    argv += ["--", f"/app/{manifest.bundle}/{manifest.entrypoint}"]

    filter_bytes = seccomp.build_filter()
    return SandboxPlan(
        app_id=app_id,
        app_uid=app_uid,
        app_gid=app_gid,
        bundle=str(bundle_path),
        state=str(state_path),
        bwrap_argv_template=argv,
        env=env,
        session_proxy_argv=session_proxy,
        session_proxy_managed=session_proxy_managed,
        system_proxy_argv=system_proxy,
        seccomp_bytes=filter_bytes,
        scope_properties={
            "MemoryMax": "768M",
            "MemorySwapMax": "0",
            "TasksMax": "256",
            "NoNewPrivileges": "yes",
            "CapabilityBoundingSet": "",
            "PrivateTmp": "yes",
        },
        security_context=f"bigos-app:{app_id}",
        extra_mounts=[],
    )


def shell_quote_plan(plan: SandboxPlan) -> str:
    return " ".join(shlex.quote(x) for x in plan.bwrap_argv())
