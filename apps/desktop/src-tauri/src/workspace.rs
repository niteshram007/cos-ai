//! The workspace window: the user's Chief of Staff web app (Command chat, Memory, Tasks,
//! documents) from the paired server, signed in with a session bound to this device.
//!
//! - The runtime asks the server for a one-time sign-in link (`POST /workspace-link`, which calls
//!   `POST /api/v1/devices/{id}/session-handoff` with the device token); the window loads it, the
//!   server sets a device-bound session cookie and redirects to `/app`.
//! - The window shows remote content, so it gets **no IPC capability** (see capabilities/main.json:
//!   only the main window is listed). The page talks to the shell one way only, by navigating to
//!   `<server origin>/__desktop/<action>`: `on_navigation` cancels that navigation and handles
//!   the action (`reauth`, `controls`, `permissions`, `activity`).
//! - Navigation stays on the server origin. Links to any other origin open in the system browser.
//! - The agent controls open as a panel on the right of this window: a second webview, labelled
//!   `workspace-controls`, showing the bundled local UI. Only that webview has IPC (its own
//!   capability, capabilities/controls.json, granted by webview label); the workspace page beside
//!   it still has none, and the panel can only navigate within the bundled UI.

use std::sync::atomic::{AtomicBool, AtomicU32, Ordering};
use std::sync::Mutex;
use std::time::{Duration, Instant};

use tauri::webview::{DownloadEvent, NewWindowResponse, WebviewBuilder};
use tauri::{
    AppHandle, Emitter, LogicalPosition, LogicalSize, Manager, Url, WebviewUrl, WebviewWindow,
    WebviewWindowBuilder,
};

use crate::runtime::{self, RuntimeState};

pub const LABEL: &str = "workspace";
/// The agent controls panel inside the workspace window (bundled local UI, with IPC).
pub const CONTROLS: &str = "workspace-controls";
/// Width of the controls panel, in logical pixels (never more than the window).
const PANEL_WIDTH: f64 = 400.0;
const POPUP_PREFIX: &str = "workspace-popup-";
const TITLE: &str = "Chief of Staff";
const UA_TOKEN: &str = "ChiefOfStaffDesktop";
/// A page that keeps asking to re-authenticate (or bouncing to /login) is not re-signed in more
/// often than this, so a broken session can't loop.
const REAUTH_MIN_INTERVAL: Duration = Duration::from_secs(10);
/// The same external link is opened in the browser at most once in this window.
const EXTERNAL_DEDUPE: Duration = Duration::from_secs(2);
/// If the runtime hasn't reported in by then, show the main window so the app is not invisible.
const LAUNCH_FALLBACK: Duration = Duration::from_secs(12);

#[derive(Default)]
pub struct WorkspaceState {
    /// The launch decision (open the workspace or show the sign-in screen) was made.
    launch_decided: AtomicBool,
    opening: AtomicBool,
    popups: AtomicU32,
    /// Origin the workspace window is locked to (ASCII serialization).
    origin: Mutex<Option<String>>,
    last_reauth: Mutex<Option<Instant>>,
    last_external: Mutex<Option<(String, Instant)>>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DesktopAction {
    Reauth,
    Controls,
    Permissions,
    Activity,
    /// Start recording this computer's microphone and meeting audio (Meetings → Record).
    Record,
    /// Stop that recording and send it for transcription.
    RecordStop,
    /// Download the new version, replace the installed app and restart (the page's update banner).
    Update,
}

impl DesktopAction {
    fn parse(name: &str) -> Option<Self> {
        match name {
            "reauth" => Some(Self::Reauth),
            "controls" => Some(Self::Controls),
            "permissions" => Some(Self::Permissions),
            "activity" => Some(Self::Activity),
            "record" => Some(Self::Record),
            "record-stop" => Some(Self::RecordStop),
            "update" => Some(Self::Update),
            _ => None,
        }
    }

    /// Route in the local UI (the controls panel, or the main window as a fallback).
    fn route(self) -> &'static str {
        match self {
            Self::Reauth | Self::Controls | Self::Record | Self::RecordStop | Self::Update => {
                "home"
            }
            Self::Permissions => "permissions",
            Self::Activity => "activity",
        }
    }
}

#[derive(Debug, PartialEq, Eq)]
pub enum Nav {
    /// Same origin: let the webview navigate.
    Allow,
    /// `<origin>/__desktop/<action>`: cancel and handle in the shell.
    Action(DesktopAction),
    /// The server's sign-in page: the device session expired; re-authenticate instead.
    Login,
    /// Another origin (http/https/mailto/tel): cancel and open in the system browser.
    External,
    /// Anything else (unknown `/__desktop/*` action, file:, javascript:, custom schemes): cancel.
    Block,
}

/// The origin the workspace is locked to, e.g. `https://172.16.5.123` (scheme + host + port).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Origin(String);

impl Origin {
    pub fn of(url: &Url) -> Self {
        Self(url.origin().ascii_serialization())
    }

    fn is_opaque(&self) -> bool {
        self.0 == "null"
    }
}

/// Decides what to do with a navigation of the workspace window to `target`.
pub fn decide(origin: &Origin, target: &Url) -> Nav {
    match target.scheme() {
        "about" => {
            return if matches!(target.path(), "blank" | "srcdoc") { Nav::Allow } else { Nav::Block };
        }
        "http" | "https" | "blob" => {}
        "mailto" | "tel" => return Nav::External,
        _ => return Nav::Block,
    }
    let target_origin = Origin::of(target);
    if origin.is_opaque() || target_origin.is_opaque() || &target_origin != origin {
        return if target.scheme() == "blob" { Nav::Block } else { Nav::External };
    }
    if target.scheme() == "blob" {
        return Nav::Allow;
    }
    let path = target.path();
    if let Some(action) = path.strip_prefix("/__desktop/") {
        return DesktopAction::parse(action.trim_end_matches('/')).map_or(Nav::Block, Nav::Action);
    }
    if path == "/__desktop" {
        return Nav::Block;
    }
    if path == "/login" || path == "/login/" {
        return Nav::Login;
    }
    Nav::Allow
}

/// The platform's usual webview user agent with ` ChiefOfStaffDesktop/<version>` appended, so
/// the server can tell it is rendering inside the desktop app. Tauri can only set a full string.
pub fn compose_user_agent(os: &str, arch: &str, webview_version: Option<&str>, app_version: &str) -> String {
    let base = match os {
        "windows" => {
            // WebView2 (Chromium) with the reduced Chrome UA format.
            let full = webview_version.filter(|v| !v.is_empty()).unwrap_or("130.0.0.0");
            let major = full.split('.').next().unwrap_or("130");
            format!(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) \
                 Chrome/{major}.0.0.0 Safari/537.36 Edg/{full}"
            )
        }
        // WKWebView's default (it carries no Version/Safari tokens).
        "macos" => "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko)"
            .to_string(),
        // WebKitGTK's default.
        _ => format!(
            "Mozilla/5.0 (X11; Linux {arch}) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15"
        ),
    };
    format!("{base} {UA_TOKEN}/{app_version}")
}

fn user_agent(app: &AppHandle) -> String {
    let webview_version = tauri::webview_version().ok();
    compose_user_agent(
        std::env::consts::OS,
        std::env::consts::ARCH,
        webview_version.as_deref(),
        &app.package_info().version.to_string(),
    )
}

// --- runtime --------------------------------------------------------------------------------

enum LinkError {
    /// Not paired / device removed: the user has to sign in again.
    SignedOut(String),
    Other(String),
}

impl LinkError {
    fn message(&self) -> &str {
        match self {
            Self::SignedOut(m) | Self::Other(m) => m,
        }
    }
}

/// Asks the runtime for a one-time workspace sign-in link.
async fn fetch_link(app: &AppHandle) -> Result<Url, LinkError> {
    let response = runtime::call(&app.state::<RuntimeState>(), "POST", "/workspace-link", None)
        .await
        .map_err(LinkError::Other)?;
    let status = response["status"].as_u64().unwrap_or(0);
    let body = &response["body"];
    if status != 200 {
        let detail = body["detail"]
            .as_str()
            .map(str::to_string)
            .unwrap_or_else(|| format!("The agent runtime answered {status}."));
        return Err(if status == 403 || status == 409 {
            LinkError::SignedOut(detail)
        } else {
            LinkError::Other(detail)
        });
    }
    let url = body["url"]
        .as_str()
        .and_then(|u| Url::parse(u).ok())
        .filter(|u| matches!(u.scheme(), "https" | "http"))
        .ok_or_else(|| LinkError::Other("The server sent an invalid workspace link.".into()))?;
    Ok(url)
}

fn notify(app: &AppHandle, title: &str, body: &str) {
    use tauri_plugin_notification::NotificationExt;
    let _ = app.notification().builder().title(title).body(body).show();
}

// --- window ---------------------------------------------------------------------------------

fn show_window(window: &WebviewWindow) {
    let _ = window.unminimize();
    let _ = window.show();
    let _ = window.set_focus();
}

/// Shows the main (local) window at a route of the local UI.
pub fn show_main_at(app: &AppHandle, route: &str) {
    crate::show_main(app);
    let _ = app.emit_to(crate::MAIN, "navigate", route.to_string());
}

/// Opens (or shows) the workspace window. Fetches a fresh sign-in link only when the window does
/// not exist yet; a hidden window keeps its page and session.
pub async fn open(app: &AppHandle) -> Result<(), String> {
    let state = app.state::<WorkspaceState>();
    state.launch_decided.store(true, Ordering::SeqCst);
    if let Some(window) = app.get_webview_window(LABEL) {
        show_window(&window);
        return Ok(());
    }
    if state.opening.swap(true, Ordering::SeqCst) {
        return Ok(()); // another open is in flight; its window will appear
    }
    let result = async {
        let link = match fetch_link(app).await {
            Ok(link) => link,
            Err(LinkError::SignedOut(message)) => {
                show_main_at(app, "pair");
                return Err(message);
            }
            Err(LinkError::Other(message)) => return Err(message),
        };
        build(app, link).map_err(|e| format!("Could not open the workspace window: {e}"))
    }
    .await;
    state.opening.store(false, Ordering::SeqCst);
    result
}

/// Opens the workspace and reports failures as a notification (tray, launch, page actions).
pub fn open_in_background(app: &AppHandle) {
    let app = app.clone();
    tauri::async_runtime::spawn(async move {
        if let Err(err) = open(&app).await {
            log::warn!("could not open the workspace: {err}");
            notify(&app, "Couldn't open your workspace", &err);
        }
    });
}

fn build(app: &AppHandle, link: Url) -> tauri::Result<()> {
    let origin = Origin::of(&link);
    *app.state::<WorkspaceState>().origin.lock().expect("origin lock") = Some(origin.0.clone());
    let window = configure(
        app,
        WebviewWindowBuilder::new(app, LABEL, WebviewUrl::External(link)),
        origin,
    )
    .title(TITLE)
    .inner_size(1200.0, 820.0)
    .min_inner_size(420.0, 520.0)
    .center()
    .focused(true)
    .build()?;
    show_window(&window);
    Ok(())
}

/// Hooks shared by the workspace window and the pop-up windows it opens.
fn configure<'a>(
    app: &AppHandle,
    builder: WebviewWindowBuilder<'a, tauri::Wry, AppHandle>,
    origin: Origin,
) -> WebviewWindowBuilder<'a, tauri::Wry, AppHandle> {
    let nav_app = app.clone();
    let nav_origin = origin.clone();
    let popup_app = app.clone();
    let download_app = app.clone();
    builder
        .user_agent(&user_agent(app))
        // Let the page receive dropped files (chat attachments, Library, recordings): with the
        // shell's own drop handler on, WebKitGTK/WebView2 never deliver them to the page.
        .disable_drag_drop_handler()
        .on_navigation(move |url| handle_navigation(&nav_app, &nav_origin, url))
        .on_new_window(move |url, features| {
            if decide(&origin, &url) == Nav::Allow && matches!(url.scheme(), "https" | "http") {
                // Same-origin pop-up (e.g. a document preview): its own window with the same
                // rules, sharing the session.
                match open_popup(&popup_app, &origin, url, features) {
                    Some(window) => NewWindowResponse::Create { window },
                    None => NewWindowResponse::Deny,
                }
            } else {
                match decide(&origin, &url) {
                    Nav::External => open_external(&popup_app, &url),
                    Nav::Action(action) => run_action(&popup_app, action),
                    _ => {}
                }
                NewWindowResponse::Deny
            }
        })
        .on_download(move |_webview, event| {
            if let DownloadEvent::Finished { path, success, .. } = event {
                let body = match (success, path.as_ref().and_then(|p| p.file_name())) {
                    (true, Some(name)) => format!("{} is in your Downloads folder.", name.to_string_lossy()),
                    (true, None) => "The file is in your Downloads folder.".to_string(),
                    (false, _) => "The download did not complete.".to_string(),
                };
                notify(&download_app, if success { "Download complete" } else { "Download failed" }, &body);
            }
            true // default destination: the Downloads folder, never overwriting
        })
}

fn open_popup(
    app: &AppHandle,
    origin: &Origin,
    url: Url,
    features: tauri::webview::NewWindowFeatures,
) -> Option<WebviewWindow> {
    let n = app.state::<WorkspaceState>().popups.fetch_add(1, Ordering::SeqCst);
    let label = format!("{POPUP_PREFIX}{n}");
    let builder = WebviewWindowBuilder::new(app, label, WebviewUrl::External(url))
        .title(TITLE)
        .inner_size(1000.0, 760.0)
        .min_inner_size(420.0, 520.0)
        .window_features(features);
    match configure(app, builder, origin.clone()).build() {
        Ok(window) => Some(window),
        Err(err) => {
            log::warn!("could not open a workspace pop-up: {err}");
            None
        }
    }
}

fn handle_navigation(app: &AppHandle, origin: &Origin, url: &Url) -> bool {
    match decide(origin, url) {
        Nav::Allow => true,
        Nav::Action(action) => {
            run_action(app, action);
            false
        }
        Nav::Login => {
            if reauth_allowed(app) {
                spawn_reauth(app);
                false
            } else {
                true // just re-signed in and bounced again: let the page show
            }
        }
        Nav::External => {
            open_external(app, url);
            false
        }
        Nav::Block => {
            log::warn!("workspace: blocked navigation to {}", redact(url));
            false
        }
    }
}

fn run_action(app: &AppHandle, action: DesktopAction) {
    match action {
        DesktopAction::Reauth => {
            if reauth_allowed(app) {
                spawn_reauth(app);
            } else {
                log::warn!("workspace: re-authentication requested again too soon; ignored");
            }
        }
        // Reports the outcome as a notification (and the runtime shows its recording banner).
        DesktopAction::Record => runtime::recording_async(app, true),
        DesktopAction::RecordStop => runtime::recording_async(app, false),
        DesktopAction::Update => crate::updates::update_now(app, true),
        other => {
            // Off the webview callback: window changes from inside it can re-enter the webview.
            let app = app.clone();
            tauri::async_runtime::spawn(async move { show_controls(&app, other.route()) });
        }
    }
}

fn reauth_allowed(app: &AppHandle) -> bool {
    let state = app.state::<WorkspaceState>();
    let mut last = state.last_reauth.lock().expect("reauth lock");
    let now = Instant::now();
    if last.is_some_and(|t| now.duration_since(t) < REAUTH_MIN_INTERVAL) {
        return false;
    }
    *last = Some(now);
    true
}

fn spawn_reauth(app: &AppHandle) {
    let app = app.clone();
    tauri::async_runtime::spawn(async move { reauth(&app).await });
}

/// Fetches a fresh sign-in link and loads it in the workspace window.
async fn reauth(app: &AppHandle) {
    let link = match fetch_link(app).await {
        Ok(link) => link,
        Err(LinkError::SignedOut(message)) => {
            log::warn!("workspace re-authentication: signed out: {message}");
            close_all(app, true);
            show_main_at(app, "pair");
            return;
        }
        Err(err) => {
            log::warn!("workspace re-authentication failed: {}", err.message());
            notify(app, "Couldn't reconnect your workspace", err.message());
            return;
        }
    };
    let same_origin = app
        .state::<WorkspaceState>()
        .origin
        .lock()
        .expect("origin lock")
        .as_deref()
        == Some(Origin::of(&link).0.as_str());
    match app.get_webview_window(LABEL) {
        Some(window) if same_origin => {
            if let Err(err) = window.navigate(link) {
                log::warn!("workspace navigation failed: {err}");
            }
        }
        Some(_) => {
            // Signed in to a different server since the window was built: start over.
            close_all(app, false);
            if let Err(err) = build(app, link) {
                log::warn!("could not reopen the workspace: {err}");
            }
        }
        None => {
            if let Err(err) = build(app, link) {
                log::warn!("could not open the workspace: {err}");
            }
        }
    }
}

fn open_external(app: &AppHandle, url: &Url) {
    {
        let state = app.state::<WorkspaceState>();
        let mut last = state.last_external.lock().expect("external lock");
        let now = Instant::now();
        if let Some((prev, at)) = last.as_ref() {
            if prev == url.as_str() && now.duration_since(*at) < EXTERNAL_DEDUPE {
                return;
            }
        }
        *last = Some((url.as_str().to_string(), now));
    }
    use tauri_plugin_opener::OpenerExt;
    if let Err(err) = app.opener().open_url(url.as_str(), None::<&str>) {
        log::warn!("could not open {} in the browser: {err}", redact(url));
    }
}

/// URL for logs without its query string (sign-in codes, tokens).
fn redact(url: &Url) -> String {
    let mut url = url.clone();
    url.set_query(None);
    url.set_fragment(None);
    url.to_string()
}

/// Closes the workspace window and its pop-ups. With `forget`, also clears the webview's
/// browsing data so the device-bound session cookie does not outlive the pairing.
fn close_all(app: &AppHandle, forget: bool) {
    for (label, window) in app.webview_windows() {
        if label == LABEL || label.starts_with(POPUP_PREFIX) {
            if forget && label == LABEL {
                if let Err(err) = window.clear_all_browsing_data() {
                    log::warn!("could not clear workspace browsing data: {err}");
                }
            }
            let _ = window.destroy();
        }
    }
    *app.state::<WorkspaceState>().origin.lock().expect("origin lock") = None;
}

// --- agent controls panel -------------------------------------------------------------------

/// Shows the agent controls inside the workspace window, at a route of the local UI (`home`,
/// `permissions`, `activity`). Without a workspace window (not open yet, or it failed), the
/// controls window is shown instead.
pub fn show_controls(app: &AppHandle, route: &str) {
    let Some(window) = app.get_webview_window(LABEL) else {
        show_main_at(app, route);
        return;
    };
    show_window(&window);
    if let Some(panel) = app.get_webview(CONTROLS) {
        let _ = panel.show();
        layout_controls(app);
        let _ = app.emit_to(CONTROLS, "navigate", route.to_string());
        let _ = panel.set_focus();
        return;
    }
    if let Err(err) = add_controls(app, &window, route) {
        log::warn!("could not open the agent controls panel: {err}");
        show_main_at(app, route);
    }
}

/// The panel's close button: hides it (it keeps its state for the next time).
pub fn hide_controls(app: &AppHandle) {
    if let Some(panel) = app.get_webview(CONTROLS) {
        let _ = panel.hide();
    }
    if let Some(window) = app.get_webview_window(LABEL) {
        let _ = window.set_focus();
    }
}

/// Whether a navigation of the controls panel stays inside the bundled UI.
fn is_local_ui(url: &Url) -> bool {
    match (url.scheme(), url.host_str()) {
        ("tauri", Some("localhost")) => true,                     // macOS, Linux
        ("http" | "https", Some("tauri.localhost")) => true,      // Windows
        ("http", Some("127.0.0.1")) => cfg!(debug_assertions) && url.port() == Some(1420), // dev
        _ => false,
    }
}

fn add_controls(app: &AppHandle, window: &WebviewWindow, route: &str) -> tauri::Result<()> {
    let route = serde_json::to_string(route).unwrap_or_else(|_| "\"home\"".into());
    let builder = WebviewBuilder::new(CONTROLS, WebviewUrl::App("index.html".into()))
        // Tells the local UI it is the panel (no "Open workspace", a close button, no update
        // checks: the main window does those) and which screen to start on.
        .initialization_script(format!("window.__COS_PANEL__ = {{ route: {route} }};"))
        .on_navigation(|url| {
            let ok = is_local_ui(url);
            if !ok {
                log::warn!("controls panel: blocked navigation to {}", redact(url));
            }
            ok
        });
    let (position, size) = panel_bounds(window);
    let host = window.as_ref().window();
    let panel = host.add_child(builder, position, size)?;
    #[cfg(target_os = "linux")]
    pack_beside(app, &host);
    #[cfg(not(target_os = "linux"))]
    let _ = app;
    let _ = panel.set_focus();
    Ok(())
}

/// Right-hand strip of the window, in logical pixels.
fn panel_bounds(window: &WebviewWindow) -> (LogicalPosition<f64>, LogicalSize<f64>) {
    let scale = window.scale_factor().unwrap_or(1.0);
    let inner = window
        .inner_size()
        .map(|s| s.to_logical::<f64>(scale))
        .unwrap_or(LogicalSize::new(1200.0, 820.0));
    let width = PANEL_WIDTH.min(inner.width);
    (LogicalPosition::new(inner.width - width, 0.0), LogicalSize::new(width, inner.height))
}

/// Keeps the panel on the right edge when the workspace window is resized. On macOS and Windows
/// the panel floats over the page's right edge; on Linux it sits beside the page (pack_beside).
pub fn layout_controls(app: &AppHandle) {
    #[cfg(not(target_os = "linux"))]
    if let (Some(window), Some(panel)) = (app.get_webview_window(LABEL), app.get_webview(CONTROLS)) {
        let (position, size) = panel_bounds(&window);
        let _ = panel.set_position(position);
        let _ = panel.set_size(size);
    }
    #[cfg(target_os = "linux")]
    let _ = app; // GTK lays the panel out itself
}

/// Linux: tauri puts every webview of a window in one vertical GTK box, ignoring positions.
/// Turn the box horizontal and give the panel (the last webview added) a fixed width, so the
/// page keeps the rest of the window. Hiding the panel gives the page the full width again.
#[cfg(target_os = "linux")]
fn pack_beside(app: &AppHandle, host: &tauri::Window) {
    let host = host.clone();
    let _ = app.run_on_main_thread(move || {
        use gtk::prelude::*;
        let Ok(vbox) = host.default_vbox() else { return };
        vbox.set_orientation(gtk::Orientation::Horizontal);
        if let Some(panel) = vbox.children().last() {
            panel.set_size_request(PANEL_WIDTH as i32, -1);
            vbox.set_child_packing(panel, false, true, 0, gtk::PackType::Start);
        }
    });
}

// --- lifecycle ------------------------------------------------------------------------------

/// First `COS_RUNTIME_READY`: open the workspace if this computer is signed in, otherwise show
/// the sign-in screen. Runs once per launch.
pub fn on_runtime_ready(app: &AppHandle) {
    let app = app.clone();
    tauri::async_runtime::spawn(async move {
        let state = app.state::<WorkspaceState>();
        if state.launch_decided.load(Ordering::SeqCst) {
            return;
        }
        let paired = runtime::call(&app.state::<RuntimeState>(), "GET", "/status", None)
            .await
            .ok()
            .and_then(|v| v["body"]["paired"].as_bool());
        if state.launch_decided.swap(true, Ordering::SeqCst) {
            return;
        }
        if paired == Some(true) {
            match open(&app).await {
                // Only the workspace at launch, even if the slow-start fallback showed the
                // controls window meanwhile.
                Ok(()) => crate::hide_main(&app),
                Err(err) => {
                    log::warn!("could not open the workspace at launch: {err}");
                    crate::show_main(&app); // shows the connection state and "Open workspace"
                }
            }
        } else {
            crate::show_main(&app);
        }
    });
}

/// Shows the main window if the runtime has not reported in shortly after launch, so the app is
/// never invisible. It does not take the launch decision: when the runtime reports in later, a
/// signed-in computer still opens the workspace (and the main window is hidden again). A slow
/// start is common: the AppImage and the PyInstaller sidecar both unpack themselves first.
pub fn launch_fallback(app: &AppHandle) {
    let app = app.clone();
    tauri::async_runtime::spawn(async move {
        tokio::time::sleep(LAUNCH_FALLBACK).await;
        if !app.state::<WorkspaceState>().launch_decided.load(Ordering::SeqCst) {
            crate::show_main(&app);
        }
    });
}

/// The runtime reported `paired: false` after being paired (unpaired here, or revoked from the
/// server): close the workspace, drop its session and show the sign-in screen.
pub fn on_unpaired(app: &AppHandle) {
    let app = app.clone();
    tauri::async_runtime::spawn(async move {
        if app.get_webview_window(LABEL).is_some() {
            close_all(&app, true);
            show_main_at(&app, "pair");
        }
    });
}

/// Second launch / dock click: the workspace if it exists, else the main window.
pub fn show_primary(app: &AppHandle) {
    match app.get_webview_window(LABEL) {
        Some(window) => show_window(&window),
        None => crate::show_main(app),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn nav(target: &str) -> Nav {
        let origin = Origin::of(&Url::parse("https://172.16.5.123").unwrap());
        decide(&origin, &Url::parse(target).unwrap())
    }

    #[test]
    fn same_origin_is_allowed() {
        assert_eq!(nav("https://172.16.5.123/app"), Nav::Allow);
        assert_eq!(nav("https://172.16.5.123/api/v1/auth/desktop?code=x"), Nav::Allow);
        assert_eq!(nav("https://172.16.5.123:443/app/memory#x"), Nav::Allow);
        assert_eq!(nav("blob:https://172.16.5.123/7f1c"), Nav::Allow);
        assert_eq!(nav("about:blank"), Nav::Allow);
    }

    #[test]
    fn desktop_actions() {
        assert_eq!(nav("https://172.16.5.123/__desktop/reauth"), Nav::Action(DesktopAction::Reauth));
        assert_eq!(nav("https://172.16.5.123/__desktop/controls"), Nav::Action(DesktopAction::Controls));
        assert_eq!(
            nav("https://172.16.5.123/__desktop/permissions/?from=menu"),
            Nav::Action(DesktopAction::Permissions)
        );
        assert_eq!(nav("https://172.16.5.123/__desktop/activity"), Nav::Action(DesktopAction::Activity));
        assert_eq!(nav("https://172.16.5.123/__desktop/record"), Nav::Action(DesktopAction::Record));
        assert_eq!(nav("https://172.16.5.123/__desktop/update"), Nav::Action(DesktopAction::Update));
        assert_eq!(
            nav("https://172.16.5.123/__desktop/record-stop"),
            Nav::Action(DesktopAction::RecordStop)
        );
        assert_eq!(nav("https://172.16.5.123/__desktop/unpair"), Nav::Block);
        assert_eq!(nav("https://172.16.5.123/__desktop"), Nav::Block);
        assert_eq!(nav("https://172.16.5.123/login?next=/app"), Nav::Login);
        // Only on the server origin.
        assert_eq!(nav("https://evil.example/__desktop/controls"), Nav::External);
        assert_eq!(DesktopAction::Activity.route(), "activity");
        assert_eq!(DesktopAction::Controls.route(), "home");
    }

    #[test]
    fn other_origins_and_schemes() {
        assert_eq!(nav("https://docs.example.com/x"), Nav::External);
        assert_eq!(nav("http://172.16.5.123/app"), Nav::External); // scheme is part of the origin
        assert_eq!(nav("https://172.16.5.123:8443/app"), Nav::External);
        assert_eq!(nav("mailto:someone@example.com"), Nav::External);
        assert_eq!(nav("blob:https://evil.example/1"), Nav::Block);
        assert_eq!(nav("file:///etc/passwd"), Nav::Block);
        assert_eq!(nav("javascript:alert(1)"), Nav::Block);
        assert_eq!(nav("cos://pair?code=ABCD-EFGH"), Nav::Block);
        assert_eq!(nav("tauri://localhost/index.html"), Nav::Block);
        assert_eq!(nav("data:text/html,hi"), Nav::Block);
    }

    #[test]
    fn user_agents_end_with_the_app_token() {
        let mac = compose_user_agent("macos", "aarch64", Some("20621"), "0.2.0");
        assert!(mac.starts_with("Mozilla/5.0 (Macintosh;") && mac.ends_with(" ChiefOfStaffDesktop/0.2.0"));
        let win = compose_user_agent("windows", "x86_64", Some("131.0.2903.70"), "0.2.0");
        assert!(win.contains("Chrome/131.0.0.0") && win.contains("Edg/131.0.2903.70"));
        assert!(win.ends_with(" ChiefOfStaffDesktop/0.2.0"));
        let linux = compose_user_agent("linux", "x86_64", None, "0.2.0");
        assert!(linux.contains("(X11; Linux x86_64)") && linux.ends_with(" ChiefOfStaffDesktop/0.2.0"));
    }

    #[test]
    fn controls_panel_stays_in_the_bundled_ui() {
        let local = |u: &str| is_local_ui(&Url::parse(u).unwrap());
        assert!(local("tauri://localhost/index.html#/permissions"));
        assert!(local("http://tauri.localhost/index.html"));
        assert!(local("https://tauri.localhost/index.html"));
        assert!(!local("https://172.16.5.123/app"));
        assert!(!local("https://tauri.localhost.evil.example/"));
        assert!(!local("tauri://evil/index.html"));
        assert!(!local("file:///etc/passwd"));
        assert_eq!(local("http://127.0.0.1:1420/"), cfg!(debug_assertions));
        assert!(!local("http://127.0.0.1:8080/"));
        assert_eq!(DesktopAction::Permissions.route(), "permissions");
    }

    #[test]
    fn logs_never_carry_query_strings() {
        let url = Url::parse("https://172.16.5.123/api/v1/auth/desktop?code=secret#x").unwrap();
        assert_eq!(redact(&url), "https://172.16.5.123/api/v1/auth/desktop");
    }
}
