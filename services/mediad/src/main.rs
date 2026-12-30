// SPDX-License-Identifier: GPL-3.0-or-later
//! bigos-mediad: trusted MPRIS broker over a host-only socket.
//!
//! Runs as the shell user (UID 1000) in a user service. It tracks session
//! MPRIS players, gates transport methods on the lock screen, pauses on
//! Bluetooth/default-sink loss, exports an AVRCP player to BlueZ on the system
//! bus, adjusts the default sink from hardware volume keys while locked, and
//! maps the Galaxy S9 Bixby key to PlayPause or launching Music.

mod app;
mod avrcp;
mod bluetooth;
mod ipc;
mod keys;
mod logind;
mod mpris;
mod policy;
mod sink;

use std::collections::HashSet;
use std::env;
use std::path::PathBuf;
use std::sync::atomic::AtomicBool;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use futures_util::FutureExt;
use tokio::signal::unix::{signal, SignalKind};
use zbus::Connection;

use app::App;
use keys::HardwareKeyWatcher;
use policy::MediaPolicy;

const DEFAULT_SOCKET: &str = "/run/bigos/mediad.sock";

struct Args {
    socket: String,
    lock_marker: String,
}

fn default_lock_marker() -> String {
    let uid = unsafe { libc::getuid() };
    let runtime = env::var("XDG_RUNTIME_DIR").unwrap_or_else(|_| format!("/run/user/{uid}"));
    format!("{runtime}/bigos-locked")
}

fn parse_args() -> Result<Args, String> {
    let mut socket = DEFAULT_SOCKET.to_string();
    let mut lock_marker = default_lock_marker();
    let mut args = env::args().skip(1);
    while let Some(arg) = args.next() {
        if let Some(value) = arg.strip_prefix("--socket=") {
            socket = value.to_string();
        } else if let Some(value) = arg.strip_prefix("--lock-marker=") {
            lock_marker = value.to_string();
        } else {
            match arg.as_str() {
                "--socket" => {
                    socket = args
                        .next()
                        .ok_or_else(|| "--socket requires a path".to_string())?;
                }
                "--lock-marker" => {
                    lock_marker = args
                        .next()
                        .ok_or_else(|| "--lock-marker requires a path".to_string())?;
                }
                "--help" | "-h" => {
                    println!("usage: bigos-mediad [--socket PATH] [--lock-marker PATH]");
                    std::process::exit(0);
                }
                other => return Err(format!("unexpected argument: {other}")),
            }
        }
    }
    Ok(Args {
        socket,
        lock_marker,
    })
}

async fn run_marker_poll(app: Arc<App>) {
    let mut interval = tokio::time::interval(Duration::from_millis(500));
    interval.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
    loop {
        interval.tick().await;
        app.refresh_lock();
    }
}

fn main() {
    let runtime = match tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
    {
        Ok(runtime) => runtime,
        Err(err) => {
            eprintln!("bigos-mediad: tokio runtime: {err}");
            std::process::exit(1);
        }
    };
    if let Err(err) = runtime.block_on(run()) {
        eprintln!("bigos-mediad: {err}");
        std::process::exit(1);
    }
}

async fn run() -> Result<(), String> {
    let args = parse_args()?;
    let listener = ipc::bind_listener(&args.socket)
        .map_err(|err| format!("bind {}: {err}", args.socket))?;
    let policy = Arc::new(Mutex::new(MediaPolicy::default()));
    let session = Connection::session()
        .await
        .map_err(|err| format!("session D-Bus: {err}"))?;
    let system = match Connection::system().await {
        Ok(connection) => Some(connection),
        Err(err) => {
            eprintln!("bigos-mediad: system D-Bus unavailable: {err}");
            None
        }
    };
    let app = Arc::new(App {
        policy: policy.clone(),
        session,
        system,
        lock_marker: PathBuf::from(&args.lock_marker),
        logind_locked: Mutex::new(None),
        bluez_owner: Mutex::new(None),
        registered_adapters: Mutex::new(HashSet::new()),
        avrcp_exported: AtomicBool::new(false),
    });
    let (key_tx, mut key_rx) = tokio::sync::mpsc::unbounded_channel();
    let mut hardware_keys = HardwareKeyWatcher::start(policy.clone(), key_tx);
    let logind_path = logind::setup_session(&app).await;
    app.refresh_lock();

    let mut tasks = Vec::new();
    let key_app = app.clone();
    tasks.push(tokio::spawn(async move {
        while key_rx.recv().await.is_some() {
            keys::handle_bixby(key_app.clone()).await;
        }
    }));
    tasks.push(tokio::spawn(ipc::run_ipc(
        listener,
        app.clone(),
        args.socket.clone(),
    )));
    tasks.push(tokio::spawn(run_marker_poll(app.clone())));
    tasks.push(tokio::spawn(logind::run_logind(
        app.clone(),
        logind_path,
    )));
    let (mpris_ready_tx, mpris_ready_rx) = tokio::sync::oneshot::channel();
    tasks.push(tokio::spawn(mpris::run_mpris(
        app.clone(),
        Some(mpris_ready_tx),
    )));
    let _ = mpris_ready_rx.await;
    tasks.push(tokio::spawn(avrcp::run_avrcp(app.clone())));
    tasks.push(tokio::spawn(sink::run_sink_watcher(app.clone())));
    tasks.push(tokio::spawn(bluetooth::run_bt_watcher(app.clone())));

    let mut terminate = signal(SignalKind::terminate())
        .map_err(|err| format!("SIGTERM handler: {err}"))?;
    let mut interrupt = signal(SignalKind::interrupt())
        .map_err(|err| format!("SIGINT handler: {err}"))?;
    futures::select! {
        _ = terminate.recv().fuse() => {}
        _ = interrupt.recv().fuse() => {}
    }

    hardware_keys.stop();
    app.unregister_players().await;
    for task in tasks {
        task.abort();
        let _ = task.await;
    }
    let _ = std::fs::remove_file(&args.socket);
    Ok(())
}
