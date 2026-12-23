"""Generate the public download page (a single index.html) for HPM-OPT Lab.

Reads the two update manifests that desktop/build_release.ps1 writes next to the
installer (release_out/latest.json and release_out/latest-gitee.json) and renders one
self-contained page whose buttons point at the newest installer. Without a manifest it
renders a placeholder, so the site can go live before the first release.

The release workflow pushes the result to the orphan `site` branch, which is what the
static hosting serves. Stdlib-only so it runs cleanly on GitHub Actions `windows-latest`.
"""

from __future__ import annotations

import argparse
import base64
import html
import json
import re
import string
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import unquote

if __package__:
    from . import check_release
else:
    import check_release

GITHUB_REPO = "HPM351/ZTTT-SAEA-Platform"
GITEE_REPO = "HPM-ZTTT/ZTTT-SAEA-Platform"
GITHUB_RELEASES = f"https://github.com/{GITHUB_REPO}/releases"
GITEE_RELEASES = f"https://gitee.com/{GITEE_REPO}/releases"
GITHUB_DOWNLOADS = f"https://github.com/{GITHUB_REPO}/releases/download/"
GITEE_DOWNLOADS = f"https://gitee.com/{GITEE_REPO}/releases/download/"
PLATFORM = "windows-x86_64"
# Releases are stamped in UTC; the page shows the date in Beijing time.
BEIJING = timezone(timedelta(hours=8))

ASSET_DIR = Path(__file__).resolve().parent / "download_page"
APP_ICON = ASSET_DIR.parents[1] / "desktop" / "src-tauri" / "icons" / "128x128.png"


def _data_uri(path: Path, media_type: str) -> str:
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{media_type};base64,{encoded}"


def _load_manifest(path: Path) -> Optional[Dict[str, Any]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _asset(manifest: Optional[Dict[str, Any]], downloads_prefix: str) -> Optional[Dict[str, str]]:
    """下载地址、校验码、大小、文件名。地址不是该站点发行版下的 https 链接就不采信。"""
    platforms = (manifest or {}).get("platforms")
    entry = platforms.get(PLATFORM) if isinstance(platforms, dict) else None
    if not isinstance(entry, dict):
        return None
    url = str(entry.get("url") or "")
    if not url.startswith(downloads_prefix):
        return None
    tag, _, filename = url[len(downloads_prefix):].partition("/")
    version = str(manifest.get("version") or "").lstrip("vV")
    filename = unquote(filename)
    if (not re.fullmatch(r"v\d+\.\d+\.\d+(?:[-+][\w.-]+)?", tag)
            or (version and tag != f"v{version}") or not filename.lower().endswith(".exe")
            or re.search(r'[\\/:*?"<>|\x00-\x1f#]', filename)):
        return None
    try:
        size = f"{int(entry.get('size')) / 1048576:.1f} MB"
    except (TypeError, ValueError):
        size = ""
    return {
        "url": url,
        "sha256": str(entry.get("sha256") or ""),
        "size": size,
        "file": filename,
    }


def _release_date(stamp: Any) -> str:
    """发布清单里的 UTC 时间换成北京时间，只留日期；读不出来就原样显示。"""
    try:
        moment = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return html.escape(str(stamp or ""))
    return moment.astimezone(BEIJING).strftime("%Y-%m-%d")


def _notes_html(notes: Any) -> str:
    """更新说明：以 - 或 * 开头的行并成列表，# 开头的当小标题，其余每行一段。"""
    parts: List[str] = []
    in_list = False
    for raw in str(notes or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            if in_list:
                parts.append("</ul>")
                in_list = False
            parts.append(f"<h3>{html.escape(line.lstrip('#').strip())}</h3>")
        elif re.match(r"[-*]\s+", line):
            if not in_list:
                parts.append("<ul>")
                in_list = True
            parts.append(f"<li>{html.escape(line[2:].strip())}</li>")
        else:
            if in_list:
                parts.append("</ul>")
                in_list = False
            parts.append(f"<p>{html.escape(line)}</p>")
    if in_list:
        parts.append("</ul>")
    return "\n".join(parts)


def _download_block(sources: List[Tuple[str, str, Dict[str, str]]], manifest: Dict[str, Any]) -> str:
    head = sources[0][2]
    tag = head["url"].split("/releases/download/", 1)[1].split("/", 1)[0]
    version = str(manifest.get("version") or tag).lstrip("vV")
    meta = [text for text in (
        f"发布于 {_release_date(manifest.get('pub_date'))}" if manifest.get("pub_date") else "",
        f"完整安装包 {head['size']}" if head["size"] else "",
    ) if text]
    buttons = []
    for index, (label, hint, asset) in enumerate(sources):
        kind = "btn-primary" if index == 0 else "btn-ghost"
        buttons.append(
            f'<a class="btn {kind}" href="{html.escape(asset["url"], quote=True)}" title="{hint}">'
            f'<svg aria-hidden="true"><use href="#download-icon"></use></svg>{label}</a>'
        )
    meta_html = "".join(f"<span>{text}</span>" for text in meta)
    return (
        f'<div class="actions">{"".join(buttons)}</div>\n'
        f'<p class="release-meta"><span class="version">v{html.escape(version)}</span>{meta_html}</p>'
        f'<p class="filename">{html.escape(head["file"])}</p>'
    )


def _placeholder_block() -> str:
    return (
        '<div class="actions">'
        f'<a class="btn btn-record" href="{GITHUB_RELEASES}" target="_blank" rel="noopener noreferrer">'
        'GitHub 发布记录<svg aria-hidden="true"><use href="#external-icon"></use></svg></a>'
        f'<a class="btn btn-ghost" href="{GITEE_RELEASES}" target="_blank" rel="noopener noreferrer">'
        'Gitee 发布记录<svg aria-hidden="true"><use href="#external-icon"></use></svg></a></div>'
        '<p class="release-meta"><span class="pending">安装包整理中</span><span>可在发布记录中查看已有版本</span></p>'
    )


def _terminal(sha256: str, file_name: str, suffix: str = "") -> str:
    literal_name = html.escape(file_name.replace("'", "''"), quote=False)
    return f"""
      <div class="terminal">
        <div class="terminal-title">
          <span lang="en"><i aria-hidden="true"></i><i aria-hidden="true"></i><i aria-hidden="true"></i>PowerShell · SHA256</span>
          <button class="copy" id="copy-cmd{suffix}" data-copy="verify-cmd{suffix}" type="button" aria-live="polite">复制命令</button>
        </div>
        <div class="terminal-cmd"><code id="verify-cmd{suffix}">Get-FileHash -LiteralPath '.\\{literal_name}' -Algorithm SHA256</code></div>
        <div class="digest">
          <div><span class="digest-label">SHA256</span><code id="sha{suffix}">{html.escape(sha256)}</code></div>
          <button class="copy" id="copy-sha{suffix}" data-copy="sha{suffix}" type="button" aria-live="polite">复制校验码</button>
        </div>
      </div>"""


def _verification_card(sha256: str, file_name: str) -> str:
    if not sha256.strip():
        return ""
    return f"""
    <section class="reference" aria-labelledby="verify-title">
      <div class="section-head">
        <span class="section-label" lang="en">INTEGRITY CHECK</span>
        <h2 id="verify-title">校验完整安装包</h2>
      </div>
      <p>在下载目录打开 PowerShell，运行以下命令，将结果与发布的 SHA256 校验码比对。</p>
      {_terminal(sha256, file_name)}
    </section>"""


def _patch_assets(manifest, site):
    # The release check verifies signatures before publication. Here, also constrain
    # every link to the current release and reject ambiguous source versions.
    try:
        assets = check_release.release_assets(manifest, manifest["version"], site)
    except (KeyError, TypeError, ValueError):
        return {}
    return {name: entry for name, entry in assets.items()
            if entry.get("from_version") and entry.get("signature")}


def _patch_section(latest, gitee_latest) -> Tuple[str, str]:
    patches = _patch_assets(latest, GITHUB_RELEASES)
    if not patches:
        return "", ""
    mirrors = _patch_assets(gitee_latest, GITEE_RELEASES)
    version = latest["version"]
    rows = []
    for index, (name, patch) in enumerate(sorted(
            patches.items(), key=lambda item: tuple(map(int, item[1]["from_version"].split("."))), reverse=True)):
        source = patch["from_version"]
        size = f"{patch['size'] / 1048576:.1f} MB"
        links = [("GitHub", patch["url"])]
        mirror = mirrors.get(name)
        if mirror and all(mirror[field] == patch[field] for field in ("size", "sha256", "signature")):
            links.append(("Gitee", mirror["url"]))
        buttons = "".join(
            f'<a href="{html.escape(url, quote=True)}" aria-label="从 {site} 下载适用于 v{source} 的补丁">'
            f'<svg aria-hidden="true"><use href="#download-icon"></use></svg>{site}</a>' for site, url in links)
        rows.append(f"""
        <div class="patch">
          <div class="history">
            <h3>从 v{source} 升级 <span>{size}</span></h3>{buttons}
          </div>
          <details>
            <summary>校验补丁 SHA256</summary>
            {_terminal(patch["sha256"], name, f"-patch-{index}")}
          </details>
        </div>""")
    link = '<a class="patch-link" href="#patches">已安装旧版？选择升级补丁 <span aria-hidden="true">→</span></a>'
    section = f"""
    <section class="reference" id="patches" aria-labelledby="patch-title">
      <div class="section-head">
        <span class="section-label" lang="en">UPDATE</span>
        <h2 id="patch-title">升级到 v{version}</h2>
      </div>
      <p>按当前版本选择一个补丁。在下载目录打开 PowerShell 核对 SHA256。确认无误后，结束仿真任务、备份工作区，从托盘选择“彻底退出”，再双击补丁。</p>
      <p>每个补丁都能从标示版本直接升级。找不到对应补丁或原程序文件已修改时，请使用完整包覆盖原安装目录，无需卸载。升级前请为旧程序和数据库备份预留空间。</p>
      {"".join(rows)}
      <p>如果找不到当前版本或补丁不适用，请下载完整安装包并安装到原目录。</p>
    </section>"""
    return link, section


def render_page(
    latest: Optional[Dict[str, Any]],
    gitee_latest: Optional[Dict[str, Any]],
    gitee_ok: bool = False,
) -> str:
    """GitHub 排在前面作为主下载入口，Gitee 镜像确实带着安装包时作为备选。"""
    github = _asset(latest, GITHUB_DOWNLOADS)
    gitee = _asset(gitee_latest, GITEE_DOWNLOADS) if gitee_ok else None
    if github and gitee:
        # The two buttons share one verification card. Never offer a stale or different mirror.
        if (github["url"][len(GITHUB_DOWNLOADS):] != gitee["url"][len(GITEE_DOWNLOADS):]
                or not re.fullmatch(r"[0-9a-f]{64}", github["sha256"], re.I)
                or github["sha256"].lower() != gitee["sha256"].lower()
                or latest["platforms"][PLATFORM].get("size") != gitee_latest["platforms"][PLATFORM].get("size")):
            gitee = None
    sources = [(label, hint, asset) for label, hint, asset in (
        ("从 GitHub 下载", "官方发布源", github),
        ("从 Gitee 下载", "国内镜像备选", gitee),
    ) if asset]

    verify_card = notes_card = notes_nav = patch_card = patch_link = ""
    details_label = "运行环境与安装指南"
    if sources:
        manifest = latest if sources[0][2] is github else gitee_latest
        download = _download_block(sources, manifest or {})
        asset = sources[0][2]
        verify_card = _verification_card(asset["sha256"], asset["file"])
        if github:
            patch_link, patch_card = _patch_section(latest, gitee_latest if gitee else None)
        details_label = "安装指南 · SHA256 校验 · 更新日志" if verify_card else "安装指南与更新日志"
        notes = _notes_html((manifest or {}).get("notes")) or "<p>此版本的更新详情可查阅发布记录。</p>"
        notes_nav = '<a href="#notes">更新日志</a>'
        notes_card = f"""
    <section class="reference" id="notes" aria-labelledby="notes-title">
      <div class="section-head">
        <span class="section-label" lang="en">RELEASE NOTES</span>
        <h2 id="notes-title">更新日志</h2>
      </div>
      <div class="notes-panel">
        <div class="notes">{notes}</div>
        <div class="history">
          <a href="{GITHUB_RELEASES}" target="_blank" rel="noopener noreferrer">GitHub 发布记录 <svg aria-hidden="true"><use href="#external-icon"></use></svg></a>
          <a href="{GITEE_RELEASES}" target="_blank" rel="noopener noreferrer">Gitee 发布记录 <svg aria-hidden="true"><use href="#external-icon"></use></svg></a>
        </div>
      </div>
    </section>"""
    else:
        download = _placeholder_block()

    source = (ASSET_DIR / "index.template.html").read_text(encoding="utf-8")
    # Compact only the authored template. Manifest text and filenames are inserted verbatim below.
    source = "\n".join(line.lstrip(" \t") for line in source.splitlines()) + "\n"
    template = string.Template(source)
    return template.substitute(
        icon=_data_uri(APP_ICON, "image/png"),
        project_url=f"https://github.com/{GITHUB_REPO}",
        nav_download_url=html.escape(sources[0][2]["url"], quote=True) if sources else GITHUB_RELEASES,
        nav_download_label="下载" if sources else "发布记录",
        nav_download_target="" if sources else ' target="_blank" rel="noopener noreferrer"',
        details_label=details_label,
        download=download,
        patch_link=patch_link,
        patch_card=patch_card,
        verify_card=verify_card,
        notes_card=notes_card,
        notes_nav=notes_nav,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate the HPM-OPT Lab download page.")
    parser.add_argument("--latest", default="release_out/latest.json", help="GitHub update manifest")
    parser.add_argument("--gitee-latest", default="release_out/latest-gitee.json", help="Gitee update manifest")
    parser.add_argument(
        "--gitee-ok",
        default="false",
        help="true only if the Gitee release really carries the installer (upload may have failed)",
    )
    parser.add_argument("--out", default="index.html")
    args = parser.parse_args()

    gitee_ok = str(args.gitee_ok).strip().lower() in {"true", "1", "yes"}
    page = render_page(
        _load_manifest(Path(args.latest)),
        _load_manifest(Path(args.gitee_latest)),
        gitee_ok,
    )
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(page, encoding="utf-8", newline="\n")
    print(f"[site] Wrote {out} ({len(page.encode('utf-8')) / 1024:.1f} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
