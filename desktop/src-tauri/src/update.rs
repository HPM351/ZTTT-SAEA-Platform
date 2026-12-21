//! Verify a staged release and start it from the shell, outside the Python job object.
use base64::{engine::general_purpose::STANDARD, Engine};
use ed25519_dalek::{Signature, VerifyingKey};
use semver::Version;
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::fs::{File, OpenOptions};
use std::io::Read;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::time::Duration;

const PUBLIC_KEY: &str = include_str!("../update-public-key.txt");

pub fn download_dir() -> PathBuf {
    std::env::temp_dir().join("HPM-OPT-Lab-Update")
}

pub struct Package {
    pub version: String,
    pub from_version: String,
    pub kind: String,
    pub sha256: String,
    pub signature: String,
}

fn public_key(encoded: &str) -> Result<VerifyingKey, String> {
    let invalid = "更新公钥无效，请从官网下载完整安装包。";
    let raw = STANDARD.decode(encoded.trim()).map_err(|_| invalid)?;
    VerifyingKey::try_from(raw.as_slice()).map_err(|_| invalid.to_string())
}

impl Package {
    // The renderer supplies signed metadata only. It cannot choose a path, command, or arguments.
    fn verified_name(&self, current: &str, key: &VerifyingKey) -> Result<String, String> {
        let version = Version::parse(&self.version).map_err(|_| "无效的目标版本。")?;
        let installed = Version::parse(current).map_err(|_| "无法读取已安装版本。")?;
        if !version.pre.is_empty() || !version.build.is_empty() {
            return Err("更新包需要正式发布的版本号。".into());
        }
        if !version.cmp_precedence(&installed).is_gt() {
            return Err("更新包的版本必须高于当前版本。".into());
        }
        let filename = match self.kind.as_str() {
            "patch" if self.from_version == current => {
                format!("HPM-OPT-Lab_{current}_to_{version}_x64-patch.exe")
            }
            "full" if self.from_version.is_empty() => {
                format!("HPM-OPT-Lab_{version}_x64-setup.exe")
            }
            _ => return Err("更新类型或补丁起始版本与当前应用不匹配。".into()),
        };
        if self.sha256.len() != 64
            || !self
                .sha256
                .bytes()
                .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
        {
            return Err("更新包 SHA256 格式无效。".into());
        }
        let message = format!(
            "HPM-OPT-Lab-update-v1\n{}\n{}\n{}\n{}\n",
            self.kind, self.from_version, self.version, self.sha256
        );
        let raw = STANDARD
            .decode(&self.signature)
            .map_err(|_| "更新签名格式无效。")?;
        let signature = Signature::from_slice(&raw).map_err(|_| "更新签名长度无效。")?;
        key.verify_strict(message.as_bytes(), &signature)
            .map_err(|_| "更新签名验证失败，已停止更新。")?;
        Ok(filename)
    }

    pub fn launch(&self, base: &str, token: &str) -> Result<(), String> {
        let filename = self.verified_name(env!("CARGO_PKG_VERSION"), &public_key(PUBLIC_KEY)?)?;
        let dir = download_dir();
        let path = dir.join(filename);
        // Keep these handles open through CreateProcess to prevent replacing the verified file.
        let _dir_lock = lock_path(&dir, true)?;
        let mut file = lock_path(&path, false)?;
        verify_digest(&mut file, &self.sha256)?;

        // Recheck task admission after downloading and hashing, before opening any UI.
        let reply = notify_backend(base, token, None)?;
        let reservation = reply["reservation"]
            .as_str()
            .filter(|s| !s.is_empty())
            .ok_or("无法确认更新状态，请重启软件后重试。")?;
        let mut command = Command::new(&path);
        if self.kind == "patch" {
            command.arg("--auto");
        }
        if let Err(error) = command.spawn() {
            if notify_backend(base, token, Some(reservation)).is_err() {
                return Err(format!("无法启动更新程序（{error}），请重启软件后重试。"));
            }
            return Err(format!("无法启动更新程序（{error}）。"));
        }
        Ok(())
    }
}

fn lock_path(path: &Path, directory: bool) -> Result<File, String> {
    let mut options = OpenOptions::new();
    options.read(true);
    #[cfg(windows)]
    {
        use std::os::windows::fs::OpenOptionsExt;
        use windows_sys::Win32::Storage::FileSystem::{
            FILE_FLAG_BACKUP_SEMANTICS, FILE_FLAG_OPEN_REPARSE_POINT, FILE_SHARE_READ,
        };
        let mut flags = FILE_FLAG_OPEN_REPARSE_POINT;
        if directory {
            flags |= FILE_FLAG_BACKUP_SEMANTICS;
        }
        options.share_mode(FILE_SHARE_READ).custom_flags(flags);
    }
    let file = options
        .open(path)
        .map_err(|e| format!("无法锁定更新包，请重新下载（{e}）。"))?;
    let info = file.metadata().map_err(|e| e.to_string())?;
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        use windows_sys::Win32::Storage::FileSystem::FILE_ATTRIBUTE_REPARSE_POINT;
        if info.file_attributes() & FILE_ATTRIBUTE_REPARSE_POINT != 0 {
            return Err("更新路径不能是链接或目录联接。".into());
        }
    }
    if (directory && !info.is_dir()) || (!directory && !info.is_file()) {
        return Err("更新包路径无效。".into());
    }
    Ok(file)
}

fn verify_digest(mut file: impl Read, expected: &str) -> Result<(), String> {
    let mut digest = Sha256::new();
    let mut buffer = [0u8; 65536];
    loop {
        let bytes = file.read(&mut buffer).map_err(|e| e.to_string())?;
        if bytes == 0 {
            break;
        }
        digest.update(&buffer[..bytes]);
    }
    if hex::encode(digest.finalize()) != expected {
        return Err("已下载的更新包与发布签名不符，请重新下载。".into());
    }
    Ok(())
}

// Only talk to the shell's current loopback backend. Never forward the session token on redirects.
fn notify_backend(base: &str, token: &str, cancel: Option<&str>) -> Result<Value, String> {
    let action = if cancel.is_some() {
        "cancel_update"
    } else {
        "reserve_update"
    };
    let request = ureq::AgentBuilder::new()
        .redirects(0)
        .timeout(Duration::from_secs(8))
        .build()
        .post(&format!("{base}/api/desktop/{action}"))
        .set("X-HPM-Token", token);
    let result = match cancel {
        Some(id) => request
            .set("Content-Type", "application/json")
            .send_string(&serde_json::json!({"reservation": id}).to_string()),
        None => request.call(),
    };
    let failure = "本地服务未能确认任务状态，已停止更新。";
    let response = match result {
        Ok(response) | Err(ureq::Error::Status(_, response)) => response,
        Err(_) => return Err(failure.into()),
    };
    let status = response.status();
    let data: Value =
        serde_json::from_reader(response.into_reader().take(8192)).map_err(|_| failure)?;
    if status != 200 || data["status"] != "success" {
        return Err(data["message"].as_str().unwrap_or(failure).to_owned());
    }
    Ok(data)
}

#[cfg(test)]
mod tests {
    use super::*;

    // Independent Ed25519 fixtures generated with Node crypto for b"MZ test only".
    const TEST_KEY: &str = "1p4pwCxBk17v5ga4BuoWhC1/NqstEV5+SUtkvtDucrQ=";
    fn fixture() -> Package {
        Package {
            version: "0.7.5".into(),
            from_version: "0.7.4".into(),
            kind: "patch".into(),
            sha256: "7b51e1a0f003f107bf9bf94aac304243368c571aca6127b3379cc27d4bbc5dad".into(),
            signature: "AEmEnfFgG6mbvdWA+PhHZh7ZpvYwM+di9+s8h1J3XmT49QeyUZ5SaN6cNr5mKNpIch2weUeoJ7QQ9rmjECJVCw==".into(),
        }
    }

    #[test]
    fn accepts_both_signed_package_types_and_checks_actual_bytes() {
        let mut pkg = fixture();
        let key = public_key(TEST_KEY).unwrap();
        assert_eq!(
            pkg.verified_name("0.7.4", &key).unwrap(),
            "HPM-OPT-Lab_0.7.4_to_0.7.5_x64-patch.exe"
        );
        verify_digest(&b"MZ test only"[..], &pkg.sha256).unwrap();
        assert!(verify_digest(&b"MZ test changed"[..], &pkg.sha256).is_err());
        pkg.kind = "full".into();
        pkg.from_version.clear();
        assert!(pkg.verified_name("0.7.4", &key).is_err());
        pkg.signature = "LM/tJVtWetKKLGs2RJWmdkEa8NdjRpO318UJnKmb/Ga3Hlps41U0DN/fi6UgyXpgGRuzmvHnGc+5MRkOqDsBBw==".into();
        assert_eq!(
            pkg.verified_name("0.7.4", &key).unwrap(),
            "HPM-OPT-Lab_0.7.5_x64-setup.exe"
        );
        assert!(pkg.verified_name("0.7.5", &key).is_err());
        assert!(pkg.verified_name("0.7.6", &key).is_err());
    }

    #[test]
    fn rejects_untrusted_keys_mismatched_baselines_and_metadata_changes() {
        let mut pkg = fixture();
        assert!(pkg
            .verified_name("0.7.4", &public_key(PUBLIC_KEY).unwrap())
            .is_err());
        let key = public_key(TEST_KEY).unwrap();
        assert!(pkg.verified_name("0.7.3", &key).is_err());
        for version in ["0.7.6", "../tools", "0.7.5\n", "0.7.5:extra"] {
            pkg.version = version.into();
            assert!(pkg.verified_name("0.7.4", &key).is_err());
        }
        pkg = fixture();
        pkg.sha256 = "0".repeat(64);
        assert!(pkg.verified_name("0.7.4", &key).is_err());
        pkg = fixture();
        pkg.signature.clear();
        assert!(pkg.verified_name("0.7.4", &key).is_err());
    }

    #[cfg(windows)]
    #[test]
    fn holds_file_and_directory_until_process_creation() {
        let dir = std::env::temp_dir().join(uuid::Uuid::new_v4().to_string());
        std::fs::create_dir(&dir).unwrap();
        let path = dir.join("test.exe");
        std::fs::copy(std::env::current_exe().unwrap(), &path).unwrap();
        {
            let _dir = lock_path(&dir, true).unwrap();
            let _file = lock_path(&path, false).unwrap();
            assert!(std::fs::write(&path, "replaced").is_err());
            assert!(std::fs::rename(&path, dir.join("new.exe")).is_err());
            let result = Command::new(&path).arg("--list").output().unwrap();
            assert!(result.status.success());
        }
        std::fs::remove_file(path).unwrap();
        std::fs::remove_dir(dir).unwrap();
    }

    #[test]
    fn reserve_and_cancel_use_local_auth_and_pass_through_task_conflicts() {
        use std::io::{BufRead, BufReader, Write};
        use std::net::TcpListener;

        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let base = format!("http://{}", listener.local_addr().unwrap());
        let server = std::thread::spawn(move || {
            for (action, status, body) in [
                (
                    "reserve_update",
                    "409 Conflict",
                    r#"{"status":"error","message":"仿真中"}"#,
                ),
                (
                    "reserve_update",
                    "200 OK",
                    r#"{"status":"success","reservation":"abc"}"#,
                ),
                ("cancel_update", "200 OK", r#"{"status":"success"}"#),
            ] {
                let (mut stream, _) = listener.accept().unwrap();
                stream
                    .set_read_timeout(Some(Duration::from_secs(3)))
                    .unwrap();
                let mut reader = BufReader::new(&stream);
                let mut headers = String::new();
                while !headers.ends_with("\r\n\r\n") {
                    assert!(reader.read_line(&mut headers).unwrap() > 0);
                }
                assert!(headers.starts_with(&format!("POST /api/desktop/{action} ")));
                assert!(headers
                    .to_ascii_lowercase()
                    .contains("x-hpm-token: test\r\n"));
                if action == "cancel_update" {
                    let expected = br#"{"reservation":"abc"}"#;
                    let mut buf = [0u8; 21];
                    reader.read_exact(&mut buf).unwrap();
                    assert_eq!(&buf, expected);
                }
                write!(
                    stream,
                    "HTTP/1.1 {status}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
                    body.len()
                )
                .unwrap();
            }
        });
        assert_eq!(notify_backend(&base, "test", None).unwrap_err(), "仿真中");
        let response = notify_backend(&base, "test", None).unwrap();
        assert_eq!(response["reservation"], "abc");
        notify_backend(&base, "test", response["reservation"].as_str()).unwrap();
        server.join().unwrap();
    }
}
