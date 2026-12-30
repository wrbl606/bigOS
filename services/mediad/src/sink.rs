// SPDX-License-Identifier: GPL-3.0-or-later
//! Default PipeWire sink watcher. Uses one persistent `pactl subscribe`
//! process instead of polling, and auto-pauses when the default sink is lost.

use std::process::Stdio;
use std::sync::Arc;
use std::time::Duration;

use tokio::io::{AsyncBufReadExt, BufReader};
use tokio::process::Command;

use crate::app::App;

async fn run_quiet(command: &[&str]) -> String {
    let Some((program, args)) = command.split_first() else {
        return String::new();
    };
    let mut child = Command::new(program);
    child
        .args(args)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .kill_on_drop(true);
    match tokio::time::timeout(Duration::from_millis(1500), child.output()).await {
        Ok(Ok(output)) => String::from_utf8_lossy(&output.stdout).trim().to_string(),
        _ => String::new(),
    }
}

async fn poll_sinks_once(app: &Arc<App>, last_sinks: &mut String) {
    let default_sink = run_quiet(&["wpctl", "get-default"]).await;
    let sinks = run_quiet(&["pactl", "list", "short", "sinks"]).await;
    let mut lost = false;
    if !last_sinks.is_empty() && sinks.trim().is_empty() {
        let mut policy = app.policy.lock().unwrap();
        lost = policy.on_sink_lost("default-sink-lost");
    } else if !default_sink.is_empty()
        && !last_sinks.is_empty()
        && default_sink != *last_sinks
    {
        let mut policy = app.policy.lock().unwrap();
        lost = policy.on_sink_lost("default-sink-changed");
    }
    *last_sinks = default_sink;
    if lost {
        app.emit_avrcp_changed(&["PlaybackStatus"]).await;
        app.pause_active().await;
    }
}

pub async fn run_sink_watcher(app: Arc<App>) {
    let mut last_sinks = String::new();
    poll_sinks_once(&app, &mut last_sinks).await;
    loop {
        let mut child = Command::new("pactl");
        child
            .arg("subscribe")
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .kill_on_drop(true);
        match child.spawn() {
            Ok(mut sink_proc) => {
                if let Some(stdout) = sink_proc.stdout.take() {
                    let mut lines = BufReader::new(stdout).lines();
                    loop {
                        match lines.next_line().await {
                            Ok(Some(line)) => {
                                if line.contains("on sink") || line.contains("on server") {
                                    poll_sinks_once(&app, &mut last_sinks).await;
                                }
                            }
                            _ => break,
                        }
                    }
                }
                let _ = sink_proc.kill().await;
                let _ = sink_proc.wait().await;
            }
            Err(_) => {}
        }
        tokio::time::sleep(Duration::from_secs(1)).await;
    }
}
