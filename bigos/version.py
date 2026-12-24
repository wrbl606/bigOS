# SPDX-License-Identifier: GPL-3.0-or-later
"""Small helpers shared by gates (version comparison)."""
from __future__ import annotations

import re


def vercmp(a: str, b: str) -> int:
    """Best-effort Arch-style version comparison (enough for floor checks)."""
    def split(v: str):
        return [int(x) if x.isdigit() else x for x in re.split(r"([0-9]+)", v) if x]
    sa, sb = split(a), split(b)
    for x, y in zip(sa, sb):
        if x == y:
            continue
        if isinstance(x, int) and isinstance(y, int):
            return 1 if x > y else -1
        rx = re.sub(r"[^a-z0-9]", "", str(x))
        ry = re.sub(r"[^a-z0-9]", "", str(y))
        if rx == ry:
            continue
        return 1 if rx > ry else -1
    return (len(sa) > len(sb)) - (len(sa) < len(sb))
