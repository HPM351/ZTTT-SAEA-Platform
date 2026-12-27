//! HPM-OPT Lab Desktop Shell (Tauri 2)
//! - Rhine-Lab geometric splash handoff (zero white flash)
//! - Adaptive multi-DPI window sizing + unplugged-monitor rescue + native dark/light titlebar
//! - System tray background run + active-simulation close guard
//! - Single-instance focus wakeup + native notifications + native .cst drag-and-drop

mod backend;
mod update;
mod window_layout;

use backend::{BackendManager, ExitState};
use std::path::Path;
use std::process::Command;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::thread;
use std::time::Duration;
use tauri::menu::{Menu, MenuItem, PredefinedMenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{
    AppHandle, DragDropEvent, Manager, State, Theme, WebviewUrl, WebviewWindow,
    WebviewWindowBuilder, WindowEvent,
};
use tauri_plugin_dialog::{DialogExt, MessageDialogButtons, MessageDialogKind};
use tauri_plugin_notification::NotificationExt;

struct AppState {
    backend: Arc<BackendManager>,
    welcome_triggered: Arc<AtomicBool>,
    main_revealed: Arc<AtomicBool>,
    quitting: Arc<AtomicBool>,
    tray_hint_shown: Arc<AtomicBool>,
}

fn push_splash_stage(app: &AppHandle, pct: u8, code: &str, label: &str) {
    if let Some(splash) = app.get_webview_window("splash") {
        let code_json = serde_json::to_string(code).unwrap_or_else(|_| "\"\"".into());
        let label_json = serde_json::to_string(label).unwrap_or_else(|_| "\"\"".into());
        let js = format!(
            "window.__HPM_SPLASH_SET__ && window.__HPM_SPLASH_SET__({}, {}, {});",
            pct, code_json, label_json
        );
        let _ = splash.eval(&js);
    }
}

fn push_splash_error(app: &AppHandle, message: &str) {
    if let Some(splash) = app.get_webview_window("splash") {
        let msg_json = serde_json::to_string(message).unwrap_or_else(|_| "\"启动失败\"".into());
        let js = format!(
            "window.__HPM_SPLASH_ERROR__ && window.__HPM_SPLASH_ERROR__({});",
            msg_json
        );
        let _ = splash.eval(&js);
        let _ = splash.show();
        let _ = splash.set_focus();
    }
}

fn finish_reveal_main(app: &AppHandle, state: &AppState) {
    if state.main_revealed.swap(true, Ordering::SeqCst) {
        return;
    }

    if let Some(splash) = app.get_webview_window("splash") {
        let _ = splash.eval("window.__HPM_SPLASH_LEAVE__ && window.__HPM_SPLASH_LEAVE__();");
    }

    if let Some(main_win) = app.get_webview_window("main") {
        let _ = main_win.show();
        let _ = main_win.unminimize();
        let _ = main_win.set_focus();
    }

    let app_clone = app.clone();
    thread::spawn(move || {
        thread::sleep(Duration::from_millis(280));
        if let Some(splash) = app_clone.get_webview_window("splash") {
            let _ = splash.close();
        }
    });
}

fn reveal_main_and_close_splash(app: &AppHandle, state: &AppState) {
    if state.welcome_triggered.swap(true, Ordering::SeqCst) {
        return;
    }

    // Signal the splash choreography that backend + workspace are ready;
    // splash finishes the ring/orbit sequence, plays the WELCOME cut, then calls splash_done.
    if let Some(splash) = app.get_webview_window("splash") {
        let _ = splash.eval("window.__HPM_SPLASH_WELCOME__ && window.__HPM_SPLASH_WELCOME__();");
    } else {
        finish_reveal_main(app, state);
        return;
    }

    // Safety fallback in case splash_done IPC is delayed
    let app_clone = app.clone();
    thread::spawn(move || {
        thread::sleep(Duration::from_millis(5200));
        let st = app_clone.state::<AppState>();
        if !st.main_revealed.load(Ordering::SeqCst) {
            finish_reveal_main(&app_clone, &st);
        }
    });
}

fn show_or_focus_main(app: &AppHandle) {
    if let Some(main_win) = app.get_webview_window("main") {
        let _ = main_win.show();
        let _ = main_win.unminimize();
        let _ = main_win.set_focus();
    } else if let Some(splash) = app.get_webview_window("splash") {
        let _ = splash.show();
        let _ = splash.set_focus();
    }
}

fn open_folder_in_explorer(dir: &Path) {
    let _ = std::fs::create_dir_all(dir);
    #[cfg(windows)]
    {
        let _ = Command::new("explorer").arg(dir).spawn();
    }
    #[cfg(not(windows))]
    {
        let _ = Command::new("xdg-open").arg(dir).spawn();
    }
}

fn perform_guarded_quit(app: &AppHandle) {
    let state = app.state::<AppState>();
    if state.quitting.load(Ordering::SeqCst) {
        return;
    }

    let warning = match state.backend.exit_state() {
        ExitState::Idle => None,
        ExitState::Busy => {
            app.dialog()
                .message("正在安装组件、启动任务或切换工作区。请等待完成后重试。如需中止下载，请先在组件页面取消。")
                .title("HPM-OPT Lab · 暂不能退出")
                .kind(MessageDialogKind::Warning)
                .blocking_show();
            return;
        }
        ExitState::Running(id) => Some(format!(
            "任务 {id} 仍在运行或收尾。退出会终止本地引擎进程。如需继续运行，请取消并最小化到托盘。确定强制退出吗？"
        )),
        ExitState::Unknown => Some(String::from(
            "无法确认后台任务状态。强制退出可能中断仿真或文件写入。建议取消并稍后重试。确定强制退出吗？",
        )),
    };
    if let Some(message) = warning {
        let confirmed = app
            .dialog()
            .message(message)
            .title("HPM-OPT Lab · 确认退出")
            .kind(MessageDialogKind::Warning)
            .buttons(MessageDialogButtons::OkCancelCustom(
                "强制退出".into(),
                "取消".into(),
            ))
            .blocking_show();
        if !confirmed {
            return;
        }
    }

    state.quitting.store(true, Ordering::SeqCst);
    if let Some(main_win) = app.get_webview_window("main") {
        window_layout::capture_and_save(&main_win, &state.backend.config.data_dir);
    }
    state.backend.stop();
    app.exit(0);
}

fn build_main_window(app: &AppHandle, target_url: &str) -> Result<WebviewWindow, String> {
    if let Some(existing) = app.get_webview_window("main") {
        let parsed = tauri::Url::parse(target_url).map_err(|e| e.to_string())?;
        existing.navigate(parsed).map_err(|e| e.to_string())?;
        return Ok(existing);
    }

    let state = app.state::<AppState>();
    let is_dev = state.backend.config.is_dev_hot_mode;
    let parsed = tauri::Url::parse(target_url).map_err(|e| format!("无效的主界面地址：{}", e))?;

    // Inject lightweight desktop-polish script (Ctrl+/-/0 zoom; suppress noisy browser context menu in prod)
    let init_script = format!(
        r#"(function(){{
  const IS_DEV = {is_dev};
  let zoom = 1.0;
  window.addEventListener('keydown', function(e){{
    if (!e.ctrlKey || e.altKey) return;
    const tauri = window.__TAURI_INTERNALS__;
    if (!tauri || typeof tauri.invoke !== 'function') return;
    if (e.key === '=' || e.key === '+') {{
      e.preventDefault();
      zoom = Math.min(1.5, Math.round((zoom + 0.1) * 10) / 10);
      tauri.invoke('set_app_zoom', {{ factor: zoom }});
    }} else if (e.key === '-') {{
      e.preventDefault();
      zoom = Math.max(0.7, Math.round((zoom - 0.1) * 10) / 10);
      tauri.invoke('set_app_zoom', {{ factor: zoom }});
    }} else if (e.key === '0') {{
      e.preventDefault();
      zoom = 1.0;
      tauri.invoke('set_app_zoom', {{ factor: zoom }});
    }}
  }});
  if (!IS_DEV) {{
    window.addEventListener('contextmenu', function(e){{
      const el = e.target;
      const editable = el && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.isContentEditable);
      const selected = window.getSelection && String(window.getSelection()).trim().length > 0;
      if (!editable && !selected) e.preventDefault();
    }});
  }}
}})();"#,
        is_dev = if is_dev { "true" } else { "false" }
    );

    let builder = WebviewWindowBuilder::new(app, "main", WebviewUrl::External(parsed))
        .title("HPM-OPT Lab")
        .visible(false)
        .resizable(true)
        .decorations(true)
        .initialization_script(&init_script);

    let win = builder
        .build()
        .map_err(|e| format!("创建主工作台窗口失败：{}", e))?;

    window_layout::apply_adaptive_layout(&win, &state.backend.config.data_dir);

    let app_handle = app.clone();
    win.on_window_event(move |event| match event {
        WindowEvent::CloseRequested { api, .. } => {
            let st = app_handle.state::<AppState>();
            if st.quitting.load(Ordering::SeqCst) {
                return;
            }
            if let Some(main_win) = app_handle.get_webview_window("main") {
                window_layout::capture_and_save(&main_win, &st.backend.config.data_dir);
            }
            let (minimize_to_tray, _) = st.backend.read_desktop_prefs();
            if minimize_to_tray {
                api.prevent_close();
                if let Some(main_win) = app_handle.get_webview_window("main") {
                    let _ = main_win.hide();
                }
                if !st.tray_hint_shown.swap(true, Ordering::SeqCst) {
                    let _ = app_handle
                        .notification()
                        .builder()
                        .title("HPM-OPT Lab 已最小化到托盘")
                        .body("后台仿真任务会继续运行，点击右下角托盘图标可随时恢复窗口。")
                        .show();
                }
            } else {
                api.prevent_close();
                let handle_for_quit = app_handle.clone();
                thread::spawn(move || perform_guarded_quit(&handle_for_quit));
            }
        }
        WindowEvent::DragDrop(DragDropEvent::Drop { paths, .. }) => {
            // Native .cst drag-and-drop: forward real OS path to the Vue page
            if let Some(cst) = paths.iter().find(|p| {
                p.extension()
                    .and_then(|e| e.to_str())
                    .map(|e| e.eq_ignore_ascii_case("cst"))
                    .unwrap_or(false)
            }) {
                if let Some(main_win) = app_handle.get_webview_window("main") {
                    if let Ok(path_json) = serde_json::to_string(&cst.to_string_lossy().to_string()) {
                        let js = format!(
                            "window.dispatchEvent(new CustomEvent('hpm-cst-dropped', {{ detail: {{ path: {} }} }}));",
                            path_json
                        );
                        let _ = main_win.eval(&js);
                    }
                }
            }
        }
        _ => {}
    });

    Ok(win)
}

fn spawn_boot_sequence(app: AppHandle) {
    thread::spawn(move || {
        let state = app.state::<AppState>();
        state.welcome_triggered.store(false, Ordering::SeqCst);
        state.main_revealed.store(false, Ordering::SeqCst);

        let app_for_stage = app.clone();
        match state.backend.start_or_attach(move |pct, code, label| {
            push_splash_stage(&app_for_stage, pct, code, label);
        }) {
            Ok(ready) => {
                if let Err(err) = build_main_window(&app, &ready.main_url) {
                    push_splash_error(&app, &err);
                    return;
                }
                // Fallback reveal timer in case frontend app_ready signal is delayed
                let app_fallback = app.clone();
                thread::spawn(move || {
                    thread::sleep(Duration::from_secs(6));
                    let st = app_fallback.state::<AppState>();
                    if !st.main_revealed.load(Ordering::SeqCst) {
                        reveal_main_and_close_splash(&app_fallback, &st);
                    }
                });
            }
            Err(err) => {
                push_splash_error(&app, &err);
            }
        }
    });
}

fn setup_tray(app: &AppHandle) -> tauri::Result<()> {
    let show_item = MenuItem::with_id(app, "show", "显示 HPM-OPT Lab", true, None::<&str>)?;
    let logs_item = MenuItem::with_id(app, "logs", "打开日志目录", true, None::<&str>)?;
    let sep = PredefinedMenuItem::separator(app)?;
    let quit_item = MenuItem::with_id(app, "quit", "彻底退出", true, None::<&str>)?;
    let menu = Menu::with_items(app, &[&show_item, &logs_item, &sep, &quit_item])?;

    let mut builder = TrayIconBuilder::with_id("main-tray")
        .tooltip("HPM-OPT Lab")
        .menu(&menu)
        .show_menu_on_left_click(false)
        .on_menu_event(|app, event| match event.id.as_ref() {
            "show" => show_or_focus_main(app),
            "logs" => {
                let st = app.state::<AppState>();
                open_folder_in_explorer(&st.backend.config.logs_dir);
            }
            "quit" => {
                let handle = app.clone();
                thread::spawn(move || perform_guarded_quit(&handle));
            }
            _ => {}
        })
        .on_tray_icon_event(|tray, event| {
            if let TrayIconEvent::Click {
                button: MouseButton::Left,
                button_state: MouseButtonState::Up,
                ..
            } = event
            {
                show_or_focus_main(tray.app_handle());
            }
        });

    if let Some(icon) = app.default_window_icon() {
        builder = builder.icon(icon.clone());
    }
    builder.build(app)?;
    Ok(())
}

// ==========================================
// Tauri IPC Commands (exposed only to splash & local loopback main window)
// ==========================================

#[tauri::command]
fn app_ready(app: AppHandle, state: State<'_, AppState>) {
    reveal_main_and_close_splash(&app, &state);
}

#[tauri::command]
fn splash_done(app: AppHandle, state: State<'_, AppState>) {
    finish_reveal_main(&app, &state);
}

#[tauri::command]
fn set_window_theme(app: AppHandle, state: State<'_, AppState>, dark: bool) {
    window_layout::update_saved_theme(&state.backend.config.data_dir, dark);
    if let Some(main_win) = app.get_webview_window("main") {
        let _ = main_win.set_theme(Some(if dark { Theme::Dark } else { Theme::Light }));
    }
}

#[tauri::command]
fn set_app_zoom(app: AppHandle, factor: f64) {
    let clamped = factor.clamp(0.7, 1.5);
    if let Some(main_win) = app.get_webview_window("main") {
        let _ = main_win.set_zoom(clamped);
    }
}

#[tauri::command]
fn notify_user(app: AppHandle, state: State<'_, AppState>, title: String, body: String) {
    let (_, notify_enabled) = state.backend.read_desktop_prefs();
    if !notify_enabled {
        return;
    }
    let _ = app.notification().builder().title(title).body(body).show();
}

#[tauri::command]
fn open_logs_dir(state: State<'_, AppState>) {
    open_folder_in_explorer(&state.backend.config.logs_dir);
}

#[tauri::command]
fn retry_backend_boot(app: AppHandle) {
    spawn_boot_sequence(app);
}

#[tauri::command]
fn quit_desktop_app(app: AppHandle) {
    // The main window uses the same task guard as the tray exit action.
    thread::spawn(move || perform_guarded_quit(&app));
}

#[tauri::command]
async fn launch_desktop_update(
    app: AppHandle,
    window: WebviewWindow,
    version: String,
    from_version: String,
    kind: String,
    sha256: String,
    signature: String,
) -> Result<bool, String> {
    let state = app.state::<AppState>();
    let base = state.backend.active_api_base().ok_or("本地服务尚未就绪。")?;
    let config = &state.backend.config;
    let origin = window
        .url()
        .map_err(|e| e.to_string())?
        .origin()
        .ascii_serialization();
    let exe = std::env::current_exe().map_err(|e| e.to_string())?;
    if window.label() != "main"
        || origin != base
        || config.is_dev_hot_mode
        || exe.parent().is_none_or(|p| p.join("app") != config.app_dir)
        || state.quitting.load(Ordering::SeqCst)
    {
        return Err("仅可在已安装的桌面应用主窗口中更新。".into());
    }
    let token = config.session_token.clone();
    let package = update::Package {
        version,
        from_version,
        kind,
        sha256,
        signature,
    };
    tauri::async_runtime::spawn_blocking(move || package.launch(&base, &token))
        .await
        .map_err(|e| e.to_string())??;

    // Release the IPC response first. A successful launch holds the backend's task reservation.
    thread::spawn(move || {
        thread::sleep(Duration::from_millis(150));
        perform_guarded_quit(&app);
    });
    Ok(true)
}

#[tauri::command]
fn force_quit_app(app: AppHandle, state: State<'_, AppState>) {
    state.quitting.store(true, Ordering::SeqCst);
    state.backend.stop();
    app.exit(0);
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let backend = Arc::new(BackendManager::new());

    tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            show_or_focus_main(app);
        }))
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_notification::init())
        .manage(AppState {
            backend: Arc::clone(&backend),
            welcome_triggered: Arc::new(AtomicBool::new(false)),
            main_revealed: Arc::new(AtomicBool::new(false)),
            quitting: Arc::new(AtomicBool::new(false)),
            tray_hint_shown: Arc::new(AtomicBool::new(false)),
        })
        .invoke_handler(tauri::generate_handler![
            app_ready,
            splash_done,
            set_window_theme,
            set_app_zoom,
            notify_user,
            open_logs_dir,
            retry_backend_boot,
            quit_desktop_app,
            launch_desktop_update,
            force_quit_app,
        ])
        .setup(|app| {
            let handle = app.handle().clone();

            // Keep splash in its signature warm alabaster light tone
            if let Some(splash) = app.get_webview_window("splash") {
                let _ = splash.center();
                let _ = splash.show();
            }

            let _ = setup_tray(&handle);
            spawn_boot_sequence(handle);
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building HPM-OPT Lab desktop shell")
        .run(move |_app_handle, event| {
            if let tauri::RunEvent::Exit = event {
                backend.stop();
            }
        });
}
