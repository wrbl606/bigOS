# SPDX-License-Identifier: GPL-3.0-or-later
"""bigOS command line (device validation, apps, portals, auditing)."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import accounts, device, hwguard, manifest, portal, profile, storage
from .tools import audit_credentials, verify_floors


def cmd_device_show(ns) -> int:
    dev = device.load_device(ns.device)
    print(json.dumps(dev, indent=2, default=str))
    return 0


def cmd_device_validate(ns) -> int:
    dev = device.load_device(ns.device)
    quirks = device.graphics_quirks(dev)
    guards = device.load_driver_guards(dev)
    patches = device.kernel_patch_queue(dev)
    print(json.dumps({
        "codename": dev["device"]["codename"],
        "graphics_quirks": quirks,
        "kernel_patches": patches,
        "driver_guards": (guards or {}).get("guards", {}),
    }, indent=2))
    return 0


def cmd_device_env(ns) -> int:
    dev = device.load_device(ns.device)
    for key, value in device.graphics_quirks(dev).items():
        print(f"{key}={value}")
    return 0


def cmd_accounts_validate(ns) -> int:
    accounts.validate_accounts(accounts.load_accounts(ns.path))
    print("accounts valid")
    return 0


def cmd_portal_revoke(ns) -> int:
    try:
        doc_id = bytes.fromhex(ns.doc_id)
    except ValueError:
        print("document id must be hex", file=sys.stderr)
        return 2
    try:
        portal.revoke_permissions(doc_id, ns.permissions or portal.PERM_DEFAULT, ns.bus)
    except Exception as exc:  # noqa: BLE001
        print(f"bigos portal-revoke: {exc}", file=sys.stderr)
        return 1
    return 0


def cmd_sandbox_plan(ns) -> int:
    from . import launcher
    man, plan, _uid = launcher.plan_for_app(ns.app, ns.root, ns.manifest, ns.pubkey_dir,
                                            verify=bool(ns.pubkey_dir))
    print(plan.to_json())
    return 0


def cmd_storage(ns) -> int:
    from . import storage
    if ns.op == "prepare":
        cfg = storage.load_device_storage(ns.device) if ns.device else {"fscrypt": False, "fscrypt_key_source": "passcoded vault"}
        path = storage.prepare_app_state(ns.app, int(ns.uid), root=ns.root, fscrypt=bool(cfg.get("fscrypt")))
        print(json.dumps({"state": str(path), "fscrypt": bool(cfg.get("fscrypt"))}))
    elif ns.op == "unlock":
        cfg = storage.load_device_storage(ns.device)
        print(json.dumps(storage.unlock_app_state(cfg, ns.path, dry_run=ns.dry_run), indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="bigos", description="bigOS security spine tools")
    sub = p.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("device-show")
    d.add_argument("device")
    d.set_defaults(func=cmd_device_show)
    d = sub.add_parser("device-validate")
    d.add_argument("device")
    d.set_defaults(func=cmd_device_validate)
    d = sub.add_parser("device-env")
    d.add_argument("device")
    d.set_defaults(func=cmd_device_env)

    a = sub.add_parser("accounts-validate")
    a.add_argument("path")
    a.set_defaults(func=cmd_accounts_validate)

    pr = sub.add_parser("portal-revoke")
    pr.add_argument("doc_id", help="hex document id returned by org.freedesktop.portal.Documents")
    pr.add_argument("--permissions", default=portal.PERM_DEFAULT)
    pr.add_argument("--bus", help="session bus address (default: session bus)")
    pr.set_defaults(func=cmd_portal_revoke)

    sp = sub.add_parser("sandbox-plan")
    sp.add_argument("app")
    sp.add_argument("--root", default="/")
    sp.add_argument("--manifest")
    sp.add_argument("--pubkey-dir")
    sp.set_defaults(func=cmd_sandbox_plan)

    st = sub.add_parser("storage")
    st.add_argument("op", choices=["prepare", "unlock"])
    st.add_argument("--device")
    st.add_argument("--app")
    st.add_argument("--uid", type=int, default=20000)
    st.add_argument("--path")
    st.add_argument("--root", default="/")
    st.add_argument("--dry-run", action="store_true")
    st.set_defaults(func=cmd_storage)

    au = sub.add_parser("audit")
    au.set_defaults(func=lambda ns: audit_credentials.main([]))
    fl = sub.add_parser("floors")
    fl.set_defaults(func=lambda ns: verify_floors.main([]))
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    ns = parser.parse_args(argv)
    try:
        return int(ns.func(ns) or 0)
    except (ValueError, OSError, RuntimeError) as exc:
        print(f"bigos: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
