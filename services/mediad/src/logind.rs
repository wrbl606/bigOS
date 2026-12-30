// SPDX-License-Identifier: GPL-3.0-or-later
//! Lock state from logind's session `LockedHint`, with the legacy marker as
//! fallback (the marker poll lives in `main.rs`).

use std::collections::HashMap;
use std::num::NonZeroUsize;
use std::sync::Arc;
use std::time::Duration;

use futures_util::{FutureExt, StreamExt};
use zbus::{MatchRule, MessageStream, OwnedObjectPath, OwnedVariant};

use crate::app::{
    App, DBUS_PROPERTIES, LOGIN1_MANAGER_IFACE, LOGIN1_PATH, LOGIN1_SERVICE,
    LOGIN1_SESSION_IFACE,
};

pub async fn setup_session(app: &Arc<App>) -> Option<OwnedObjectPath> {
    let path = find_session_path(app).await?;
    read_locked_hint(app, &path).await;
    Some(path)
}

async fn find_session_path(app: &Arc<App>) -> Option<OwnedObjectPath> {
    let system = app.system.as_ref()?;
    let fut = system.call_method(
        Some(LOGIN1_SERVICE),
        LOGIN1_PATH,
        Some(LOGIN1_MANAGER_IFACE),
        "ListSessions",
        &(),
    );
    let reply = tokio::time::timeout(Duration::from_millis(1000), fut)
        .await
        .ok()?
        .ok()?;
    let sessions: Vec<(String, u32, String, String, OwnedObjectPath)> =
        reply.body().deserialize().ok()?;
    let uid = unsafe { libc::getuid() };
    let mut chosen = None;
    let mut fallback = None;
    for (_sid, session_uid, _user, seat, path) in sessions {
        if session_uid != uid {
            continue;
        }
        if !seat.is_empty() {
            chosen = Some(path);
            break;
        }
        if fallback.is_none() {
            fallback = Some(path);
        }
    }
    chosen.or(fallback)
}

async fn read_locked_hint(app: &Arc<App>, path: &OwnedObjectPath) {
    let Some(system) = app.system.as_ref() else {
        return;
    };
    let fut = system.call_method(
        Some(LOGIN1_SERVICE),
        path.as_str(),
        Some(DBUS_PROPERTIES),
        "Get",
        &(LOGIN1_SESSION_IFACE, "LockedHint"),
    );
    let reply = match tokio::time::timeout(Duration::from_millis(1000), fut).await {
        Ok(Ok(reply)) => reply,
        _ => return,
    };
    let value: OwnedVariant = match reply.body().deserialize() {
        Ok(value) => value,
        Err(_) => return,
    };
    if let Ok(locked) = bool::try_from(&value) {
        app.set_logind_locked(locked);
    }
}

fn handle_properties_changed(
    app: &Arc<App>,
    body: &zbus::message::Body,
    path: &OwnedObjectPath,
) -> Option<bool> {
    let parsed: Result<(String, HashMap<String, OwnedVariant>, Vec<String>), _> =
        body.deserialize();
    let Ok((interface, changed, invalidated)) = parsed else {
        return None;
    };
    if interface != LOGIN1_SESSION_IFACE {
        return None;
    }
    if let Some(value) = changed.get("LockedHint") {
        if let Ok(locked) = bool::try_from(value) {
            app.set_logind_locked(locked);
        }
        return None;
    }
    if invalidated.iter().any(|name| name == "LockedHint") {
        let app = app.clone();
        let path = path.clone();
        tokio::spawn(async move {
            read_locked_hint(&app, &path).await;
        });
    }
    None
}

pub async fn run_logind(app: Arc<App>, initial_path: Option<OwnedObjectPath>) {
    let mut path = initial_path;
    loop {
        if app.system.is_none() {
            return;
        }
        if path.is_none() {
            if let Some(found) = setup_session(&app).await {
                path = Some(found);
                continue;
            }
            tokio::time::sleep(Duration::from_secs(2)).await;
            continue;
        }
        let Some(system) = app.system.as_ref().cloned() else {
            return;
        };
        let current = path.clone().unwrap();
        let rule = match MatchRule::builder()
            .msg_type(zbus::message::Type::Signal)
            .interface(DBUS_PROPERTIES)
            .member("PropertiesChanged")
            .path(current.as_str())
            .build()
        {
            Ok(rule) => rule,
            Err(err) => {
                eprintln!("bigos-mediad: logind PropertiesChanged rule: {err}");
                tokio::time::sleep(Duration::from_secs(2)).await;
                continue;
            }
        };
        let mut stream = match MessageStream::for_match_rule(
            rule,
            &system,
            NonZeroUsize::new(16),
        )
        .await
        {
            Ok(stream) => stream,
            Err(_) => {
                tokio::time::sleep(Duration::from_secs(2)).await;
                continue;
            }
        };
        loop {
            futures::select! {
                message = stream.next().fuse() => {
                    match message {
                        Some(Ok(message)) => {
                            handle_properties_changed(&app, &message.body(), &current);
                        }
                        _ => break,
                    }
                }
                _ = tokio::time::sleep(Duration::from_secs(5)).fuse() => {
                    read_locked_hint(&app, &current).await;
                }
            }
        }
        tokio::time::sleep(Duration::from_secs(1)).await;
    }
}
