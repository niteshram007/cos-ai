//! Supervises the Python agent runtime (the `cos-runtime` sidecar) and proxies the UI's calls to
//! its local API.
//!
//! Contract with the runtime (apps/desktop/runtime):
//! - spawned with COS_RUNTIME_PORT=0, COS_RUNTIME_SECRET=<per-launch secret>, COS_DATA_DIR=<app data>;
//! - prints `COS_RUNTIME_READY port=<port>` once its API listens on 127.0.0.1;
//! - every API call carries `Authorization: Bearer <secret>`.
//!
//! The secret never leaves this process except through the main-window-only `runtime_info`
//! command; the UI normally goes through `runtime_call`, so other local processes and other
//! webviews cannot drive the runtime.

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Mutex;
use std::time::{Duration, Instant};

use base64::Engine;
use rand::RngCore;
use serde_json::{json, Value};
use tauri::{AppHandle, Emitter, Manager};
use tauri_plugin_shell::process::{CommandChild, CommandEvent};
use tauri_plugin_shell::ShellExt;

pub const SIDECAR: &str = "cos-runtime";
const READY_PREFIX: &str = "COS_RUNTIME_READY port=";
const MAX_BACKOFF_SECS: u64 = 30;
const HEALTHY_AFTER: Duration = Duration::from_secs(60);

/// Paths the UI may call on the runtime (query strings allowed).
const ALLOWED_PATHS: &[&str] = &[
    "/status",
    "/pair",
    "/pair-password",
    "/pair-browser",
    "/pair-browser/cancel",
    "/unpair",
    "/workspace-link",
    "/settings",
    "/tools",
    "/activity",
    "/stop",
    "/resume",
    "/recording",
    "/recording/start",
    "/recording/stop",
    "/recording/cancel",
    "/recording/catch-up",
    "/recording/prompt",
];

pub struct RuntimeState {
    pub secret: String,
    pub port: Mutex<Option<u16>>,
    pub child: Mutex<Option<CommandChild>>,
    pub quitting: AtomicBool,
    pub client: reqwest::Client,
}

impl RuntimeState {
    pub fn new() -> Self {
        let mut bytes = [0u8; 32];
        rand::rngs::OsRng.fill_bytes(&mut bytes);
        let client = reqwest::Client::builder()
            .no_proxy() // never route loopback traffic through a system proxy
            .timeout(Duration::from_secs(15))
            .build()
            .expect("failed to build HTTP client");
        Self {
            secret: hex::encode(bytes),
            port: Mutex::new(None),
            child: Mutex::new(None),
            quitting: AtomicBool::new(false),
            client,
        }
    }

    pub fn port(&self) -> Option<u16> {
        *self.port.lock().expect("port lock")
    }
}

pub fn is_allowed_path(path: &str) -> bool {
    let base = path.split('?').next().unwrap_or("");
    !path.contains("..") && ALLOWED_PATHS.iter().any(|p| *p == base)
}

/// Starts the supervisor: spawn the sidecar, restart it with backoff if it exits unexpectedly.
pub fn start(app: AppHandle) {
    tauri::async_runtime::spawn(async move {
        let mut backoff = 1u64;
        loop {
            if app.state::<RuntimeState>().quitting.load(Ordering::SeqCst) {
                break;
            }
            let started = Instant::now();
            if let Err(err) = run_once(&app).await {
                log::error!("agent runtime failed to start: {err}");
            }
            *app.state::<RuntimeState>().port.lock().expect("port lock") = None;
            let _ = app.emit_to("main", "runtime-stopped", ());
            if app.state::<RuntimeState>().quitting.load(Ordering::SeqCst) {
                break;
            }
            if started.elapsed() > HEALTHY_AFTER {
                backoff = 1;
            }
            log::warn!("agent runtime exited; restarting in {backoff}s");
            tokio::time::sleep(Duration::from_secs(backoff)).await;
            backoff = (backoff * 2).min(MAX_BACKOFF_SECS);
        }
    });
}

async fn run_once(app: &AppHandle) -> Result<(), String> {
    let data_dir = app.path().app_data_dir().map_err(|e| e.to_string())?;
    std::fs::create_dir_all(&data_dir).map_err(|e| e.to_string())?;
    let secret = app.state::<RuntimeState>().secret.clone();

    let command = app
        .shell()
        .sidecar(SIDECAR)
        .map_err(|e| e.to_string())?
        .env("COS_RUNTIME_PORT", "0")
        .env("COS_RUNTIME_SECRET", secret)
        .env("COS_DATA_DIR", data_dir.as_os_str())
        // The shell plugin keeps the child's stdin piped and we hold the CommandChild in state, so
        // if this process dies the pipe closes and the runtime exits instead of being orphaned.
        .env("COS_EXIT_ON_STDIN_EOF", "1");
    let (mut rx, child) = command.spawn().map_err(|e| e.to_string())?;
    *app.state::<RuntimeState>().child.lock().expect("child lock") = Some(child);

    let mut pending = String::new();
    while let Some(event) = rx.recv().await {
        match event {
            CommandEvent::Stdout(bytes) => {
                pending.push_str(&String::from_utf8_lossy(&bytes));
                while let Some(idx) = pending.find('\n') {
                    let line: String = pending.drain(..=idx).collect();
                    handle_line(app, line.trim());
                }
                // Some platforms deliver the line without its newline.
                if pending.starts_with(READY_PREFIX)
                    && pending[READY_PREFIX.len()..].trim().parse::<u16>().is_ok()
                {
                    let line = std::mem::take(&mut pending);
                    handle_line(app, line.trim());
                }
            }
            CommandEvent::Stderr(bytes) => {
                log::info!("[runtime] {}", String::from_utf8_lossy(&bytes).trim_end());
            }
            CommandEvent::Error(err) => log::error!("[runtime] {err}"),
            CommandEvent::Terminated(payload) => {
                log::warn!("agent runtime terminated (code {:?})", payload.code);
                break;
            }
            _ => {}
        }
    }
    app.state::<RuntimeState>().child.lock().expect("child lock").take();
    Ok(())
}

fn handle_line(app: &AppHandle, line: &str) {
    if let Some(rest) = line.strip_prefix(READY_PREFIX) {
        if let Ok(port) = rest.trim().parse::<u16>() {
            *app.state::<RuntimeState>().port.lock().expect("port lock") = Some(port);
            log::info!("agent runtime ready on 127.0.0.1:{port}");
            let _ = app.emit_to("main", "runtime-ready", port);
            crate::workspace::on_runtime_ready(app); // no-op after the first launch decision
        }
    } else if let Some(rest) = line.strip_prefix(NOTIFY_PREFIX) {
        show_alert(app, rest);
    } else if !line.is_empty() {
        log::info!("[runtime] {line}");
    }
}

const NOTIFY_PREFIX: &str = "COS_NOTIFY ";

/// A Chief of Staff alert relayed by the runtime: shown as a system notification unless the workspace
/// window is focused (the in-app toast already shows it there).
fn show_alert(app: &AppHandle, json: &str) {
    let Ok(value) = serde_json::from_str::<serde_json::Value>(json) else {
        return;
    };
    let title = value.get("title").and_then(|v| v.as_str()).unwrap_or("").trim();
    if title.is_empty() {
        return;
    }
    let body = value.get("body").and_then(|v| v.as_str()).unwrap_or("");
    // Recorder alerts ("recording started automatically") come from this computer only, so the
    // workspace has no toast for them: always show those.
    let local = value.get("kind").and_then(|v| v.as_str()) == Some("recording");
    let focused = app
        .get_webview_window(crate::workspace::LABEL)
        .and_then(|w| w.is_focused().ok())
        .unwrap_or(false);
    if focused && !local {
        return;
    }
    use tauri_plugin_notification::NotificationExt;
    let _ = app.notification().builder().title(title).body(body).show();
}

/// Stops the sidecar for good (app quit).
pub fn shutdown(app: &AppHandle) {
    let state = app.state::<RuntimeState>();
    state.quitting.store(true, Ordering::SeqCst);
    // Take the child out first so the mutex guard is dropped before `state`.
    let child = state.child.lock().expect("child lock").take();
    if let Some(child) = child {
        let _ = child.kill();
    }
}

fn url(state: &RuntimeState, path: &str) -> Result<String, String> {
    let port = state.port().ok_or_else(|| "The agent runtime is starting…".to_string())?;
    Ok(format!("http://127.0.0.1:{port}{path}"))
}

/// Calls the runtime API. Returns `{"status": <http status>, "body": <json or text>}`.
pub async fn call(
    state: &RuntimeState,
    method: &str,
    path: &str,
    body: Option<Value>,
) -> Result<Value, String> {
    if !is_allowed_path(path) {
        return Err(format!("path not allowed: {path}"));
    }
    let method = match method.to_ascii_uppercase().as_str() {
        "GET" => reqwest::Method::GET,
        "POST" => reqwest::Method::POST,
        "PUT" => reqwest::Method::PUT,
        other => return Err(format!("method not allowed: {other}")),
    };
    let mut request = state
        .client
        .request(method, url(state, path)?)
        .bearer_auth(&state.secret);
    if let Some(body) = body {
        request = request.json(&body);
    }
    let response = request.send().await.map_err(|e| e.to_string())?;
    let status = response.status().as_u16();
    let text = response.text().await.map_err(|e| e.to_string())?;
    let body = serde_json::from_str::<Value>(&text).unwrap_or(Value::String(text));
    Ok(json!({ "status": status, "body": body }))
}

/// Fetches an activity thumbnail and returns it as a data URL (the UI cannot add the bearer
/// header to an <img> request).
pub async fn thumbnail(state: &RuntimeState, id: &str) -> Result<String, String> {
    if id.is_empty() || !id.chars().all(|c| c.is_ascii_alphanumeric() || c == '-' || c == '_') {
        return Err("invalid thumbnail id".into());
    }
    let response = state
        .client
        .get(url(state, &format!("/activity/thumbnail/{id}"))?)
        .bearer_auth(&state.secret)
        .send()
        .await
        .map_err(|e| e.to_string())?;
    if !response.status().is_success() {
        return Err(format!("thumbnail unavailable ({})", response.status()));
    }
    let mime = response
        .headers()
        .get(reqwest::header::CONTENT_TYPE)
        .and_then(|v| v.to_str().ok())
        .filter(|v| v.starts_with("image/"))
        .unwrap_or("image/png")
        .to_string();
    let bytes = response.bytes().await.map_err(|e| e.to_string())?;
    let encoded = base64::engine::general_purpose::STANDARD.encode(bytes);
    Ok(format!("data:{mime};base64,{encoded}"))
}

/// Fire-and-forget POST used by the tray and the global shortcut.
pub fn post_async(app: &AppHandle, path: &'static str, notify: Option<(&'static str, &'static str)>) {
    let app = app.clone();
    tauri::async_runtime::spawn(async move {
        let result = call(&app.state::<RuntimeState>(), "POST", path, None).await;
        if let Err(err) = &result {
            log::error!("runtime {path} failed: {err}");
        }
        if let Some((title, body)) = notify {
            use tauri_plugin_notification::NotificationExt;
            let body = if result.is_ok() { body } else { "The agent runtime did not respond." };
            let _ = app.notification().builder().title(title).body(body).show();
        }
    });
}

/// Starts or stops a meeting recording (tray) and says how it went in a notification.
pub fn recording_async(app: &AppHandle, start: bool) {
    let app = app.clone();
    tauri::async_runtime::spawn(async move {
        use tauri_plugin_notification::NotificationExt;
        let (path, body) = if start {
            ("/recording/start", Some(json!({})))
        } else {
            ("/recording/stop", None)
        };
        let (title, message) = match call(&app.state::<RuntimeState>(), "POST", path, body).await {
            Ok(v) if v["status"].as_u64().is_some_and(|s| (200..300).contains(&s)) => {
                if start {
                    (
                        "Recording this meeting",
                        "Let everyone on the call know you are recording. Stop it from the tray."
                            .to_string(),
                    )
                } else {
                    (
                        "Recording saved",
                        "The transcript and notes appear in your workspace under Meetings in a few minutes."
                            .to_string(),
                    )
                }
            }
            Ok(v) => (
                "Recording",
                v["body"]["detail"]
                    .as_str()
                    .unwrap_or("The recorder refused the request.")
                    .to_string(),
            ),
            Err(err) => {
                log::error!("runtime {path} failed: {err}");
                ("Recording", "The agent runtime did not respond.".to_string())
            }
        };
        let _ = app.notification().builder().title(title).body(message).show();
    });
}

/// Tray "Discard recording": asks first (it can't be undone), then deletes the recording here
/// and on the server, and says what actually happened.
pub fn discard_recording(app: &AppHandle) {
    use tauri_plugin_dialog::{DialogExt, MessageDialogButtons, MessageDialogKind};
    let app = app.clone();
    app.dialog()
        .message("The recording is deleted from this computer and from Chief of Staff. This can't be undone.")
        .title("Discard this recording?")
        .kind(MessageDialogKind::Warning)
        .buttons(MessageDialogButtons::OkCancelCustom("Discard".into(), "Keep recording".into()))
        .show(move |confirmed| {
            if !confirmed {
                return;
            }
            let app = app.clone();
            tauri::async_runtime::spawn(async move {
                use tauri_plugin_notification::NotificationExt;
                let state = app.state::<RuntimeState>();
                let (title, body) = match call(&state, "POST", "/recording/cancel", None).await {
                    Ok(v) if v["status"].as_u64().is_some_and(|s| (200..300).contains(&s)) => {
                        ("Recording discarded", "Nothing from this recording was kept.".to_string())
                    }
                    Ok(v) => (
                        "Recording",
                        v["body"]["detail"]
                            .as_str()
                            .unwrap_or("There was nothing to discard.")
                            .to_string(),
                    ),
                    Err(err) => {
                        log::error!("runtime /recording/cancel failed: {err}");
                        ("Recording", "The agent runtime did not respond.".to_string())
                    }
                };
                let _ = app.notification().builder().title(title).body(body).show();
            });
        });
}

/// Polls `/status` and shows the banner while computer control is active or a meeting is being
/// recorded, and the "record this meeting?" prompt while auto-record has a question open.
/// Also notices when the computer stops being paired (unpaired or revoked) and closes the
/// workspace window.
pub fn watch_computer_control(app: AppHandle) {
    tauri::async_runtime::spawn(async move {
        // "" (hidden), "control" (the agent drives the computer) or "recording" (a meeting is
        // being recorded). Computer control wins: its banner carries the stop shortcut.
        let mut mode: &'static str = "";
        let mut was_paired: Option<bool> = None;
        let mut prompt_key: Option<String> = None;
        loop {
            tokio::time::sleep(Duration::from_millis(500)).await;
            let state = app.state::<RuntimeState>();
            if state.quitting.load(Ordering::SeqCst) {
                break;
            }
            let (active, recording, paired, prompt) =
                match call(&state, "GET", "/status", None).await {
                    Ok(v) => (
                        v["body"]["computer_control_active"].as_bool().unwrap_or(false),
                        v["body"]["recording"]["recording"].as_bool().unwrap_or(false),
                        v["body"]["paired"].as_bool(),
                        Some(v["body"]["auto_record"]["prompt"].clone()).filter(|p| p.is_object()),
                    ),
                    Err(_) => (false, false, None, None),
                };
            let key = prompt
                .as_ref()
                .and_then(|p| p["key"].as_str().map(str::to_string));
            if key != prompt_key {
                crate::prompt::set(&app, prompt);
                prompt_key = key;
            }
            let next = if active {
                "control"
            } else if recording {
                "recording"
            } else {
                ""
            };
            if next != mode {
                if !next.is_empty() {
                    crate::banner::set_mode(&app, next);
                }
                if next.is_empty() != mode.is_empty() {
                    crate::banner::set_visible(&app, !next.is_empty());
                }
                mode = next;
            }
            if let Some(paired) = paired {
                if was_paired == Some(true) && !paired {
                    crate::workspace::on_unpaired(&app);
                }
                was_paired = Some(paired);
            }
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn allowlist() {
        assert!(is_allowed_path("/status"));
        assert!(is_allowed_path("/activity?limit=50"));
        assert!(is_allowed_path("/pair-password"));
        assert!(is_allowed_path("/workspace-link"));
        assert!(is_allowed_path("/recording/start"));
        assert!(is_allowed_path("/recording/prompt"));
        assert!(is_allowed_path("/recording/catch-up?job=0b0e5f52-9a1c-4c8e-a1f0-0000000000aa"));
        assert!(!is_allowed_path("/recording/start/../x"));
        assert!(!is_allowed_path("/activity/thumbnail/x"));
        assert!(!is_allowed_path("/admin"));
        assert!(!is_allowed_path("/status/../admin"));
        assert!(is_allowed_path("/pair-browser"));
        assert!(is_allowed_path("/pair-browser/cancel"));
    }

    /// Every runtime path the UI calls (ui/src/api.ts) must be on the allowlist, or that screen
    /// fails in the installed app only ("path not allowed"); the browser preview never checks.
    #[test]
    fn allowlist_covers_every_path_the_ui_calls() {
        let api = include_str!("../../ui/src/api.ts");
        let mut checked = 0;
        for quote in ['"', '`'] {
            for method in ["GET", "POST", "PUT"] {
                let needle = format!("\"{method}\", {quote}/");
                for (i, _) in api.match_indices(&needle) {
                    let start = i + needle.len() - 1;
                    let path: String = api[start..]
                        .chars()
                        .take_while(|c| c.is_ascii_alphanumeric() || "/-_".contains(*c))
                        .collect();
                    assert!(is_allowed_path(&path), "ui/src/api.ts calls {path}, not allowed");
                    checked += 1;
                }
            }
        }
        assert!(checked >= 10, "found only {checked} paths; did api.ts change shape?");
    }
}
