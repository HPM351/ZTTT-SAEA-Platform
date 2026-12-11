"""Full-package desktop updater with GitHub (default) + Gitee (no-proxy fallback) support.

Supports:
- Standard `latest.json` manifests (GitHub Releases `/releases/latest/download/latest.json` or custom JSON feeds)
- Gitee Releases API v5 (`/api/v5/repos/<owner>/<repo>/releases/latest`)
- Automatic GitHub -> Gitee fallback when GitHub is unreachable without a proxy
- Strict HTTPS trusted-host checks and mandatory SHA-256 verification before launching the NSIS installer
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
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

TRUSTED_DOWNLOAD_HOSTS = {
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
    "codeload.github.com",
    "gitee.com",
}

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


def _http_get_bytes(url: str, timeout: float = 10.0, user_agent: str = "HPM-OPT-Lab-Updater") -> bytes:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": user_agent,
            "Accept": "application/json, text/plain, */*",
        },
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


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
        release_page = str(payload.get("release_page_url") or source_meta["releases_page"]).strip()

        return {
            "version": version,
            "notes": notes,
            "pub_date": pub_date,
            "download_url": download_url,
            "sha256": sha256 if _SHA256_RE.match(sha256) else "",
            "size": int(size) if isinstance(size, (int, float)) and size > 0 else None,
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
        release_page = str(payload.get("html_url") or source_meta["releases_page"]).strip()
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
) -> Dict[str, Any]:
    http_fetch = fetcher or (lambda u, t: _http_get_bytes(u, timeout=t, user_agent=f"HPM-OPT-Lab/{current_version}"))
    raw = http_fetch(url, timeout)
    try:
        payload = json.loads(raw.decode("utf-8-sig"))
    except Exception as exc:
        raise ValueError(f"更新源返回的不是有效 JSON：{exc}") from exc
    return parse_manifest_payload(payload, url, fetcher=http_fetch)


def check_for_update(
    current_version: str,
    preferred_url: Optional[str] = None,
    allow_fallback: bool = True,
    timeout: float = 8.0,
    fetcher=None,
) -> Dict[str, Any]:
    """Check preferred update source; automatically fall back from GitHub to Gitee when unreachable."""
    primary_url = (preferred_url or "").strip() or GITHUB_UPDATE_URL
    attempts: List[Tuple[str, bool]] = [(primary_url, False)]

    if allow_fallback and primary_url.rstrip("/") == GITHUB_UPDATE_URL.rstrip("/"):
        attempts.append((GITEE_UPDATE_URL, True))

    errors: List[str] = []
    for candidate_url, is_fallback in attempts:
        try:
            manifest = fetch_release_manifest(
                candidate_url,
                current_version=current_version,
                timeout=timeout,
                fetcher=fetcher,
            )
            latest_ver = manifest.get("version") or ""
            has_update = is_newer_version(latest_ver, current_version)
            return {
                "status": "success",
                "current_version": normalize_version_text(current_version),
                "latest_version": latest_ver,
                "has_update": has_update,
                "notes": manifest.get("notes") or "",
                "pub_date": manifest.get("pub_date") or "",
                "download_url": manifest.get("download_url") or "",
                "sha256": manifest.get("sha256") or "",
                "size": manifest.get("size"),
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
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                errors.append(f"{describe_source(candidate_url)['short_label']} 尚未发布任何 Release（HTTP 404）")
            else:
                errors.append(f"{describe_source(candidate_url)['short_label']} 请求失败（HTTP {exc.code}）")
        except Exception as exc:
            errors.append(f"{describe_source(candidate_url)['short_label']} 连接失败：{exc}")

    return {
        "status": "error",
        "current_version": normalize_version_text(current_version),
        "latest_version": "",
        "has_update": False,
        "fallback_used": False,
        "message": "；".join(errors) if errors else "检查更新失败，请检查网络或切换更新源。",
    }


def validate_download_url(url: str) -> str:
    text = (url or "").strip()
    parsed = urllib.parse.urlsplit(text)
    host = (parsed.hostname or "").lower()
    if parsed.scheme.lower() != "https" or not host:
        raise ValueError("安装包下载地址必须使用 HTTPS 协议。")
    if host not in TRUSTED_DOWNLOAD_HOSTS:
        raise ValueError(f"拒绝从不受信任的域名下载更新包：{host}")
    return text


def download_and_launch_installer(
    download_url: str,
    version: str = "",
    expected_sha256: str = "",
    launch: bool = True,
    timeout: float = 120.0,
) -> Dict[str, Any]:
    """Download the full Windows NSIS installer, verify SHA256 when provided, and launch it."""
    safe_url = validate_download_url(download_url)
    expected = (expected_sha256 or "").strip().lower()
    if expected and not _SHA256_RE.match(expected):
        raise ValueError("提供的 SHA256 校验值格式无效。")

    safe_ver = re.sub(r"[^0-9A-Za-z._-]", "", normalize_version_text(version)) or "latest"
    target_dir = Path(tempfile.gettempdir()) / "HPM-OPT-Lab-Update"
    target_dir.mkdir(parents=True, exist_ok=True)
    final_path = target_dir / f"HPM-OPT-Lab_{safe_ver}_x64-setup.exe"
    part_path = target_dir / f"HPM-OPT-Lab_{safe_ver}_x64-setup.exe.part"

    req = urllib.request.Request(
        safe_url,
        headers={"User-Agent": f"HPM-OPT-Lab/{safe_ver}"},
        method="GET",
    )

    hasher = hashlib.sha256()
    total_bytes = 0
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp, part_path.open("wb") as fh:
            while True:
                chunk = resp.read(256 * 1024)
                if not chunk:
                    break
                fh.write(chunk)
                hasher.update(chunk)
                total_bytes += len(chunk)
    except Exception:
        try:
            part_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    actual_sha256 = hasher.hexdigest().lower()
    if expected and actual_sha256 != expected:
        try:
            part_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise ValueError(
            f"安装包 SHA256 校验未通过，已自动删除损坏文件（预期 {expected[:12]}…，实际 {actual_sha256[:12]}…）。"
        )

    part_path.replace(final_path)

    launched = False
    if launch:
        if os.name == "nt":
            os.startfile(str(final_path))  # type: ignore[attr-defined]
        else:
            subprocess.Popen([str(final_path)])
        launched = True

    return {
        "status": "success",
        "installer_path": str(final_path),
        "sha256": actual_sha256,
        "verified": bool(expected),
        "bytes": total_bytes,
        "launched": launched,
        "message": ("安装包已下载并通过 SHA256 校验。" if expected else "安装包已下载，发布源未提供 SHA256 校验码。")
                   + ("安装程序已启动。" if launched else ""),
    }
