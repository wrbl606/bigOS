// SPDX-License-Identifier: GPL-3.0-or-later
//! Shared daemon state and D-Bus calls used by the watchers and AVRCP bridge.

use std::collections::{HashMap, HashSet};
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use serde_json::{Map, Value};
use zbus::fdo::ManagedObjects;
use zbus::{Connection, ObjectPath, OwnedObjectPath, OwnedVariant, Variant};

use crate::policy::{validate_player_name, MediaPolicy};

pub const TRUSTED_MPRIS_PREFIX: &str = "org.mpris.MediaPlayer2.";
pub const MPRIS_PATH: &str = "/org/mpris/MediaPlayer2";
pub const MPRIS_PLAYER_IFACE: &str = "org.mpris.MediaPlayer2.Player";
pub const DBUS_SERVICE: &str = "org.freedesktop.DBus";
pub const DBUS_PATH: &str = "/org/freedesktop/DBus";
pub const DBUS_IFACE: &str = "org.freedesktop.DBus";
pub const DBUS_PROPERTIES: &str = "org.freedesktop.DBus.Properties";
pub const BLUEZ_SERVICE: &str = "org.bluez";
pub const BLUEZ_MEDIA_IFACE: &str = "org.bluez.Media1";
pub const BLUEZ_ADAPTER_IFACE: &str = "org.bluez.Adapter1";
pub const BLUEZ_DEVICE_IFACE: &str = "org.bluez.Device1";
pub const OBJECT_MANAGER_IFACE: &str = "org.freedesktop.DBus.ObjectManager";
pub const AVRCP_OBJECT_PATH: &str = "/org/bigos/mediad/Player";
pub const LOGIN1_SERVICE: &str = "org.freedesktop.login1";
pub const LOGIN1_PATH: &str = "/org/freedesktop/login1";
pub const LOGIN1_MANAGER_IFACE: &str = "org.freedesktop.login1.Manager";
pub const LOGIN1_SESSION_IFACE: &str = "org.freedesktop.login1.Session";

pub enum PlayerArgs {
    None,
    Seek(i64),
    SetPosition(OwnedObjectPath, i64),
}

pub struct App {
    pub policy: Arc<Mutex<MediaPolicy>>,
    pub session: Connection,
    pub system: Option<Connection>,
    pub lock_marker: PathBuf,
    pub logind_locked: Mutex<Option<bool>>,
    pub bluez_owner: Mutex<Option<String>>,
    pub registered_adapters: Mutex<HashSet<String>>,
    pub avrcp_exported: AtomicBool,
}

impl App {
    pub fn refresh_lock(&self) {
        let marker = self.lock_marker.exists();
        let hint = *self.logind_locked.lock().unwrap();
        let locked = marker || hint.unwrap_or(false);
        let mut policy = self.policy.lock().unwrap();
        policy.set_locked(locked);
    }

    pub fn set_logind_locked(&self, locked: bool) {
        *self.logind_locked.lock().unwrap() = Some(locked);
        self.refresh_lock();
    }

    pub async fn call_active(&self, method: &str, args: PlayerArgs) -> bool {
        let player = {
            let policy = self.policy.lock().unwrap();
            policy.active_player.clone()
        };
        let Some(player) = player else {
            return false;
        };
        let fut = async {
            match args {
                PlayerArgs::None => {
                    self.session
                        .call_method(
                            Some(player.as_str()),
                            MPRIS_PATH,
                            Some(MPRIS_PLAYER_IFACE),
                            method,
                            &(),
                        )
                        .await
                }
                PlayerArgs::Seek(offset) => {
                    self.session
                        .call_method(
                            Some(player.as_str()),
                            MPRIS_PATH,
                            Some(MPRIS_PLAYER_IFACE),
                            method,
                            &offset,
                        )
                        .await
                }
                PlayerArgs::SetPosition(track_id, position) => {
                    self.session
                        .call_method(
                            Some(player.as_str()),
                            MPRIS_PATH,
                            Some(MPRIS_PLAYER_IFACE),
                            method,
                            &(&track_id, position),
                        )
                        .await
                }
            }
        };
        matches!(
            tokio::time::timeout(Duration::from_millis(1000), fut).await,
            Ok(Ok(_))
        )
    }

    pub async fn dispatch_avrcp(&self, method: &str, args: PlayerArgs) -> bool {
        {
            let policy = self.policy.lock().unwrap();
            if policy.dispatch(method).is_err() {
                return false;
            }
        }
        self.call_active(method, args).await
    }

    pub async fn pause_active(&self) {
        let _ = self.call_active("Pause", PlayerArgs::None).await;
    }

    pub async fn emit_avrcp_changed(&self, names: &[&str]) {
        let Some(system) = &self.system else {
            return;
        };
        if !self.avrcp_exported.load(Ordering::Acquire) {
            return;
        }
        let props = {
            let policy = self.policy.lock().unwrap();
            crate::avrcp::avrcp_properties(&policy)
        };
        let mut changed = HashMap::new();
        for name in names {
            if let Some(value) = props.get(*name) {
                changed.insert((*name).to_string(), value.clone());
            }
        }
        if changed.is_empty() {
            return;
        }
        let body = (MPRIS_PLAYER_IFACE, changed, Vec::<&str>::new());
        let fut = system.emit_signal(
            None::<&str>,
            AVRCP_OBJECT_PATH,
            DBUS_PROPERTIES,
            "PropertiesChanged",
            &body,
        );
        let _ = tokio::time::timeout(Duration::from_millis(1000), fut).await;
    }

    pub async fn lookup_bluez_owner(&self) {
        let Some(system) = &self.system else {
            return;
        };
        let owner = get_name_owner(system, BLUEZ_SERVICE).await;
        *self.bluez_owner.lock().unwrap() = owner;
    }

    pub async fn register_players(&self) {
        let Some(system) = &self.system else {
            return;
        };
        if self.bluez_owner.lock().unwrap().is_none() {
            return;
        }
        let Some(objects) = get_managed_objects(system).await else {
            return;
        };
        let mut adapters: Vec<String> = objects
            .iter()
            .filter(|(_path, interfaces)| {
                interfaces
                    .keys()
                    .any(|iface| iface.as_str() == BLUEZ_ADAPTER_IFACE)
            })
            .map(|(path, _interfaces)| path.as_str().to_string())
            .collect();
        adapters.sort();
        if adapters.is_empty() {
            return;
        }
        let props = {
            let policy = self.policy.lock().unwrap();
            crate::avrcp::avrcp_properties(&policy)
        };
        for adapter in adapters {
            if self.registered_adapters.lock().unwrap().contains(&adapter) {
                continue;
            }
            let path = ObjectPath::from_static_str_unchecked(AVRCP_OBJECT_PATH);
            let body = (path, props.clone());
            let result = tokio::time::timeout(
                Duration::from_millis(1000),
                system.call_method(
                    Some(BLUEZ_SERVICE),
                    adapter.as_str(),
                    Some(BLUEZ_MEDIA_IFACE),
                    "RegisterPlayer",
                    &body,
                ),
            )
            .await;
            match result {
                Ok(Ok(_)) => {
                    self.registered_adapters
                        .lock()
                        .unwrap()
                        .insert(adapter);
                }
                Ok(Err(err)) => {
                    let text = err.to_string();
                    if text.contains("AlreadyExists") || text.contains("Already Exists") {
                        self.registered_adapters
                            .lock()
                            .unwrap()
                            .insert(adapter);
                    } else {
                        eprintln!("bigos-mediad: avrcp RegisterPlayer {adapter}: {err}");
                    }
                }
                Err(_) => {
                    eprintln!("bigos-mediad: avrcp RegisterPlayer {adapter}: timeout");
                }
            }
        }
    }

    pub async fn unregister_players(&self) {
        let Some(system) = &self.system else {
            return;
        };
        let adapters: Vec<String> = self
            .registered_adapters
            .lock()
            .unwrap()
            .drain()
            .collect();
        let path = ObjectPath::from_static_str_unchecked(AVRCP_OBJECT_PATH);
        for adapter in adapters {
            let fut = system.call_method(
                Some(BLUEZ_SERVICE),
                adapter.as_str(),
                Some(BLUEZ_MEDIA_IFACE),
                "UnregisterPlayer",
                &path,
            );
            let _ = tokio::time::timeout(Duration::from_millis(500), fut).await;
        }
    }
}

pub async fn get_name_owner(conn: &Connection, name: &str) -> Option<String> {
    let fut = conn.call_method(
        Some(DBUS_SERVICE),
        DBUS_PATH,
        Some(DBUS_IFACE),
        "GetNameOwner",
        &name,
    );
    let Ok(Ok(reply)) = tokio::time::timeout(Duration::from_millis(1000), fut).await else {
        return None;
    };
    let owner: String = reply.body().deserialize().ok()?;
    if owner.is_empty() {
        None
    } else {
        Some(owner)
    }
}

pub async fn get_managed_objects(conn: &Connection) -> Option<ManagedObjects> {
    let fut = conn.call_method(
        Some(BLUEZ_SERVICE),
        "/",
        Some(OBJECT_MANAGER_IFACE),
        "GetManagedObjects",
        &(),
    );
    let Ok(Ok(reply)) = tokio::time::timeout(Duration::from_millis(1000), fut).await else {
        return None;
    };
    reply.body().deserialize().ok()
}

pub async fn list_mpris_players(conn: &Connection) -> Option<Vec<String>> {
    let fut = conn.call_method(
        Some(DBUS_SERVICE),
        DBUS_PATH,
        Some(DBUS_IFACE),
        "ListNames",
        &(),
    );
    let Ok(Ok(reply)) = tokio::time::timeout(Duration::from_millis(1000), fut).await else {
        return None;
    };
    let names: Vec<String> = reply.body().deserialize().ok()?;
    let mut players: Vec<String> = names
        .into_iter()
        .filter(|name| name.starts_with(TRUSTED_MPRIS_PREFIX) && validate_player_name(name))
        .collect();
    players.sort();
    players.truncate(16);
    Some(players)
}

pub fn variant_to_json(variant: &Variant<'_>) -> Value {
    match variant {
        Variant::U8(value) => Value::from(*value),
        Variant::Bool(value) => Value::Bool(*value),
        Variant::I16(value) => Value::from(*value as i64),
        Variant::U16(value) => Value::from(*value),
        Variant::I32(value) => Value::from(*value as i64),
        Variant::U32(value) => Value::from(*value),
        Variant::I64(value) => Value::from(*value),
        Variant::U64(value) => Value::from(*value),
        Variant::F64(value) => serde_json::Number::from_f64(*value)
            .map(Value::Number)
            .unwrap_or(Value::Null),
        Variant::Str(value) => Value::String(value.as_str().to_string()),
        Variant::Signature(value) => Value::String(value.to_string()),
        Variant::ObjectPath(value) => Value::String(value.as_str().to_string()),
        Variant::Variant(inner) => variant_to_json(inner),
        Variant::Array(array) => Value::Array(
            array
                .inner()
                .iter()
                .map(variant_to_json)
                .collect::<Vec<Value>>(),
        ),
        Variant::Dict(dict) => {
            let mut map = Map::new();
            for (key, value) in dict.iter() {
                let key = match key {
                    Variant::Str(text) => text.as_str().to_string(),
                    Variant::ObjectPath(path) => path.as_str().to_string(),
                    Variant::Signature(sig) => sig.to_string(),
                    other => other.to_string(),
                };
                map.insert(key, variant_to_json(value));
            }
            Value::Object(map)
        }
        Variant::Structure(structure) => Value::Array(
            structure
                .fields()
                .iter()
                .map(variant_to_json)
                .collect::<Vec<Value>>(),
        ),
        #[cfg(unix)]
        Variant::Fd(_) => Value::Null,
    }
}

pub fn owned_variant_to_json(variant: &OwnedVariant) -> Value {
    variant_to_json(variant)
}

pub fn owned_variant_to_string(variant: &OwnedVariant) -> Option<String> {
    <&str>::try_from(variant).ok().map(str::to_string)
}
