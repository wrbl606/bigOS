#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Simple sandboxed bigOS music player.

Reads audio files from the manifest-declared read-only /music directory and
plays them through GStreamer's native PipeWire sink.  Files are added by the
system CLI bigos-app-files; this app has no access to the host filesystem.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gst", "1.0")
gi.require_version("Pango", "1.0")
from gi.repository import GLib, Gio, Gst, Gtk, Pango  # noqa: E402

MUSIC_DIR = Path("/music")
AUDIO_SUFFIXES = {".mp3", ".flac", ".ogg", ".oga", ".opus", ".wav", ".m4a", ".aac"}

CSS = b"""
window { background-color: #14121d; color: #f4f0ff; }
headerbar { background-image: none; background-color: #1d1a2b; border-bottom: 1px solid rgba(255,255,255,0.08); box-shadow: none; }
headerbar label { color: #f4f0ff; }
headerbar button { background-image: none; background-color: transparent; color: #f4f0ff; box-shadow: none; }
headerbar button:hover { background-color: rgba(255,255,255,0.12); }
.title { font-size: 26px; font-weight: 800; color: #f4f0ff; }
.subtitle { font-size: 13px; color: #b9b1d3; }
.empty { font-size: 15px; color: #b9b1d3; padding: 32px 18px; }
list { background: transparent; }
row { padding: 14px 16px; margin: 6px 10px; border-radius: 16px; background-image: none; background-color: rgba(255,255,255,0.055); color: #f4f0ff; }
row:selected { background-image: none; background-color: #6f5bd4; color: #ffffff; }
.track-title { font-size: 16px; font-weight: 700; color: #f4f0ff; }
.track-kind { font-size: 11px; color: #c8bdf0; }
row:selected .track-title { color: #ffffff; }
row:selected .track-kind { color: #eee8ff; }
.transport { padding: 12px 16px 20px 16px; }
.transport button { min-width: 64px; min-height: 64px; border-radius: 32px; background-image: none; background-color: #2a2540; color: #f4f0ff; border: none; box-shadow: none; }
.transport button.play { min-width: 80px; min-height: 80px; border-radius: 40px; background-image: none; background-color: #8b72ff; color: #120d24; }
.status { font-size: 13px; color: #cfc7e8; }
progressbar { min-height: 8px; }
progressbar trough { min-height: 8px; background-color: #2a2540; border: none; border-radius: 4px; }
progressbar progress { min-height: 8px; background-color: #8b72ff; border: none; border-radius: 4px; }
"""


def discover_tracks(directory: Path = MUSIC_DIR) -> list[Path]:
    try:
        entries = list(directory.iterdir())
    except OSError:
        return []
    tracks = []
    for entry in entries:
        if not entry.is_file():
            continue
        if entry.name.startswith("."):
            continue
        if entry.suffix.lower() in AUDIO_SUFFIXES:
            tracks.append(entry)
    tracks.sort(key=lambda p: p.name.lower())
    return tracks


def pretty_title(path: Path) -> str:
    stem = path.stem
    if len(stem) > 3 and stem[:2].isdigit() and stem[2] in " -_.":
        return stem[3:].lstrip(" -_.")
    return stem


def format_time(ns: int) -> str:
    if ns < 0:
        return "0:00"
    seconds = ns // 1_000_000_000
    return f"{seconds // 60}:{seconds % 60:02d}"


class MusicWindow(Gtk.ApplicationWindow):
    def __init__(self, app: Gtk.Application):
        super().__init__(application=app, title="Music")
        self.set_default_size(420, 760)
        self.tracks = discover_tracks()
        self.index = -1
        self.player = Gst.ElementFactory.make("playbin", "player")
        self.bus = self.player.get_bus() if self.player is not None else None
        self._position_timer = None
        if self.player is not None:
            self._configure_audio_sink()
            self._position_timer = GLib.timeout_add(150, self._tick)
        self._build_ui()
        self.connect("close-request", self._on_close)

    def _configure_audio_sink(self) -> None:
        sink = Gst.ElementFactory.make("pipewiresink", "audio-sink")
        if sink is None:
            sink = Gst.ElementFactory.make("autoaudiosink", "audio-sink")
        if sink is not None:
            self.player.set_property("audio-sink", sink)

    def _build_ui(self) -> None:
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_display(
            self.get_display(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

        header = Gtk.HeaderBar()
        header.set_title_widget(Gtk.Label(label="Music"))
        self.set_titlebar(header)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.set_child(outer)

        heading = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        heading.set_margin_top(18)
        heading.set_margin_start(18)
        heading.set_margin_end(18)
        heading.set_margin_bottom(8)
        title = Gtk.Label(label="Music", xalign=0)
        title.add_css_class("title")
        count = "No tracks" if not self.tracks else (
            "1 track" if len(self.tracks) == 1 else f"{len(self.tracks)} tracks"
        )
        subtitle = Gtk.Label(label=count, xalign=0)
        subtitle.add_css_class("subtitle")
        heading.append(title)
        heading.append(subtitle)
        outer.append(heading)

        if not self.tracks:
            empty = Gtk.Label(
                label=("No music files yet.\nAdd some on the host with:\n"
                       "bigos-app-files add com.bigos.music <files>"),
                justify=Gtk.Justification.CENTER,
            )
            empty.set_vexpand(True)
            empty.set_wrap(True)
            empty.add_css_class("empty")
            outer.append(empty)
        else:
            scrolled = Gtk.ScrolledWindow()
            scrolled.set_vexpand(True)
            scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            listbox = Gtk.ListBox()
            listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
            listbox.connect("row-activated", self._on_row_activated)
            self.listbox = listbox
            for number, path in enumerate(self.tracks):
                row = Gtk.ListBoxRow()
                box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
                title_label = Gtk.Label(label=pretty_title(path), xalign=0)
                title_label.set_ellipsize(Pango.EllipsizeMode.END)
                title_label.add_css_class("track-title")
                kind_label = Gtk.Label(label=path.suffix[1:].upper(), xalign=0)
                kind_label.add_css_class("track-kind")
                box.append(title_label)
                box.append(kind_label)
                row.set_child(box)
                row.track_index = number
                listbox.append(row)
            scrolled.set_child(listbox)
            outer.append(scrolled)

        self.status = Gtk.Label(label="Stopped", xalign=0)
        self.status.add_css_class("status")
        self.status.set_margin_start(18)
        self.status.set_margin_end(18)
        self.status.set_margin_top(8)
        outer.append(self.status)

        progress = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        progress.set_margin_start(18)
        progress.set_margin_end(18)
        progress.set_margin_top(10)
        self.progress = Gtk.ProgressBar()
        self.progress.set_hexpand(True)
        self.progress.set_valign(Gtk.Align.CENTER)
        self.progress.set_size_request(120, 8)
        self.position_label = Gtk.Label(label="0:00")
        self.duration_label = Gtk.Label(label="0:00")
        progress.append(self.position_label)
        progress.append(self.progress)
        progress.append(self.duration_label)
        outer.append(progress)

        transport = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        transport.set_halign(Gtk.Align.CENTER)
        transport.add_css_class("transport")
        self.prev_button = self._transport_button("media-skip-backward-symbolic", "Previous", self._previous)
        self.play_button = self._transport_button("media-playback-start-symbolic", "Play/Pause", self._toggle_play, play=True)
        self.next_button = self._transport_button("media-skip-forward-symbolic", "Next", self._next)
        transport.append(self.prev_button)
        transport.append(self.play_button)
        transport.append(self.next_button)
        outer.append(transport)

    def _transport_button(self, icon_name: str, label: str, callback, *, play: bool = False) -> Gtk.Button:
        image = Gtk.Image.new_from_icon_name(icon_name)
        image.set_pixel_size(30)
        button = Gtk.Button()
        button.set_child(image)
        button.set_tooltip_text(label)
        button.set_accessible_role(Gtk.AccessibleRole.BUTTON)
        button.connect("clicked", lambda _button: callback())
        if play:
            button.add_css_class("play")
        return button

    def _on_row_activated(self, _listbox, row) -> None:
        self._play_index(row.track_index)

    def _play_index(self, index: int) -> None:
        if not (0 <= index < len(self.tracks)):
            return
        self.index = index
        path = self.tracks[index]
        if self.player is None:
            self.status.set_label("GStreamer playbin unavailable")
            return
        self.player.set_state(Gst.State.NULL)
        self.player.set_property("uri", GLib.filename_to_uri(str(path), None))
        self.player.set_state(Gst.State.PLAYING)
        self.listbox.select_row(self.listbox.get_row_at_index(index))
        self.status.set_label(f"Playing: {pretty_title(path)}")
        self.play_button.set_child(self._icon("media-playback-pause-symbolic"))
        self.progress.set_fraction(0.0)
        self.position_label.set_label("0:00")
        self.duration_label.set_label("0:00")

    def _icon(self, name: str) -> Gtk.Image:
        image = Gtk.Image.new_from_icon_name(name)
        image.set_pixel_size(30)
        return image

    def _toggle_play(self) -> None:
        if self.player is None:
            return
        state = self.player.get_state(0)  # (ret, state, pending)
        cur = state[1] if isinstance(state, tuple) else state
        if cur == Gst.State.PLAYING:
            self.player.set_state(Gst.State.PAUSED)
            self.status.set_label("Paused")
            self.play_button.set_child(self._icon("media-playback-start-symbolic"))
        elif self.index >= 0:
            self.player.set_state(Gst.State.PLAYING)
            self.status.set_label(f"Playing: {pretty_title(self.tracks[self.index])}")
            self.play_button.set_child(self._icon("media-playback-pause-symbolic"))
        elif self.tracks:
            self._play_index(0)

    def _next(self) -> None:
        if self.tracks:
            self._play_index((self.index + 1) % len(self.tracks))

    def _previous(self) -> None:
        if self.tracks:
            self._play_index((self.index - 1) % len(self.tracks))

    def _tick(self) -> bool:
        if self.bus is not None:
            while True:
                message = self.bus.pop()
                if message is None:
                    break
                if message.type == Gst.MessageType.EOS:
                    self._next()
                elif message.type == Gst.MessageType.ERROR:
                    _err, debug = message.parse_error()
                    self.status.set_label(f"Playback error: {debug or 'unknown'}")
                    if self.player is not None:
                        self.player.set_state(Gst.State.NULL)
                    self.play_button.set_child(self._icon("media-playback-start-symbolic"))
        if self.player is not None and self.index >= 0:
            ok, duration = self.player.query_duration(Gst.Format.TIME)
            ok_pos, position = self.player.query_position(Gst.Format.TIME)
            if ok and duration > 0:
                self.duration_label.set_label(format_time(duration))
                if ok_pos:
                    self.position_label.set_label(format_time(position))
                    self.progress.set_fraction(min(1.0, max(0.0, position / duration)))
            state = self.player.get_state(0)
            cur = state[1] if isinstance(state, tuple) else state
            if cur == Gst.State.PLAYING:
                self.play_button.set_child(self._icon("media-playback-pause-symbolic"))
            elif cur == Gst.State.PAUSED:
                self.play_button.set_child(self._icon("media-playback-start-symbolic"))
        return True

    def _on_close(self, _window) -> bool:
        if self._position_timer is not None:
            GLib.source_remove(self._position_timer)
            self._position_timer = None
        if self.player is not None:
            self.player.set_state(Gst.State.NULL)
        return False


class MusicApplication(Gtk.Application):
    def __init__(self):
        super().__init__(application_id="com.bigos.music",
                         flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.activate_window = None

    def do_activate(self):
        window = self.activate_window
        if window is None:
            window = MusicWindow(self)
            self.activate_window = window
        window.present()


def main() -> int:
    Gst.init(None)
    app = MusicApplication()
    return app.run(sys.argv)


if __name__ == "__main__":
    raise SystemExit(main())
