// SPDX-License-Identifier: GPL-3.0-or-later
//! AVRCP target bridge: exports an MPRIS Player on the system bus and
//! registers it with BlueZ (`org.bluez.Media1.RegisterPlayer`).

use std::collections::HashMap;
use std::num::NonZeroUsize;
use std::sync::atomic::Ordering;
use std::sync::Arc;
use std::time::Duration;

use futures_util::{FutureExt, StreamExt};
use serde_json::Value;
use zbus::message::Header;
use zbus::{
    fdo, interface, DBusError, MatchRule, MessageStream, OwnedObjectPath, OwnedVariant, Variant,
};

use crate::app::{App, PlayerArgs, AVRCP_OBJECT_PATH, BLUEZ_SERVICE};

#[derive(Debug, DBusError)]
#[zbus(prefix = "org.mpris.MediaPlayer2.Error")]
pub enum AvrcpError {
    #[zbus(error)]
    ZBus(zbus::Error),
    NotSupported(String),
}

impl AvrcpError {
    fn access_denied(message: &str) -> Self {
        Self::ZBus(zbus::Error::FDO(Box::new(fdo::Error::AccessDenied(
            message.to_string(),
        ))))
    }
}

fn ov_string(value: impl Into<String>) -> OwnedVariant {
    let variant: Variant<'static> = Variant::from(value.into());
    OwnedVariant::try_from(variant).expect("owned string variant")
}

fn ov_strings(values: Vec<String>) -> OwnedVariant {
    let variant: Variant<'static> = Variant::from(values);
    OwnedVariant::try_from(variant).expect("owned string array variant")
}

fn truncate_text(value: &str, limit: usize) -> String {
    value.chars().take(limit).collect()
}

fn string_list(value: Option<&Value>, limit: usize) -> Vec<String> {
    let items: Vec<String> = match value {
        Some(Value::String(text)) => vec![text.clone()],
        Some(Value::Array(items)) => items
            .iter()
            .filter_map(|item| match item {
                Value::String(text) => Some(text.clone()),
                Value::Number(number) => Some(number.to_string()),
                _ => None,
            })
            .collect(),
        _ => Vec::new(),
    };
    items
        .into_iter()
        .take(8)
        .map(|item| truncate_text(&item, limit))
        .collect()
}

/// MPRIS metadata fields BlueZ's AVRCP bridge accepts, with bounded text and
/// numeric tags. Artwork URLs and arbitrary MPRIS keys never cross onto the
/// system bus.
pub fn avrcp_metadata_fields(metadata: &serde_json::Map<String, Value>) -> HashMap<String, OwnedVariant> {
    let mut fields = HashMap::new();
    if let Some(Value::String(title)) = metadata.get("xesam:title") {
        fields.insert("xesam:title".into(), ov_string(truncate_text(title, 512)));
    }
    let artists = string_list(metadata.get("xesam:artist"), 256);
    if !artists.is_empty() {
        fields.insert("xesam:artist".into(), ov_strings(artists));
    }
    if let Some(Value::String(album)) = metadata.get("xesam:album") {
        fields.insert("xesam:album".into(), ov_string(truncate_text(album, 512)));
    }
    let genres = string_list(metadata.get("xesam:genre"), 128);
    if !genres.is_empty() {
        fields.insert("xesam:genre".into(), ov_strings(genres));
    }
    if let Some(length) = metadata.get("mpris:length") {
        let number = match length {
            Value::Number(number) => number.as_i64().or_else(|| number.as_f64().map(|v| v as i64)),
            _ => None,
        };
        if let Some(length) = number {
            fields.insert("mpris:length".into(), OwnedVariant::from(length));
        }
    }
    if let Some(Value::Number(track)) = metadata.get("xesam:trackNumber") {
        if let Some(track) = track.as_i64().and_then(|v| i32::try_from(v).ok()) {
            fields.insert("xesam:trackNumber".into(), OwnedVariant::from(track));
        }
    }
    fields
}

pub fn sanitized_status(status: &str) -> &str {
    match status {
        "Playing" | "Paused" | "Stopped" => status,
        _ => "Stopped",
    }
}

pub fn sanitized_loop_status(status: &str) -> &str {
    match status {
        "None" | "Track" | "Playlist" => status,
        _ => "None",
    }
}

pub fn avrcp_properties(policy: &crate::policy::MediaPolicy) -> HashMap<String, OwnedVariant> {
    let metadata = avrcp_metadata_fields(&policy.metadata);
    let metadata_variant: Variant<'static> = Variant::from(metadata);
    let metadata_owned =
        OwnedVariant::try_from(metadata_variant).expect("owned metadata variant");
    let mut props = HashMap::new();
    props.insert(
        "PlaybackStatus".into(),
        ov_string(sanitized_status(&policy.playback_status)),
    );
    props.insert(
        "LoopStatus".into(),
        ov_string(sanitized_loop_status(&policy.loop_status)),
    );
    props.insert("Rate".into(), OwnedVariant::from(1.0f64));
    props.insert("Shuffle".into(), OwnedVariant::from(false));
    props.insert("Metadata".into(), metadata_owned);
    props.insert("Volume".into(), OwnedVariant::from(policy.volume));
    props.insert("Position".into(), OwnedVariant::from(0i64));
    props.insert("MinimumRate".into(), OwnedVariant::from(1.0f64));
    props.insert("MaximumRate".into(), OwnedVariant::from(1.0f64));
    props.insert("CanGoNext".into(), OwnedVariant::from(true));
    props.insert("CanGoPrevious".into(), OwnedVariant::from(true));
    props.insert("CanPlay".into(), OwnedVariant::from(true));
    props.insert("CanPause".into(), OwnedVariant::from(true));
    props.insert("CanSeek".into(), OwnedVariant::from(true));
    props.insert("CanControl".into(), OwnedVariant::from(true));
    props.insert("Identity".into(), ov_string("bigOS Media"));
    props
}

pub struct AvrcpPlayer {
    app: Arc<App>,
}

impl AvrcpPlayer {
    fn check_sender(&self, header: &Header<'_>) -> Result<(), AvrcpError> {
        let owner = self.app.bluez_owner.lock().unwrap().clone();
        let sender = header.sender().map(|name| name.to_string());
        match (owner, sender) {
            (Some(owner), Some(sender)) if owner == sender => Ok(()),
            _ => Err(AvrcpError::access_denied("untrusted caller")),
        }
    }

    async fn dispatch(&self, method: &str, args: PlayerArgs) -> Result<(), AvrcpError> {
        if self.app.dispatch_avrcp(method, args).await {
            Ok(())
        } else {
            Err(AvrcpError::NotSupported("operation unavailable".into()))
        }
    }
}

#[interface(name = "org.mpris.MediaPlayer2.Player")]
impl AvrcpPlayer {
    async fn play(&self, #[zbus(header)] header: Header<'_>) -> Result<(), AvrcpError> {
        self.check_sender(&header)?;
        self.dispatch("Play", PlayerArgs::None).await
    }

    async fn pause(&self, #[zbus(header)] header: Header<'_>) -> Result<(), AvrcpError> {
        self.check_sender(&header)?;
        self.dispatch("Pause", PlayerArgs::None).await
    }

    async fn play_pause(&self, #[zbus(header)] header: Header<'_>) -> Result<(), AvrcpError> {
        self.check_sender(&header)?;
        self.dispatch("PlayPause", PlayerArgs::None).await
    }

    async fn stop(&self, #[zbus(header)] header: Header<'_>) -> Result<(), AvrcpError> {
        self.check_sender(&header)?;
        self.dispatch("Stop", PlayerArgs::None).await
    }

    async fn next(&self, #[zbus(header)] header: Header<'_>) -> Result<(), AvrcpError> {
        self.check_sender(&header)?;
        self.dispatch("Next", PlayerArgs::None).await
    }

    async fn previous(&self, #[zbus(header)] header: Header<'_>) -> Result<(), AvrcpError> {
        self.check_sender(&header)?;
        self.dispatch("Previous", PlayerArgs::None).await
    }

    async fn seek(
        &self,
        offset: i64,
        #[zbus(header)] header: Header<'_>,
    ) -> Result<(), AvrcpError> {
        self.check_sender(&header)?;
        self.dispatch("Seek", PlayerArgs::Seek(offset)).await
    }

    async fn set_position(
        &self,
        track_id: OwnedObjectPath,
        position: i64,
        #[zbus(header)] header: Header<'_>,
    ) -> Result<(), AvrcpError> {
        self.check_sender(&header)?;
        self.dispatch("SetPosition", PlayerArgs::SetPosition(track_id, position))
            .await
    }

    #[zbus(property(emits_changed_signal = "false"))]
    fn playback_status(&self) -> String {
        let policy = self.app.policy.lock().unwrap();
        sanitized_status(&policy.playback_status).to_string()
    }

    #[zbus(property(emits_changed_signal = "false"))]
    fn loop_status(&self) -> String {
        let policy = self.app.policy.lock().unwrap();
        sanitized_loop_status(&policy.loop_status).to_string()
    }

    #[zbus(property(emits_changed_signal = "false"))]
    fn rate(&self) -> f64 {
        1.0
    }

    #[zbus(property(emits_changed_signal = "false"))]
    fn shuffle(&self) -> bool {
        false
    }

    #[zbus(property(emits_changed_signal = "false"))]
    fn metadata(&self) -> HashMap<String, OwnedVariant> {
        let policy = self.app.policy.lock().unwrap();
        avrcp_metadata_fields(&policy.metadata)
    }

    #[zbus(property(emits_changed_signal = "false"))]
    fn volume(&self) -> f64 {
        self.app.policy.lock().unwrap().volume
    }

    #[zbus(property(emits_changed_signal = "false"))]
    fn position(&self) -> i64 {
        0
    }

    #[zbus(property(emits_changed_signal = "false"))]
    fn minimum_rate(&self) -> f64 {
        1.0
    }

    #[zbus(property(emits_changed_signal = "false"))]
    fn maximum_rate(&self) -> f64 {
        1.0
    }

    #[zbus(property(emits_changed_signal = "false"))]
    fn can_go_next(&self) -> bool {
        true
    }

    #[zbus(property(emits_changed_signal = "false"))]
    fn can_go_previous(&self) -> bool {
        true
    }

    #[zbus(property(emits_changed_signal = "false"))]
    fn can_play(&self) -> bool {
        true
    }

    #[zbus(property(emits_changed_signal = "false"))]
    fn can_pause(&self) -> bool {
        true
    }

    #[zbus(property(emits_changed_signal = "false"))]
    fn can_seek(&self) -> bool {
        true
    }

    #[zbus(property(emits_changed_signal = "false"))]
    fn can_control(&self) -> bool {
        true
    }

    #[zbus(property(emits_changed_signal = "false"))]
    fn identity(&self) -> String {
        "bigOS Media".into()
    }
}

pub async fn run_avrcp(app: Arc<App>) {
    let Some(system) = app.system.as_ref().cloned() else {
        return;
    };
    if let Err(err) = system
        .object_server()
        .at(
            AVRCP_OBJECT_PATH,
            AvrcpPlayer { app: app.clone() },
        )
        .await
    {
        eprintln!("bigos-mediad: avrcp export failed: {err}");
        return;
    }
    app.avrcp_exported.store(true, Ordering::Release);
    let rule = match MatchRule::builder()
        .msg_type(zbus::message::Type::Signal)
        .sender("org.freedesktop.DBus")
        .interface("org.freedesktop.DBus")
        .member("NameOwnerChanged")
        .path("/org/freedesktop/DBus")
        .build()
    {
        Ok(rule) => rule,
        Err(err) => {
            eprintln!("bigos-mediad: avrcp NameOwnerChanged rule: {err}");
            return;
        }
    };
    let mut stream = match MessageStream::for_match_rule(
        rule,
        &system,
        NonZeroUsize::new(8),
    )
    .await
    {
        Ok(stream) => stream,
        Err(err) => {
            eprintln!("bigos-mediad: avrcp NameOwnerChanged stream: {err}");
            return;
        }
    };
    app.lookup_bluez_owner().await;
    if app.bluez_owner.lock().unwrap().is_some() {
        app.register_players().await;
    }
    loop {
        futures::select! {
            message = stream.next().fuse() => {
                let Some(Ok(message)) = message else {
                    break;
                };
                let body = message.body();
                let parsed: Result<(String, String, String), _> = body.deserialize();
                let Ok((name, _old, new)) = parsed else {
                    continue;
                };
                if name != BLUEZ_SERVICE {
                    continue;
                }
                app.registered_adapters.lock().unwrap().clear();
                *app.bluez_owner.lock().unwrap() = if new.is_empty() { None } else { Some(new) };
                if app.bluez_owner.lock().unwrap().is_some() {
                    app.register_players().await;
                }
            }
            _ = tokio::time::sleep(Duration::from_secs(2)).fuse() => {
                let need_retry = app.bluez_owner.lock().unwrap().is_none()
                    || app.registered_adapters.lock().unwrap().is_empty();
                if need_retry {
                    if app.bluez_owner.lock().unwrap().is_none() {
                        app.lookup_bluez_owner().await;
                    }
                    if app.bluez_owner.lock().unwrap().is_some()
                        && app.registered_adapters.lock().unwrap().is_empty()
                    {
                        app.register_players().await;
                    }
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::app::owned_variant_to_string;
    use serde_json::{json, Map, Value};

    #[test]
    fn metadata_fields_are_bounded_and_typed() {
        let mut metadata = Map::new();
        metadata.insert("xesam:title".into(), json!("Track"));
        metadata.insert("xesam:artist".into(), json!(["Artist", 7]));
        metadata.insert("xesam:album".into(), json!("Album"));
        metadata.insert("xesam:genre".into(), json!(["Pop"]));
        metadata.insert("mpris:length".into(), json!(123000000));
        metadata.insert("xesam:trackNumber".into(), json!(4));
        metadata.insert("mpris:artUrl".into(), json!("file:///etc/shadow"));
        metadata.insert("xesam:url".into(), json!("file:///secret"));
        let fields = avrcp_metadata_fields(&metadata);
        assert_eq!(
            owned_variant_to_string(&fields["xesam:title"]).unwrap(),
            "Track"
        );
        let artists: Vec<String> = fields["xesam:artist"].clone().try_into().unwrap();
        assert_eq!(artists, vec!["Artist".to_string(), "7".to_string()]);
        let genres: Vec<String> = fields["xesam:genre"].clone().try_into().unwrap();
        assert_eq!(genres, vec!["Pop".to_string()]);
        assert_eq!(i64::try_from(&fields["mpris:length"]).unwrap(), 123000000);
        assert_eq!(i32::try_from(&fields["xesam:trackNumber"]).unwrap(), 4);
        assert!(!fields.contains_key("mpris:artUrl"));
        assert!(!fields.contains_key("xesam:url"));
    }

    #[test]
    fn properties_map_metadata_and_capabilities() {
        let mut policy = crate::policy::MediaPolicy::default();
        let mut metadata = Map::new();
        metadata.insert("xesam:title".into(), Value::String("Track".into()));
        metadata.insert(
            "xesam:artist".into(),
            Value::Array(vec![Value::String("Artist".into())]),
        );
        metadata.insert("mpris:length".into(), json!(5000000));
        metadata.insert(
            "mpris:artUrl".into(),
            Value::String("file:///etc/shadow".into()),
        );
        policy.update_player("Playing", metadata);
        let props = avrcp_properties(&policy);
        assert_eq!(
            owned_variant_to_string(&props["PlaybackStatus"]).unwrap(),
            "Playing"
        );
        assert!(bool::try_from(&props["CanControl"]).unwrap());
        assert!(bool::try_from(&props["CanPlay"]).unwrap());
        assert!(bool::try_from(&props["CanPause"]).unwrap());
        let json = crate::app::owned_variant_to_json(&props["Metadata"]);
        assert_eq!(json["xesam:title"], Value::String("Track".into()));
        assert!(json.get("mpris:artUrl").is_none());
        let raw: Variant<'_> = props["Metadata"].clone().into();
        let meta = match raw {
            Variant::Dict(dict) => dict,
            other => panic!("unexpected metadata variant: {other:?}"),
        };
        let mut names: Vec<String> = meta
            .iter()
            .map(|(key, _value)| match key {
                Variant::Str(text) => text.as_str().to_string(),
                _ => String::new(),
            })
            .collect();
        names.sort();
        assert_eq!(
            names,
            vec![
                "mpris:length".to_string(),
                "xesam:artist".to_string(),
                "xesam:title".to_string(),
            ]
        );
    }
}
