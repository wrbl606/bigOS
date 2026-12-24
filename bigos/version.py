# SPDX-License-Identifier: GPL-3.0-or-later
"""Small helpers shared by gates (version comparison)."""
from __future__ import annotations

import re


def _epoch(value: str) -> tuple[int, str]:
    epoch, sep, rest = value.partition(":")
    if sep and epoch.isdigit():
        return int(epoch), rest
    return 0, value


def _segments(value: str) -> list[tuple[bool, int | str]]:
    """Split an Arch version into numeric and alphabetic segments.

    Separators (. - _ + :) are ignored, matching pkgver segment comparison for
    the package floors used by bigOS.
    """
    out: list[tuple[bool, int | str]] = []
    for token in re.findall(r"[0-9]+|[A-Za-z]+", value):
        if token.isdigit():
            out.append((True, int(token)))
        else:
            out.append((False, token))
    return out


def vercmp(a: str, b: str) -> int:
    """Compare two Arch-style package versions (epoch, pkgver, pkgrel)."""
    ea, va = _epoch(str(a).strip())
    eb, vb = _epoch(str(b).strip())
    if ea != eb:
        return 1 if ea > eb else -1
    sa, sb = _segments(va), _segments(vb)
    for x, y in zip(sa, sb):
        if x == y:
            continue
        x_num, x_val = x
        y_num, y_val = y
        if x_num != y_num:
            # Numeric segments sort after alphabetic segments in Arch pkgver.
            return 1 if x_num else -1
        return 1 if x_val > y_val else -1
    if len(sa) == len(sb):
        return 0
    return 1 if len(sa) > len(sb) else -1
