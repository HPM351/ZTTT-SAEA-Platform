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


class DownloadPageTests(unittest.TestCase):
    def test_released_page_points_at_the_newest_installer(self):
        out = page.render_page(_manifest(GITHUB_URL), _manifest(GITEE_URL), gitee_ok=True)
        self.assertIn(f'href="{GITEE_URL}"', out)
        self.assertIn(f'href="{GITHUB_URL}"', out)
        self.assertLess(out.index(GITEE_URL), out.index(GITHUB_URL))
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
        self.assertNotIn('class="btn btn-primary"', out)
        self.assertNotIn('id="copy-sha"', out)
        self.assertIn(f'href="{page.GITHUB_RELEASES}"', out)
        self.assertIn(f'href="{page.GITEE_RELEASES}"', out)

    def test_links_outside_the_release_pages_are_not_trusted(self):
        out = page.render_page(_manifest("https://example.com/HPM-OPT-Lab_0.6.1_x64-setup.exe"), None)
        self.assertNotIn("example.com", out)
        self.assertIn("安装包整理中", out)
