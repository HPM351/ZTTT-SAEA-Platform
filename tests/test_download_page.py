"""Unit tests for the generated public download page (tools/build_download_page.py)."""

from __future__ import annotations

import unittest

from tools import build_download_page as page

GITHUB_URL = "https://github.com/HPM351/ZTTT-SAEA-Platform/releases/download/v0.6.1/HPM-OPT-Lab_0.6.1_x64-setup.exe"
GITEE_URL = "https://gitee.com/HPM-ZTTT/ZTTT-SAEA-Platform/releases/download/v0.6.1/HPM-OPT-Lab_0.6.1_x64-setup.exe"


def _manifest(url: str, **overrides) -> dict:
    data = {
        "version": "0.6.1",
        "notes": "- 加了下载页\n- 修了别的问题",
        "pub_date": "2026-12-12T18:30:00Z",
        "release_page_url": "https://github.com/HPM351/ZTTT-SAEA-Platform/releases/tag/v0.6.1",
        "platforms": {"windows-x86_64": {"url": url, "sha256": "ab" * 32, "size": 90_000_000}},
    }
    data.update(overrides)
    return data


def _patch_release(site: str):
    url = f"{site}/download/v0.7.4/HPM-OPT-Lab_0.7.4_x64-setup.exe"
    manifest = _manifest(url, version="0.7.4", release_page_url=f"{site}/tag/v0.7.4")
    entry = manifest["platforms"][page.PLATFORM]
    entry["signature"] = "installer-signature"
    entry["patches"] = [
        dict(from_version=base, sha256=digest * 32, size=size, signature=f"patch-signature-{base}",
             url=f"{site}/download/v0.7.4/HPM-OPT-Lab_{base}_to_0.7.4_x64-patch.exe")
        for base, digest, size in (("0.7.2", "12", 5_242_880), ("0.7.3", "13", 4_194_304))
    ]
    return manifest


class DownloadPageTests(unittest.TestCase):
    def test_released_page_points_at_the_newest_installer(self):
        out = page.render_page(_manifest(GITHUB_URL), _manifest(GITEE_URL), gitee_ok=True)
        self.assertIn(f'href="{GITHUB_URL}"', out)
        self.assertIn(f'href="{GITEE_URL}"', out)
        self.assertLess(out.index(GITHUB_URL), out.index(GITEE_URL))
        self.assertIn(f'<a class="btn btn-primary" href="{GITHUB_URL}"', out)
        self.assertIn(f'id="nav-download" href="{GITHUB_URL}"', out)
        self.assertIn(f'<a class="btn btn-ghost" href="{GITEE_URL}"', out)
        self.assertIn('<span class="version">v0.6.1</span>', out)
        # 18:30 UTC is already the next day in Beijing
        self.assertIn("发布于 2026-12-13", out)
        self.assertIn("安装包 85.8 MB", out)
        self.assertIn(f'<code id="sha">{"ab" * 32}</code>', out)
        self.assertIn("HPM-OPT-Lab_0.6.1_x64-setup.exe", out)
        self.assertIn("<li>加了下载页</li>", out)

    def test_gitee_button_needs_the_mirror_to_carry_the_installer(self):
        out = page.render_page(_manifest(GITHUB_URL), _manifest(GITEE_URL), gitee_ok=False)
        self.assertNotIn(GITEE_URL, out)
        self.assertIn(f'<a class="btn btn-primary" href="{GITHUB_URL}"', out)

    def test_mirror_must_match_version_digest_and_exact_byte_count(self):
        for key, value in (("sha256", "df" * 32), ("size", 90_000_001), ("url", GITEE_URL.replace("0.6.1", "0.6.0"))):
            with self.subTest(key=key):
                mirror = _manifest(GITEE_URL)
                mirror["platforms"]["windows-x86_64"][key] = value
                out = page.render_page(_manifest(GITHUB_URL), mirror, True)
                self.assertNotIn(page.GITEE_DOWNLOADS, out)
                self.assertIn(GITHUB_URL, out)

    def test_invalid_entries_and_nested_or_wrong_tag_downloads_are_not_linked(self):
        for bad in (_manifest(GITHUB_URL.replace("v0.6.1", "v0.6.2")),
                    _manifest(GITHUB_URL.replace("HPM-", "..%2FHPM-")),
                    _manifest(GITHUB_URL + ".zip"), {"platforms": [1]}):
            self.assertIn("安装包整理中", page.render_page(bad, None))

    def test_installation_guide_covers_first_run_and_both_data_choices(self):
        out = page.render_page(_manifest(GITHUB_URL), None)
        for text in ("WebView2", "暂不配置 CST", "彻底退出", "卸载", "默认保留数据", "旧版", "仍要运行",
                     "HPM_Data", "高级设置", "设置 → 仿真软件", "无需安装求解器", "MAGIC3D"):
            self.assertIn(text, out)

    def test_unreadable_gitee_manifest_falls_back_to_github(self):
        out = page.render_page(_manifest(GITHUB_URL), None, gitee_ok=True)
        self.assertNotIn("gitee.com/HPM-ZTTT/ZTTT-SAEA-Platform/releases/download", out)
        self.assertIn(f'href="{GITHUB_URL}"', out)

    def test_notes_are_escaped_and_turned_into_a_list(self):
        out = page.render_page(_manifest(GITHUB_URL, notes="## 改动\n- a <script>alert(1)</script>\n普通一行"), None)
        self.assertNotIn("<script>alert(1)</script>", out)
        self.assertIn("<h3>改动</h3>\n<ul>\n<li>a &lt;script&gt;alert(1)&lt;/script&gt;</li>\n</ul>\n<p>普通一行</p>", out)

    def test_without_a_manifest_it_renders_a_placeholder(self):
        out = page.render_page(None, None, gitee_ok=True)
        self.assertIn("安装包整理中", out)
        self.assertIn(f'id="nav-download" href="{page.GITHUB_RELEASES}"', out)
        self.assertIn('id="detail-pill-text">运行环境与安装指南</span>', out)
        self.assertNotIn('class="btn btn-primary"', out)
        self.assertNotIn('id="copy-sha"', out)
        self.assertIn(f'href="{page.GITHUB_RELEASES}"', out)
        self.assertIn(f'href="{page.GITEE_RELEASES}"', out)

    def test_links_outside_the_release_pages_are_not_trusted(self):
        out = page.render_page(_manifest("https://example.com/HPM-OPT-Lab_0.6.1_x64-setup.exe"), None)
        self.assertNotIn("example.com", out)
        self.assertIn("安装包整理中", out)

    def test_copyable_command_quotes_the_installer_filename_for_powershell(self):
        url = GITHUB_URL.rsplit("/", 1)[0] + "/Lab%27s%20Setup.exe"
        out = page.render_page(_manifest(url), None)
        self.assertIn(
            """<code id="verify-cmd">Get-FileHash -LiteralPath '.\\Lab''s Setup.exe' -Algorithm SHA256</code>""",
            out,
        )
        self.assertIn('id="copy-cmd"', out)
        self.assertIn('id="copy-sha"', out)

    def test_missing_checksum_keeps_release_notes_and_omits_verification_controls(self):
        manifest = _manifest(GITHUB_URL)
        del manifest["platforms"]["windows-x86_64"]["sha256"]
        out = page.render_page(manifest, None)
        self.assertIn(f'href="{GITHUB_URL}"', out)
        self.assertIn('href="#notes"', out)
        self.assertIn('id="notes-title"', out)
        self.assertIn('id="detail-pill-text">安装指南与更新日志</span>', out)
        self.assertNotIn('id="verify-title"', out)
        self.assertNotIn('id="copy-cmd"', out)
        self.assertNotIn('id="copy-sha"', out)

    def test_manual_patches_list_each_source_version_size_and_own_checksum(self):
        latest, mirror = _patch_release(page.GITHUB_RELEASES), _patch_release(page.GITEE_RELEASES)
        out = page.render_page(latest, mirror, True)
        self.assertIn('class="patch-link" href="#patches"', out)
        self.assertIn("升级到 v0.7.4", out)
        self.assertLess(out.index("从 v0.7.3 升级"), out.index("从 v0.7.2 升级"))
        for index, (base, size, digest) in enumerate((("0.7.3", "4.0 MB", "13"), ("0.7.2", "5.0 MB", "12"))):
            name = f"HPM-OPT-Lab_{base}_to_0.7.4_x64-patch.exe"
            for host in (page.GITHUB_DOWNLOADS, page.GITEE_DOWNLOADS):
                self.assertIn(f'href="{host}v0.7.4/{name}"', out)
            self.assertIn(size, out)
            self.assertIn(f'<code id="sha-patch-{index}">{digest * 32}</code>', out)
            self.assertIn(f'data-copy="verify-cmd-patch-{index}"', out)
            self.assertIn(f"Get-FileHash -LiteralPath '.\\{name}'", out)
        self.assertIn('id="nav-download" href="' + latest["platforms"][page.PLATFORM]["url"] + '"', out)
        self.assertNotIn(page.GITEE_DOWNLOADS, page.render_page(latest, mirror, False))
        self.assertNotIn('class="patch-link"', page.render_page(_manifest(GITHUB_URL), None))

    def test_patch_link_must_match_release_and_mirror_must_match_its_signature(self):
        latest, mirror = _patch_release(page.GITHUB_RELEASES), _patch_release(page.GITEE_RELEASES)
        bad = mirror["platforms"][page.PLATFORM]["patches"][0]
        bad["signature"] = "a-different-signature"
        out = page.render_page(latest, mirror, True)
        self.assertNotIn(bad["url"], out)
        self.assertIn(mirror["platforms"][page.PLATFORM]["patches"][1]["url"], out)
        latest["platforms"][page.PLATFORM]["patches"][0]["url"] = "https://example.com/patch.exe"
        out = page.render_page(latest, mirror, True)
        self.assertNotIn("example.com", out)
        self.assertNotIn('class="patch-link"', out)
        self.assertIn(latest["platforms"][page.PLATFORM]["url"], out)
