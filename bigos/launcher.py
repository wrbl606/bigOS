# SPDX-License-Identifier: GPL-3.0-or-later
"""bigos-launch: mandatory signed-manifest application launcher."""
from __future__ import annotations

import argparse
import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

from . import accounts, manifest as manifest_mod, paths, profile, sandbox, seccomp


class LaunchError(RuntimeError):
    pass


def app_bundle_dir(app_id: str, root: str | Path = "/") -> Path:
    return paths.under(root, f"{paths.APP_BUNDLES}/{app_id}")


def app_manifest_path(app_id: str, root: str | Path = "/") -> Path:
    return app_bundle_dir(app_id, root) / "manifest.json"


def ensure_state_dir(app_id: str, uid: int, root: str | Path = "/", fscrypt: bool = False) -> Path:
    path = accounts.state_dir(app_id, root)
    path.mkdir(parents=True, exist_ok=True)
    if os.geteuid() == 0:
        os.chown(path, uid, uid)
    os.chmod(path, 0o700)
    return path


def plan_for_app(app_id: str, root: str | Path = "/", manifest_path: str | Path | None = None,
                 pubkey_dir: str | Path | None = None, verify: bool = True,
                 minisign: str | None = None) -> tuple[manifest_mod.Manifest, sandbox.SandboxPlan, int]:
    uid = accounts.uid_for_app(app_id, root)
    if uid is None:
        raise LaunchError(f"app {app_id!r} has no allocated UID (run bigos-appctl install)")
    mp = Path(manifest_path) if manifest_path else app_manifest_path(app_id, root)
    if verify:
        keys = Path(pubkey_dir) if pubkey_dir else paths.under(root, paths.TRUSTED_KEYS_DIR)
        man = manifest_mod.load_verified_manifest(mp, keys, bundle_dir=app_bundle_dir(app_id, root),
                                                  minisign=minisign)
    else:
        man = manifest_mod.load_manifest(mp, bundle_dir=app_bundle_dir(app_id, root))
    if man.app_id != app_id:
        raise LaunchError(f"manifest app_id {man.app_id!r} does not match requested {app_id!r}")
    state = ensure_state_dir(app_id, uid, root)
    shell_runtime = Path(f"/run/user/{accounts.shell_uid(root)}")
    runtime_env = os.environ.get("RUNTIME_DIRECTORY", "").split(":", 1)[0]
    private_runtime = Path(runtime_env) if runtime_env else Path(f"/run/bigos-app-{app_id}")
    wayland_socket = shell_runtime / "wayland-0"
    bound_wayland = private_runtime / "wayland-0"
    if bound_wayland.exists():
        wayland_socket = bound_wayland
    pipewire_socket = shell_runtime / "pipewire-0"
    bound_pipewire = private_runtime / "pipewire-0"
    if man.pipewire and bound_pipewire.exists():
        pipewire_socket = bound_pipewire
    session_proxy_managed = bool(
        (man.dbus_session_talk or man.own_names)
        and (private_runtime / "xdg-session.sock").exists()
    )
    plan = sandbox.plan_sandbox(man, app_uid=uid, state=state, root=root,
                                app_runtime_dir=private_runtime,
                                wayland_socket=wayland_socket,
                                pipewire_socket=pipewire_socket,
                                session_proxy_managed=session_proxy_managed)
    return man, plan, uid


def start_proxies(plan: sandbox.SandboxPlan) -> list[subprocess.Popen]:
    procs: list[subprocess.Popen] = []
    argv_list = [] if plan.session_proxy_managed else [plan.session_proxy_argv]
    argv_list.append(plan.system_proxy_argv)
    for argv in argv_list:
        if not argv:
            continue
        socket_path = Path(argv[2])
        socket_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            socket_path.unlink()
        except FileNotFoundError:
            pass
        procs.append(subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE))
    # Wait briefly for sockets to appear; xdg-dbus-proxy creates them on start.
    deadline = time.monotonic() + 3.0
    for argv in (plan.session_proxy_argv, plan.system_proxy_argv):
        if not argv:
            continue
        socket_path = Path(argv[2])
        while time.monotonic() < deadline and not socket_path.exists():
            time.sleep(0.02)
        if not socket_path.exists():
            raise LaunchError(f"xdg-dbus-proxy did not create {socket_path}")
    return procs


def run_app(man: manifest_mod.Manifest, plan: sandbox.SandboxPlan,
            extra_args: list[str] | None = None,
            dry_run: bool = False) -> int:
    # The systemd instance runs bigos-launch under the dedicated app UID.
    # Running it as the shell user/admin directly would defeat the per-app
    # UID split, so refuse rather than silently sandboxing under the caller.
    if not dry_run and os.geteuid() != plan.app_uid:
        raise LaunchError(
            f"{man.app_id} must be launched by bigos-app@{man.app_id}.service "
            f"(expected uid {plan.app_uid}, running as {os.geteuid()}); "
            f"use bigos-app-launch {man.app_id}"
        )
    seccomp_fd = seccomp.memfd_filter()
    os.set_inheritable(seccomp_fd, True)
    try:
        argv = plan.bwrap_argv(seccomp_fd) + list(extra_args or [])
        if dry_run:
            print(json.dumps({"argv": argv, "env": plan.env}, indent=2, sort_keys=True))
            return 0
        procs = start_proxies(plan)
        try:
            res = subprocess.run(argv, env=plan.env, pass_fds=(seccomp_fd,), check=False)
            return res.returncode
        finally:
            for proc in procs:
                proc.terminate()
            for proc in procs:
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
    finally:
        os.close(seccomp_fd)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="bigos-launch", description="launch a signed bigOS app in its sandbox")
    parser.add_argument("--app", help="app id")
    parser.add_argument("--manifest")
    parser.add_argument("--pubkey-dir")
    parser.add_argument("--root", default="/")
    parser.add_argument("--print-plan", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("args", nargs=argparse.REMAINDER)
    ns = parser.parse_args(argv)
    if not ns.app:
        parser.error("--app is required")
    try:
        man, plan, uid = plan_for_app(ns.app, ns.root, ns.manifest, ns.pubkey_dir,
                                      verify=not ns.print_plan or ns.pubkey_dir is not None)
        if ns.print_plan:
            print(plan.to_json())
            return 0
        return run_app(man, plan, extra_args=ns.args, dry_run=ns.dry_run)
    except (LaunchError, manifest_mod.ManifestError, accounts.AccountError, ValueError, OSError) as exc:
        print(f"bigos-launch: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
