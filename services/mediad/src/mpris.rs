// SPDX-License-Identifier: GPL-3.0-or-later
//! Session-bus MPRIS discovery, metadata tracking and transport forwarding.

use std::collections::HashMap;
use std::num::NonZeroUsize;
use std::sync::Arc;
use std::time::Duration;

use futures_util::{FutureExt, StreamExt};
use serde_json::{Map, Value};
use zbus::{MatchRule, MessageStream, OwnedVariant};

use crate::app::{
    list_mpris_players, owned_variant_to_json, owned_variant_to_string, App, DBUS_IFACE,
    DBUS_PATH, DBUS_PROPERTIES, DBUS_SERVICE, MPRIS_PATH, MPRIS_PLAYER_IFACE,
    TRUSTED_MPRIS_PREFIX,
};

pub async fn run_mpris(
    app: Arc<App>,
    ready: Option<tokio::sync::oneshot::Sender<()>>,
) {
    let conn = app.session.clone();
    let name_rule = match MatchRule::builder()
        .msg_type(zbus::message::Type::Signal)
        .sender(DBUS_SERVICE)
        .interface(DBUS_IFACE)
        .member("NameOwnerChanged")
        .path(DBUS_PATH)
        .build()
    {
        Ok(rule) => rule,
        Err(err) => {
            eprintln!("bigos-mediad: mpris NameOwnerChanged rule: {err}");
            return;
        }
    };
    let props_rule = match MatchRule::builder()
        .msg_type(zbus::message::Type::Signal)
        .interface(DBUS_PROPERTIES)
        .member("PropertiesChanged")
        .path(MPRIS_PATH)
        .build()
    {
        Ok(rule) => rule,
        Err(err) => {
            eprintln!("bigos-mediad: mpris PropertiesChanged rule: {err}");
            return;
        }
    };
    let Some(limit) = NonZeroUsize::new(16) else {
        return;
    };
    let mut name_stream = match MessageStream::for_match_rule(name_rule, &conn, Some(limit)).await {
        Ok(stream) => stream,
        Err(err) => {
            eprintln!("bigos-mediad: mpris NameOwnerChanged stream: {err}");
            return;
        }
    };
    let mut props_stream = match MessageStream::for_match_rule(props_rule, &conn, Some(limit)).await {
        Ok(stream) => stream,
        Err(err) => {
            eprintln!("bigos-mediad: mpris PropertiesChanged stream: {err}");
            return;
        }
    };
    let mut last_players: Vec<String> = Vec::new();
    refresh_players(&app, &mut last_players).await;
    if let Some(ready) = ready {
        let _ = ready.send(());
    }
    loop {
        futures::select! {
            message = name_stream.next().fuse() => {
                let Some(Ok(message)) = message else {
                    break;
                };
                let body = message.body();
                let parsed: Result<(String, String, String), _> = body.deserialize();
                let Ok((name, _old, _new)) = parsed else {
                    continue;
                };
                if !name.starts_with(TRUSTED_MPRIS_PREFIX) {
                    continue;
                }
                refresh_players(&app, &mut last_players).await;
            }
            message = props_stream.next().fuse() => {
                let Some(Ok(message)) = message else {
                    break;
                };
                let body = message.body();
                let parsed: Result<(String, HashMap<String, OwnedVariant>, Vec<String>), _> =
                    body.deserialize();
                let Ok((interface, _changed, _invalidated)) = parsed else {
                    continue;
                };
                if interface == MPRIS_PLAYER_IFACE {
                    refresh_active_player(&app).await;
                }
            }
        }
    }
}

async fn refresh_players(app: &Arc<App>, last_players: &mut Vec<String>) {
    let valid = list_mpris_players(&app.session)
        .await
        .unwrap_or_else(|| last_players.clone());
    if valid != *last_players {
        *last_players = valid.clone();
        let (old_status, old_metadata) = {
            let policy = app.policy.lock().unwrap();
            (policy.playback_status.clone(), policy.metadata.clone())
        };
        {
            let mut policy = app.policy.lock().unwrap();
            let active_valid = policy
                .active_player
                .as_ref()
                .is_some_and(|active| valid.contains(active));
            if !active_valid {
                policy.set_active_player(valid.first().cloned());
            }
        }
        let (new_status, new_metadata) = {
            let policy = app.policy.lock().unwrap();
            (policy.playback_status.clone(), policy.metadata.clone())
        };
        let mut changed: Vec<&str> = Vec::new();
        if new_status != old_status {
            changed.push("PlaybackStatus");
        }
        if new_metadata != old_metadata {
            changed.push("Metadata");
        }
        if !changed.is_empty() {
            app.emit_avrcp_changed(&changed).await;
        }
    }
    let has_active = app.policy.lock().unwrap().active_player.is_some();
    if has_active {
        refresh_active_player(app).await;
    }
}

async fn refresh_active_player(app: &Arc<App>) {
    let player = {
        let policy = app.policy.lock().unwrap();
        policy.active_player.clone()
    };
    let Some(player) = player else {
        return;
    };
    let fut = app.session.call_method(
        Some(player.as_str()),
        MPRIS_PATH,
        Some(DBUS_PROPERTIES),
        "GetAll",
        &MPRIS_PLAYER_IFACE,
    );
    let reply = match tokio::time::timeout(Duration::from_millis(1000), fut).await {
        Ok(Ok(reply)) => reply,
        _ => return,
    };
    let props: HashMap<String, OwnedVariant> = match reply.body().deserialize() {
        Ok(props) => props,
        Err(_) => return,
    };
    let status = props
        .get("PlaybackStatus")
        .and_then(owned_variant_to_string)
        .unwrap_or_default();
    let metadata: Map<String, Value> = match props.get("Metadata").map(owned_variant_to_json) {
        Some(Value::Object(map)) => map,
        _ => Map::new(),
    };
    let (old_status, old_metadata) = {
        let policy = app.policy.lock().unwrap();
        (policy.playback_status.clone(), policy.metadata.clone())
    };
    if (!status.is_empty() && status != old_status) || metadata != old_metadata {
        let (new_status, new_metadata) = {
            let mut policy = app.policy.lock().unwrap();
            if !status.is_empty() {
                policy.update_player(&status, metadata.clone());
            } else if !metadata.is_empty() {
                policy.metadata = metadata;
            }
            (policy.playback_status.clone(), policy.metadata.clone())
        };
        let mut changed: Vec<&str> = Vec::new();
        if new_status != old_status {
            changed.push("PlaybackStatus");
        }
        if new_metadata != old_metadata {
            changed.push("Metadata");
        }
        if !changed.is_empty() {
            app.emit_avrcp_changed(&changed).await;
        }
    }
}
