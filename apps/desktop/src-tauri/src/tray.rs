//! System tray: open the workspace or the agent controls, stop or resume the agent, quit.

use tauri::menu::{Menu, MenuItem, PredefinedMenuItem};
use tauri::tray::TrayIconBuilder;
use tauri::AppHandle;

use crate::runtime;

pub fn create(app: &AppHandle) -> tauri::Result<()> {
    let workspace = MenuItem::with_id(app, "workspace", "Open workspace", true, None::<&str>)?;
    let open = MenuItem::with_id(app, "open", "Agent controls", true, None::<&str>)?;
    let stop = MenuItem::with_id(app, "stop", "Stop agent", true, None::<&str>)?;
    let resume = MenuItem::with_id(app, "resume", "Resume agent", true, None::<&str>)?;
    let separator = PredefinedMenuItem::separator(app)?;
    let quit = MenuItem::with_id(app, "quit", "Quit", true, None::<&str>)?;
    let menu = Menu::with_items(app, &[&workspace, &open, &stop, &resume, &separator, &quit])?;

    let mut builder = TrayIconBuilder::with_id("main")
        .tooltip("COS AI")
        .menu(&menu)
        .on_menu_event(|app, event| match event.id.as_ref() {
            "workspace" => crate::workspace::open_in_background(app),
            "open" => crate::show_main(app),
            "stop" => runtime::post_async(
                app,
                "/stop",
                Some(("Agent stopped", "All agent activity is paused.")),
            ),
            "resume" => runtime::post_async(app, "/resume", None),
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
