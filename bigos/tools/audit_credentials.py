#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Phase 0 credential/privilege audit for bigOS shipping code and overlays."""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

ROOT = Path(__file__).resolve().parents[2]

# Shipping paths that end up in images or drive the build. Documentation and
# the test fixtures are intentionally excluded so prose can discuss history.
SCAN_PREFIXES = (
    "installer/", "rootfs/", "os/overlay/", "bigos/", "ial/", "ztmetro/",
    "devices/", "packaging/", ".github/workflows/", "initramfs/",
)
SCAN_EXACT = {
    "flake.nix", "VERSION", ".gitignore", ".gitmodules",
    "scripts/build-arch-root.sh", "scripts/build-boot.sh",
}
TEXT_SUFFIXES = {
    "", ".py", ".sh", ".c", ".h", ".toml", ".conf", ".rules", ".service", ".timer",
    ".yml", ".yaml", ".json", ".txt", ".env", ".desktop", ".list", ".md",
}

# (name, regex, predicate/filter) — broad `alarm` is not a credential; account
# contexts are what we forbid.
PATTERNS = [
    ("default-username-zerone", re.compile(r"\bzerone\b")),
    ("default-password-toor", re.compile(r"\btoor\b", re.I)),
    ("default-account-alarm", re.compile(
        r"(?:useradd[^\n]*\balarm\b|chpasswd[^\n]*\balarm\b|ZTOS_USER=alarm|"
        r"/home/alarm\b|alarm@172\.16\.42\.1|\balarm\s*:\s*alarm|"
        r"login\s+is\s+.*\balarm\b)", re.I)),
    ("nopasswd-sudo", re.compile(r"\bNOPASSWD\b")),
    ("broad-wheel-polkit", re.compile(r"isInGroup\(\s*[\"']wheel[\"']\s*\)|%wheel\b")),
    ("password-auth-enabled", re.compile(r"^\s*PasswordAuthentication\s+yes\b", re.I | re.M)),
    ("root-login-enabled", re.compile(r"^\s*PermitRootLogin\s+yes\b", re.I | re.M)),
    ("password-env-sdk", re.compile(r"\bZTOS_(?:ROOT_)?PASSWORD\b")),
    ("password-ssh-script", re.compile(r"\bssh-pw(?:\.py)?\b")),
    ("telnet-psh-script", re.compile(r"\bpsh\.py\b")),
    ("legacy-polkit-rule", re.compile(r"50-zboot")),
]


def shipping_files(root: Path) -> list[Path]:
    try:
        out = subprocess.run(["git", "-C", str(root), "ls-files", "-z"],
                             capture_output=True, check=True).stdout
        files = [root / p for p in out.decode().split("\0") if p]
    except Exception:
        files = [p for p in root.rglob("*") if p.is_file() and ".git" not in p.parts]
    result = []
    for path in files:
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        if rel == "overview.md" or rel.startswith(("docs/", "tests/", "devices-site/", "design/")):
            continue
        if rel.startswith("bigos/tools/audit_credentials.py"):
            continue  # this file's patterns mention the forbidden tokens
        if not rel.startswith(SCAN_PREFIXES) and rel not in SCAN_EXACT:
            continue
        if path.suffix == ".md" or path.name == "LICENSE":
            continue
        if path.suffix not in TEXT_SUFFIXES:
            continue
        try:
            if path.read_bytes()[:4] == b"\x7fELF":
                continue
        except OSError:
            continue
        if rel.startswith(("ztmetro/desktop/",)):
            continue
        if rel in {
            "bigos/accounts.py", "bigos/firstboot.py",
            "installer/ztos_installer/build.py",
        } or rel.startswith("bigos/tools/"):
            # These files define the forbidden-credential policy / cleanup rules.
            continue
        result.append(path)
    return result


def scan(root: Path = ROOT) -> list[tuple[str, int, str, str]]:
    findings: list[tuple[str, int, str, str]] = []
    for path in shipping_files(root):
        rel = path.relative_to(root).as_posix()
        try:
            text = path.read_text(errors="replace")
        except OSError:
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            for name, pattern in PATTERNS:
                if not pattern.search(line):
                    continue
                # Legitimate explicit provisioning / documentation references:
                if name == "default-account-alarm" and "alarm" in line.lower() and not re.search(
                        r"useradd|chpasswd|/home/alarm|ZTOS_USER=|alarm@|\balarm\s*:\s*alarm|login", line, re.I):
                    continue
                if name == "password-env-sdk" and rel.startswith("scripts/dev/"):
                    continue
                if name == "default-account-alarm" and rel.startswith("scripts/dev/"):
                    continue
                if name == "telnet-psh-script" and ('scripts" / "dev" / "psh.py"' in line or "scripts/dev/psh.py" in line):
                    continue
                findings.append((rel, lineno, name, line.strip()[:160]))
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="bigOS credential/privilege audit")
    parser.add_argument("--root", default=str(ROOT))
    parser.add_argument("--json", action="store_true")
    ns = parser.parse_args(argv)
    findings = scan(Path(ns.root))
    if ns.json:
        import json
        print(json.dumps([
            {"file": f, "line": n, "rule": r, "text": t} for f, n, r, t in findings
        ], indent=2))
    elif findings:
        for f, n, r, t in findings:
            print(f"{f}:{n}: [{r}] {t}")
    else:
        print("credential audit: clean")
    return 1 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main())
