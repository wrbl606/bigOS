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

MPRIS_NAME = "org.mpris.MediaPlayer2.com.bigos.music"
MPRIS_PATH = "/org/mpris/MediaPlayer2"
MPRIS_ROOT_IFACE = "org.mpris.MediaPlayer2"
MPRIS_PLAYER_IFACE = "org.mpris.MediaPlayer2.Player"
MPRIS_XML = """<node>
  <interface name="org.mpris.MediaPlayer2">
    <method name="Raise"/>
    <method name="Quit"/>
    <property name="CanQuit" type="b" access="read"/>
    <property name="Fullscreen" type="b" access="read"/>
    <property name="CanSetFullscreen" type="b" access="read"/>
    <property name="CanRaise" type="b" access="read"/>
    <property name="HasTrackList" type="b" access="read"/>
    <property name="Identity" type="s" access="read"/>
    <property name="DesktopEntry" type="s" access="read"/>
    <property name="SupportedUriSchemes" type="as" access="read"/>
    <property name="SupportedMimeTypes" type="as" access="read"/>
  </interface>
  <interface name="org.mpris.MediaPlayer2.Player">
    <method name="Next"/>
    <method name="Previous"/>
    <method name="Pause"/>
    <method name="PlayPause"/>
    <method name="Stop"/>
    <method name="Play"/>
    <method name="Seek">
      <arg name="Offset" type="x" direction="in"/>
    </method>
    <method name="SetPosition">
      <arg name="TrackId" type="o" direction="in"/>
      <arg name="Position" type="x" direction="in"/>
    </method>
    <method name="OpenUri">
      <arg name="Uri" type="s" direction="in"/>
    </method>
    <signal name="Seeked">
      <arg name="Position" type="x"/>
    </signal>
    <property name="PlaybackStatus" type="s" access="read"/>
    <property name="LoopStatus" type="s" access="read"/>
    <property name="Rate" type="d" access="read"/>
    <property name="Shuffle" type="b" access="read"/>
    <property name="Metadata" type="a{sv}" access="read"/>
    <property name="Volume" type="d" access="read"/>
    <property name="Position" type="x" access="read"/>
    <property name="MinimumRate" type="d" access="read"/>
    <property name="MaximumRate" type="d" access="read"/>
    <property name="CanGoNext" type="b" access="read"/>
    <property name="CanGoPrevious" type="b" access="read"/>
    <property name="CanPlay" type="b" access="read"/>
    <property name="CanPause" type="b" access="read"/>
    <property name="CanSeek" type="b" access="read"/>
    <property name="CanControl" type="b" access="read"/>
  </interface>
</node>"""


class MprisService:
    """Publish the sandboxed player on the filtered session bus for Denial."""

    def __init__(self, window: "MusicWindow"):
        self.window = window
        self.connection = None
        self._name_id = 0
        self._started = False

    def start(self) -> None:
        if self._started:
            return
        self._started = True
        self._name_id = Gio.bus_own_name(
            Gio.BusType.SESSION,
            MPRIS_NAME,
            Gio.BusNameOwnerFlags.NONE,
            self._on_bus_acquired,
            None,
            self._on_name_lost,
        )

    def stop(self) -> None:
        if self._name_id:
            Gio.bus_unown_name(self._name_id)
            self._name_id = 0
        self.connection = None

    def _on_bus_acquired(self, connection, name) -> None:
        self.connection = connection
        try:
            node = Gio.DBusNodeInfo.new_for_xml(MPRIS_XML)
            for iface in node.interfaces:
                connection.register_object(
                    MPRIS_PATH,
                    iface,
                    self._on_method_call,
                    self._on_get_property,
                    None,
                )
        except GLib.Error as exc:
            print(f"mpris: registration failed: {exc}", file=sys.stderr)

    def _on_name_lost(self, connection, name) -> None:
        if self.connection is None:
            print(f"mpris: session bus unavailable for {name}", file=sys.stderr)

    def metadata_variant(self) -> GLib.Variant:
        meta = self.window.mpris_metadata()
        return GLib.Variant("a{sv}", {
            "xesam:title": GLib.Variant("s", meta["title"]),
            "xesam:artist": GLib.Variant("as", meta["artists"]),
            "xesam:album": GLib.Variant("s", meta["album"]),
            "mpris:length": GLib.Variant("x", meta["length_us"]),
            "mpris:trackid": GLib.Variant("o", meta["track_id"]),
        })

    def notify(self, changed: dict[str, GLib.Variant]) -> None:
        if self.connection is None or not changed:
            return
        try:
            self.connection.emit_signal(
                None,
                MPRIS_PATH,
                "org.freedesktop.DBus.Properties",
                "PropertiesChanged",
                GLib.Variant("(sa{sv}as)", (MPRIS_PLAYER_IFACE, changed, [])),
            )
        except GLib.Error as exc:
            print(f"mpris: PropertiesChanged failed: {exc}", file=sys.stderr)

    def emit_seeked(self, position_us: int) -> None:
        if self.connection is None:
            return
        try:
            self.connection.emit_signal(
                None,
                MPRIS_PATH,
                MPRIS_PLAYER_IFACE,
                "Seeked",
                GLib.Variant("(x)", (max(0, int(position_us)),)),
            )
        except GLib.Error:
            pass

    def _on_get_property(self, connection, sender, object_path, interface_name, property_name):
        if interface_name == MPRIS_ROOT_IFACE:
            if property_name == "Identity":
                return GLib.Variant("s", "Music")
            if property_name == "DesktopEntry":
                return GLib.Variant("s", "com.bigos.music")
            if property_name in ("SupportedUriSchemes", "SupportedMimeTypes"):
                return GLib.Variant("as", [])
            return GLib.Variant("b", False)
        if interface_name != MPRIS_PLAYER_IFACE:
            return None
        status = self.window.playback_status()
        has_track = bool(self.window.tracks)
        if property_name == "PlaybackStatus":
            return GLib.Variant("s", status)
        if property_name == "Metadata":
            return self.metadata_variant()
        if property_name == "Position":
            return GLib.Variant("x", self.window.position_us())
        if property_name in ("CanGoNext", "CanGoPrevious", "CanPlay"):
            return GLib.Variant("b", has_track)
        if property_name == "CanPause":
            return GLib.Variant("b", status == "Playing")
        if property_name == "CanSeek":
            return GLib.Variant("b", self.window.index >= 0)
        if property_name == "CanControl":
            return GLib.Variant("b", True)
        if property_name in ("Rate", "MinimumRate", "MaximumRate", "Volume"):
            return GLib.Variant("d", 1.0)
        if property_name == "LoopStatus":
            return GLib.Variant("s", "None")
        if property_name == "Shuffle":
            return GLib.Variant("b", False)
        return None

    def _on_method_call(self, connection, sender, object_path, interface_name,
                        method_name, parameters, invocation) -> None:
        try:
            if interface_name == MPRIS_ROOT_IFACE:
                if method_name == "Raise":
                    self.window.present()
                elif method_name == "Quit":
                    self.window.close()
            elif interface_name == MPRIS_PLAYER_IFACE:
                if method_name == "PlayPause":
                    self.window.toggle_play()
                elif method_name == "Play":
                    self.window.play_playback()
                elif method_name == "Pause":
                    self.window.pause_playback()
                elif method_name == "Stop":
                    self.window.stop_playback()
                elif method_name == "Next":
                    self.window.next_track()
                elif method_name == "Previous":
                    self.window.previous_track()
                elif method_name == "Seek":
                    offset = parameters.unpack()[0] if parameters is not None else 0
                    self.window.seek_relative_us(int(offset))
                elif method_name == "SetPosition":
                    args = parameters.unpack() if parameters is not None else ()
                    if len(args) >= 2:
                        self.window.set_position_us(str(args[0]), int(args[1]))
        finally:
            invocation.return_value(None)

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
        self.tags = {"title": "", "artist": "", "album": ""}
        self._last_position_us = 0
        self._last_mpris_status = ""
        self.player = Gst.ElementFactory.make("playbin", "player")
        self.bus = self.player.get_bus() if self.player is not None else None
        self._position_timer = None
        self.mpris = None
        if self.player is not None:
            self._configure_audio_sink()
            self._position_timer = GLib.timeout_add(150, self._tick)
        self._build_ui()
        self.mpris = MprisService(self)
        self.mpris.start()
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
        self.prev_button = self._transport_button("media-skip-backward-symbolic", "Previous", self.previous_track)
        self.play_button = self._transport_button("media-playback-start-symbolic", "Play/Pause", self._toggle_play, play=True)
        self.next_button = self._transport_button("media-skip-forward-symbolic", "Next", self.next_track)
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

    def _player_state(self):
        if self.player is None:
            return Gst.State.NULL
        try:
            result = self.player.get_state(0)
            return result[1] if isinstance(result, tuple) else result
        except Exception:
            return Gst.State.NULL

    def playback_status(self) -> str:
        if self.player is None or self.index < 0:
            return "Stopped"
        cur = self._player_state()
        if cur == Gst.State.PLAYING:
            return "Playing"
        if cur == Gst.State.PAUSED:
            return "Paused"
        return "Stopped"

    def _duration_us(self) -> int:
        if self.player is None or self.index < 0:
            return 0
        try:
            ok, duration = self.player.query_duration(Gst.Format.TIME)
            if ok and duration > 0:
                return int(duration // 1000)
        except Exception:
            pass
        return 0

    def position_us(self) -> int:
        if self.player is not None and self.index >= 0:
            try:
                ok, position = self.player.query_position(Gst.Format.TIME)
                if ok and position >= 0:
                    self._last_position_us = int(position // 1000)
            except Exception:
                pass
        return max(0, self._last_position_us)

    def mpris_metadata(self) -> dict:
        if 0 <= self.index < len(self.tracks):
            path = self.tracks[self.index]
            title = self.tags.get("title") or pretty_title(path)
            artist = self.tags.get("artist") or ""
            album = self.tags.get("album") or ""
            track_id = f"/com/bigos/music/track/{self.index}"
            return {
                "title": title,
                "artists": [artist] if artist else [],
                "album": album,
                "length_us": self._duration_us(),
                "track_id": track_id,
            }
        return {
            "title": "",
            "artists": [],
            "album": "",
            "length_us": 0,
            "track_id": "/org/mpris/MediaPlayer2/TrackList/NoTrack",
        }

    def _notify_mpris(self, *, status: bool = False, metadata: bool = False) -> None:
        if self.mpris is None:
            return
        changed: dict[str, GLib.Variant] = {}
        if status:
            current = self.playback_status()
            self._last_mpris_status = current
            changed["PlaybackStatus"] = GLib.Variant("s", current)
        if metadata:
            changed["Metadata"] = self.mpris.metadata_variant()
        self.mpris.notify(changed)

    def _play_index(self, index: int) -> None:
        if not (0 <= index < len(self.tracks)):
            return
        self.index = index
        path = self.tracks[index]
        if self.player is None:
            self.status.set_label("GStreamer playbin unavailable")
            return
        self.tags = {"title": "", "artist": "", "album": ""}
        self._last_position_us = 0
        self.player.set_state(Gst.State.NULL)
        self.player.set_property("uri", GLib.filename_to_uri(str(path), None))
        self.player.set_state(Gst.State.PLAYING)
        if hasattr(self, "listbox"):
            self.listbox.select_row(self.listbox.get_row_at_index(index))
        self.status.set_label(f"Playing: {pretty_title(path)}")
        self.play_button.set_child(self._icon("media-playback-pause-symbolic"))
        self.progress.set_fraction(0.0)
        self.position_label.set_label("0:00")
        self.duration_label.set_label("0:00")
        self._notify_mpris(status=True, metadata=True)

    def _icon(self, name: str) -> Gtk.Image:
        image = Gtk.Image.new_from_icon_name(name)
        image.set_pixel_size(30)
        return image

    def toggle_play(self) -> None:
        if self.player is None:
            return
        cur = self._player_state()
        if cur == Gst.State.PLAYING:
            self.pause_playback()
        elif self.index >= 0:
            self.play_playback()
        elif self.tracks:
            self._play_index(0)

    def _toggle_play(self) -> None:
        self.toggle_play()

    def play_playback(self) -> None:
        if self.player is None:
            return
        if self.index < 0 and self.tracks:
            self._play_index(0)
            return
        if self.index < 0:
            return
        self.player.set_state(Gst.State.PLAYING)
        self.status.set_label(f"Playing: {pretty_title(self.tracks[self.index])}")
        self.play_button.set_child(self._icon("media-playback-pause-symbolic"))
        self._notify_mpris(status=True)

    def pause_playback(self) -> None:
        if self.player is None or self.index < 0:
            return
        self.player.set_state(Gst.State.PAUSED)
        self.status.set_label("Paused")
        self.play_button.set_child(self._icon("media-playback-start-symbolic"))
        self._last_position_us = self.position_us()
        self._notify_mpris(status=True)

    def stop_playback(self) -> None:
        if self.player is None:
            return
        self.player.set_state(Gst.State.NULL)
        self._last_position_us = 0
        self.status.set_label("Stopped")
        self.play_button.set_child(self._icon("media-playback-start-symbolic"))
        self._notify_mpris(status=True)

    def next_track(self) -> None:
        if self.tracks:
            self._play_index((self.index + 1) % len(self.tracks))

    def previous_track(self) -> None:
        if self.tracks:
            self._play_index((self.index - 1) % len(self.tracks))

    def _seek_to_us(self, position_us: int) -> None:
        if self.player is None or self.index < 0:
            return
        upper = self._duration_us()
        pos = max(0, int(position_us))
        if upper > 0:
            pos = min(pos, upper)
        self._last_position_us = pos
        try:
            self.player.seek_simple(
                Gst.Format.TIME,
                Gst.SeekFlags.FLUSH | Gst.SeekFlags.KEY_UNIT,
                pos * 1000,
            )
            if self.mpris is not None:
                self.mpris.emit_seeked(pos)
        except Exception:
            pass

    def seek_relative_us(self, offset_us: int) -> None:
        self._seek_to_us(self.position_us() + int(offset_us))

    def set_position_us(self, track_id: str, position_us: int) -> None:
        current = self.mpris_metadata()["track_id"]
        if track_id == current:
            self._seek_to_us(position_us)

    def _on_tags(self, tags) -> None:
        if tags is None:
            return
        changed = False
        for key, tag in (
            ("title", Gst.TAG_TITLE),
            ("artist", Gst.TAG_ARTIST),
            ("album", Gst.TAG_ALBUM),
        ):
            value = self._tag_string(tags, tag)
            if value and value != self.tags.get(key):
                self.tags[key] = value
                changed = True
        if changed:
            if self.index >= 0:
                self.status.set_label(f"Playing: {self.tags.get('title') or pretty_title(self.tracks[self.index])}")
            self._notify_mpris(metadata=True)

    @staticmethod
    def _tag_string(tags, tag) -> str:
        try:
            value = tags.get_string(tag)
            if isinstance(value, tuple):
                ok, text = value
                return str(text) if ok and text else ""
            return str(value) if value else ""
        except Exception:
            return ""

    def _tick(self) -> bool:
        if self.bus is not None:
            while True:
                message = self.bus.pop()
                if message is None:
                    break
                if message.type == Gst.MessageType.EOS:
                    self.next_track()
                elif message.type == Gst.MessageType.TAG:
                    try:
                        self._on_tags(message.parse_tag())
                    except Exception:
                        pass
                elif message.type == Gst.MessageType.ERROR:
                    _err, debug = message.parse_error()
                    self.status.set_label(f"Playback error: {debug or 'unknown'}")
                    if self.player is not None:
                        self.player.set_state(Gst.State.NULL)
                    self.play_button.set_child(self._icon("media-playback-start-symbolic"))
                    self._notify_mpris(status=True)
        if self.player is not None and self.index >= 0:
            ok, duration = self.player.query_duration(Gst.Format.TIME)
            ok_pos, position = self.player.query_position(Gst.Format.TIME)
            if ok and duration > 0:
                self.duration_label.set_label(format_time(duration))
                if ok_pos:
                    self.position_label.set_label(format_time(position))
                    self.progress.set_fraction(min(1.0, max(0.0, position / duration)))
            cur = self._player_state()
            if cur == Gst.State.PLAYING:
                self.play_button.set_child(self._icon("media-playback-pause-symbolic"))
            elif cur == Gst.State.PAUSED:
                self.play_button.set_child(self._icon("media-playback-start-symbolic"))
            current_status = self.playback_status()
            if current_status != self._last_mpris_status:
                self._notify_mpris(status=True)
        return True

    def _on_close(self, _window) -> bool:
        if self._position_timer is not None:
            GLib.source_remove(self._position_timer)
            self._position_timer = None
        if self.mpris is not None:
            self.mpris.stop()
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
