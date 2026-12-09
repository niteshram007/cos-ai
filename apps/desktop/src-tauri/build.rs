fn main() {
    // Declaring the app commands generates permissions (`allow-runtime-call`, ...), so they are
    // callable only from windows whose capability grants them (the main window), not from the
    // banner window or any other webview.
    tauri_build::try_build(tauri_build::Attributes::new().app_manifest(
        tauri_build::AppManifest::new().commands(&[
            "runtime_info",
            "runtime_call",
            "runtime_thumbnail",
            "take_pending_pair",
            "open_workspace",
            "app_platform",
            "record_prompt_info",
            "answer_record_prompt",
        ]),
    ))
    .expect("failed to run tauri-build");
}
