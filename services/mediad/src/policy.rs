// SPDX-License-Identifier: GPL-3.0-or-later
//! Pure media policy shared by the IPC, MPRIS and AVRCP paths.

use serde::Serialize;
use serde_json::{Map, Value};

pub const TRUSTED_MPRIS_PREFIX: &str = "org.mpris.MediaPlayer2.";

pub const LOCKED_ALLOWED: &[&str] = &[
    "PlayPause", "Play", "Pause", "Stop", "Next", "Previous", "Seek",
];
pub const UNLOCKED_ALLOWED: &[&str] = &[
    "PlayPause", "Play", "Pause", "Stop", "Next", "Previous", "Seek",
    "SetPosition", "Raise", "OpenUri", "Quit", "Fullscreen", "SetVolume",
];
pub const LOCKED_BLOCKED: &[&str] = &[
    "Raise", "OpenUri", "Quit", "Fullscreen", "SetPosition",
];

pub fn validate_player_name(name: &str) -> bool {
    let Some(suffix) = name.strip_prefix(TRUSTED_MPRIS_PREFIX) else {
        return false;
    };
    !name.contains('*')
        && !suffix.is_empty()
        && suffix
            .chars()
            .all(|ch| ch.is_ascii_alphanumeric() || matches!(ch, '.' | '_' | '-'))
}

#[derive(Clone, Debug, Serialize)]
pub struct MediaSnapshot {
    pub locked: bool,
    pub active_player: Option<String>,
    pub playback_status: String,
    pub metadata: Map<String, Value>,
    pub volume: f64,
    pub sink_present: bool,
    pub bt_connected: bool,
    pub artist: String,
    pub loop_status: String,
    pub allowed_methods: Vec<String>,
}

#[derive(Clone, Debug)]
pub struct MediaPolicy {
    pub locked: bool,
    pub active_player: Option<String>,
    pub playback_status: String,
    pub metadata: Map<String, Value>,
    pub volume: f64,
    pub sink_present: bool,
    pub bt_connected: bool,
    pub loop_status: String,
}

impl Default for MediaPolicy {
    fn default() -> Self {
        Self {
            // The shell can briefly start before logind publishes its first hint.
            locked: true,
            active_player: None,
            playback_status: "Stopped".into(),
            metadata: Map::new(),
            volume: 1.0,
            sink_present: true,
            bt_connected: true,
            loop_status: "None".into(),
        }
    }
}

impl MediaPolicy {
    pub fn allowed_methods(&self) -> Vec<String> {
        let methods: &[&str] = if self.locked {
            LOCKED_ALLOWED
        } else {
            UNLOCKED_ALLOWED
        };
        let mut out: Vec<String> = methods.iter().map(|m| (*m).to_string()).collect();
        out.sort();
        out
    }

    pub fn method_allowed(&self, method: &str) -> bool {
        if self.locked && LOCKED_BLOCKED.contains(&method) {
            return false;
        }
        let methods: &[&str] = if self.locked {
            LOCKED_ALLOWED
        } else {
            UNLOCKED_ALLOWED
        };
        methods.contains(&method)
    }

    pub fn dispatch(&self, method: &str) -> Result<(), String> {
        if self.method_allowed(method) {
            Ok(())
        } else {
            Err(format!("{method} is blocked while the screen is locked"))
        }
    }

    pub fn set_locked(&mut self, locked: bool) -> bool {
        if self.locked == locked {
            return false;
        }
        self.locked = locked;
        true
    }

    pub fn set_active_player(&mut self, player: Option<String>) -> bool {
        let player = match player {
            None => None,
            Some(name) if validate_player_name(&name) => Some(name),
            Some(_) => return false,
        };
        if self.active_player == player {
            return false;
        }
        self.active_player = player;
        if self.active_player.is_none() {
            self.playback_status = "Stopped".into();
        }
        true
    }

    pub fn update_player(&mut self, status: &str, metadata: Map<String, Value>) -> bool {
        let new_status = if status.is_empty() {
            self.playback_status.clone()
        } else {
            status.to_string()
        };
        let changed = self.playback_status != new_status || self.metadata != metadata;
        self.playback_status = new_status;
        self.metadata = metadata;
        changed
    }

    pub fn on_sink_lost(&mut self, _reason: &str) -> bool {
        self.sink_present = false;
        self.auto_pause()
    }

    pub fn on_bt_disconnect(&mut self) -> bool {
        self.bt_connected = false;
        self.auto_pause()
    }

    pub fn on_bt_connect(&mut self) {
        self.bt_connected = true;
    }

    #[allow(dead_code)]
    pub fn on_sink_available(&mut self) {
        self.sink_present = true;
    }

    fn auto_pause(&mut self) -> bool {
        if self.playback_status == "Playing" && self.active_player.is_some() {
            self.playback_status = "Paused".into();
            true
        } else {
            false
        }
    }

    pub fn snapshot(&self) -> MediaSnapshot {
        let mut metadata = self.metadata.clone();
        // Never expose raw file paths to locked widgets or the compositor.
        metadata.remove("mpris:artUrl");
        MediaSnapshot {
            locked: self.locked,
            active_player: self.active_player.clone(),
            playback_status: self.playback_status.clone(),
            metadata,
            volume: self.volume,
            sink_present: self.sink_present,
            bt_connected: self.bt_connected,
            artist: String::new(),
            loop_status: self.loop_status.clone(),
            allowed_methods: self.allowed_methods(),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn player_name_exact() {
        assert!(validate_player_name(
            "org.mpris.MediaPlayer2.com.bigos.music"
        ));
        for bad in [
            "org.mpris.MediaPlayer2.*",
            "org.mpris.MediaPlayer2.",
            "org.example.Evil",
            "org.mpris.MediaPlayer2.a/b",
        ] {
            assert!(!validate_player_name(bad), "{bad}");
        }
    }

    #[test]
    fn lock_blocks_raise_openuri_allows_transport() {
        let mut pol = MediaPolicy::default();
        pol.set_active_player(Some("org.mpris.MediaPlayer2.com.bigos.music".into()));
        pol.set_locked(true);
        for allowed in [
            "PlayPause", "Play", "Pause", "Stop", "Next", "Previous", "Seek",
        ] {
            assert!(pol.dispatch(allowed).is_ok(), "{allowed}");
        }
        for blocked in ["Raise", "OpenUri", "Quit", "Fullscreen", "SetPosition"] {
            assert!(pol.dispatch(blocked).is_err(), "{blocked}");
        }
        pol.set_locked(false);
        for allowed in ["Raise", "OpenUri"] {
            assert!(pol.dispatch(allowed).is_ok(), "{allowed}");
        }
    }

    #[test]
    fn snapshot_strips_art_url() {
        let mut pol = MediaPolicy::default();
        let mut meta = Map::new();
        meta.insert("xesam:title".into(), Value::String("T".into()));
        meta.insert(
            "mpris:artUrl".into(),
            Value::String("file:///etc/shadow".into()),
        );
        pol.update_player("Playing", meta);
        let snap = pol.snapshot();
        assert!(!snap.metadata.contains_key("mpris:artUrl"));
        assert_eq!(snap.metadata["xesam:title"], "T");
    }

    #[test]
    fn auto_pause_on_sink_loss_and_bt_disconnect() {
        let mut pol = MediaPolicy::default();
        pol.set_active_player(Some("org.mpris.MediaPlayer2.bigos.worker".into()));
        let mut meta = Map::new();
        meta.insert("xesam:title".into(), Value::String("Song".into()));
        pol.update_player("Playing", meta.clone());
        assert!(pol.on_sink_lost("default-sink-lost"));
        assert_eq!(pol.playback_status, "Paused");
        pol.update_player("Playing", meta);
        assert!(pol.on_bt_disconnect());
        assert_eq!(pol.playback_status, "Paused");
        assert!(!pol.on_bt_disconnect());
    }
}
