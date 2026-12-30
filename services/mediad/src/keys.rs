// SPDX-License-Identifier: GPL-3.0-or-later
//! Hardware volume and Bixby keys.
//!
//! Volume keys adjust the default sink while the session is locked (Denial's
//! native lock-screen path reserves them for call/ring volume). The S9 Bixby
//! key is exposed by the device tree as `KEY_CAMERA`; `bigos-mediad` turns it
//! into PlayPause when a player is active and otherwise brings up the Music
//! app through the signed sandbox launcher.

use std::fs::{self, OpenOptions};
use std::io::Read;
use std::os::fd::AsRawFd;
use std::os::unix::fs::OpenOptionsExt;
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::thread::{self, JoinHandle};
use std::time::Duration;

use tokio::sync::mpsc::UnboundedSender;

use crate::app::{App, PlayerArgs};
use crate::policy::MediaPolicy;

pub const EV_KEY: u16 = 1;
pub const KEY_VOLUMEDOWN: u16 = 114;
pub const KEY_VOLUMEUP: u16 = 115;
/// Bixby on the Galaxy S9 device tree (`wink-key`, stock camera button code).
pub const KEY_CAMERA: u16 = 212;
pub const EVENT_SIZE: usize = 24;
const VOLUME_STEP: &str = "5%";
pub const MUSIC_APP_ID: &str = "com.bigos.music";
const APP_LAUNCHER: &str = "/usr/local/bin/bigos-app-launch";

pub fn bitmap_has(text: &str, code: u32) -> bool {
    let words: Vec<&str> = text.split_whitespace().collect();
    if words.is_empty() {
        return false;
    }
    let index = words.len() as isize - 1 - (code / 64) as isize;
    if index < 0 {
        return false;
    }
    let Ok(word) = u64::from_str_radix(words[index as usize], 16) else {
        return false;
    };
    (word >> (code % 64)) & 1 != 0
}

fn input_device_wanted(keys: &str) -> bool {
    let volume = bitmap_has(keys, KEY_VOLUMEDOWN as u32) && bitmap_has(keys, KEY_VOLUMEUP as u32);
    volume || bitmap_has(keys, KEY_CAMERA as u32)
}

pub fn hardware_input_paths() -> Vec<String> {
    let Ok(entries) = fs::read_dir("/sys/class/input") else {
        return Vec::new();
    };
    let mut out = Vec::new();
    for entry in entries.flatten() {
        let name = entry.file_name();
        let name = name.to_string_lossy();
        let Some(suffix) = name.strip_prefix("event") else {
            continue;
        };
        if suffix.is_empty() || !suffix.chars().all(|c| c.is_ascii_digit()) {
            continue;
        }
        let cap = entry.path().join("device/capabilities/key");
        let Ok(text) = fs::read_to_string(cap) else {
            continue;
        };
        if input_device_wanted(&text) {
            out.push(format!("/dev/input/{name}"));
        }
    }
    out.sort();
    out
}

pub fn decode_events(data: &[u8]) -> Vec<(u16, u16, i32)> {
    let mut out = Vec::new();
    for chunk in data.chunks_exact(EVENT_SIZE) {
        let event_type = u16::from_ne_bytes([chunk[16], chunk[17]]);
        let code = u16::from_ne_bytes([chunk[18], chunk[19]]);
        let value = i32::from_ne_bytes([chunk[20], chunk[21], chunk[22], chunk[23]]);
        out.push((event_type, code, value));
    }
    out
}

pub fn adjust_default_sink(delta: i32) -> bool {
    if delta == 0 {
        return false;
    }
    let step = format!("{VOLUME_STEP}{}", if delta > 0 { '+' } else { '-' });
    let _ = Command::new("wpctl")
        .args(["set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", &step])
        .output();
    if delta > 0 {
        let _ = Command::new("wpctl")
            .args(["set-mute", "@DEFAULT_AUDIO_SINK@", "0"])
            .output();
    }
    true
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum HardwareKey {
    Bixby,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum BixbyAction {
    PlayPause,
    Raise,
    LaunchMusic,
}

/// PlayPause when a player is active, bring it forward when unlocked, or start
/// the Music app when nothing is active.
pub fn bixby_action(policy: &MediaPolicy) -> BixbyAction {
    let active = policy.active_player.is_some();
    match policy.playback_status.as_str() {
        "Playing" | "Paused" if active => BixbyAction::PlayPause,
        _ if active && !policy.locked => BixbyAction::Raise,
        _ => BixbyAction::LaunchMusic,
    }
}

pub async fn launch_music_app() -> bool {
    let mut command = tokio::process::Command::new(APP_LAUNCHER);
    command
        .arg(MUSIC_APP_ID)
        .kill_on_drop(true)
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    match tokio::time::timeout(Duration::from_secs(2), command.status()).await {
        Ok(Ok(status)) => status.success(),
        Ok(Err(err)) => {
            eprintln!("bigos-mediad: launch {MUSIC_APP_ID}: {err}");
            false
        }
        Err(_) => {
            eprintln!("bigos-mediad: launch {MUSIC_APP_ID}: timeout");
            false
        }
    }
}

pub async fn handle_bixby(app: Arc<App>) {
    let action = {
        let policy = app.policy.lock().unwrap();
        bixby_action(&policy)
    };
    let handled = match action {
        BixbyAction::PlayPause => app.dispatch_avrcp("PlayPause", PlayerArgs::None).await,
        BixbyAction::Raise => app.dispatch_avrcp("Raise", PlayerArgs::None).await,
        BixbyAction::LaunchMusic => false,
    };
    if !handled {
        let _ = launch_music_app().await;
    }
}

pub struct HardwareKeyWatcher {
    stop: Arc<AtomicBool>,
    thread: Option<JoinHandle<()>>,
}

impl HardwareKeyWatcher {
    pub fn start(policy: Arc<Mutex<MediaPolicy>>, events: UnboundedSender<HardwareKey>) -> Self {
        let stop = Arc::new(AtomicBool::new(false));
        let stop_thread = stop.clone();
        let thread = thread::Builder::new()
            .name("bigos-hardware-keys".into())
            .spawn(move || run(policy, events, stop_thread))
            .ok();
        Self { stop, thread }
    }

    pub fn stop(&mut self) {
        self.stop.store(true, Ordering::Release);
        if let Some(handle) = self.thread.take() {
            let _ = handle.join();
        }
    }
}

impl Drop for HardwareKeyWatcher {
    fn drop(&mut self) {
        self.stop();
    }
}

fn run(policy: Arc<Mutex<MediaPolicy>>, events: UnboundedSender<HardwareKey>, stop: Arc<AtomicBool>) {
    let paths = hardware_input_paths();
    let mut devices = Vec::new();
    for path in paths {
        match OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_NONBLOCK | libc::O_CLOEXEC)
            .open(&path)
        {
            Ok(file) => devices.push(file),
            Err(_) => continue,
        }
    }
    if devices.is_empty() {
        return;
    }
    let mut fds: Vec<libc::pollfd> = devices
        .iter()
        .map(|file| libc::pollfd {
            fd: file.as_raw_fd(),
            events: libc::POLLIN,
            revents: 0,
        })
        .collect();
    let mut buffer = [0u8; EVENT_SIZE * 32];
    while !stop.load(Ordering::Acquire) {
        for fd in &mut fds {
            fd.revents = 0;
        }
        let ready = unsafe {
            libc::poll(
                fds.as_mut_ptr(),
                fds.len() as libc::nfds_t,
                500,
            )
        };
        if ready <= 0 {
            continue;
        }
        for (index, entry) in fds.iter().enumerate() {
            if entry.revents & libc::POLLIN == 0 {
                continue;
            }
            let Ok(count) = devices[index]
                .read(&mut buffer)
            else {
                continue;
            };
            if count == 0 {
                continue;
            }
            for (event_type, code, value) in decode_events(&buffer[..count]) {
                if event_type != EV_KEY || value != 1 {
                    continue;
                }
                if code == KEY_CAMERA {
                    let _ = events.send(HardwareKey::Bixby);
                    continue;
                }
                if code != KEY_VOLUMEDOWN && code != KEY_VOLUMEUP {
                    continue;
                }
                let locked = policy.lock().map(|s| s.locked).unwrap_or(true);
                if !locked {
                    continue;
                }
                let _ = adjust_default_sink(if code == KEY_VOLUMEUP { 1 } else { -1 });
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::Map;

    #[test]
    fn linux_key_capability_bitmap() {
        let bitmap = "100000 0 1c000000000000 0";
        assert!(bitmap_has(bitmap, 114));
        assert!(bitmap_has(bitmap, 115));
        assert!(bitmap_has(bitmap, 116));
        assert!(bitmap_has(bitmap, 212));
        assert!(!bitmap_has(bitmap, 113));
        assert!(!bitmap_has("", 114));
        assert!(input_device_wanted(bitmap));
        assert!(input_device_wanted("100000 0 0 0"));
        assert!(input_device_wanted("0 0 1c000000000000 0"));
        assert!(!input_device_wanted("0 0 0 0"));
    }

    #[test]
    fn decode_input_events() {
        let mut raw = vec![0u8; EVENT_SIZE * 3];
        raw[16..18].copy_from_slice(&EV_KEY.to_ne_bytes());
        raw[18..20].copy_from_slice(&KEY_VOLUMEUP.to_ne_bytes());
        raw[20..24].copy_from_slice(&1i32.to_ne_bytes());
        raw[EVENT_SIZE + 16..EVENT_SIZE + 18].copy_from_slice(&EV_KEY.to_ne_bytes());
        raw[EVENT_SIZE + 18..EVENT_SIZE + 20].copy_from_slice(&KEY_VOLUMEDOWN.to_ne_bytes());
        raw[EVENT_SIZE * 2 + 16..EVENT_SIZE * 2 + 18].copy_from_slice(&EV_KEY.to_ne_bytes());
        raw[EVENT_SIZE * 2 + 18..EVENT_SIZE * 2 + 20].copy_from_slice(&KEY_CAMERA.to_ne_bytes());
        raw[EVENT_SIZE * 2 + 20..EVENT_SIZE * 2 + 24].copy_from_slice(&1i32.to_ne_bytes());
        assert_eq!(
            decode_events(&raw),
            vec![
                (EV_KEY, KEY_VOLUMEUP, 1),
                (EV_KEY, KEY_VOLUMEDOWN, 0),
                (EV_KEY, KEY_CAMERA, 1),
            ]
        );
    }

    #[test]
    fn bixby_action_follows_playback_and_lock_state() {
        let mut pol = MediaPolicy::default();
        assert_eq!(bixby_action(&pol), BixbyAction::LaunchMusic);

        pol.set_active_player(Some("org.mpris.MediaPlayer2.com.bigos.music".into()));
        pol.set_locked(false);
        assert_eq!(bixby_action(&pol), BixbyAction::Raise);

        pol.set_locked(true);
        assert_eq!(bixby_action(&pol), BixbyAction::LaunchMusic);

        pol.update_player("Paused", Map::new());
        assert_eq!(bixby_action(&pol), BixbyAction::PlayPause);

        pol.update_player("Playing", Map::new());
        assert_eq!(bixby_action(&pol), BixbyAction::PlayPause);

        pol.set_locked(false);
        assert_eq!(bixby_action(&pol), BixbyAction::PlayPause);
    }
}
