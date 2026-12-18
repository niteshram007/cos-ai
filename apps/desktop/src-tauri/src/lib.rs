//! COS AI desktop shell (Tauri 2).
//!
//! Responsibilities: host the bundled local UI, supervise the Python agent runtime sidecar,
//! provide the kill switch (tray + global shortcut), show the "agent is driving" banner, handle
//! `cos://pair` deep links, check for signed updates, and show the user's workspace (the server's
//! web app) in the `workspace` window. Remote web content is never loaded in a window that has IPC
//! access: the workspace window has no capability and talks to the shell only through
//! `/__desktop/*` navigations (see workspace.rs).

mod banner;
mod prompt;
mod runtime;
mod tray;
mod updates;
mod workspace;

use std::sync::Mutex;

use serde::Serialize;
use serde_json::Value;
use tauri::{AppHandle, Emitter, Manager, State, Webview, WindowEvent};

use runtime::RuntimeState;

pub(crate) const MAIN: &str = "main";

#[derive(Clone, Serialize, Debug, PartialEq)]
pub struct PairLink {
    pub code: String,
    pub server: Option<String>,
}

#[derive(Default)]
pub struct PendingPair(pub Mutex<Option<PairLink>>);

#[derive(Serialize)]
struct RuntimeInfo {
    port: Option<u16>,
    secret: String,
}

// Defence in depth: capabilities already restrict each command to the webviews below.

/// The main (local) window only.
fn ensure_main(webview: &Webview) -> Result<(), String> {
    if webview.label() == MAIN {
        Ok(())
    } else {
        Err("forbidden".into())
    }
}

/// The bundled local UI: the main window or the agent controls panel in the workspace window.
/// Never the workspace page itself (remote content), whose label is `workspace`.
fn ensure_local(webview: &Webview) -> Result<(), String> {
    if webview.label() == MAIN || webview.label() == workspace::CONTROLS {
        Ok(())
    } else {
        Err("forbidden".into())
    }
}

pub(crate) fn show_main(app: &AppHandle) {
    if let Some(window) = app.get_webview_window(MAIN) {
        let _ = window.unminimize();
        let _ = window.show();
        let _ = window.set_focus();
    }
}

/// `cos://pair?code=XXXX-XXXX&server=https://cos.example.com`
pub fn parse_pair_link(url: &tauri::Url) -> Option<PairLink> {
    if url.scheme() != "cos" {
        return None;
    }
    let target = url.host_str().unwrap_or_else(|| url.path().trim_matches('/'));
    if target != "pair" {
        return None;
    }
    let mut code = None;
    let mut server = None;
    for (key, value) in url.query_pairs() {
        match key.as_ref() {
            "code" => code = Some(value.to_string()),
            "server" => server = Some(value.to_string()),
            _ => {}
        }
    }
    let code = code?.trim().to_uppercase();
    if code.len() < 8 || code.len() > 12 || !code.chars().all(|c| c.is_ascii_alphanumeric() || c == '-') {
        return None;
    }
    // Only HTTPS servers (plain HTTP is accepted for localhost development).
    let server = server.filter(|s| {
        s.starts_with("https://") || s.starts_with("http://localhost") || s.starts_with("http://127.0.0.1")
    });
    Some(PairLink { code, server })
}

fn handle_deep_links(app: &AppHandle, urls: &[tauri::Url]) {
    for url in urls {
        if let Some(link) = parse_pair_link(url) {
            *app.state::<PendingPair>().0.lock().expect("pending pair lock") = Some(link.clone());
            show_main(app);
            let _ = app.emit_to(MAIN, "pair-link", link);
        }
    }
}

// --- commands (main window only) ---------------------------------------------------------

#[tauri::command]
fn runtime_info(webview: Webview, state: State<'_, RuntimeState>) -> Result<RuntimeInfo, String> {
    ensure_main(&webview)?;
    Ok(RuntimeInfo { port: state.port(), secret: state.secret.clone() })
}

#[tauri::command]
async fn runtime_call(
    webview: Webview,
    state: State<'_, RuntimeState>,
    method: String,
    path: String,
    body: Option<Value>,
) -> Result<Value, String> {
    ensure_local(&webview)?;
    runtime::call(&state, &method, &path, body).await
}

#[tauri::command]
async fn runtime_thumbnail(
    webview: Webview,
    state: State<'_, RuntimeState>,
    id: String,
) -> Result<String, String> {
    ensure_local(&webview)?;
    runtime::thumbnail(&state, &id).await
}

#[tauri::command]
fn take_pending_pair(webview: Webview, pending: State<'_, PendingPair>) -> Result<Option<PairLink>, String> {
    ensure_main(&webview)?;
    Ok(pending.0.lock().expect("pending pair lock").take())
}

/// Opens (or shows) the workspace window; called by the local UI after sign-in and from Home.
/// The workspace is the app: once it is open, the local controls window steps aside. The agent
/// controls then open as a panel inside the workspace (tray "Agent controls", the workspace's
/// `/__desktop/controls`).
#[tauri::command]
async fn open_workspace(webview: Webview, app: AppHandle) -> Result<(), String> {
    ensure_main(&webview)?;
    workspace::open(&app).await?;
    hide_main(&app);
    Ok(())
}

/// The controls panel's close button.
#[tauri::command]
fn close_controls(webview: Webview, app: AppHandle) -> Result<(), String> {
    if webview.label() != workspace::CONTROLS {
        return Err("forbidden".into());
    }
    workspace::hide_controls(&app);
    Ok(())
}

pub(crate) fn hide_main(app: &AppHandle) {
    if let Some(window) = app.get_webview_window(MAIN) {
        let _ = window.hide();
    }
}

#[tauri::command]
fn app_platform() -> &'static str {
    std::env::consts::OS
}

// --- kill switch shortcut ------------------------------------------------------------------

#[cfg(desktop)]
fn stop_shortcut() -> tauri_plugin_global_shortcut::Shortcut {
    use tauri_plugin_global_shortcut::{Code, Modifiers, Shortcut};
    // macOS ⌘⇧Esc · Linux Ctrl+Shift+Esc · Windows Ctrl+Alt+Esc (Ctrl+Shift+Esc opens Task Manager).
    #[cfg(target_os = "macos")]
    let modifiers = Modifiers::SUPER | Modifiers::SHIFT;
    #[cfg(target_os = "windows")]
    let modifiers = Modifiers::CONTROL | Modifiers::ALT;
    #[cfg(not(any(target_os = "macos", target_os = "windows")))]
    let modifiers = Modifiers::CONTROL | Modifiers::SHIFT;
    Shortcut::new(Some(modifiers), Code::Escape)
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let mut builder = tauri::Builder::default();

    // Must be registered first. With the `deep-link` feature, links that launch a second
    // instance are forwarded to the deep-link handler of the running instance.
    #[cfg(desktop)]
    {
        builder = builder.plugin(tauri_plugin_single_instance::init(|app, _argv, _cwd| {
            workspace::show_primary(app);
        }));
    }

    builder = builder
        .plugin(tauri_plugin_deep_link::init())
        .plugin(tauri_plugin_shell::init())
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_notification::init())
        .plugin(tauri_plugin_process::init());

    #[cfg(desktop)]
    {
        builder = builder
            .plugin(tauri_plugin_updater::Builder::new().build())
            .plugin(tauri_plugin_autostart::init(
                tauri_plugin_autostart::MacosLauncher::LaunchAgent,
                None,
            ));
    }

    let app = builder
        .manage(RuntimeState::new())
        .manage(PendingPair::default())
        .manage(workspace::WorkspaceState::default())
        .manage(prompt::PromptState::default())
        .manage(updates::UpdateState::default())
        .invoke_handler(tauri::generate_handler![
            runtime_info,
            runtime_call,
            runtime_thumbnail,
            take_pending_pair,
            open_workspace,
            close_controls,
            app_platform,
            prompt::record_prompt_info,
            prompt::answer_record_prompt
        ])
        .on_window_event(|window, event| match event {
            // Closing the main or workspace window keeps the agent running in the tray (Quit is in
            // the tray); the workspace keeps its page and session for the next "Open workspace".
            WindowEvent::CloseRequested { api, .. }
                if window.label() == MAIN || window.label() == workspace::LABEL =>
            {
                api.prevent_close();
                let _ = window.hide();
            }
            WindowEvent::Resized(_) | WindowEvent::ScaleFactorChanged { .. }
                if window.label() == workspace::LABEL =>
            {
                workspace::layout_controls(window.app_handle());
            }
            _ => {}
        })
        .setup(|app| {
            let handle = app.handle().clone();

            #[cfg(desktop)]
            {
                use tauri_plugin_global_shortcut::{GlobalShortcutExt, ShortcutState};
                let stop = stop_shortcut();
                app.handle().plugin(
                    tauri_plugin_global_shortcut::Builder::new()
                        .with_handler(move |app, shortcut, event| {
                            if shortcut == &stop && matches!(event.state(), ShortcutState::Pressed) {
                                runtime::post_async(
                                    app,
                                    "/stop",
                                    Some(("Agent stopped", "All agent activity is paused.")),
                                );
                            }
                        })
                        .build(),
                )?;
                if let Err(err) = app.global_shortcut().register(stop) {
                    log::warn!("could not register the stop shortcut: {err}");
                }
            }

            // Deep links: register schemes on Linux (and Windows dev builds), then handle the
            // link that launched us and any that arrive later.
            {
                use tauri_plugin_deep_link::DeepLinkExt;
                #[cfg(any(target_os = "linux", all(debug_assertions, windows)))]
                {
                    if let Err(err) = app.deep_link().register_all() {
                        log::warn!("deep link registration failed: {err}");
                    }
                }
                if let Ok(Some(urls)) = app.deep_link().get_current() {
                    handle_deep_links(&handle, &urls);
                }
                let link_handle = handle.clone();
                app.deep_link().on_open_url(move |event| {
                    handle_deep_links(&link_handle, &event.urls());
                });
            }

            tray::create(&handle)?;
            banner::create(&handle)?;
            prompt::create(&handle)?;
            // The main window starts hidden: once the runtime is ready, a signed-in computer opens
            // the workspace and an unpaired one shows the sign-in screen (workspace.rs).
            workspace::launch_fallback(&handle);
            runtime::start(handle.clone());
            updates::start(handle.clone());
            runtime::watch_computer_control(handle);
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building COS AI");

    app.run(|handle, event| {
        if let tauri::RunEvent::Exit = event {
            runtime::shutdown(handle);
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    fn link(s: &str) -> Option<PairLink> {
        parse_pair_link(&tauri::Url::parse(s).unwrap())
    }

    #[test]
    fn parses_pair_links() {
        assert_eq!(
            link("cos://pair?code=gdm6-45qu&server=https://cos.example.com"),
            Some(PairLink { code: "GDM6-45QU".into(), server: Some("https://cos.example.com".into()) })
        );
        assert_eq!(link("cos://pair?code=GDM645QU&server=http://evil.example.com").unwrap().server, None);
        assert_eq!(link("cos://other?code=GDM645QU"), None);
        assert_eq!(link("https://pair?code=GDM645QU"), None);
        assert_eq!(link("cos://pair?code=<script>"), None);
    }
}
