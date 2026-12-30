// SPDX-License-Identifier: GPL-3.0-or-later
//! Host-only line-JSON socket for session widgets.

use std::fs;
use std::io;
use std::os::unix::fs::{DirBuilderExt, PermissionsExt};
use std::path::Path;
use std::sync::Arc;

use serde_json::{json, Value};
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
use tokio::net::{UnixListener, UnixStream};

use crate::app::App;

pub fn bind_listener(path: &str) -> io::Result<UnixListener> {
    if let Some(parent) = Path::new(path).parent() {
        if !parent.as_os_str().is_empty() {
            let mut builder = fs::DirBuilder::new();
            builder.recursive(true).mode(0o700);
            builder.create(parent)?;
        }
    }
    match fs::remove_file(path) {
        Ok(()) => {}
        Err(err) if err.kind() == io::ErrorKind::NotFound => {}
        Err(err) => return Err(err),
    }
    let listener = UnixListener::bind(path)?;
    fs::set_permissions(path, fs::Permissions::from_mode(0o600))?;
    Ok(listener)
}

fn response_for(app: &Arc<App>, raw: &[u8]) -> String {
    let request: Value = match serde_json::from_slice(raw) {
        Ok(value) => value,
        Err(_) => return "{\"error\":\"bad-request\"}\n".into(),
    };
    if !request.is_object() {
        return "{\"error\":\"bad-request\"}\n".into();
    }
    let cmd = request.get("cmd").and_then(|value| value.as_str());
    match cmd {
        Some("snapshot") => {
            let snapshot = app.policy.lock().unwrap().snapshot();
            match serde_json::to_string(&snapshot) {
                Ok(text) => format!("{text}\n"),
                Err(_) => "{\"error\":\"internal\"}\n".into(),
            }
        }
        Some(method)
            if matches!(
                method,
                "PlayPause" | "Next" | "Previous" | "Seek" | "Raise" | "OpenUri"
            ) =>
        {
            let result = {
                let policy = app.policy.lock().unwrap();
                policy.dispatch(method)
            };
            match result {
                Ok(()) => "{\"ok\":true}\n".into(),
                Err(error) => {
                    format!("{}\n", json!({"ok": false, "error": error}))
                }
            }
        }
        _ => "{\"error\":\"unknown\"}\n".into(),
    }
}

async fn handle_client(
    stream: UnixStream,
    uid: u32,
    shell_uid: u32,
    app: Arc<App>,
) -> io::Result<()> {
    if uid != shell_uid {
        let mut stream = stream;
        let _ = stream.write_all(b"{\"error\":\"denied\"}\n").await;
        let _ = stream.shutdown().await;
        return Ok(());
    }
    let (read_half, mut write_half) = stream.into_split();
    let mut reader = BufReader::new(read_half);
    let mut buffer = Vec::new();
    loop {
        buffer.clear();
        let read = reader.read_until(b'\n', &mut buffer).await?;
        if read == 0 {
            break;
        }
        let response = response_for(&app, &buffer);
        write_half.write_all(response.as_bytes()).await?;
    }
    Ok(())
}

pub async fn run_ipc(listener: UnixListener, app: Arc<App>, _socket_path: String) {
    let shell_uid = unsafe { libc::getuid() };
    loop {
        match listener.accept().await {
            Ok((stream, _addr)) => {
                let uid = stream
                    .peer_cred()
                    .map(|cred| cred.uid())
                    .unwrap_or(u32::MAX);
                let app = app.clone();
                tokio::spawn(async move {
                    let _ = handle_client(stream, uid, shell_uid, app).await;
                });
            }
            Err(err) if err.kind() == io::ErrorKind::Interrupted => continue,
            Err(_) => break,
        }
    }
}
