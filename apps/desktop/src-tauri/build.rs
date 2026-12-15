fn main() {
    // Declaring the app commands generates permissions (`allow-runtime-call`, ...), so they are
    // callable only from webviews whose capability grants them (the main window and the agent
    // controls panel), not from the banner, the workspace page or any other webview.
    tauri_build::try_build(tauri_build::Attributes::new().app_manifest(
        tauri_build::AppManifest::new().commands(&[
            "runtime_info",
            "runtime_call",
            "runtime_thumbnail",
            "take_pending_pair",
            "open_workspace",
            "close_controls",
            "app_platform",
            "record_prompt_info",
            "answer_record_prompt",
        ]),
    ))
    .expect("failed to run tauri-build");
}
