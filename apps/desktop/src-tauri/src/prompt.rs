//! "<meeting> has started. Record it?": a small always-on-top window in the top-right corner,
//! shown while the runtime's auto-recorder (Ask mode) has an open question
//! (`/status` → `auto_record.prompt`, polled in runtime.rs).
//!
//! The page is local and may call exactly two commands (capabilities/prompt.json):
//! `record_prompt_info` (the question on screen) and `answer_record_prompt` (yes / not now).
//! Which meeting an answer applies to is kept here, never taken from the page.

use std::sync::Mutex;

use serde_json::{json, Value};
use tauri::{AppHandle, Manager, State, WebviewUrl, WebviewWindow, WebviewWindowBuilder};

use crate::runtime::{self, RuntimeState};

pub const LABEL: &str = "record-prompt";
const WIDTH: f64 = 400.0;
const HEIGHT: f64 = 112.0;
const MARGIN: f64 = 16.0;

/// The question on screen: `{"key", "title", "external"}` from the runtime, or None.
#[derive(Default)]
pub struct PromptState(pub Mutex<Option<Value>>);

pub fn create(app: &AppHandle) -> tauri::Result<()> {
    let mut builder = WebviewWindowBuilder::new(app, LABEL, WebviewUrl::App("prompt.html".into()))
        .title("Record this meeting?")
        .inner_size(WIDTH, HEIGHT)
        .resizable(false)
        .decorations(false)
        .always_on_top(true)
        .skip_taskbar(true)
        .focused(false) // never steal the keyboard from the call
        .visible(false);
    if let Ok(Some(monitor)) = app.primary_monitor() {
        let scale = monitor.scale_factor();
        let logical_width = monitor.size().width as f64 / scale;
        let x = monitor.position().x as f64 / scale + (logical_width - WIDTH - MARGIN).max(0.0);
        // Below the recording banner (40 px tall, 8 px from the top).
        let y = monitor.position().y as f64 / scale + 56.0;
        builder = builder.position(x, y);
    }
    builder.build()?;
    Ok(())
}

/// Shows `prompt` (a new question) or hides the window (None).
pub fn set(app: &AppHandle, prompt: Option<Value>) {
    let Some(window) = app.get_webview_window(LABEL) else {
        return;
    };
    let shown = prompt.as_ref().map(|p| {
        json!({
            "key": p.get("key").and_then(Value::as_str).unwrap_or(""),
            "title": p.get("title").and_then(Value::as_str).unwrap_or("Meeting"),
            "external": p.get("external").and_then(Value::as_bool).unwrap_or(false),
        })
    });
    *app.state::<PromptState>().0.lock().expect("prompt lock") = shown.clone();
    match shown {
        Some(p) => {
            // A JSON value is a valid JavaScript literal; the page only puts it in textContent.
            let script = format!("window.cosPrompt && window.cosPrompt({p});");
            if let Err(err) = window.eval(&script) {
                log::warn!("record prompt update failed: {err}");
            }
            if let Err(err) = window.show() {
                log::warn!("record prompt could not be shown: {err}");
            }
        }
        None => {
            let _ = window.hide();
        }
    }
}

fn ensure_prompt(window: &WebviewWindow) -> Result<(), String> {
    // Defence in depth: capabilities already restrict these commands to the prompt window.
    if window.label() == LABEL {
        Ok(())
    } else {
        Err("forbidden".into())
    }
}

#[tauri::command]
pub fn record_prompt_info(
    window: WebviewWindow,
    prompt: State<'_, PromptState>,
) -> Result<Option<Value>, String> {
    ensure_prompt(&window)?;
    Ok(prompt.0.lock().expect("prompt lock").clone())
}

#[tauri::command]
pub async fn answer_record_prompt(
    window: WebviewWindow,
    app: AppHandle,
    state: State<'_, RuntimeState>,
    prompt: State<'_, PromptState>,
    accept: bool,
) -> Result<(), String> {
    ensure_prompt(&window)?;
    let key = prompt
        .0
        .lock()
        .expect("prompt lock")
        .as_ref()
        .and_then(|p| p.get("key").and_then(Value::as_str).map(str::to_string));
    let Some(key) = key else {
        let _ = window.hide();
        return Ok(());
    };
    let result = runtime::call(
        &state,
        "POST",
        "/recording/prompt",
        Some(json!({ "key": key, "accept": accept })),
    )
    .await;
    // The runtime didn't answer: keep the question on screen so it can be answered again.
    let response = result?;
    set(&app, None);
    let ok = response["status"].as_u64().is_some_and(|s| (200..300).contains(&s));
    if accept {
        use tauri_plugin_notification::NotificationExt;
        let (title, body) = if ok {
            (
                "Recording this meeting",
                "It stops when the call ends. Stop or discard it earlier from the tray menu."
                    .to_string(),
            )
        } else {
            let detail = response["body"]["detail"]
                .as_str()
                .unwrap_or("The recorder refused the request.")
                .to_string();
            ("Couldn't record this meeting", detail)
        };
        let _ = app.notification().builder().title(title).body(body).show();
    }
    Ok(())
}
