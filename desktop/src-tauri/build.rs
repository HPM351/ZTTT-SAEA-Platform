fn main() {
    println!("cargo:rerun-if-changed=icons/icon.ico");
    println!("cargo:rerun-if-changed=icons/icon.png");
    println!("cargo:rerun-if-changed=icons/32x32.png");
    println!("cargo:rerun-if-changed=icons/128x128.png");
    println!("cargo:rerun-if-changed=icons/128x128@2x.png");
    println!("cargo:rerun-if-changed=../splash/index.html");

    tauri_build::try_build(
        tauri_build::Attributes::new().app_manifest(
            tauri_build::AppManifest::new().commands(&[
                "app_ready",
                "splash_done",
                "set_window_theme",
                "set_app_zoom",
                "notify_user",
                "open_logs_dir",
                "retry_backend_boot",
                "quit_desktop_app",
                "launch_desktop_update",
                "force_quit_app",
            ]),
        ),
    )
    .expect("failed to run tauri-build");
}
