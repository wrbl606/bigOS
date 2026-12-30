// SPDX-License-Identifier: GPL-3.0-or-later
//! Bluetooth disconnect auto-pause via BlueZ managed objects.

use std::sync::Arc;
use std::time::Duration;

use tokio::time::MissedTickBehavior;

use crate::app::{
    get_managed_objects, App, BLUEZ_DEVICE_IFACE,
};

async fn bluez_connected(app: &Arc<App>) -> Option<bool> {
    let system = app.system.as_ref()?;
    let objects = get_managed_objects(system).await?;
    for interfaces in objects.values() {
        if let Some(props) = interfaces
            .iter()
            .find(|(iface, _)| iface.as_str() == BLUEZ_DEVICE_IFACE)
            .map(|(_iface, props)| props)
        {
            if let Some(connected) = props.get("Connected") {
                if bool::try_from(connected).ok() == Some(true) {
                    return Some(true);
                }
            }
        }
    }
    Some(false)
}

pub async fn run_bt_watcher(app: Arc<App>) {
    let mut last_bt: Option<bool> = None;
    let mut interval = tokio::time::interval(Duration::from_secs(5));
    interval.set_missed_tick_behavior(MissedTickBehavior::Skip);
    loop {
        interval.tick().await;
        let status = {
            let policy = app.policy.lock().unwrap();
            policy.playback_status.clone()
        };
        if status != "Playing" {
            continue;
        }
        let Some(connected) = bluez_connected(&app).await else {
            continue;
        };
        if let Some(previous) = last_bt {
            if previous && !connected {
                let changed = {
                    let mut policy = app.policy.lock().unwrap();
                    policy.on_bt_disconnect()
                };
                if changed {
                    app.emit_avrcp_changed(&["PlaybackStatus"]).await;
                    app.pause_active().await;
                }
            } else if !previous && connected {
                app.policy.lock().unwrap().on_bt_connect();
            }
        }
        last_bt = Some(connected);
    }
}
