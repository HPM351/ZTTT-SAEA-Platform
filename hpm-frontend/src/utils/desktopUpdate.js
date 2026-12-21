import axios from "axios";

export function updateDownloadLabel(info, kind = info.kind) {
  const bytes = kind === "full" ? info.full_size : info.size;
  const size = bytes >= 1024 ** 2
    ? `${(bytes / 1024 ** 2).toFixed(1)} MB`
    : `${Math.ceil(bytes / 1024)} KB`;
  if (kind === "patch") return `下载补丁 · ${size}`;
  return `${info.kind === "patch" ? "改用" : "下载"}完整包 · ${size}`;
}

// The shell owns signature verification, final task admission, process creation and exit.
// Never pass a path or a download URL to a native command.
export async function installDesktopUpdate(info, kind = info.kind) {
  const shell = window.__TAURI_INTERNALS__;
  if (!info.can_install || typeof shell?.invoke !== "function") {
    throw new Error("无法在应用内安装此更新，请前往官方发布页。");
  }
  const sha256 = kind === "full" ? info.full_sha256 : info.sha256;
  if (!sha256 || (kind !== info.kind && kind !== "full")) throw new Error("请重新检查更新。");
  const { data } = await axios.post("/api/desktop/install_update", {
    source_url: info.source_url,
    version: info.latest_version,
    kind,
    sha256,
  });
  const update = data?.update;
  if (data?.status !== "success" || !update?.signature || update.version !== info.latest_version ||
      update.kind !== kind || update.sha256 !== sha256 ||
      update.fromVersion !== (kind === "patch" ? info.current_version : "")) {
    throw new Error(data?.message || "更新包与所选版本不符，请重新检查更新。");
  }
  try {
    const launched = await shell.invoke("launch_desktop_update", {
      version: update.version, fromVersion: update.fromVersion, kind, sha256, signature: update.signature,
    });
    if (launched !== true) throw new Error("更新程序尚未启动。");
  } catch (error) {
    throw error instanceof Error ? error : new Error(String(error || "启动更新程序失败。"));
  }
}
