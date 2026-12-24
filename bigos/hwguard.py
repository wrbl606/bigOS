# SPDX-License-Identifier: GPL-3.0-or-later
"""bigos-hwguard: generic declarative crash-loop guard consumer.

Reads driver-guards.toml (device layer) and enforces:
  * crash-loop mark files stop automatic retry until explicitly cleared;
  * hardware modules are never rmmod'ed (reboot instead);
  * hotplug helper must be loaded before any core offlining.
"""
from __future__ import annotations

import os
import stat
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass
class GuardAction:
    guard: str
    action: str
    detail: str
    allowed: bool


class HWGuard:
    def __init__(self, config: dict[str, Any], root: str | Path = "/") -> None:
        self.config = config
        self.root = Path(root)
        self.policy = config.get("policy", {})
        self.guards = config.get("guards", {})
        if self.policy.get("never_rmmod") is not True:
            raise ValueError("driver-guards policy must set never_rmmod = true")

    @classmethod
    def from_device_toml(cls, device_toml: str | Path, root: str | Path = "/") -> "HWGuard":
        data = tomllib.loads(Path(device_toml).read_text())
        guards_rel = data.get("hwguard", {}).get("driver_guards")
        if not guards_rel:
            return cls({"policy": {"never_rmmod": True}, "guards": {}}, root=root)
        base = Path(device_toml).parent
        path = Path(guards_rel)
        if not path.is_absolute():
            path = base / path
        return cls(tomllib.loads(path.read_text()), root=root)

    def _path(self, p: str) -> Path:
        path = Path(p)
        return path if path.is_absolute() and self.root == Path("/") else self.root / p.lstrip("/")

    def mark_exists(self, guard_name: str) -> bool:
        guard = self.guards.get(guard_name)
        if not guard:
            return False
        return self._path(guard["mark"]).exists()

    def request_load(self, module: str, unit: str | None = None) -> GuardAction:
        """Decide whether a service may load MODULE, honoring crash-loop marks."""
        for name, guard in self.guards.items():
            if guard.get("module") != module:
                continue
            if self.mark_exists(name):
                return GuardAction(name, "refuse-load",
                                   f"crash-loop mark {guard['mark']} present; clear it manually after reboot",
                                   False)
        return GuardAction(module, "load", "no crash-loop mark; load allowed", True)

    def mark_loading(self, module: str) -> Path | None:
        for name, guard in self.guards.items():
            if guard.get("module") == module:
                path = self._path(guard["mark"])
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("loading\n")
                return path
        return None

    def clear_mark(self, module: str) -> bool:
        for name, guard in self.guards.items():
            if guard.get("module") == module:
                path = self._path(guard["mark"])
                if path.exists():
                    path.unlink()
                    return True
        return False

    def request_unload(self, module: str) -> GuardAction:
        # No-rmmod rule: never unload a hardware module; reboot instead.
        if self.policy.get("reboot_instead_of_rmmod", True):
            return GuardAction(module, "reboot-instead-of-rmmod",
                               "refusing rmmod on hardware module; reboot to reset", False)
        return GuardAction(module, "unload", "unload permitted by policy", True)

    def request_offline(self, caller_module_loaded: bool | None = None) -> GuardAction:
        helper = self.policy.get("load_before_offline")
        if not helper:
            return GuardAction("hotplug", "offline", "no helper requirement", True)
        loaded = caller_module_loaded
        if loaded is None:
            for guard in self.guards.values():
                if guard.get("module") == helper:
                    loaded = self.mark_exists(next((n for n, g in self.guards.items()
                                                    if g.get("module") == helper), ""))
                    break
        if not loaded:
            return GuardAction("hotplug", "refuse-offline",
                               f"{helper} must be loaded before offlining cores", False)
        return GuardAction("hotplug", "offline", f"{helper} loaded", True)


def render_unit(guard: dict[str, Any]) -> str:
    """Systemd drop-in style snippet documenting the guard for a device unit."""
    mark = guard.get("mark", "")
    return "\n".join([
        "[Unit]",
        f"# bigos-hwguard: crash-loop mark {mark}",
        "StartLimitIntervalSec=0",
        "",
        "[Service]",
        "ExecStartPre=/usr/local/sbin/bigos-hwguard check-load " + str(guard.get("module", "")),
        "",
    ])


def main(argv: list[str] | None = None) -> int:
    import argparse
    import sys
    parser = argparse.ArgumentParser(prog="bigos-hwguard")
    parser.add_argument("--device", default="/vendor/ztos/device.toml")
    parser.add_argument("--root", default="/")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("start")
    p = sub.add_parser("check-load")
    p.add_argument("module")
    p = sub.add_parser("mark-loading")
    p.add_argument("module")
    p = sub.add_parser("clear-mark")
    p.add_argument("module")
    p = sub.add_parser("unload")
    p.add_argument("module")
    sub.add_parser("check-offline")
    ns = parser.parse_args(argv)
    try:
        guard = HWGuard.from_device_toml(ns.device, root=ns.root)
    except FileNotFoundError:
        if ns.cmd == "start":
            print("bigos-hwguard: no device.toml; nothing to guard")
            return 0
        raise
    if ns.cmd == "start":
        # Mark boot healthy and report any active crash-loop guards.
        active = [name for name in guard.guards if guard.mark_exists(name)]
        print("bigos-hwguard: active marks: " + (", ".join(active) if active else "none"))
        return 0
    if ns.cmd == "check-load":
        action = guard.request_load(ns.module)
        print(action.detail)
        return 0 if action.allowed else 1
    if ns.cmd == "mark-loading":
        guard.mark_loading(ns.module)
        return 0
    if ns.cmd == "clear-mark":
        return 0 if guard.clear_mark(ns.module) else 1
    if ns.cmd == "unload":
        action = guard.request_unload(ns.module)
        print(action.detail, file=sys.stderr)
        return 0 if action.allowed else 1
    if ns.cmd == "check-offline":
        action = guard.request_offline()
        print(action.detail)
        return 0 if action.allowed else 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
