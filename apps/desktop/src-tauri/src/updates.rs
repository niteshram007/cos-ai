//! One-click updates, done by the shell itself (tauri-plugin-updater):
//!
//! - **Update now**: the workspace page's banner navigates to `/__desktop/update` (workspace.rs)
//!   and the tray has "Check for updates". Both download the new version, check its signature
//!   (the updater public key is built in), replace the installed app and restart it. On Linux a
//!   `.deb` install asks for an administrator password (dpkg); AppImage, macOS and Windows don't.
//! - **In the background**: 30 s after start and every 6 hours the shell checks quietly and, when
//!   a new version is out, says so in a notification (once per version). Nothing installs
//!   without a click.
//!
//! The person asked for it, so there is no second confirmation; their work is on the server and
//! the local runtime is stopped cleanly before the restart.

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Mutex;
use std::time::Duration;

use tauri::{AppHandle, Manager};
use tauri_plugin_updater::UpdaterExt;

use crate::runtime;

const FIRST_CHECK: Duration = Duration::from_secs(30);
const EVERY: Duration = Duration::from_secs(6 * 60 * 60);

#[derive(Default)]
pub struct UpdateState {
    busy: AtomicBool,
    /// The version we last told the person about, so a notification isn't repeated.
    announced: Mutex<Option<String>>,
}

fn notify(app: &AppHandle, title: &str, body: &str) {
    use tauri_plugin_notification::NotificationExt;
    let _ = app.notification().builder().title(title).body(body).show();
}

/// Starts the background checks (notify only).
pub fn start(app: AppHandle) {
    tauri::async_runtime::spawn(async move {
        tokio::time::sleep(FIRST_CHECK).await;
        loop {
            match app.updater().map(|u| u.check()) {
                Ok(fut) => match fut.await {
                    Ok(Some(update)) => announce(&app, &update.version),
                    Ok(None) => {}
                    Err(err) => log::info!("update check failed: {err}"),
                },
                Err(err) => log::info!("updater not configured: {err}"),
            }
            tokio::time::sleep(EVERY).await;
        }
    });
}

fn announce(app: &AppHandle, version: &str) {
    let state = app.state::<UpdateState>();
    let mut last = state.announced.lock().expect("announced lock");
    if last.as_deref() == Some(version) {
        return;
    }
    *last = Some(version.to_string());
    notify(
        app,
        &format!("Chief of Staff {version} is available"),
        "Click Update now in the app, or choose Check for updates in the tray menu.",
    );
}

/// Checks and, if there is a newer version, installs it and restarts. `quiet_if_none`: no
/// "you're up to date" notification (used by the page banner, which only shows when one exists).
pub fn update_now(app: &AppHandle, quiet_if_none: bool) {
    let app = app.clone();
    tauri::async_runtime::spawn(async move {
        let state = app.state::<UpdateState>();
        if state.busy.swap(true, Ordering::SeqCst) {
            return; // already downloading
        }
        let result = install(&app, quiet_if_none).await;
        app.state::<UpdateState>().busy.store(false, Ordering::SeqCst);
        if let Err(err) = result {
            log::warn!("update failed: {err}");
            notify(
                &app,
                "Update didn't install",
                &format!("{err}. Try again, or download it from the Chief of Staff website."),
            );
        }
    });
}

async fn install(app: &AppHandle, quiet_if_none: bool) -> Result<(), String> {
    let updater = app.updater().map_err(|e| format!("Updates aren't set up in this build ({e})"))?;
    let Some(update) = updater.check().await.map_err(|e| format!("Couldn't check for updates ({e})"))? else {
        if !quiet_if_none {
            let version = app.package_info().version.to_string();
            notify(app, "You're up to date", &format!("Chief of Staff {version} is the latest version."));
        }
        return Ok(());
    };
    notify(
        app,
        &format!("Updating to {}", update.version),
        "Downloading. The app restarts by itself when it's done.",
    );
    update
        .download_and_install(|_chunk, _total| {}, || {})
        .await
        .map_err(|e| format!("The download or install failed ({e})"))?;
    // Stop the local runtime cleanly, then start the new version.
    runtime::shutdown(app);
    app.restart();
}
