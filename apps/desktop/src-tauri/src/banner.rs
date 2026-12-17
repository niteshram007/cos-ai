//! The "Chief of Staff is controlling your computer" banner: a small always-on-top window at the
//! top of the primary screen, click-through and never focused, shown only while the runtime
//! reports `computer_control_active`, or (with other text) while a meeting is being recorded.
//! It loads a static local page and has no IPC permissions.

use tauri::{AppHandle, Manager, WebviewUrl, WebviewWindowBuilder};

pub const LABEL: &str = "banner";
const WIDTH: f64 = 640.0;
const HEIGHT: f64 = 40.0;

pub fn create(app: &AppHandle) -> tauri::Result<()> {
    let mut builder = WebviewWindowBuilder::new(app, LABEL, WebviewUrl::App("banner.html".into()))
        .title("Chief of Staff — working on this computer")
        .inner_size(WIDTH, HEIGHT)
        .resizable(false)
        .decorations(false)
        .always_on_top(true)
        .skip_taskbar(true)
        .focused(false)
        .shadow(false)
        .visible(false);
    if let Ok(Some(monitor)) = app.primary_monitor() {
        let scale = monitor.scale_factor();
        let logical_width = monitor.size().width as f64 / scale;
        let x = monitor.position().x as f64 / scale + (logical_width - WIDTH).max(0.0) / 2.0;
        let y = monitor.position().y as f64 / scale + 8.0;
        builder = builder.position(x, y);
    }
    builder.build()?;
    Ok(())
}

/// Switches the banner's text: "control" (the agent drives the computer) or "recording".
/// The page has no IPC; the shell sets a data attribute that its CSS keys on.
pub fn set_mode(app: &AppHandle, mode: &str) {
    if let Some(window) = app.get_webview_window(LABEL) {
        let mode = if mode == "recording" { "recording" } else { "control" };
        if let Err(err) = window.eval(&format!("document.body.dataset.mode = '{mode}';")) {
            log::warn!("banner mode change failed: {err}");
        }
    }
}

pub fn set_visible(app: &AppHandle, visible: bool) {
    if let Some(window) = app.get_webview_window(LABEL) {
        let result = if visible { window.show() } else { window.hide() };
        if let Err(err) = result {
            log::warn!("banner visibility change failed: {err}");
        }
        // Clicks pass through to whatever is underneath, so the banner never blocks the agent or
        // you. Set after show(): on Linux the native window only exists once it has been shown,
        // and setting it on a never-shown window panics inside tao.
        if visible {
            if let Err(err) = window.set_ignore_cursor_events(true) {
                log::warn!("banner click-through unavailable: {err}");
            }
        }
    }
}
