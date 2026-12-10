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
import html
import json
import re
import string
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import unquote

GITHUB_REPO = "HPM351/ZTTT-SAEA-Platform"
GITEE_REPO = "HPM-ZTTT/ZTTT-SAEA-Platform"
GITHUB_RELEASES = f"https://github.com/{GITHUB_REPO}/releases"
GITEE_RELEASES = f"https://gitee.com/{GITEE_REPO}/releases"
GITHUB_DOWNLOADS = f"https://github.com/{GITHUB_REPO}/releases/download/"
GITEE_DOWNLOADS = f"https://gitee.com/{GITEE_REPO}/releases/download/"
PLATFORM = "windows-x86_64"
# Releases are stamped in UTC; the page shows the date in Beijing time.
BEIJING = timezone(timedelta(hours=8))

PAGE = string.Template(
    """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>HPM-OPT Lab 下载</title>
<meta name="description" content="HPM-OPT Lab Windows 桌面版安装包下载：最新版本、安装步骤和 SHA256 校验码。">
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' rx='9' fill='%232563eb'/%3E%3Ccircle cx='16' cy='16' r='7' fill='none' stroke='white' stroke-width='3'/%3E%3C/svg%3E">
<style>
* { box-sizing: border-box; }
:root {
  --font-sans: "PingFang SC", "Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", system-ui, -apple-system, sans-serif;
  --font-mono: "Cascadia Mono", "SF Mono", "Consolas", ui-monospace, monospace;
  --glow:
    radial-gradient(860px 540px at 8% 0%, rgba(164, 204, 246, 0.26) 0%, rgba(164, 204, 246, 0) 68%),
    radial-gradient(820px 520px at 94% 6%, rgba(198, 208, 244, 0.22) 0%, rgba(198, 208, 244, 0) 68%),
    linear-gradient(180deg, #f5f7fc 0%, #ecf0f7 100%);
  --card: #ffffff;
  --well: rgba(26, 28, 34, 0.045);
  --text: #1a1c22;
  --muted: #4b5568;
  --accent: #2563eb;
  --accent-deep: #1d4ed8;
  --accent-soft: rgba(37, 99, 235, 0.1);
  --on-accent: #ffffff;
  --edge: rgba(26, 28, 34, 0.1);
  --shadow: 0 1px 2px rgba(20, 30, 60, 0.06), 0 12px 32px rgba(20, 30, 60, 0.08);
  color-scheme: light;
}
@media (prefers-color-scheme: dark) {
  :root {
    --glow: radial-gradient(900px 600px at 12% 0%, rgba(96, 165, 250, 0.12) 0%, rgba(96, 165, 250, 0) 70%), #090a0c;
    --card: #15171b;
    --well: #20232a;
    --text: #eceef2;
    --muted: #a7adba;
    --accent: #60a5fa;
    --accent-deep: #93c5fd;
    --accent-soft: rgba(96, 165, 250, 0.14);
    --on-accent: #0b1220;
    --edge: rgba(255, 255, 255, 0.12);
    --shadow: 0 12px 32px rgba(0, 0, 0, 0.45);
    color-scheme: dark;
  }
}
body {
  margin: 0;
  min-height: 100vh;
  color: var(--text);
  font: 15px/1.75 var(--font-sans);
  background: var(--glow);
}
.wrap { max-width: 720px; margin: 0 auto; padding: 64px 24px 48px; }
.brand { display: flex; align-items: center; gap: 14px; }
.mark {
  position: relative; flex: none; width: 44px; height: 44px; border-radius: 13px;
  background: linear-gradient(145deg, var(--accent), var(--accent-deep));
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.35), 0 6px 14px rgba(37, 99, 235, 0.28);
}
.mark::after {
  content: ""; position: absolute; inset: 12px; border-radius: 50%;
  border: 3px solid #ffffff; opacity: 0.92;
}
h1 { margin: 0; font-size: 22px; line-height: 1.3; font-weight: 600; }
.tagline { margin: 2px 0 0; color: var(--muted); font-size: 14px; }
.card {
  margin-top: 16px; padding: 28px; border-radius: 20px;
  background: var(--card); box-shadow: var(--shadow);
}
main > .card:first-child { margin-top: 28px; }
h2 { margin: 0 0 12px; font-size: 16px; font-weight: 600; }
.version-line { display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 14px; }
.version { font-size: 30px; line-height: 1.2; font-weight: 600; }
.meta { color: var(--muted); font-size: 14px; }
.lead { margin: 10px 0 0; color: var(--muted); }
.actions { display: flex; flex-wrap: wrap; gap: 12px; margin-top: 20px; }
.btn {
  display: inline-flex; flex-direction: column; align-items: center; justify-content: center;
  min-height: 50px; padding: 0 22px; border-radius: 12px;
  color: var(--text); font-size: 15px; font-weight: 500; line-height: 1.4; text-align: center; text-decoration: none;
  transition: transform 150ms, box-shadow 150ms, background-color 150ms;
}
.btn small { font-size: 12px; font-weight: 400; opacity: 0.8; }
.btn-primary {
  color: var(--on-accent); background: var(--accent);
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.28), 0 8px 18px rgba(37, 99, 235, 0.28);
}
.btn-primary:hover { background: var(--accent-deep); transform: translateY(-1px); }
.btn-ghost { background: var(--card); box-shadow: inset 0 0 0 1px var(--edge), 0 2px 6px rgba(20, 30, 60, 0.06); }
.btn-ghost:hover { transform: translateY(-1px); }
.btn:active { transform: translateY(0); }
.file { margin: 14px 0 0; color: var(--muted); font: 13px/1.6 var(--font-mono); word-break: break-all; }
.steps { margin: 0; padding: 0; list-style: none; counter-reset: step; }
.steps li { position: relative; padding-left: 36px; counter-increment: step; }
.steps li + li { margin-top: 12px; }
.steps li::before {
  content: counter(step); position: absolute; left: 0; top: 4px; width: 24px; height: 24px;
  border-radius: 8px; background: var(--accent-soft); color: var(--accent-deep);
  font-size: 13px; font-weight: 600; line-height: 24px; text-align: center;
}
.hint { margin: 12px 0 0; color: var(--muted); font-size: 14px; }
.hint code { padding: 1px 6px; border-radius: 6px; background: var(--well); color: var(--text); font: 13px var(--font-mono); }
.hash { display: flex; gap: 10px; align-items: stretch; margin-top: 12px; }
.hash code {
  flex: 1; min-width: 0; margin: 0; padding: 12px 14px; border-radius: 12px; background: var(--well);
  color: var(--text); font: 13px/1.6 var(--font-mono); word-break: break-all; user-select: all;
}
.copy {
  flex: none; min-width: 76px; padding: 0 16px; border: 0; border-radius: 12px;
  background: var(--accent); color: var(--on-accent); font: 500 14px var(--font-sans); cursor: pointer;
}
.copy:hover { background: var(--accent-deep); }
.notes ul { margin: 0; padding-left: 20px; }
.notes li + li { margin-top: 6px; }
.notes h3 { margin: 0 0 8px; font-size: 15px; font-weight: 600; }
.notes h3 + ul { margin-top: 4px; }
.notes p { margin: 0 0 8px; }
.foot { display: flex; flex-wrap: wrap; gap: 4px 18px; margin-top: 28px; color: var(--muted); font-size: 13px; }
.foot a { color: inherit; text-decoration: none; border-bottom: 1px solid var(--edge); }
.foot a:hover { color: var(--accent-deep); border-bottom-color: var(--accent-deep); }
a:focus-visible, button:focus-visible { outline: 2px solid var(--accent); outline-offset: 3px; }
.foot { display: flex; flex-wrap: wrap; gap: 4px 18px; margin-top: 28px; color: var(--muted); font-size: 13px; }
@media (max-width: 560px) {
  .wrap { padding: 40px 16px 32px; }
  .card { padding: 22px 18px; border-radius: 16px; }
  .actions { flex-direction: column; align-items: stretch; }
  .hash { flex-direction: column; }
  .copy { min-height: 44px; }
}
</style>
</head>
<body>
<div class="wrap">
  <header class="brand">
    <div class="mark" aria-hidden="true"></div>
    <div>
      <h1>HPM-OPT Lab</h1>
      <p class="tagline">$tagline</p>
    </div>
  </header>
  <main>
    <section class="card">
$download
    </section>
$install$notes_card
  </main>
  <footer class="foot">
    <span>安装包每次发布后，本页自动更新。</span>$foot_links
  </footer>
</div>
<script>
(function () {
  var button = document.getElementById("copy-sha");
  var code = document.getElementById("sha");
  if (!button || !code) return;
  function done(ok) {
    var previous = button.textContent;
    button.textContent = ok ? "已复制" : "复制失败";
    setTimeout(function () { button.textContent = previous; }, 1600);
  }
  button.addEventListener("click", function () {
    var text = code.textContent.trim();
    var finished = false;
    function finish(ok) { if (!finished) { finished = true; done(ok); } }
    function bySelection() {
      var range = document.createRange();
      range.selectNodeContents(code);
      var selection = window.getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
      var ok = false;
      try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
      selection.removeAllRanges();
      finish(ok);
    }
    function byClipboardApi() {
      if (!(navigator.clipboard && navigator.clipboard.writeText)) return false;
      function fallback() { if (!finished) bySelection(); }
      navigator.clipboard.writeText(text).then(function () { finish(true); }, fallback);
      // Embedded browsers may never settle this promise; do not leave the button silent.
      setTimeout(fallback, 400);
      return true;
    }
    if (!byClipboardApi()) bySelection();
  });
})();
</script>
</body>
</html>
"""
)


def _load_manifest(path: Path) -> Optional[Dict[str, Any]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _asset(manifest: Optional[Dict[str, Any]], downloads_prefix: str) -> Optional[Dict[str, str]]:
    """下载地址、校验码、大小、文件名。地址不是该站点发行版下的 https 链接就不采信。"""
    entry = ((manifest or {}).get("platforms") or {}).get(PLATFORM) or {}
    url = str(entry.get("url") or "")
    if not url.startswith(downloads_prefix):
        return None
    try:
        size = f"{int(entry.get('size')) / 1048576:.1f} MB"
    except (TypeError, ValueError):
        size = ""
    return {
        "url": url,
        "sha256": str(entry.get("sha256") or ""),
        "size": size,
        "file": unquote(url.rsplit("/", 1)[-1]),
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
    version = str(manifest.get("version") or "").lstrip("vV")
    if not version:
        version = head["url"].split("/releases/download/", 1)[1].split("/", 1)[0]
    meta = [text for text in (
        f"发布于 {_release_date(manifest.get('pub_date'))}" if manifest.get("pub_date") else "",
        f"安装包 {head['size']}" if head["size"] else "",
    ) if text]
    buttons = []
    for index, (label, hint, asset) in enumerate(sources):
        kind = "btn-primary" if index == 0 else "btn-ghost"
        buttons.append(
            f'      <a class="btn {kind}" href="{html.escape(asset["url"], quote=True)}">'
            f"{label}<small>{hint}</small></a>"
        )
    meta_html = "\n".join(f'      <span class="meta">{text}</span>' for text in meta)
    return (
        '      <div class="version-line">\n'
        f'        <span class="version">v{html.escape(version)}</span>\n'
        f"{meta_html}\n"
        "      </div>\n"
        '      <div class="actions">\n'
        + "\n".join(buttons)
        + "\n      </div>\n"
        f'      <p class="file">{html.escape(head["file"])}</p>'
    )


def _placeholder_block() -> str:
    return (
        '      <div class="version-line">\n'
        '        <span class="version">安装包整理中</span>\n'
        "      </div>\n"
        '      <p class="lead">第一个版本发布后，这里会出现下载按钮。</p>\n'
        '      <div class="actions">\n'
        f'        <a class="btn btn-ghost" href="{GITHUB_RELEASES}" target="_blank" rel="noopener noreferrer">GitHub 发布记录</a>\n'
        f'        <a class="btn btn-ghost" href="{GITEE_RELEASES}" target="_blank" rel="noopener noreferrer">Gitee 发布记录</a>\n'
        "      </div>"
    )


def _install_cards(sha256: str, file_name: str) -> str:
    return f"""
    <section class="card">
      <h2>安装</h2>
      <ol class="steps">
        <li>下载安装包，双击运行。</li>
        <li>安装包没有数字签名，Windows 会弹出“Windows 已保护你的电脑”。点“更多信息”，再点“仍要运行”。</li>
        <li>按提示完成安装。安装包自带 Python 运行时和界面，不需要另外安装 Python；覆盖安装会保留已有的数据库和设置。</li>
      </ol>
      <p class="hint">跑仿真需要这台电脑装有 CST Studio Suite 2024 或更高版本。</p>
    </section>
    <section class="card">
      <h2>校验安装包</h2>
      <p class="hint">在 PowerShell 里运行 <code>Get-FileHash .\\{html.escape(file_name)} -SHA256</code>，结果应与下面的一致。</p>
      <div class="hash">
        <code id="sha">{html.escape(sha256)}</code>
        <button class="copy" id="copy-sha" type="button">复制</button>
      </div>
    </section>"""


def render_page(
    latest: Optional[Dict[str, Any]],
    gitee_latest: Optional[Dict[str, Any]],
    gitee_ok: bool = False,
) -> str:
    """Gitee 的镜像确实带着安装包时排在前面（国内访问快），否则只给 GitHub。"""
    github = _asset(latest, GITHUB_DOWNLOADS)
    gitee = _asset(gitee_latest, GITEE_DOWNLOADS) if gitee_ok else None
    sources = [(label, hint, asset) for label, hint, asset in (
        ("从 Gitee 下载", "国内访问快", gitee),
        ("从 GitHub 下载", "国内访问可能较慢", github),
    ) if asset]

    tagline = "高功率微波优化实验平台的 Windows 桌面版"
    if sources:
        manifest = gitee_latest if sources[0][2] is gitee else latest
        download = _download_block(sources, manifest or {})
        install = _install_cards(sources[0][2]["sha256"], sources[0][2]["file"])
        notes = _notes_html((manifest or {}).get("notes")) or "<p>这一版的说明见发布记录。</p>"
        notes_card = f"""
    <section class="card">
      <h2>这一版的更新内容</h2>
      <div class="notes">
{notes}
      </div>
    </section>"""
        foot_links = f"""
    <a href="{GITHUB_RELEASES}" target="_blank" rel="noopener noreferrer">以前的版本：GitHub 发布记录</a>
    <a href="{GITEE_RELEASES}" target="_blank" rel="noopener noreferrer">Gitee 发布记录</a>"""
    else:
        # The placeholder card already links to both release lists; do not repeat them in the footer.
        download = _placeholder_block()
        install = ""
        notes_card = ""
        foot_links = ""

    return PAGE.substitute(
        tagline=tagline,
        download=download,
        install=install,
        notes_card=notes_card,
        foot_links=foot_links,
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
