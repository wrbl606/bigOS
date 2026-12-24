# SPDX-License-Identifier: GPL-3.0-or-later
"""Wayland security-context-v1 policy for sandboxed applications.

ztMETRO will associate each sandboxed app Wayland connection with a
wp_security_context_v1 tagged ``bigos-app:<app_id>``.  Globals that enable
screen capture, virtual input, or host-only layer surfaces are withheld from
untrusted contexts; only the trusted host compositor session may bind them.
"""
from __future__ import annotations

from typing import Iterable

APP_TAG_PREFIX = "bigos-app:"
HOST_TAG = "bigos-host"

# Interfaces stripped from sandboxed app Wayland connections.
STRIPPED_GLOBALS = frozenset({
    "wlr_screencopy_manager_v1",
    "zwlr_screencopy_manager_v1",
    "zwlr_export_dmabuf_manager_v1",
    "zwlr_screenshot_manager_v1",
    "zwlr_virtual_pointer_manager_v1",
    "zwlr_virtual_keyboard_manager_v1",
    "zwp_input_method_manager_v2",
    "zwlr_layer_shell_v1",
    "org_kde_kwin_fake_input",
    "ext_image_copy_capture_manager_v1",
    "ext_output_image_capture_source_manager_v1",
})
STRIPPED_PREFIXES = ("zwlr_layer_shell", "wlr_screencopy", "zwlr_screencopy", "zwlr_virtual")


def tag_for_app(app_id: str) -> str:
    return f"{APP_TAG_PREFIX}{app_id}"


def is_sandboxed(tag: str | None) -> bool:
    return bool(tag and tag.startswith(APP_TAG_PREFIX))


def global_allowed(tag: str | None, name: str) -> bool:
    """Decide whether a Wayland global may be exposed to this security context."""
    if not is_sandboxed(tag):
        # Host/trusted compositor clients (ztMETRO, bigos-mediad, shell host)
        # may use layer-shell and capture/diagnostics as before.
        return True
    if name in STRIPPED_GLOBALS:
        return False
    return not any(name.startswith(prefix) for prefix in STRIPPED_PREFIXES)


def filter_globals(tag: str | None, names: Iterable[str]) -> list[str]:
    return [name for name in names if global_allowed(tag, name)]
