"""Select and stage desktop updates. Only the Rust shell can verify signatures and launch them."""

from __future__ import annotations

import base64
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from fnmatch import fnmatchcase
import hashlib
import http.client
import json
import os
import re
import stat
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

GITHUB_REPO = "HPM351/ZTTT-SAEA-Platform"
GITEE_REPO = "HPM-ZTTT/ZTTT-SAEA-Platform"

GITHUB_UPDATE_URL = f"https://github.com/{GITHUB_REPO}/releases/latest/download/latest.json"
GITEE_UPDATE_URL = f"https://gitee.com/api/v5/repos/{GITEE_REPO}/releases/latest"

GITHUB_RELEASES_PAGE = f"https://github.com/{GITHUB_REPO}/releases"
GITEE_RELEASES_PAGE = f"https://gitee.com/{GITEE_REPO}/releases"

UPDATE_SOURCE_PRESETS: List[Dict[str, str]] = [
    {
        "id": "github",
        "label": "GitHub 官方源（默认 · 需代理环境）",
        "short_label": "GitHub 官方源",
        "url": GITHUB_UPDATE_URL,
        "releases_page": GITHUB_RELEASES_PAGE,
    },
    {
        "id": "gitee",
        "label": "Gitee 国内源（无代理推荐）",
        "short_label": "Gitee 国内源",
        "url": GITEE_UPDATE_URL,
        "releases_page": GITEE_RELEASES_PAGE,
    },
]

_OFFICIAL_RELEASES = {
    GITHUB_UPDATE_URL: GITHUB_RELEASES_PAGE,
    GITEE_UPDATE_URL: GITEE_RELEASES_PAGE,
}

_VERSION_RE = re.compile(r"[0-9]{1,10}\.[0-9]{1,10}\.[0-9]{1,10}")
_SEMVER_RE = re.compile(r"^\s*v?(\d+)(?:\.(\d+))?(?:\.(\d+))?")
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")


def parse_semver(raw: Optional[str]) -> Tuple[int, int, int]:
    """Parse version strings like 'v0.6.1' or '0.5.1' into a comparable 3-tuple."""
    text = str(raw or "").strip()
    m = _SEMVER_RE.match(text)
    if not m:
        return (0, 0, 0)
    major = int(m.group(1) or 0)
    minor = int(m.group(2) or 0)
    patch = int(m.group(3) or 0)
    return (major, minor, patch)


def is_newer_version(latest: str, current: str) -> bool:
    """Return True strictly when `latest` > `current`."""
    l_ver = parse_semver(latest)
    c_ver = parse_semver(current)
    return l_ver > c_ver and l_ver != (0, 0, 0)


def normalize_version_text(raw: Optional[str]) -> str:
    text = str(raw or "").strip()
    if text.lower().startswith("v") and len(text) > 1 and text[1].isdigit():
        return text[1:]
    return text


def describe_source(url: str) -> Dict[str, str]:
    normalized = (url or "").strip().rstrip("/")
    for preset in UPDATE_SOURCE_PRESETS:
        if preset["url"].rstrip("/") == normalized:
            return preset
    if "gitee.com" in normalized.lower():
        return {
            "id": "gitee",
            "label": "Gitee 国内源（无代理推荐）",
            "short_label": "Gitee 国内源",
            "url": normalized or GITEE_UPDATE_URL,
            "releases_page": GITEE_RELEASES_PAGE,
        }
    if "github.com" in normalized.lower():
        return {
            "id": "github",
            "label": "GitHub 官方源（默认 · 需代理环境）",
            "short_label": "GitHub 官方源",
            "url": normalized or GITHUB_UPDATE_URL,
            "releases_page": GITHUB_RELEASES_PAGE,
        }
    return {
        "id": "custom",
        "label": "自定义更新源",
        "short_label": "自定义更新源",
        "url": normalized,
        "releases_page": GITHUB_RELEASES_PAGE,
    }


class _FeedProxy(urllib.request.ProxyHandler):
    """For public HTTPS feeds, match Windows proxy exceptions against the requested host.

    CPython 3.10's registry proxy handler does blocking forward and reverse DNS even
    when the proxy resolves the host. Keep the normal handler for other proxy types.
    """

    def __init__(self, proxies, overrides):
        super().__init__(proxies)
        self.exceptions = [s.strip().lower() for s in overrides.split(";") if s.strip()]

    def proxy_open(self, req, proxy, kind):
        parsed = urllib.parse.urlsplit(proxy)
        host = urllib.parse.urlsplit(req.full_url).hostname or ""
        if (kind != "https" or parsed.scheme != "http" or not parsed.netloc or parsed.username is not None
                or not (host in {"github.com", "gitee.com"}
                        or host.endswith((".githubusercontent.com", ".github.com", ".gitee.com")))):
            return super().proxy_open(req, proxy, kind)
        if any((rule == "<local>" and "." not in host) or fnmatchcase(host, rule)
               or fnmatchcase(req.host.lower(), rule) for rule in self.exceptions):
            return None
        req.set_proxy(parsed.netloc, parsed.scheme)
        return None


def _feed_opener(url):
    if (os.name != "nt" or not (url in _OFFICIAL_RELEASES or url.startswith(GITEE_RELEASES_PAGE + "/download/"))
            or urllib.request.getproxies_environment()):
        return urllib.request.urlopen
    proxies = urllib.request.getproxies()
    if not proxies.get("https"):
        return urllib.request.urlopen
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings") as key:
            overrides = winreg.QueryValueEx(key, "ProxyOverride")[0]
    except OSError:
        return urllib.request.urlopen
    return urllib.request.build_opener(_FeedProxy(proxies, str(overrides))).open


def _http_get_bytes(url: str, timeout: float = 10.0, user_agent: str = "HPM-OPT-Lab-Updater") -> bytes:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": user_agent,
            "Accept": "application/json, text/plain, */*",
        },
        method="GET",
    )
    with _feed_opener(url)(req, timeout=timeout) as resp:
        data = resp.read(2 * 1024 * 1024 + 1)
        if len(data) > 2 * 1024 * 1024:
            raise ValueError("更新清单过大。")
        return data


def _parse_sha256sums(text: str, target_filename: str = "") -> str:
    target_lower = target_filename.lower()
    fallback_hash = ""
    for line in (text or "").splitlines():
        parts = line.strip().split()
        if len(parts) >= 2 and _SHA256_RE.match(parts[0]):
            digest = parts[0].lower()
            fname = parts[-1].lstrip("*").strip().lower()
            if target_lower and fname.endswith(target_lower):
                return digest
            if fname.endswith(".exe") and not fallback_hash:
                fallback_hash = digest
    return fallback_hash


def parse_manifest_payload(
    payload: Dict[str, Any],
    source_url: str,
    fetcher=_http_get_bytes,
) -> Dict[str, Any]:
    """Normalize either a `latest.json` manifest or a Gitee/GitHub Releases API JSON object."""
    if not isinstance(payload, dict):
        raise ValueError("更新清单格式无效（非 JSON 对象）。")

    source_meta = describe_source(source_url)

    # Case 1: Standard `latest.json` manifest (Tauri / custom full-package format)
    if "version" in payload:
        version = normalize_version_text(payload.get("version"))
        notes = str(payload.get("notes") or payload.get("body") or "").strip()
        pub_date = str(payload.get("pub_date") or payload.get("published_at") or "").strip()

        platforms = payload.get("platforms")
        win_entry: Dict[str, Any] = {}
        if isinstance(platforms, dict):
            win_entry = (
                platforms.get("windows-x86_64")
                or platforms.get("windows-x86_64-nsis")
                or platforms.get("windows")
                or {}
            )
            if not isinstance(win_entry, dict):
                win_entry = {}

        download_url = str(win_entry.get("url") or payload.get("url") or "").strip()
        sha256 = str(win_entry.get("sha256") or payload.get("sha256") or "").strip().lower()
        size = win_entry.get("size") if win_entry.get("size") is not None else payload.get("size")
        signature = win_entry.get("signature") or payload.get("signature")
        patches = win_entry.get("patches")
        release_page = source_meta["releases_page"]
        if _VERSION_RE.fullmatch(version):
            release_page += f"/tag/v{version}"

        return {
            "version": version,
            "notes": notes,
            "pub_date": pub_date,
            "download_url": download_url,
            "sha256": sha256 if _SHA256_RE.match(sha256) else "",
            "size": size if type(size) is int and size > 0 else None,
            "signature": signature,
            "patches": patches if isinstance(patches, list) else [],
            "release_page_url": release_page,
            "source_id": source_meta["id"],
            "source_label": source_meta["short_label"],
            "source_url": source_url,
        }

    # Case 2: Gitee (or GitHub) Releases API JSON (`tag_name` + `assets`)
    if "tag_name" in payload:
        version = normalize_version_text(payload.get("tag_name"))
        notes = str(payload.get("body") or "").strip()
        pub_date = str(payload.get("created_at") or payload.get("published_at") or "").strip()
        assets = payload.get("assets") if isinstance(payload.get("assets"), list) else []

        # Prefer attached `latest-gitee.json` / `latest.json` if present (carries exact sha256 & size)
        manifest_asset = None
        exe_asset = None
        sums_asset = None
        for asset in assets:
            if not isinstance(asset, dict):
                continue
            name = str(asset.get("name") or "").strip()
            name_lower = name.lower()
            dl_url = str(asset.get("browser_download_url") or "").strip()
            if not dl_url:
                continue
            official = _OFFICIAL_RELEASES.get(source_url)
            if official and dl_url != f"{official}/download/v{version}/{name}":
                continue
            if name_lower in {"latest-gitee.json", "latest.json"}:
                manifest_asset = asset
            elif name_lower.endswith(".exe") and ("setup" in name_lower or exe_asset is None):
                exe_asset = asset
            elif name_lower == "sha256sums.txt":
                sums_asset = asset

        if manifest_asset:
            try:
                raw_json = fetcher(str(manifest_asset["browser_download_url"]), 8.0)
                sub_payload = json.loads(raw_json.decode("utf-8-sig"))
                if normalize_version_text(sub_payload.get("version")) != version:
                    raise ValueError("发布标签和更新清单版本不符。")
                parsed = parse_manifest_payload(sub_payload, source_url, fetcher=fetcher)
                if not parsed["notes"] and notes:
                    parsed["notes"] = notes
                if not parsed["download_url"] and exe_asset:
                    parsed["download_url"] = str(exe_asset.get("browser_download_url") or "").strip()
                return parsed
            except Exception:
                # Fall back cleanly to parsing the release assets directly
                pass

        download_url = str((exe_asset or {}).get("browser_download_url") or "").strip()
        exe_name = str((exe_asset or {}).get("name") or "").strip()
        sha256 = ""
        if sums_asset:
            try:
                raw_sums = fetcher(str(sums_asset["browser_download_url"]), 8.0)
                sha256 = _parse_sha256sums(raw_sums.decode("utf-8", errors="ignore"), exe_name)
            except Exception:
                sha256 = ""

        # Fallback: extract SHA256 from release notes if written as `SHA256: <64-hex>`
        if not sha256 and notes:
            m_sha = re.search(r"SHA256[:：\s`]+([0-9a-fA-F]{64})", notes)
            if m_sha:
                sha256 = m_sha.group(1).lower()

        size_val = (exe_asset or {}).get("size")
        release_page = source_meta["releases_page"]
        return {
            "version": version,
            "notes": notes,
            "pub_date": pub_date,
            "download_url": download_url,
            "sha256": sha256,
            "size": int(size_val) if isinstance(size_val, (int, float)) and size_val > 0 else None,
            "release_page_url": release_page,
            "source_id": source_meta["id"],
            "source_label": source_meta["short_label"],
            "source_url": source_url,
        }

    raise ValueError("无法识别的更新清单内容（缺少 version 或 tag_name 字段）。")


def fetch_release_manifest(
    url: str,
    current_version: str = "0.5.1",
    timeout: float = 10.0,
    fetcher=None,
    *,
    check_only=False,
) -> Dict[str, Any]:
    fetch = fetcher or (lambda u, t: _http_get_bytes(u, timeout=t, user_agent=f"HPM-OPT-Lab/{current_version}"))
    deadline = time.monotonic() + timeout

    def http_fetch(target, seconds):
        if check_only:
            # Allow the Gitee parser to report a new tag even when its optional
            # attachment is unavailable. Without a signed manifest installation stays off.
            reserve = 0.25 if target != url else 0
            seconds = min(seconds, deadline - time.monotonic() - reserve)
            if seconds <= 0:
                raise TimeoutError("检查更新超时")
        return fetch(target, seconds)

    raw = http_fetch(url, timeout)
    try:
        payload = json.loads(raw.decode("utf-8-sig"))
    except Exception as exc:
        raise ValueError(f"更新源返回的不是有效 JSON：{exc}") from exc
    if check_only and url == GITEE_UPDATE_URL and isinstance(payload, dict) and "version" not in payload:
        version = normalize_version_text(payload.get("tag_name"))
        if _VERSION_RE.fullmatch(version) and not is_newer_version(version, current_version):
            # No patch or checksum is needed for a version we cannot install.
            payload = {**payload, "assets": []}
    return parse_manifest_payload(payload, url, fetcher=http_fetch)


def _signed_asset(manifest: Dict[str, Any], current: str, source_url: str, kind: str) -> Optional[Dict[str, Any]]:
    """Filter metadata only. The shell verifies the actual signature against its pinned key."""
    releases = _OFFICIAL_RELEASES.get(source_url)
    version = manifest["version"]
    if not releases or not _VERSION_RE.fullmatch(version) or not _VERSION_RE.fullmatch(current):
        return None
    if not is_newer_version(version, current):
        return None
    if kind == "patch":
        matches = [p for p in manifest.get("patches", []) if isinstance(p, dict) and p.get("from_version") == current]
        if len(matches) != 1:
            return None
        entry = matches[0]
        filename = f"HPM-OPT-Lab_{current}_to_{version}_x64-patch.exe"
        url = entry.get("url")
    elif kind == "full":
        entry = manifest
        filename = f"HPM-OPT-Lab_{version}_x64-setup.exe"
        url = entry.get("download_url")
    else:
        return None

    if url != f"{releases}/download/v{version}/{filename}":
        return None
    size = entry.get("size")
    if type(size) is not int or not 0 < size <= 2 * 1024**3:
        return None
    if kind == "patch" and manifest.get("size") and size >= manifest["size"]:
        return None
    digest = str(entry.get("sha256") or "").lower()
    signature = entry.get("signature")
    if not _SHA256_RE.fullmatch(digest) or not isinstance(signature, str) or len(signature) != 88:
        return None
    try:
        if len(base64.b64decode(signature, validate=True)) != 64:
            return None
    except ValueError:
        return None
    return {"filename": filename, "download_url": url, "sha256": digest, "size": size, "signature": signature}


# One check can involve DNS, redirects and multiple Gitee assets. Socket timeouts alone
# do not bound the wait. A shared, bounded pool lets a slow connection finish off the UI path.
_FEED_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="update-feed")
_FALLBACK_AFTER = 0.55


def _update_info(current_version, candidate_url, manifest, is_fallback):
    latest_ver = manifest.get("version") or ""
    has_update = is_newer_version(latest_ver, current_version)
    current = normalize_version_text(current_version)
    patch = _signed_asset(manifest, current, candidate_url, "patch")
    full = _signed_asset(manifest, current, candidate_url, "full")
    selected = patch or full or manifest
    return {
        "status": "success",
        "current_version": normalize_version_text(current_version),
        "latest_version": latest_ver,
        "has_update": has_update,
        "notes": manifest.get("notes") or "",
        "pub_date": manifest.get("pub_date") or "",
        "kind": "patch" if patch else "full",
        "can_install": bool(patch or full),
        "download_url": selected.get("download_url") or "",
        "sha256": selected.get("sha256") or "",
        "size": selected.get("size"),
        "full_size": manifest.get("size"),
        "full_sha256": full["sha256"] if full else "",
        "source_id": manifest.get("source_id") or "github",
        "source_label": manifest.get("source_label") or "GitHub 官方源",
        "source_url": candidate_url,
        "release_page_url": manifest.get("release_page_url") or GITHUB_RELEASES_PAGE,
        "fallback_used": is_fallback,
        "message": (
            f"发现新版本 v{latest_ver}"
            if has_update
            else f"当前已是最新版本（v{normalize_version_text(current_version)}）"
        ),
    }


def check_for_update(
    current_version: str,
    preferred_url: Optional[str] = None,
    allow_fallback: bool = True,
    timeout: float = 4.5,
    fetcher=None,
) -> Dict[str, Any]:
    """Give the selected source a head start. Only default GitHub permits a mirror."""
    primary = (preferred_url or "").strip() or GITHUB_UPDATE_URL
    if primary.rstrip("/") in _OFFICIAL_RELEASES:
        primary = primary.rstrip("/")
    mirror = allow_fallback and primary == GITHUB_UPDATE_URL
    started = time.monotonic()
    deadline = started + timeout
    errors = []

    def load(url):
        manifest = fetch_release_manifest(url, current_version, timeout=deadline - time.monotonic(),
                                          fetcher=fetcher, check_only=True)
        version = manifest.get("version", "")
        if not version or not _SEMVER_RE.match(version):
            raise ValueError("更新清单的版本号无效")
        return _update_info(current_version, url, manifest, url != primary)

    pending = {_FEED_POOL.submit(load, primary): primary}
    alternative = None
    try:
        while pending or mirror:
            now = time.monotonic()
            if now >= deadline:
                errors.append("检查更新超时，请稍后重试或切换更新源")
                break
            if mirror and (not pending or now - started >= _FALLBACK_AFTER):
                pending[_FEED_POOL.submit(load, GITEE_UPDATE_URL)] = GITEE_UPDATE_URL
                mirror = False
            until = min(deadline, started + _FALLBACK_AFTER) if mirror else deadline
            done, _ = wait(pending, timeout=until - now, return_when=FIRST_COMPLETED)
            for future in sorted(done, key=lambda f: pending[f] != primary):
                url = pending.pop(future)
                label = describe_source(url)["short_label"]
                try:
                    info = future.result()
                except urllib.error.HTTPError as exc:
                    errors.append(f"{label} 尚未发布任何 Release（HTTP 404）" if exc.code == 404
                                  else f"{label} 请求失败（HTTP {exc.code}）")
                except Exception as exc:
                    errors.append(f"{label} 连接失败：{exc}")
                else:
                    if url == primary or info["has_update"] or not pending:
                        return info
                    # A mirror can lag a release. Don't let a negative answer hide a
                    # newer primary version that arrives within the check deadline.
                    alternative = info
    finally:
        for future in pending:
            future.cancel()
    if alternative:
        return alternative
    return {
        "status": "error",
        "current_version": normalize_version_text(current_version),
        "latest_version": "",
        "has_update": False,
        "fallback_used": False,
        "message": "；".join(errors) if errors else "检查更新失败，请检查网络或切换更新源。",
    }


def _plain_file(path: Path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError("更新包路径必须是普通文件，不能是链接。")
    return info


def _partial_path(folder: Path, asset: dict) -> Path:
    # The same URL can be reused. Never mix bytes from different builds or mirrors.
    identity = f'{asset["download_url"]}\n{asset["size"]}\n{asset["sha256"]}'
    return folder / ("hpm-" + hashlib.sha256(identity.encode()).hexdigest() + ".part")


def _matches_asset(part, asset: dict) -> bool:
    if part.seek(0, os.SEEK_END) != asset["size"]:
        return False
    part.seek(0)
    digest = hashlib.sha256()
    while chunk := part.read(256 * 1024):
        digest.update(chunk)
    return digest.hexdigest() == asset["sha256"]


class _RestartDownload(Exception):
    """The server could not supply the requested suffix."""


class _InterruptedDownload(Exception):
    """Transport failure. Preserve the partial file for the next request."""


def _fetch_suffix(part, asset: dict, current: str, timeout: float):
    start = part.seek(0, os.SEEK_END)
    size = asset["size"]
    headers = {"User-Agent": f"HPM-OPT-Lab/{current}", "Accept-Encoding": "identity"}
    if start:
        headers["Range"] = f"bytes={start}-"
    request = urllib.request.Request(asset["download_url"], headers=headers)
    try:
        response = urllib.request.urlopen(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        exc.close()
        if start and exc.code == 416:
            raise _RestartDownload from exc
        if exc.code in (408, 500, 502, 503, 504):
            raise _InterruptedDownload from exc
        raise
    except (OSError, http.client.HTTPException) as exc:
        raise _InterruptedDownload from exc

    with response:
        if urllib.parse.urlsplit(response.geturl()).scheme != "https":
            raise ValueError("安装包下载地址必须使用 HTTPS 协议。")
        status = getattr(response, "status", 200)
        meta = getattr(response, "headers", {})
        if status == 416 and start:
            raise _RestartDownload
        if status == 206 and start:
            expected = f"bytes {start}-{size - 1}/{size}"
            if meta.get("Content-Range", "").strip().lower() != expected:
                raise _RestartDownload
        elif status == 200:
            # Some mirrors ignore Range. Their body starts at zero, not at our saved offset.
            start = 0
            part.seek(0)
            part.truncate()
        else:
            raise ValueError("更新源返回了意外的下载状态，请重新检查更新。")
        length = meta.get("Content-Length")
        if ((length is not None and str(length).strip() != str(size - start))
                or meta.get("Content-Encoding", "identity").lower() != "identity"):
            if start:
                raise _RestartDownload
            raise ValueError("更新包大小或编码与清单不符，请重新检查更新。")
        while True:
            try:
                chunk = response.read(256 * 1024)
            except (OSError, http.client.HTTPException) as exc:
                raise _InterruptedDownload from exc
            if not chunk:
                # http.client can return EOF instead of IncompleteRead for bounded reads.
                if part.tell() < size and (length is not None or status == 206):
                    raise _InterruptedDownload
                return
            if part.tell() + len(chunk) > size:
                raise ValueError("更新包超出清单所示大小，已停止下载。")
            part.write(chunk)


def _complete_download(part, asset: dict, current: str, timeout: float):
    # A connection may drop before we discover that the mirror rejects Range.
    # Allow one transport retry and one clean restart, at most three requests in all.
    retried = restarted = False
    while True:
        if part.seek(0, os.SEEK_END) >= asset["size"]:
            if _matches_asset(part, asset):
                return
            part.truncate(0)
        try:
            _fetch_suffix(part, asset, current, timeout)
        except _RestartDownload:
            part.truncate(0)
            if restarted:
                raise ValueError("更新源无法续传，请重试下载。") from None
            restarted = True
        except _InterruptedDownload as exc:
            if retried:
                raise OSError("下载中断，请检查网络后重试，可从已下载的位置继续。") from exc
            retried = True
        else:
            if not _matches_asset(part, asset):
                raise ValueError("更新包大小或 SHA256 校验未通过，请重试。")
            return


def _stage_asset(folder: Path, asset: dict, current: str, timeout: float):
    target = folder / asset["filename"]
    _plain_file(target)
    path = _partial_path(folder, asset)
    previous = _plain_file(path)
    # Exclusive create for new checkpoints. For existing files, compare the open handle
    # with lstat before writing or truncating anything in the temporary directory.
    with path.open("r+b" if previous else "x+b") as part:
        info = os.fstat(part.fileno())
        if info.st_nlink != 1 or (previous and not os.path.samestat(previous, info)):
            raise ValueError("更新临时文件已被替换，请重试。")
        try:
            _complete_download(part, asset, current, timeout)
        except ValueError:
            part.close()
            saved = _plain_file(path)
            if saved and os.path.samestat(info, saved):
                path.unlink(missing_ok=True)
            raise
    saved = _plain_file(path)
    if not saved or not os.path.samestat(info, saved):
        raise ValueError("更新临时文件已被替换，请重试。")
    path.replace(target)


def download_update(
    current_version: str,
    source_url: str,
    version: str,
    kind: str,
    expected_sha256: str,
    timeout: float = 120.0,
) -> Dict[str, Any]:
    """Re-check the official feed, then stage only the asset the user selected."""
    if source_url not in _OFFICIAL_RELEASES or kind not in {"patch", "full"}:
        raise ValueError("请选择官方更新源和有效的更新类型。")
    if not _VERSION_RE.fullmatch(version) or not _SHA256_RE.fullmatch(expected_sha256):
        raise ValueError("缺少有效的版本号或 SHA256 校验值，请重新检查更新。")
    current = normalize_version_text(current_version)
    manifest = fetch_release_manifest(source_url, current)
    asset = _signed_asset(manifest, current, source_url, kind)
    if not asset or manifest["version"] != version or asset["sha256"] != expected_sha256.lower():
        raise ValueError("官方清单已变化或缺少有效的签名信息，请重新检查更新。")

    # Rust supplies the exact folder because Python and Windows may resolve TEMP and TMP differently.
    update_dir = os.getenv("HPM_UPDATE_DIR")
    target_dir = Path(update_dir) if update_dir else Path(tempfile.gettempdir()) / "HPM-OPT-Lab-Update"
    target_dir.mkdir(parents=True, exist_ok=True)
    if target_dir.is_symlink() or getattr(target_dir.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("更新临时目录不能是链接。")
    _stage_asset(target_dir, asset, current, timeout)

    # No executable path crosses the webview. Rust independently derives the filename,
    # verifies the Ed25519 signature and on-disk digest, then reserves and launches.
    return {
        "status": "success",
        "update": {
            "version": version,
            "fromVersion": current if kind == "patch" else "",
            "kind": kind,
            "sha256": asset["sha256"],
            "signature": asset["signature"],
        },
    }
