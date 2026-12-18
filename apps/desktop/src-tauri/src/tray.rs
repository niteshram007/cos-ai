//! System tray: open the workspace or the agent controls (a panel inside the workspace), record a meeting, stop or resume the
//! agent, quit.

use tauri::menu::{Menu, MenuItem, PredefinedMenuItem};
use tauri::tray::TrayIconBuilder;
use tauri::AppHandle;

use crate::runtime;

pub fn create(app: &AppHandle) -> tauri::Result<()> {
    let workspace = MenuItem::with_id(app, "workspace", "Open workspace", true, None::<&str>)?;
    let open = MenuItem::with_id(app, "open", "This computer", true, None::<&str>)?;
    let stop = MenuItem::with_id(app, "stop", "Pause assistant", true, None::<&str>)?;
    let resume = MenuItem::with_id(app, "resume", "Resume assistant", true, None::<&str>)?;
    let record = MenuItem::with_id(app, "record_start", "Record meeting", true, None::<&str>)?;
    let record_stop =
        MenuItem::with_id(app, "record_stop", "Stop recording", true, None::<&str>)?;
    let record_discard =
        MenuItem::with_id(app, "record_discard", "Discard recording", true, None::<&str>)?;
    let separator = PredefinedMenuItem::separator(app)?;
    let separator2 = PredefinedMenuItem::separator(app)?;
    let separator3 = PredefinedMenuItem::separator(app)?;
    let update = MenuItem::with_id(app, "update", "Check for updates", true, None::<&str>)?;
    let quit = MenuItem::with_id(app, "quit", "Quit", true, None::<&str>)?;
    let menu = Menu::with_items(
        app,
        &[
            &workspace, &open, &separator, &record, &record_stop, &record_discard, &separator2,
            &stop, &resume, &separator3, &update, &quit,
        ],
    )?;

    let mut builder = TrayIconBuilder::with_id("main")
        .tooltip("Chief of Staff")
        .menu(&menu)
        .on_menu_event(|app, event| match event.id.as_ref() {
            "workspace" => crate::workspace::open_in_background(app),
            "open" => crate::workspace::show_controls(app, "home"),
            "stop" => runtime::post_async(
                app,
                "/stop",
                Some(("Assistant paused", "Nothing runs on this computer until you resume.")),
            ),
            "resume" => runtime::post_async(app, "/resume", None),
            "record_start" => runtime::recording_async(app, true),
            "record_stop" => runtime::recording_async(app, false),
            "record_discard" => runtime::discard_recording(app),
            "update" => crate::updates::update_now(app, false),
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
