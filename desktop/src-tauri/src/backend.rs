//! Python backend discovery, silent subprocess launch, Windows Job Object cleanup, and health probing.

use serde_json::Value;
use std::collections::VecDeque;
use std::env;
use std::fs;
use std::io::{BufRead, BufReader};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::{mpsc, Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

#[cfg(windows)]
use std::os::windows::io::AsRawHandle;
#[cfg(windows)]
use std::os::windows::process::CommandExt;

#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

#[derive(Debug, Clone)]
pub struct LaunchConfig {
    pub is_dev_hot_mode: bool,
    pub frontend_url_override: Option<String>,
    pub backend_port_override: Option<u16>,
    pub app_dir: PathBuf,
    pub python_exe: PathBuf,
    pub data_dir: PathBuf,
    pub logs_dir: PathBuf,
    pub settings_file: PathBuf,
    pub bootstrap_file: PathBuf,
    pub session_token: String,
}

#[derive(Debug, Clone)]
#[allow(dead_code)]
pub struct BackendReady {
    pub backend_port: u16,
    pub main_url: String,
    pub api_base: String,
}

pub struct BackendManager {
    pub config: LaunchConfig,
    child: Mutex<Option<Child>>,
    active_port: Mutex<Option<u16>>,
    #[cfg(windows)]
    job_handle: Mutex<Option<isize>>,
}

// A multi-GB database may legitimately take longer than an ordinary startup.
// Only explicit status markers from the backend extend its deadline.
#[derive(Debug, PartialEq)]
enum BootSignal {
    Ready(u16),
    DatabaseActive,
    DatabaseFailed,
}

fn boot_signal(line: &str) -> Option<BootSignal> {
    match line.trim() {
        "HPM_DB_UPGRADE=ACTIVE" => Some(BootSignal::DatabaseActive),
        "HPM_DB_UPGRADE=FAILED" => Some(BootSignal::DatabaseFailed),
        other => other.strip_prefix("HPM_READY_PORT=")?.trim().parse().ok().map(BootSignal::Ready),
    }
}

#[derive(Debug, PartialEq)]
pub enum ExitState {
    Idle,
    Running(String),
    Busy,
    Unknown,
}

fn decode_exit_state(body: &str) -> ExitState {
    let Ok(value) = serde_json::from_str::<Value>(body) else {
        return ExitState::Unknown;
    };
    match value.get("state").and_then(Value::as_str) {
        Some("idle") => ExitState::Idle,
        Some("busy") => ExitState::Busy,
        Some("running") => ExitState::Running(
            value.get("task_id").and_then(Value::as_str).unwrap_or("后台任务").to_owned(),
        ),
        _ => ExitState::Unknown,
    }
}

impl BackendManager {
    pub fn new() -> Self {
        Self {
            config: resolve_launch_config(),
            child: Mutex::new(None),
            active_port: Mutex::new(None),
            #[cfg(windows)]
            job_handle: Mutex::new(None),
        }
    }

    pub fn active_api_base(&self) -> Option<String> {
        self.active_port
            .lock()
            .ok()
            .and_then(|g| *g)
            .map(|p| format!("http://127.0.0.1:{}", p))
    }

    /// Ensure the backend is running and return the ready frontend URL + backend port.
    pub fn start_or_attach<F>(&self, mut on_stage: F) -> Result<BackendReady, String>
    where
        F: FnMut(u8, &str, &str),
    {
        self.stop();

        // Mode 1: Dev hot-reload mode (Vite HMR + FastAPI reload)
        if self.config.is_dev_hot_mode {
            let backend_port = self.config.backend_port_override.unwrap_or(8000);
            let frontend_url = self
                .config
                .frontend_url_override
                .clone()
                .unwrap_or_else(|| "http://127.0.0.1:5173".to_string());

            on_stage(22, "01 / 03", "CONNECT_DEV_ENGINE");
            if !probe_http_ok(&format!("http://127.0.0.1:{}/api/health", backend_port)) {
                // Spawn dev backend automatically if dev.ps1 wasn't used
                self.spawn_python_backend(false, backend_port)?;
                wait_for_http_ready(
                    &format!("http://127.0.0.1:{}/api/health", backend_port),
                    Duration::from_secs(25),
                )?;
            }

            on_stage(58, "02 / 03", "CONNECT_VITE_HMR");
            wait_for_http_ready(&frontend_url, Duration::from_secs(20))?;

            if let Ok(mut guard) = self.active_port.lock() {
                *guard = Some(backend_port);
            }
            on_stage(82, "03 / 03", "MOUNT_WORKSPACE");
            return Ok(BackendReady {
                backend_port,
                main_url: frontend_url,
                api_base: format!("http://127.0.0.1:{}", backend_port),
            });
        }

        // Mode 2: Desktop / isolated sandbox mode (FastAPI serves dist/ on dynamic free port)
        on_stage(24, "01 / 03", "BOOT_ENGINE");
        let port = self.spawn_and_wait_ready_port(|| on_stage(45, "02 / 03", "BACKUP_DATABASE"))?;

        on_stage(64, "02 / 03", "VERIFY_STORAGE");
        let api_base = format!("http://127.0.0.1:{}", port);
        wait_for_http_ready(&format!("{}/api/health", api_base), Duration::from_secs(12))?;

        if let Ok(mut guard) = self.active_port.lock() {
            *guard = Some(port);
        }
        on_stage(84, "03 / 03", "MOUNT_WORKSPACE");
        Ok(BackendReady {
            backend_port: port,
            main_url: format!("{}/", api_base),
            api_base,
        })
    }

    fn spawn_python_backend(&self, desktop_prod: bool, port: u16) -> Result<(), String> {
        let main_py = self.config.app_dir.join("main.py");
        if !main_py.is_file() {
            return Err(format!("未找到后端入口文件：{}", main_py.display()));
        }

        let mut cmd = Command::new(&self.config.python_exe);
        cmd.current_dir(&self.config.app_dir)
            .arg(&main_py)
            .arg("--host")
            .arg("127.0.0.1")
            .arg("--port")
            .arg(port.to_string())
            .env("PYTHONUTF8", "1")
            .env("PYTHONIOENCODING", "utf-8")
            .env("HPM_SESSION_TOKEN", &self.config.session_token)
            .stdout(Stdio::null())
            .stderr(Stdio::null());

        if desktop_prod {
            cmd.arg("--desktop")
                .env("HPM_DESKTOP_MODE", "1")
                .env("HPM_PRODUCTION", "1")
                .env("HPM_DATA_DIR", &self.config.data_dir)
                .env("HPM_SETTINGS_FILE", &self.config.settings_file)
                .env("HPM_BOOTSTRAP_FILE", &self.config.bootstrap_file);
        }

        #[cfg(windows)]
        cmd.creation_flags(CREATE_NO_WINDOW);

        let child = cmd
            .spawn()
            .map_err(|e| format!("无法启动 Python 引擎（{}）：{}", self.config.python_exe.display(), e))?;

        self.attach_windows_job(&child);
        if let Ok(mut guard) = self.child.lock() {
            *guard = Some(child);
        }
        Ok(())
    }

    fn spawn_and_wait_ready_port(&self, mut on_upgrade: impl FnMut()) -> Result<u16, String> {
        let main_py = self.config.app_dir.join("main.py");
        if !main_py.is_file() {
            return Err(format!("未找到后端入口文件：{}", main_py.display()));
        }
        if !self.config.python_exe.exists() {
            return Err(format!(
                "未找到 Python 解释器：{}",
                self.config.python_exe.display()
            ));
        }

        let mut cmd = Command::new(&self.config.python_exe);
        cmd.current_dir(&self.config.app_dir)
            .arg("-B")
            .arg("-u")
            .arg(&main_py)
            .arg("--desktop")
            .arg("--host")
            .arg("127.0.0.1")
            .arg("--port")
            .arg("0")
            .env("PYTHONUTF8", "1")
            .env("PYTHONIOENCODING", "utf-8")
            .env("HPM_DESKTOP_MODE", "1")
            .env("HPM_PRODUCTION", "1")
            .env("HPM_DATA_DIR", &self.config.data_dir)
            .env("HPM_SETTINGS_FILE", &self.config.settings_file)
            .env("HPM_BOOTSTRAP_FILE", &self.config.bootstrap_file)
            .env("HPM_UPDATE_DIR", crate::update::download_dir())
            .env("HPM_SESSION_TOKEN", &self.config.session_token)
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());

        #[cfg(windows)]
        cmd.creation_flags(CREATE_NO_WINDOW);

        let mut child = cmd
            .spawn()
            .map_err(|e| format!("启动 Python 后端失败（{}）：{}", self.config.python_exe.display(), e))?;

        self.attach_windows_job(&child);

        let stdout = child.stdout.take();
        let stderr = child.stderr.take();
        let (signals, received) = mpsc::channel();
        let recent_err: Arc<Mutex<VecDeque<String>>> = Arc::new(Mutex::new(VecDeque::with_capacity(20)));

        if let Some(out) = stdout {
            thread::spawn(move || {
                let reader = BufReader::new(out);
                for line in reader.lines().map_while(Result::ok) {
                    if let Some(signal) = boot_signal(&line) {
                        // Keep draining stdout after startup even if the receiver has gone.
                        let _ = signals.send(signal);
                    }
                }
            });
        }

        if let Some(err) = stderr {
            let err_ref = Arc::clone(&recent_err);
            thread::spawn(move || {
                let reader = BufReader::new(err);
                for line in reader.lines().map_while(Result::ok) {
                    if let Ok(mut buf) = err_ref.lock() {
                        if buf.len() >= 18 {
                            buf.pop_front();
                        }
                        buf.push_back(line);
                    }
                }
            });
        }

        let mut deadline = Instant::now() + Duration::from_secs(30);
        let mut upgrading = false;
        let mut ready_port: Option<u16> = None;
        'waiting: while Instant::now() < deadline {
            for signal in received.try_iter() {
                match signal {
                    BootSignal::Ready(port) => {
                        ready_port = Some(port);
                        break 'waiting;
                    }
                    BootSignal::DatabaseActive => {
                        if !upgrading {
                            on_upgrade();
                        }
                        upgrading = true;
                        deadline = Instant::now() + Duration::from_secs(180);
                    }
                    BootSignal::DatabaseFailed => upgrading = true,
                }
            }
            if let Ok(Some(status)) = child.try_wait() {
                if upgrading || received.try_iter().any(|msg| msg == BootSignal::DatabaseFailed) {
                    return Err("数据库打开、备份或升级失败。请检查原数据库位置、磁盘空间和写入权限，关闭占用程序后重试。详情请查看本地日志。".into());
                }
                let tail = recent_err
                    .lock()
                    .map(|b| b.iter().cloned().collect::<Vec<_>>().join(" | "))
                    .unwrap_or_default();
                return Err(format!(
                    "本地计算引擎意外退出（状态码：{}）。{}",
                    status,
                    if tail.is_empty() {
                        "请点击“打开日志”排查详情。".to_string()
                    } else {
                        tail
                    }
                ));
            }
            thread::sleep(Duration::from_millis(80));
        }

        if let Some(port) = ready_port {
            if let Ok(mut guard) = self.child.lock() {
                *guard = Some(child);
            }
            Ok(port)
        } else {
            let _ = child.kill();
            let _ = child.wait();
            if upgrading {
                return Err("数据库升级已连续 3 分钟没有进度。请检查磁盘状态、可用空间及数据库占用情况后重试。".into());
            }
            let tail = recent_err
                .lock()
                .map(|b| b.iter().cloned().collect::<Vec<_>>().join(" | "))
                .unwrap_or_default();
            Err(format!(
                "等待本地引擎就绪超时（30 秒）。{}",
                if tail.is_empty() {
                    "请点击“打开日志”排查详情。".to_string()
                } else {
                    tail
                }
            ))
        }
    }

    pub fn stop(&self) {
        if let Ok(mut guard) = self.child.lock() {
            if let Some(mut child) = guard.take() {
                #[cfg(windows)]
                {
                    let pid = child.id();
                    let _ = Command::new("taskkill")
                        .args(["/PID", &pid.to_string(), "/T", "/F"])
                        .creation_flags(CREATE_NO_WINDOW)
                        .stdout(Stdio::null())
                        .stderr(Stdio::null())
                        .status();
                }
                let _ = child.kill();
                let _ = child.wait();
            }
        }
        if let Ok(mut g) = self.active_port.lock() {
            *g = None;
        }
    }

    pub fn read_desktop_prefs(&self) -> (bool, bool) {
        // Returns (minimize_to_tray, notify_on_finish)
        let raw = fs::read_to_string(&self.config.settings_file).ok();
        if let Some(text) = raw {
            if let Ok(val) = serde_json::from_str::<Value>(&text) {
                let desktop = val.get("desktop");
                let min_tray = desktop
                    .and_then(|d| d.get("minimize_to_tray"))
                    .and_then(|v| v.as_bool())
                    .unwrap_or(true);
                let notify = desktop
                    .and_then(|d| d.get("notify_on_finish"))
                    .and_then(|v| v.as_bool())
                    .unwrap_or(true);
                return (min_tray, notify);
            }
        }
        (true, true)
    }

    pub fn exit_state(&self) -> ExitState {
        let Some(base) = self.active_api_base() else {
            return ExitState::Unknown;
        };
        let result = ureq::AgentBuilder::new()
            .redirects(0)
            .timeout(Duration::from_secs(2))
            .build()
            .get(&format!("{base}/api/desktop/exit_state"))
            .set("X-HPM-Token", &self.config.session_token)
            .call()
            .ok()
            .and_then(|response| response.into_string().ok());
        result.as_deref().map(decode_exit_state).unwrap_or(ExitState::Unknown)
    }

    #[cfg(windows)]
    fn attach_windows_job(&self, child: &Child) {
        use std::mem::size_of;
        use std::ptr::null_mut;
        use windows_sys::Win32::System::JobObjects::{
            AssignProcessToJobObject, CreateJobObjectW, JobObjectExtendedLimitInformation,
            SetInformationJobObject, JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
            JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
        };

        let Ok(mut job_guard) = self.job_handle.lock() else {
            return;
        };
        let job = match *job_guard {
            Some(existing) if existing != 0 => existing as *mut std::ffi::c_void,
            _ => unsafe {
                let created = CreateJobObjectW(null_mut(), null_mut());
                if created.is_null() {
                    return;
                }
                let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = std::mem::zeroed();
                info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
                let _ = SetInformationJobObject(
                    created,
                    JobObjectExtendedLimitInformation,
                    &info as *const _ as *const std::ffi::c_void,
                    size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
                );
                *job_guard = Some(created as isize);
                created
            },
        };

        unsafe {
            let _ = AssignProcessToJobObject(job, child.as_raw_handle() as *mut std::ffi::c_void);
        }
    }

    #[cfg(not(windows))]
    fn attach_windows_job(&self, _child: &Child) {}
}

impl Drop for BackendManager {
    fn drop(&mut self) {
        self.stop();
        #[cfg(windows)]
        if let Ok(mut guard) = self.job_handle.lock() {
            if let Some(h) = guard.take() {
                if h != 0 {
                    unsafe {
                        windows_sys::Win32::Foundation::CloseHandle(h as *mut std::ffi::c_void);
                    }
                }
            }
        }
    }
}

fn env_truthy(key: &str) -> bool {
    env::var(key)
        .map(|v| matches!(v.trim().to_ascii_lowercase().as_str(), "1" | "true" | "yes" | "on"))
        .unwrap_or(false)
}

fn default_local_app_dir() -> PathBuf {
    if let Ok(local) = env::var("LOCALAPPDATA") {
        if !local.trim().is_empty() {
            return PathBuf::from(local).join("HPM_Opt");
        }
    }
    if let Ok(home) = env::var("USERPROFILE").or_else(|_| env::var("HOME")) {
        return PathBuf::from(home).join(".hpm_opt");
    }
    env::temp_dir().join("HPM_Opt")
}

/// Match project_config.existing_desktop_data_dir. Never silently move an existing workspace.
fn resolve_default_data_dir(install_dir: Option<&Path>, legacy_dir: &Path) -> PathBuf {
    if folder_in_use(legacy_dir) {
        let fallback = legacy_dir.join("HPM_Data");
        if fallback.is_dir()
            && !["settings.json", "saea_data.db", "bo_runs", "magic_runs"]
                .iter().any(|name| legacy_dir.join(name).exists())
        {
            return fallback;
        }
        return legacy_dir.to_path_buf();
    }
    if let Some(install) = install_dir {
        let old = install.join("data");
        if folder_in_use(&old) {
            return old;
        }
        let candidate = install.join("HPM_Data");
        if folder_in_use(&candidate) || can_write_in(&candidate) {
            return candidate;
        }
        return legacy_dir.join("HPM_Data");
    }
    legacy_dir.to_path_buf()
}

/// bootstrap.json is always written at the default location, whatever data folder is in use, so it alone
/// does not count.
fn folder_in_use(dir: &Path) -> bool {
    match fs::read_dir(dir) {
        Ok(entries) => entries.flatten().any(|entry| {
            !matches!(entry.file_name().to_str(), Some("bootstrap.json" | "bo-mcp-clients"))
        }),
        Err(err) if err.kind() == std::io::ErrorKind::PermissionDenied => true,
        Err(_) => false,
    }
}

/// Create the folder when missing and make sure a file can be written and removed in it. A folder created
/// here is taken away again when the probe fails, so an install folder that cannot be written is left as it was.
fn can_write_in(dir: &Path) -> bool {
    let created = match fs::create_dir(dir) {
        Ok(()) => true,
        Err(err) if err.kind() == std::io::ErrorKind::AlreadyExists => false,
        Err(_) => return false,
    };
    let probe = dir.join(format!(".write-probe-{}", std::process::id()));
    let writable = fs::write(&probe, b"probe").is_ok() && fs::remove_file(&probe).is_ok();
    if !writable && created {
        let _ = fs::remove_dir(dir);
    }
    writable
}

/// The folder a packaged program is installed in (<install>\hpm-opt-desktop.exe next to app\ and runtime\),
/// or None for the development layouts, which keep their data where they always did.
fn packaged_install_dir() -> Option<PathBuf> {
    let exe_dir = env::current_exe().ok()?.parent()?.to_path_buf();
    exe_dir.join("app").join("main.py").is_file().then_some(exe_dir)
}

fn resolve_app_dir() -> PathBuf {
    if let Ok(explicit) = env::var("HPM_APP_DIR") {
        let p = PathBuf::from(explicit.trim());
        if p.join("main.py").is_file() {
            return p;
        }
    }
    if let Ok(exe) = env::current_exe() {
        if let Some(exe_dir) = exe.parent() {
            // Packaged layout: <install>/HPM_Opt.exe + <install>/app/main.py
            if exe_dir.join("app").join("main.py").is_file() {
                return exe_dir.join("app");
            }
            if exe_dir.join("main.py").is_file() {
                return exe_dir.to_path_buf();
            }
            // Dev cargo layout: <repo>/desktop/src-tauri/target/debug/hpm-opt-desktop.exe
            for ancestor in exe_dir.ancestors().take(6) {
                if ancestor.join("main.py").is_file() {
                    return ancestor.to_path_buf();
                }
            }
        }
    }
    if let Ok(cwd) = env::current_dir() {
        for ancestor in cwd.ancestors().take(5) {
            if ancestor.join("main.py").is_file() {
                return ancestor.to_path_buf();
            }
        }
    }
    PathBuf::from(".")
}

fn resolve_python_exe(app_dir: &Path) -> PathBuf {
    if let Ok(explicit) = env::var("HPM_PYTHON_EXE") {
        let p = PathBuf::from(explicit.trim());
        if p.is_file() {
            return p;
        }
    }
    if let Ok(exe) = env::current_exe() {
        if let Some(exe_dir) = exe.parent() {
            let embedded = exe_dir.join("runtime").join("python.exe");
            if embedded.is_file() {
                return embedded;
            }
        }
    }
    let venv_win = app_dir.join(".venv").join("Scripts").join("python.exe");
    if venv_win.is_file() {
        return venv_win;
    }
    let venv_unix = app_dir.join(".venv").join("bin").join("python");
    if venv_unix.is_file() {
        return venv_unix;
    }
    PathBuf::from("python")
}

fn read_bootstrap_data_dir(bootstrap_file: &Path) -> Option<PathBuf> {
    let raw = fs::read_to_string(bootstrap_file).ok()?;
    let val: Value = serde_json::from_str(raw.trim_start_matches('\u{feff}')).ok()?;
    let text = val.get("data_dir")?.as_str()?.trim();
    if text.is_empty() {
        None
    } else {
        Some(PathBuf::from(text))
    }
}

fn resolve_launch_config() -> LaunchConfig {
    let is_dev_hot_mode = env_truthy("HPM_DESKTOP_DEV");
    let frontend_url_override = env::var("HPM_DEV_URL")
        .ok()
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty());
    let backend_port_override = env::var("HPM_PORT")
        .ok()
        .and_then(|s| s.trim().parse::<u16>().ok())
        .filter(|&p| p > 0);

    let app_dir = resolve_app_dir();
    let python_exe = resolve_python_exe(&app_dir);

    let bootstrap_file = env::var("HPM_BOOTSTRAP_FILE")
        .ok()
        .filter(|s| !s.trim().is_empty())
        .map(PathBuf::from)
        .unwrap_or_else(|| default_local_app_dir().join("bootstrap.json"));

    let legacy_data_dir = default_local_app_dir();

    // An empty HPM_DATA_DIR counts as not set.
    let data_dir = match env::var("HPM_DATA_DIR").ok().filter(|s| !s.trim().is_empty()) {
        Some(explicit) => PathBuf::from(explicit.trim()),
        None if is_dev_hot_mode => app_dir.clone(),
        None => read_bootstrap_data_dir(&bootstrap_file).unwrap_or_else(|| {
            resolve_default_data_dir(packaged_install_dir().as_deref(), &legacy_data_dir)
        }),
    };

    let settings_file = env::var("HPM_SETTINGS_FILE")
        .ok()
        .filter(|s| !s.trim().is_empty())
        .map(PathBuf::from)
        .unwrap_or_else(|| {
            if is_dev_hot_mode {
                app_dir.join("configs").join("app_settings.json")
            } else {
                data_dir.join("settings.json")
            }
        });

    let logs_dir = data_dir.join("logs");

    let session_token = env::var("HPM_SESSION_TOKEN")
        .ok()
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| {
            format!(
                "{}{}",
                uuid::Uuid::new_v4().simple(),
                uuid::Uuid::new_v4().simple()
            )
        });

    LaunchConfig {
        is_dev_hot_mode,
        frontend_url_override,
        backend_port_override,
        app_dir,
        python_exe,
        data_dir,
        logs_dir,
        settings_file,
        bootstrap_file,
        session_token,
    }
}

fn probe_http_ok(url: &str) -> bool {
    ureq::get(url)
        .timeout(Duration::from_millis(900))
        .call()
        .map(|r| r.status() < 500)
        .unwrap_or(false)
}

fn wait_for_http_ready(url: &str, timeout: Duration) -> Result<(), String> {
    let deadline = Instant::now() + timeout;
    while Instant::now() < deadline {
        if probe_http_ok(url) {
            return Ok(());
        }
        thread::sleep(Duration::from_millis(120));
    }
    Err(format!("服务连接超时：{}", url))
}

#[cfg(test)]
mod default_data_dir_tests {
    use super::{boot_signal, can_write_in, folder_in_use, read_bootstrap_data_dir, resolve_default_data_dir, BootSignal};
    use std::fs;
    use std::path::{Path, PathBuf};
    use std::sync::atomic::{AtomicU32, Ordering};
    use std::time::{SystemTime, UNIX_EPOCH};

    #[test]
    fn exit_requires_an_explicit_idle_response() {
        use super::{decode_exit_state, ExitState};
        assert_eq!(decode_exit_state(r#"{"state":"idle"}"#), ExitState::Idle);
        assert_eq!(decode_exit_state(r#"{"state":"busy"}"#), ExitState::Busy);
        assert_eq!(decode_exit_state(r#"{"state":"running","task_id":"a"}"#), ExitState::Running("a".into()));
        for body in ["", "{}", "unavailable", r#"{"state":"timeout"}"#] {
            assert_eq!(decode_exit_state(body), ExitState::Unknown);
        }
    }

    static COUNTER: AtomicU32 = AtomicU32::new(0);

    #[test]
    fn startup_waits_only_for_database_progress_and_a_valid_ready_signal() {
        assert_eq!(boot_signal("HPM_DB_UPGRADE=ACTIVE"), Some(BootSignal::DatabaseActive));
        assert_eq!(boot_signal("HPM_DB_UPGRADE=FAILED"), Some(BootSignal::DatabaseFailed));
        assert_eq!(boot_signal("HPM_READY_PORT=8123"), Some(BootSignal::Ready(8123)));
        assert_eq!(boot_signal("HPM_READY_PORT=invalid"), None);
        assert_eq!(boot_signal("error HPM_DB_UPGRADE=ACTIVE"), None);
    }

    #[test]
    fn bootstrap_with_a_windows_utf8_bom_still_points_to_the_linked_workspace() {
        let root = scratch();
        let file = root.join("bootstrap.json");
        fs::write(&file, "\u{feff}{\"data_dir\":\"D:/my data\"}").unwrap();
        assert_eq!(read_bootstrap_data_dir(&file), Some(PathBuf::from("D:/my data")));
        fs::remove_dir_all(&root).unwrap();
    }

    /// A private folder under the temp folder: the tests never touch a real install or the real %LOCALAPPDATA%.
    fn scratch() -> PathBuf {
        let nanos = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_nanos()).unwrap_or(0);
        let name = format!(
            "hpm_data_dir_{}_{nanos}_{}",
            std::process::id(),
            COUNTER.fetch_add(1, Ordering::Relaxed)
        );
        let root = std::env::temp_dir().join(name);
        fs::create_dir_all(&root).expect("scratch folder");
        root
    }

    /// What an installed copy looks like from the outside: <install>\app\main.py.
    fn install_layout(root: &Path) -> PathBuf {
        let install = root.join("HPM-OPT Lab");
        fs::create_dir_all(install.join("app")).unwrap();
        fs::write(install.join("app").join("main.py"), b"").unwrap();
        install
    }

    fn legacy_layout(root: &Path) -> PathBuf {
        let legacy = root.join("Local").join("HPM_Opt");
        fs::create_dir_all(&legacy).unwrap();
        legacy
    }

    #[test]
    fn a_fresh_install_keeps_its_data_next_to_the_program() {
        let root = scratch();
        let (install, legacy) = (install_layout(&root), legacy_layout(&root));
        let chosen = resolve_default_data_dir(Some(&install), &legacy);
        assert_eq!(chosen, install.join("HPM_Data"));
        assert!(chosen.is_dir());
        assert_eq!(fs::read_dir(&chosen).unwrap().count(), 0, "the probe leaves nothing behind");
        fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn an_existing_install_data_folder_survives_an_upgrade() {
        let root = scratch();
        let (install, legacy) = (install_layout(&root), legacy_layout(&root));
        fs::create_dir_all(install.join("data")).unwrap();
        fs::create_dir_all(legacy.join("bo-mcp-clients")).unwrap();
        fs::write(install.join("data").join("settings.json"), b"{}").unwrap();
        assert_eq!(resolve_default_data_dir(Some(&install), &legacy), install.join("data"));
        assert!(!install.join("HPM_Data").exists());
        fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn a_legacy_folder_left_by_an_earlier_version_stays_in_use() {
        let root = scratch();
        let (install, legacy) = (install_layout(&root), legacy_layout(&root));
        fs::write(legacy.join("settings.json"), b"{}").unwrap();
        assert_eq!(resolve_default_data_dir(Some(&install), &legacy), legacy);
        assert!(!install.join("HPM_Data").exists(), "no second data folder is started beside the first");
        fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn bootstrap_json_alone_does_not_pull_a_fresh_install_back_to_the_legacy_folder() {
        // bootstrap.json is written there whatever data folder is in use, so it must not count as "in use".
        let root = scratch();
        let (install, legacy) = (install_layout(&root), legacy_layout(&root));
        fs::write(legacy.join("bootstrap.json"), b"{}").unwrap();
        assert_eq!(resolve_default_data_dir(Some(&install), &legacy), install.join("HPM_Data"));
        fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn an_install_folder_that_cannot_take_the_data_folder_falls_back_and_is_left_as_it_was() {
        let root = scratch();
        let (install, legacy) = (install_layout(&root), legacy_layout(&root));
        // Something else already uses the name "HPM_Data", so the folder cannot be created there.
        fs::write(install.join("HPM_Data"), b"not a folder").unwrap();
        assert_eq!(resolve_default_data_dir(Some(&install), &legacy), legacy.join("HPM_Data"));
        assert_eq!(fs::read(install.join("HPM_Data")).unwrap(), b"not a folder");
        fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn a_missing_legacy_folder_counts_as_unused() {
        let root = scratch();
        let install = install_layout(&root);
        let legacy = root.join("Local").join("HPM_Opt");
        assert!(!legacy.exists());
        assert_eq!(resolve_default_data_dir(Some(&install), &legacy), install.join("HPM_Data"));
        fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn the_development_layouts_keep_the_old_default() {
        let root = scratch();
        let legacy = legacy_layout(&root);
        assert_eq!(resolve_default_data_dir(None, &legacy), legacy);
        assert_eq!(fs::read_dir(&legacy).unwrap().count(), 0);
        fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn can_write_in_creates_the_folder_and_leaves_nothing_behind_where_it_cannot() {
        let root = scratch();
        assert!(can_write_in(&root.join("new")));
        assert!(root.join("new").is_dir());
        assert!(!folder_in_use(&root.join("new")));
        // The parent is a file: nothing can be created there, and nothing is left behind.
        fs::write(root.join("file"), b"x").unwrap();
        assert!(!can_write_in(&root.join("file").join("data")));
        assert_eq!(fs::read_dir(&root).unwrap().count(), 2);
        fs::remove_dir_all(&root).unwrap();
    }
}
