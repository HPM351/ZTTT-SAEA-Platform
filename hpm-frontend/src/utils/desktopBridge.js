/**
 * Desktop / browser bridge + automatic X-HPM-Token session auth interceptor.
 * - Inside Tauri 2 WebView: uses native dialog plugin when available.
 * - Inside PyCharm / regular browser: falls back transparently to FastAPI /api/browse_* endpoints.
 */
import axios from "axios";

let _sessionToken = "";
let _tokenPromise = null;
let _interceptorInstalled = false;

export function isTauriDesktop() {
  return (
    typeof window !== "undefined" &&
    Boolean(window.__TAURI_INTERNALS__ || window.__TAURI__)
  );
}

export async function invokeTauri(command, args = {}) {
  if (!isTauriDesktop()) return null;
  try {
    const internals = window.__TAURI_INTERNALS__;
    if (internals && typeof internals.invoke === "function") {
      return await internals.invoke(command, args);
    }
  } catch {
    // Running outside Tauri or command unavailable; ignore gracefully.
  }
  return null;
}

export function notifyAppReady() {
  return invokeTauri("app_ready");
}

export function syncWindowTheme(dark) {
  return invokeTauri("set_window_theme", { dark: Boolean(dark) });
}

export function sendDesktopNotification(title, body) {
  return invokeTauri("notify_user", {
    title: String(title || "HPM-OPT Lab"),
    body: String(body || ""),
  });
}

export function quitDesktopApp() {
  return invokeTauri("quit_desktop_app");
}

export function onCstFileDropped(handler) {
  if (typeof window === "undefined" || typeof handler !== "function") {
    return () => {};
  }
  const listener = (event) => {
    const droppedPath = event?.detail?.path;
    if (typeof droppedPath === "string" && droppedPath.trim()) {
      handler(droppedPath.trim());
    }
  };
  window.addEventListener("hpm-cst-dropped", listener);
  return () => window.removeEventListener("hpm-cst-dropped", listener);
}

export async function fetchSessionToken(forceRefresh = false) {
  if (_sessionToken && !forceRefresh) return _sessionToken;
  if (_tokenPromise && !forceRefresh) return _tokenPromise;

  _tokenPromise = axios
    .get("/api/auth/session")
    .then((res) => {
      const token = res?.data?.token || "";
      if (token) _sessionToken = token;
      return _sessionToken;
    })
    .catch(() => "")
    .finally(() => {
      _tokenPromise = null;
    });

  return _tokenPromise;
}

const PROTECTED_API_RE = /^\/api\/(settings|setup|browse_|desktop\/|wechat\/|magic\/)/;

export function installAuthInterceptor() {
  if (_interceptorInstalled) return;
  _interceptorInstalled = true;

  axios.interceptors.request.use(async (config) => {
    const url = String(config.url || "");
    const method = String(config.method || "get").toLowerCase();
    // WeChat reads include a short-lived binding QR and private task previews.
    if ((method !== "get" || url.startsWith("/api/wechat/") || url.startsWith("/api/magic/")) && PROTECTED_API_RE.test(url)) {
      const token = await fetchSessionToken(false);
      if (token) {
        config.headers = config.headers || {};
        config.headers["X-HPM-Token"] = token;
      }
    }
    return config;
  });

  axios.interceptors.response.use(
    (response) => response,
    async (error) => {
      const cfg = error?.config;
      if (
        error?.response?.status === 403 &&
        cfg &&
        !cfg._hpmTokenRetried &&
        PROTECTED_API_RE.test(String(cfg.url || ""))
      ) {
        cfg._hpmTokenRetried = true;
        const fresh = await fetchSessionToken(true);
        if (fresh) {
          cfg.headers = cfg.headers || {};
          cfg.headers["X-HPM-Token"] = fresh;
          return axios(cfg);
        }
      }
      return Promise.reject(error);
    },
  );
}

async function tryTauriDialogOpen(options) {
  if (!isTauriDesktop()) return { handled: false };
  try {
    const internals = window.__TAURI_INTERNALS__;
    if (internals && typeof internals.invoke === "function") {
      const selected = await internals.invoke("plugin:dialog|open", { options });
      if (Array.isArray(selected)) {
        return { handled: true, path: selected[0] || "" };
      }
      return { handled: true, path: typeof selected === "string" ? selected : "" };
    }
  } catch {
    // Fall back to backend dialog helper if dialog plugin is not attached yet.
  }
  return { handled: false };
}

export async function browseDirectory({ title = "请选择文件夹", initialDir = "" } = {}) {
  installAuthInterceptor();
  const nativeRes = await tryTauriDialogOpen({
    title,
    directory: true,
    multiple: false,
    defaultPath: initialDir || undefined,
  });
  if (nativeRes.handled) {
    return nativeRes.path
      ? { status: "success", path: nativeRes.path }
      : { status: "cancelled", path: "" };
  }

  const res = await axios.post("/api/browse_dir", {
    title,
    initial_dir: initialDir || "",
  });
  return res.data;
}

export async function browseFile({
  title = "请选择文件",
  initialDir = "",
  extensions = [],
} = {}) {
  installAuthInterceptor();
  const filters =
    extensions && extensions.length
      ? [{ name: "Supported Files", extensions: extensions.map((e) => e.replace(/^\./, "")) }]
      : undefined;

  const nativeRes = await tryTauriDialogOpen({
    title,
    directory: false,
    multiple: false,
    defaultPath: initialDir || undefined,
    filters,
  });
  if (nativeRes.handled) {
    return nativeRes.path
      ? { status: "success", path: nativeRes.path }
      : { status: "cancelled", path: "" };
  }

  const res = await axios.post("/api/browse_file", {
    title,
    initial_dir: initialDir || "",
    extensions: extensions || [],
  });
  return res.data;
}

export function triggerFileDownload(url) {
  const link = document.createElement("a");
  link.href = url;
  link.setAttribute("download", "");
  link.style.display = "none";
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
}
