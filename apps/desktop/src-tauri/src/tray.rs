//! System tray: open the workspace or the agent controls (a panel inside the workspace), record a meeting, stop or resume the
//! agent, quit.

use tauri::menu::{Menu, MenuItem, PredefinedMenuItem};
use tauri::tray::TrayIconBuilder;
use tauri::AppHandle;

use crate::runtime;

pub fn create(app: &AppHandle) -> tauri::Result<()> {
    let workspace = MenuItem::with_id(app, "workspace", "Open workspace", true, None::<&str>)?;
    let open = MenuItem::with_id(app, "open", "Agent controls", true, None::<&str>)?;
    let stop = MenuItem::with_id(app, "stop", "Stop agent", true, None::<&str>)?;
    let resume = MenuItem::with_id(app, "resume", "Resume agent", true, None::<&str>)?;
    let record = MenuItem::with_id(app, "record_start", "Record meeting", true, None::<&str>)?;
    let record_stop =
        MenuItem::with_id(app, "record_stop", "Stop recording", true, None::<&str>)?;
    let record_discard =
        MenuItem::with_id(app, "record_discard", "Discard recording", true, None::<&str>)?;
    let separator = PredefinedMenuItem::separator(app)?;
    let separator2 = PredefinedMenuItem::separator(app)?;
    let separator3 = PredefinedMenuItem::separator(app)?;
    let quit = MenuItem::with_id(app, "quit", "Quit", true, None::<&str>)?;
    let menu = Menu::with_items(
        app,
        &[
            &workspace, &open, &separator, &record, &record_stop, &record_discard, &separator2,
            &stop, &resume, &separator3, &quit,
        ],
    )?;

    let mut builder = TrayIconBuilder::with_id("main")
        .tooltip("COS AI")
        .menu(&menu)
        .on_menu_event(|app, event| match event.id.as_ref() {
            "workspace" => crate::workspace::open_in_background(app),
            "open" => crate::workspace::show_controls(app, "home"),
            "stop" => runtime::post_async(
                app,
                "/stop",
                Some(("Agent stopped", "All agent activity is paused.")),
            ),
            "resume" => runtime::post_async(app, "/resume", None),
            "record_start" => runtime::recording_async(app, true),
            "record_stop" => runtime::recording_async(app, false),
            "record_discard" => runtime::discard_recording(app),
            "quit" => {
                runtime::shutdown(app);
                app.exit(0);
            }
            other => log::debug!("unhandled tray item {other}"),
        });
    if let Some(icon) = app.default_window_icon() {
        builder = builder.icon(icon.clone());
    }
    builder.build(app)?;
    Ok(())
}
