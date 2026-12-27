"""选装组件（PyTorch / 本地知识库）的安装器和接口（12-13）：勾选结果怎么读、清单怎么分、下载怎么续、装完算不算数。
全部用临时目录和替身，不联网、不起 CST。真下载在装好的程序上验。"""
import hashlib
import http.server
import json
import os
import re
import sys
import threading
import unittest
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import ImageFont

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import project_config as pc
import main
from engine import addon_installer as ai

SHA = lambda data: hashlib.sha256(data).hexdigest()
TORCH_URL = "https://example.invalid/torch-2.11.0-cp310-cp310-win_amd64.whl"
CHROMA_URL = "https://example.invalid/chromadb-1.5.9-cp39-abi3-win_amd64.whl"
# 卸载确认页的说明文字：中文由微软雅黑、英文由 Segoe UI 9 磅显示
UNINSTALL_NOTE_FONTS = (r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\segoeui.ttf")


def _uninstall_note_lines(text, font_path):
    """这段说明在卸载确认页的说明栏（400 像素宽）里要占几行：按字体的实际宽度换行，汉字逐字可断，英文整词换行。"""
    font = ImageFont.truetype(font_path, 12)
    lines, line = 1, ""
    for word in re.findall(r"[A-Za-z0-9_\\.-]+|.", text):
        if line and font.getlength(line + word) > 400:
            lines, line = lines + 1, word
        else:
            line += word
    return lines


def plan_item(name, version, url, requires=()):
    return {
        "metadata": {"name": name, "version": version, "requires_dist": list(requires)},
        "download_info": {"url": url, "archive_info": {"hashes": {"sha256": SHA(name.encode())}}},
    }


class SelectionTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory()))
        self.addons = self.root / "addons"
        self.addons.mkdir()
        stack.enter_context(patch.dict(os.environ, {"HPM_ADDON_SELECTION_FILE": str(self.root / "sel.json")}))
        # 开发环境的 venv 里有 torch；这里按装好的程序来：运行环境里什么都没有
        stack.enter_context(patch.object(ai, "usable_in_environment", return_value=False))
        self.settings = stack.enter_context(patch.object(ai, "read_settings", return_value={}))
        self.written = {}
        stack.enter_context(patch.object(ai, "write_settings", side_effect=lambda updates: self.written.update(updates)))

    def write(self, payload):
        Path(self.root / "sel.json").write_text(json.dumps(payload), encoding="utf-8")

    def test_missing_or_unreadable_selection_means_nothing_was_chosen(self):
        self.assertIsNone(ai.read_selection())
        (self.root / "sel.json").write_text("{not json", encoding="utf-8")
        self.assertIsNone(ai.read_selection())
        self.write(["pytorch"])
        self.assertIsNone(ai.read_selection())
        self.write({"pytorch": False, "embedding": False})
        self.assertIsNone(ai.read_selection())
        self.assertEqual(ai.pending_addons(self.addons), [])

    def test_ticking_only_the_knowledge_base_also_selects_pytorch(self):
        self.write({"pytorch": False, "embedding": True, "version": "0.7.0"})
        self.assertEqual(ai.read_selection()["selected"], ["pytorch", "embedding"])
        self.write({"pytorch": True})
        self.assertEqual(ai.read_selection()["selected"], ["pytorch"])
        self.assertEqual(ai.read_selection()["version"], "")

    def test_requested_names_are_ordered_and_completed_with_their_dependency(self):
        self.assertEqual(ai.normalize_requested(["embedding", "what"]), ["pytorch", "embedding"])
        self.assertEqual(ai.normalize_requested(["embedding", "pytorch"]), ["pytorch", "embedding"])
        self.assertEqual(ai.normalize_requested(["pytorch"]), ["pytorch"])
        self.assertEqual(ai.normalize_requested([]), [])

    def test_installed_needs_the_marker_and_the_key_files(self):
        base = self.addons / "pytorch"
        self.assertFalse(ai.is_installed(self.addons, "pytorch"))
        base.mkdir()
        (base / ai.MARKER_NAME).write_text("{}", encoding="utf-8")
        self.assertFalse(ai.is_installed(self.addons, "pytorch"), "只有记号、没有文件不算装好")
        (base / ai.SITE_PACKAGES / "torch").mkdir(parents=True)
        (base / ai.SITE_PACKAGES / "torch" / "__init__.py").write_text("", encoding="utf-8")
        self.assertTrue(ai.is_installed(self.addons, "pytorch"))

    @patch.object(ai, "EMBEDDING_MODEL_FILES", {"model.safetensors":(32,SHA(b"x"*32)),"config.json":(4,SHA(b"xxxx"))})
    def test_installed_knowledge_base_needs_every_model_file_at_full_size(self):
        base = self.addons / "embedding"
        site = base / ai.SITE_PACKAGES
        for probe in ai.ADDON_SPECS["embedding"]["probes"]:
            (site / probe).parent.mkdir(parents=True)
            (site / probe).write_text("", encoding="utf-8")
        (base / ai.MARKER_NAME).write_text("{}", encoding="utf-8")
        self.assertFalse(ai.is_installed(self.addons, "embedding"), "缺模型文件不算装好")
        model = base / ai.MODEL_DIR_NAME
        for rel, (size, _digest) in ai.EMBEDDING_MODEL_FILES.items():
            (model / rel).parent.mkdir(parents=True, exist_ok=True)
            (model / rel).write_bytes(b"x" * size)
        self.assertTrue(ai.is_installed(self.addons, "embedding"))
        (model / "config.json").write_bytes(b"xxxx" + b"broken")
        self.assertFalse(ai.is_installed(self.addons, "embedding"))
        (model / "config.json").write_bytes(b"yyyy")
        self.assertFalse(ai.is_installed(self.addons, "embedding"), "同大小文件也要校验内容")
        (model / "config.json").write_bytes(b"xxxx")
        (model / "model.safetensors").write_bytes(b"x" * 16)
        self.assertFalse(ai.is_installed(self.addons, "embedding"), "模型文件不完整不算装好")

    def test_pending_means_chosen_missing_and_not_yet_declined(self):
        self.write({"pytorch": True})
        status = ai.addon_status()
        self.assertEqual(status["pending"], ["pytorch"])
        self.assertTrue(status["items"]["pytorch"]["selected"])
        self.assertFalse(status["items"]["embedding"]["selected"])

        ai.dismiss(["pytorch"], ai.read_selection())
        self.assertEqual(self.written["addons_dismissed"], {"pytorch": "pytorch"})
        self.settings.return_value = dict(self.written)
        self.assertEqual(ai.pending_addons(self.addons), [], "说过暂不安装就不再问")
        # 安装器后来写出不一样的勾选结果，会再问一次
        self.write({"pytorch": True, "embedding": True})
        self.assertEqual(ai.pending_addons(self.addons), ["pytorch", "embedding"])

    def test_something_usable_in_the_environment_is_never_pending(self):
        self.write({"pytorch": True})
        with patch.object(ai, "usable_in_environment", return_value=True):
            status = ai.addon_status()
        self.assertEqual(status["pending"], [])
        self.assertTrue(status["items"]["pytorch"]["available"])
        self.assertFalse(status["items"]["pytorch"]["installed"])

    def test_status_reports_where_the_knowledge_base_contents_go(self):
        self.write({"pytorch": True})
        with patch.object(ai, "get_addons_dir", return_value=self.addons), \
             patch.object(pc, "get_rag_kb_dir", return_value=self.root / "kb"):
            status = ai.addon_status()
        self.assertFalse(status["items"]["embedding"]["kb_ready"])
        self.assertEqual(status["items"]["embedding"]["kb_dir"], str(self.root / "kb"))
        (self.root / "kb").mkdir()
        (self.root / "kb" / "chroma.sqlite3").write_bytes(b"x")
        with patch.object(ai, "get_addons_dir", return_value=self.addons), \
             patch.object(pc, "get_rag_kb_dir", return_value=self.root / "kb"):
            self.assertTrue(ai.addon_status()["items"]["embedding"]["kb_ready"])


class PlanTests(unittest.TestCase):
    def test_packages_missing_from_the_environment_are_downloaded_and_matching_ones_are_skipped(self):
        items = [plan_item("torch", "2.11.0", TORCH_URL), plan_item("typing_extensions", "4.16.0", TORCH_URL)]
        to_install, kept = ai.split_plan(items, {"typing-extensions": ("4.16.0", "runtime")})
        self.assertEqual([item["metadata"]["name"] for item in to_install], ["torch"])
        self.assertEqual([item["metadata"]["name"] for item in kept], ["typing_extensions"])

    def test_a_different_version_already_in_the_environment_is_reported_not_installed(self):
        items = [
            plan_item("scikit-learn", "1.7.2", TORCH_URL, requires=["numpy>=2.0.0"]),
            plan_item("numpy", "2.2.6", TORCH_URL),
        ]
        with self.assertRaises(ai.AddonError) as caught:
            ai.split_plan(items, {"numpy": ("1.26.4", "runtime")})
        text = str(caught.exception)
        for part in ("numpy 1.26.4", "2.2.6", "numpy>=2.0.0", "scikit-learn"):
            self.assertIn(part, text)

    def test_visible_packages_are_read_from_the_given_site_packages(self):
        with TemporaryDirectory() as folder:
            info = Path(folder) / "Demo_Pkg-3.1.4.dist-info"
            info.mkdir()
            (info / "METADATA").write_text("Metadata-Version: 2.1\nName: Demo.Pkg\nVersion: 3.1.4\n", encoding="utf-8")
            (info / "RECORD").write_text("", encoding="utf-8")
            found = ai._visible_distributions([folder, folder + "-missing"])
        self.assertEqual(found["demo-pkg"], ("3.1.4", folder))


class _RangeHandler(http.server.BaseHTTPRequestHandler):
    payload = b""

    def do_GET(self):
        rng = self.headers.get("Range")
        if rng:
            start = int(rng.split("=", 1)[1].split("-", 1)[0])
            body = self.payload[start:]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{len(self.payload) - 1}/{len(self.payload)}")
        else:
            body = self.payload
            self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class DownloadTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory()))
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _RangeHandler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        stack.callback(self.server.server_close)
        stack.callback(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/file.bin"
        # 测试里的本机地址不走系统代理
        opener = ai.urllib.request.build_opener(ai.urllib.request.ProxyHandler({}))
        stack.enter_context(patch.object(ai.urllib.request, "urlopen", lambda req, timeout=None: opener.open(req, timeout=timeout)))

    def test_downloads_verifies_and_leaves_no_part_file(self):
        _RangeHandler.payload = bytes(range(256)) * 300
        seen = []
        dest = self.root / "wheels" / "file.bin"
        got = ai.download_file(self.url, dest, expected_sha256=SHA(_RangeHandler.payload), progress=lambda done, total: seen.append((done, total)))
        self.assertEqual(got, len(_RangeHandler.payload))
        self.assertEqual(dest.read_bytes(), _RangeHandler.payload)
        self.assertFalse(dest.with_name(dest.name + ".part").exists())
        self.assertEqual(seen[0][1], len(_RangeHandler.payload), "大小一开始就知道")
        self.assertEqual(seen[-1], (len(_RangeHandler.payload), len(_RangeHandler.payload)))

    def test_a_wrong_checksum_deletes_the_file_and_raises(self):
        _RangeHandler.payload = b"abc" * 1000
        dest = self.root / "file.bin"
        with self.assertRaises(ai.AddonError) as caught:
            ai.download_file(self.url, dest, expected_sha256="0" * 64)
        self.assertIn("SHA256", str(caught.exception))
        self.assertFalse(dest.exists())
        self.assertFalse(dest.with_name(dest.name + ".part").exists())

    def test_a_size_mismatch_is_reported_and_kept_for_retry(self):
        _RangeHandler.payload = b"abc" * 1000
        dest = self.root / "file.bin"
        with self.assertRaises(ai.AddonError) as caught:
            ai.download_file(self.url, dest, expected_sha256=SHA(_RangeHandler.payload), expected_size=9999)
        self.assertIn("大小", str(caught.exception))
        self.assertTrue(dest.with_name(dest.name + ".part").exists())
        self.assertFalse(dest.exists())

    def test_an_interrupted_download_resumes_from_the_part_file(self):
        _RangeHandler.payload = bytes(range(256)) * 400
        dest = self.root / "file.bin"
        dest.with_name(dest.name + ".part").write_bytes(_RangeHandler.payload[:50000])
        got = ai.download_file(self.url, dest, expected_sha256=SHA(_RangeHandler.payload), expected_size=len(_RangeHandler.payload))
        self.assertEqual(got, len(_RangeHandler.payload) - 50000, "只下缺的那一段")
        self.assertEqual(dest.read_bytes(), _RangeHandler.payload)

    def test_a_part_file_that_is_already_complete_is_verified_without_downloading(self):
        _RangeHandler.payload = b"xyz" * 2000
        dest = self.root / "file.bin"
        dest.with_name(dest.name + ".part").write_bytes(_RangeHandler.payload)
        got = ai.download_file(self.url, dest, expected_sha256=SHA(_RangeHandler.payload), expected_size=len(_RangeHandler.payload))
        self.assertEqual(got, 0)
        self.assertEqual(dest.read_bytes(), _RangeHandler.payload)

    def test_a_finished_file_with_the_right_checksum_is_reused(self):
        _RangeHandler.payload = b"q" * 777
        dest = self.root / "file.bin"
        dest.write_bytes(_RangeHandler.payload)
        with patch.object(ai.urllib.request, "urlopen", side_effect=AssertionError("should not fetch")):
            self.assertEqual(ai.download_file(self.url, dest, expected_sha256=SHA(_RangeHandler.payload)), 0)

    def test_cancelling_stops_mid_download_and_keeps_what_was_fetched(self):
        _RangeHandler.payload = b"z" * (2 << 20)
        cancel = threading.Event()
        dest = self.root / "file.bin"
        calls = []

        def progress(done, total):
            calls.append(done)
            if done >= 256 * 1024:
                cancel.set()

        with self.assertRaises(ai.AddonCancelled):
            ai.download_file(self.url, dest, progress=progress, cancel=cancel)
        part = dest.with_name(dest.name + ".part")
        self.assertTrue(part.exists())
        self.assertGreater(part.stat().st_size, 0)
        self.assertLess(part.stat().st_size, len(_RangeHandler.payload))
        self.assertFalse(dest.exists())

    def test_download_names_come_from_the_address_and_refuse_paths(self):
        self.assertEqual(ai._filename_of("https://example.invalid/a/b/c/wheel-1.0-py3-none-any.whl?x=1"), "wheel-1.0-py3-none-any.whl")
        self.assertEqual(ai._filename_of("https://example.invalid/a/%E4%B8%AD.whl"), "中.whl")
        for bad in ("https://example.invalid/", "https://example.invalid/a/", "https://example.invalid/.."):
            with self.subTest(url=bad), self.assertRaises(ai.AddonError):
                ai._filename_of(bad)


class RunPipTests(unittest.TestCase):
    """真跑一次 pip（只问版本，不联网）：带额外目录的那段启动代码是能在当前解释器上跑起来的。"""

    def test_pip_runs_with_and_without_an_extra_site_packages_directory(self):
        cancel = threading.Event()
        with TemporaryDirectory() as folder:
            plain, extra = [], []
            self.assertEqual(ai._run_pip(["--version"], cancel, plain), 0)
            self.assertEqual(ai._run_pip(["--version"], cancel, extra, [folder, folder + "-missing"]), 0)
        self.assertRegex(plain[-1], r"^pip \d+")
        self.assertRegex(extra[-1], r"^pip \d+")

    def test_cancelling_ends_pip(self):
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(ai.AddonCancelled):
            ai._run_pip(["--version"], cancel, [])


class InstallerTemplateTests(unittest.TestCase):
    """安装器的勾选页靠三样东西对得上：发布配置指向模板、模板只比默认的多了标着 HPM 的几段、文字文件带 BOM。"""

    TAURI = ROOT / "desktop" / "src-tauri"

    def test_release_config_points_at_the_template_next_to_it(self):
        config = json.loads((self.TAURI / "tauri.release.conf.json").read_text(encoding="utf-8-sig"))
        nsis = config["bundle"]["windows"]["nsis"]
        self.assertEqual(nsis["template"], "installer.nsi")
        self.assertTrue((self.TAURI / nsis["template"]).is_file())
        self.assertEqual(nsis["languages"], ["SimpChinese", "English"])

    def test_the_bundled_folders_are_named_as_folders(self):
        # tauri-cli 2.13.0 平铺通配符写法（"staging/app/**/*": "app/"）：所有文件直接落在 app\ 下、同名的互相覆盖。
        # 12-13 第一次装真安装包时 app\ 只剩 141 个文件，桌面壳起不了后端；键写成目录才保留结构
        config = json.loads((self.TAURI / "tauri.release.conf.json").read_text(encoding="utf-8-sig"))
        self.assertEqual(config["bundle"]["resources"], {"staging/app": "app/", "staging/runtime": "runtime/"})

    def test_the_chinese_strings_file_keeps_its_byte_order_mark(self):
        data = (self.TAURI / "hpm-addons.nsh").read_bytes()
        self.assertTrue(data.startswith(b"\xef\xbb\xbf"), "makensis 靠 BOM 认 UTF-8，丢了安装器里就是乱码")
        text = data.decode("utf-8-sig").replace("\r\n", "\n")
        for language in ("LANG_SIMPCHINESE", "LANG_ENGLISH"):
            for name in ("HpmAddonTitle", "HpmAddonSubtitle", "HpmAddonIntro", "HpmAddonPytorch", "HpmAddonEmbedding",
                         "HpmDeleteDataBox", "HpmDeleteDataNote"):
                self.assertIn(f"LangString {name} ${{{language}}} ", text)
        for function in ("HpmAddonPageCreate", "HpmAddonPageLeave",
                         "HpmAddonPytorchClicked", "HpmAddonEmbeddingClicked"):
            self.assertIn(f"Function {function}\n", text)
        # 卸载确认页先照 Tauri 的原样建，再把“删除应用程序数据”的文字换掉
        confirm = text[text.index("Function un.HpmConfirmShow"):]
        self.assertIn("Call un.ConfirmShow\n", confirm)
        self.assertIn("SendMessage $DeleteAppDataCheckbox ${WM_SETTEXT} 0", confirm)
        # 说明要点明数据目录的新位置（安装目录下的 data）和旧版本用的位置
        for language in ("LANG_SIMPCHINESE", "LANG_ENGLISH"):
            note = re.search(r"LangString HpmDeleteDataNote \$\{" + language + r'\} "(.*)"', text).group(1)
            self.assertIn("HPM_Data", note)
            self.assertIn("data", note)
            self.assertIn("AppData\\Local\\HPM_Opt", note)
            self.assertIn("微信" if language == "LANG_SIMPCHINESE" else "WeChat", note)

    @unittest.skipUnless(all(Path(p).is_file() for p in UNINSTALL_NOTE_FONTS), "量宽度要用的系统字体不在这台机器上")
    def test_the_uninstall_note_fits_the_two_lines_of_the_confirm_page(self):
        # 说明栏只有两行的高度（400 × 46），第三行会被裁掉。0.7.0 的英文说明就是三行
        text = (self.TAURI / "hpm-addons.nsh").read_bytes().decode("utf-8-sig")
        for language, font in zip(("LANG_SIMPCHINESE", "LANG_ENGLISH"), UNINSTALL_NOTE_FONTS):
            note = re.search(r"LangString HpmDeleteDataNote \$\{" + language + r'\} "(.*)"', text).group(1)
            self.assertEqual(_uninstall_note_lines(note, font), 2, note)

    def test_the_template_is_the_default_one_plus_the_marked_blocks_and_stays_ascii(self):
        data = (self.TAURI / "installer.nsi").read_bytes()
        self.assertTrue(all(byte < 128 for byte in data), "模板里不放中文：中文都在 hpm-addons.nsh 里")
        text = data.decode("ascii")
        for marker, count in (
            ("Page custom HpmAddonPageCreate HpmAddonPageLeave", 1),
            ('!include "${TAURIDIR}\\hpm-addons.nsh"', 1),
            ('FileOpen $0 "$INSTDIR\\addon_selection.json" w', 1),
            ('Delete "$INSTDIR\\addon_selection.json"', 1),
            ('!insertmacro HpmRejectLink "$INSTDIR\\addon_selection.json"', 1),
            ('IfFileExists "$INSTDIR\\addon_selection.json" invalid', 1),
            ("${If} $HpmAddonPageShown = 1", 1),
            ("Call HpmBeginUpgrade", 1),
            ("Call HpmCommitUpgrade", 1),
            ("Function HpmValidateTarget", 1),
            ("Call HpmValidateTarget", 1),
            ("MUI_PAGE_CUSTOMFUNCTION_LEAVE HpmValidateTarget", 1),
            ("Function un.HpmRemoveTree", 1),
            ("MUI_PAGE_CUSTOMFUNCTION_SHOW un.HpmConfirmShow", 1),
        ):
            self.assertEqual(text.count(marker), count, marker)
        # 卸载逐级检查目录联接，不能跟随联接删除外部文件，也不能只删清单漏掉运行时缓存。
        self.assertNotRegex(text, r"(?i)rmdir\s+/r")
        walk = text[text.index("Function un.HpmRemoveTree"):text.index("Function .onInit")]
        self.assertLess(walk.index("0x400"), walk.index("FindFirst"))
        self.assertIn("Call un.HpmRemoveTree", walk)
        for tree in (r"$INSTDIR\app", r"$INSTDIR\runtime", r"$INSTDIR\HPM_Data", r"$INSTDIR\data", r"$LOCALAPPDATA\HPM_Opt"):
            self.assertRegex(text, rf'Push "{re.escape(tree)}"\s+Call un\.HpmRemoveTree')
        app = text.index('Push "$INSTDIR\\app"')
        self.assertLess(text.index("Section Uninstall"), app)
        self.assertLess(app, text.index('Delete "$INSTDIR\\addon_selection.json"'))
        # 数据目录只在卸载确认页勾了“删除应用程序数据”才删，升级时勾了也不删：安装目录下的 data
        # 和 0.7.0 及更早版本用的 %LOCALAPPDATA%\HPM_Opt 都删；没勾时 data 留着，安装目录也跟着留下
        tick = text.index("${If} $DeleteAppDataCheckboxState = 1")
        old_data_dir = text.index('Push "$LOCALAPPDATA\\HPM_Opt"')
        data_dir = text.index('Push "$INSTDIR\\data"')
        self.assertIn(r'!insertmacro HpmRejectLink "$INSTDIR\HPM_Data"', text)
        self.assertIn(r'Push "$INSTDIR\HPM_Data"', text[tick:old_data_dir])
        self.assertLess(tick, old_data_dir)
        self.assertLess(old_data_dir, data_dir)
        self.assertLess(data_dir, text.index("${EndIf}", data_dir))
        self.assertIn("${AndIf} $UpdateMode <> 1", text[tick:old_data_dir])
        # 上面那次 RMDir 是非递归的：data 还在时安装目录删不掉，要等数据删掉以后再删一次
        remove_install_dir = [m.start() for m in re.finditer(r'RMDir "\$INSTDIR"\r?\n', text)]
        self.assertEqual(len(remove_install_dir), 2)
        self.assertLess(remove_install_dir[0], tick)
        self.assertLess(data_dir, remove_install_dir[1])
        self.assertLess(remove_install_dir[1], text.index("${EndIf}", data_dir))
        # 覆盖安装直接保留原选择文件，不能先调用老版本卸载器再根据两个开关重建。
        self.assertNotIn("PageLeaveReinstall", text)
        self.assertIn(r'${AndIfNot} ${FileExists} "$INSTDIR\addon_selection.json"', text)
        # 这一页夹在选安装目录之后、开始菜单之前
        directory, page, start_menu = (
            text.index(part) for part in
            ("!insertmacro MUI_PAGE_DIRECTORY", "Page custom HpmAddonPageCreate", "!insertmacro MUI_PAGE_STARTMENU"))
        self.assertLess(directory, page)
        self.assertLess(page, start_menu)

    def test_the_packaging_script_pins_the_cli_version_and_ships_the_requirement_lists(self):
        script = (ROOT / "desktop" / "build_release.ps1").read_text(encoding="utf-8-sig")
        pinned = re.search(r"@tauri-apps/cli@(\d+\.\d+\.\d+) build", script)
        self.assertIsNotNone(pinned, "命令行版本要钉死：模板是按这个版本的默认模板改的")
        self.assertIn(f"tauri-cli {pinned.group(1)}", (self.TAURI / "installer.nsi").read_text(encoding="ascii"))
        for name in ("requirements-addons-nn.txt", "requirements-addons-rag.txt"):
            self.assertIn(f'"{name}"', script)
            self.assertEqual(sum(spec["requirements"] == name for spec in ai.ADDON_SPECS.values()), 1)
        # 知识库内容来自提交中的快照，缺失时停止构建。
        self.assertIn('Join-Path $StagingAppDir "knowledge\\kb_data"', script)
        self.assertIn("Missing the knowledge base", script)


class InstallerTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory()))
        self.addons = self.root / "addons"
        self.addons.mkdir()
        self.downloads = self.root / "downloads"
        self.downloads.mkdir()
        reqs = self.root / "reqs"
        reqs.mkdir()
        for spec in ai.ADDON_SPECS.values():
            (reqs / spec["requirements"]).write_text("# fixture\n", encoding="utf-8")
        stack.enter_context(patch.object(ai, "EMBEDDING_MODEL_FILES",
            {"model.safetensors": (128, SHA(bytes(128))), "config.json": (16, SHA(bytes(16)))}))
        self.installer = ai.AddonInstaller(addons_dir=lambda: self.addons, requirements_dir=reqs)
        self.plans = {
            "pytorch": [plan_item("torch", "2.11.0", TORCH_URL)],
            "embedding": [
                plan_item("chromadb", "1.5.9", CHROMA_URL, requires=["torch>=1.11.0"]),
                plan_item("sentence-transformers", "6.3.0", CHROMA_URL),
            ],
        }
        self.plan_errors = {}
        self.visible = {}
        self.resolve_calls = []
        self.install_calls = []
        self.downloaded = []
        self.fail_model = False
        self.mounted = []
        stack.enter_context(patch.object(ai, "resolve_plan", side_effect=self.fake_resolve))
        stack.enter_context(patch.object(ai, "_visible_distributions", side_effect=lambda extra: dict(self.visible)))
        stack.enter_context(patch.object(ai, "install_wheels", side_effect=self.fake_install))
        stack.enter_context(patch.object(ai, "download_file", side_effect=self.fake_download))
        stack.enter_context(patch.object(ai, "mount_addon_paths", side_effect=lambda: self.mounted.append(True)))
        stack.enter_context(patch.object(ai, "usable_in_environment", return_value=False))
        stack.enter_context(patch.object(ai, "RETRY_WAITS", (0, 0)))
        self.drop_times = {}

    def fake_resolve(self, requirements, work, cancel, log, index_url="", extra_path=()):
        name = {spec["requirements"]: key for key, spec in ai.ADDON_SPECS.items()}[Path(requirements).name]
        self.resolve_calls.append((name, index_url, [str(p) for p in extra_path]))
        if index_url in self.plan_errors.get(name, []):
            log.append(f"pip said no on {index_url or 'default'}")
            raise ai.AddonError("pip 退出码 1；最后一行输出：pip said no")
        return [json.loads(json.dumps(item)) for item in self.plans.get(name, [])]

    def fake_install(self, wheel_dir, site, items, cancel, log):
        self.install_calls.append((Path(wheel_dir), Path(site), [item["metadata"]["name"] for item in items]))
        for item in items:
            top = item["metadata"]["name"].replace("-", "_")
            (Path(site) / top).mkdir(parents=True, exist_ok=True)
            (Path(site) / top / "__init__.py").write_text("", encoding="utf-8")

    def fake_download(self, url, dest, **kwargs):
        size = kwargs.get("expected_size") or 2048
        record = (url, Path(dest), kwargs.get("expected_sha256", ""), size)
        if "/resolve/" in url and self.fail_model:
            self.downloaded.append(record)
            raise OSError("connection reset")
        dest = Path(dest)
        left = self.drop_times.setdefault(record[0], 0)
        if left:
            self.drop_times[record[0]] = left - 1
            self.downloaded.append(record)
            raise ConnectionResetError("connection reset")
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("wb") as fh:
            fh.truncate(size)  # 稀疏文件：大小对得上，又不真的占磁盘
        self.downloaded.append(record)
        return 0

    def install(self, names):
        return self.installer.start(names, wait=True)

    def test_pytorch_is_downloaded_installed_and_mounted(self):
        job = self.install(["pytorch"])
        self.assertEqual((job["stage"], job["finished"], job["running"]), ("done", ["pytorch"], False))
        self.assertTrue(ai.is_installed(self.addons, "pytorch"))
        marker = json.loads((self.addons / "pytorch" / ai.MARKER_NAME).read_text(encoding="utf-8"))
        self.assertEqual((marker["addon"], marker["app_version"]), ("pytorch", pc.get_app_version()))
        self.assertEqual(self.downloaded[0][0], TORCH_URL)
        self.assertEqual(self.downloaded[0][2], SHA(b"torch"), "按清单里的 sha256 校验")
        self.assertEqual(self.install_calls[0][2], ["torch"])
        self.assertEqual(self.mounted, [True])
        self.assertFalse((self.addons / "pytorch" / "site-packages.new").exists())
        self.assertFalse((self.addons / ai.WORK_DIR_NAME).exists(), "临时目录装完就收掉")

    def test_the_knowledge_base_brings_pytorch_along_and_its_model_files(self):
        job = self.install(["embedding"])
        self.assertEqual(job["requested"], ["pytorch", "embedding"])
        self.assertEqual(job["finished"], ["pytorch", "embedding"])
        self.assertTrue(ai.is_installed(self.addons, "pytorch"))
        self.assertTrue(ai.is_installed(self.addons, "embedding"))
        # 解析知识库那组时，已经装好的 PyTorch 组件算进当前环境，torch 不会再装一遍
        self.assertEqual(self.resolve_calls[1][0], "embedding")
        self.assertEqual(self.resolve_calls[1][2], [str(self.addons / "pytorch" / ai.SITE_PACKAGES)])
        model_urls = [url for url, _dest, _sha, _size in self.downloaded if "/resolve/" in url]
        self.assertEqual(len(model_urls), len(ai.EMBEDDING_MODEL_FILES))
        self.assertTrue(all(url.startswith(ai.MODEL_SOURCES[0]) for url in model_urls), "先用第一个地址")
        self.assertTrue((self.addons / "embedding" / ai.MODEL_DIR_NAME / "model.safetensors").is_file())

    def test_model_only_repair_checks_bytes_keeps_good_files_and_does_not_resolve_wheels(self):
        self.assertEqual(self.install(["embedding"])["stage"],"done")
        model = self.addons / "embedding" / ai.MODEL_DIR_NAME
        config = model / "config.json"
        config.write_bytes(b"x"*16)
        self.assertFalse(ai.is_installed(self.addons,"embedding"))
        self.resolve_calls.clear()
        self.downloaded.clear()
        with patch.object(ai, "usable_in_environment", return_value=True), \
                patch.object(pc, "get_rag_model_dir", return_value=model):
            self.assertFalse(ai._available(self.addons, "embedding"))
            self.assertEqual(self.install(["embedding"])["stage"],"done")
        self.assertEqual(self.resolve_calls, [])
        self.assertEqual([dest for _,dest,_,_ in self.downloaded], [config])
        self.assertTrue(ai.is_installed(self.addons,"embedding"))

    def test_interrupted_site_swap_recovers_the_old_directory(self):
        base = self.addons / "pytorch"
        old = base / "site-packages.old"
        old.mkdir(parents=True)
        (old / "original").write_bytes(b"intact")
        pc._recover_interrupted_addons(self.addons)
        site = base / ai.SITE_PACKAGES
        self.assertEqual((site/"original").read_bytes(), b"intact")
        with patch.object(self.installer, "_publish_marker", side_effect=ai.AddonError("marker write failed")):
            self.assertEqual(self.install(["pytorch"])["stage"],"error")
        self.assertEqual((site/"original").read_bytes(), b"intact")

    def test_a_download_that_drops_once_is_resumed_and_the_install_goes_on(self):
        self.drop_times[TORCH_URL] = 1
        job = self.install(["pytorch"])
        self.assertEqual((job["stage"], job["finished"]), ("done", ["pytorch"]), job["error"])
        self.assertEqual(len(self.downloaded), 2, "断了的那一个接着下，别的不重下")
        self.assertTrue(ai.is_installed(self.addons, "pytorch"))

    def test_a_download_that_keeps_dropping_ends_with_the_reason(self):
        self.drop_times[TORCH_URL] = 99
        job = self.install(["pytorch"])
        self.assertEqual(job["stage"], "error")
        self.assertEqual(len(self.downloaded), ai.DOWNLOAD_ATTEMPTS)
        self.assertIn("torch 2.11.0 没下下来（试了 3 次）：connection reset", job["error"])
        self.assertEqual(job["finished"], [])
        self.assertFalse(ai.is_installed(self.addons, "pytorch"))

    def test_leftover_downloads_are_cleared_once_both_addons_are_installed(self):
        stale = self.addons / ai.DOWNLOADS_DIR_NAME / "old_version.whl.part"
        stale.parent.mkdir(parents=True)
        stale.write_bytes(b"stale")
        self.install(["pytorch"])
        self.assertTrue(stale.exists(), "还有一组没装时留着，下一组可能要接着下")
        job = self.install(["embedding"])
        self.assertEqual(job["finished"], ["pytorch", "embedding"], job["error"])
        self.assertFalse(stale.parent.exists(), "两组都有了，下载目录整个收掉")

    def test_an_installed_addon_is_skipped_on_the_next_run(self):
        self.install(["pytorch"])
        self.downloaded.clear()
        job = self.install(["pytorch"])
        self.assertEqual(job["stage"], "done")
        self.assertEqual(self.downloaded, [])
        self.assertEqual(job["finished"], ["pytorch"])
        self.assertFalse((self.addons / ai.WORK_DIR_NAME).exists(), "没什么要装时不留临时目录")

    def test_the_mirror_is_tried_when_the_default_index_fails(self):
        self.plan_errors["pytorch"] = [""]
        job = self.install(["pytorch"])
        self.assertEqual(job["stage"], "done")
        self.assertEqual([call[1] for call in self.resolve_calls], ["", ai.PIP_MIRROR_INDEX])
        self.assertEqual(job["source"], "国内镜像")

    def test_both_indexes_failing_ends_with_the_reasons(self):
        self.plan_errors["pytorch"] = ["", ai.PIP_MIRROR_INDEX]
        job = self.install(["pytorch"])
        self.assertEqual(job["stage"], "error")
        self.assertIn("默认的源：pip 退出码 1", job["error"])
        self.assertIn("国内镜像：pip 退出码 1", job["error"])
        self.assertFalse(ai.is_installed(self.addons, "pytorch"))

    def test_a_package_the_environment_cannot_satisfy_stops_with_a_clear_reason(self):
        self.plan_errors["pytorch"] = [""]
        self.plans["pytorch"] = [plan_item("numpy", "2.2.6", TORCH_URL, requires=["torch>2"])]
        self.visible["numpy"] = ("1.26.4", "runtime")
        job = self.install(["pytorch"])
        self.assertEqual(job["stage"], "error")
        self.assertIn("numpy 1.26.4", job["error"])
        self.assertEqual(self.downloaded, [], "冲突时不去下载")
        self.assertEqual(self.resolve_calls[-1][1], ai.PIP_MIRROR_INDEX, "默认的源失败后才换镜像")

    def test_when_the_environment_already_has_everything_nothing_is_installed(self):
        self.plans["pytorch"] = [plan_item("torch", "2.11.0", TORCH_URL)]
        self.visible["torch"] = ("2.11.0", "runtime")
        job = self.install(["pytorch"])
        self.assertEqual(job["stage"], "error")
        self.assertIn("不需要另装", job["error"])
        self.assertFalse(ai.is_installed(self.addons, "pytorch"))

    def test_a_failing_model_download_tries_every_address_and_reports(self):
        self.fail_model = True
        job = self.install(["embedding"])
        self.assertEqual(job["stage"], "error")
        self.assertIn("没下下来", job["error"])
        model_urls = [url for url, _dest, _sha, _size in self.downloaded if "/resolve/" in url]
        sources_tried = {source for source in ai.MODEL_SOURCES if any(url.startswith(source + "/") for url in model_urls)}
        self.assertEqual(sources_tried, set(ai.MODEL_SOURCES))
        self.assertEqual(job["finished"], ["pytorch"], "PyTorch 那一组已经装好了")
        self.assertFalse(ai.is_installed(self.addons, "embedding"))
        self.assertEqual(self.mounted, [True], "PyTorch 那一组装好时就已经挂上了")

    def test_an_empty_request_or_a_second_concurrent_one_is_refused(self):
        with self.assertRaises(ValueError):
            self.installer.start([])
        self.plans["pytorch"] = [plan_item("torch", "2.11.0", TORCH_URL)]
        gate = threading.Event()

        def slow_install(wheel_dir, site, items, cancel, log):
            gate.wait(5)
            (Path(site) / "torch").mkdir(parents=True, exist_ok=True)
            (Path(site) / "torch" / "__init__.py").write_text("", encoding="utf-8")

        with patch.object(ai, "install_wheels", side_effect=slow_install):
            self.installer.start(["pytorch"])
            try:
                with self.assertRaises(RuntimeError):
                    self.installer.start(["pytorch"])
                self.assertTrue(self.installer.snapshot()["running"])
                gate.set()
                self.installer._thread.join(5)
            finally:
                gate.set()
        job = self.installer.snapshot()
        self.assertEqual((job["stage"], job["running"]), ("done", False), job["error"])

    def test_cancelling_before_the_end_leaves_no_marker(self):
        self.plans["pytorch"] = [plan_item("torch", "2.11.0", TORCH_URL)]
        cancel = threading.Event()
        seen = []

        def cancel_during_install(*args, **kwargs):
            seen.append(self.installer.snapshot()["running"])
            cancel.set()
            raise ai.AddonCancelled()

        with patch.object(ai, "install_wheels", side_effect=cancel_during_install):
            job = self.installer.start(["pytorch", "embedding"], wait=False)
            self.installer._thread.join(5)
            job = self.installer.snapshot()
        self.assertEqual((job["stage"], job["running"], job["finished"]), ("cancelled", False, []))
        self.assertTrue(seen[0], "取消的时候任务还在跑")
        self.assertFalse((self.addons / "pytorch" / ai.MARKER_NAME).exists())
        self.assertEqual(self.mounted, [])


class AddonApiTests(unittest.TestCase):
    """第一次启动的下载页和设置页用的四个接口。"""

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory()))
        stack.enter_context(patch.dict(os.environ, {
            "HPM_DESKTOP_MODE": "1",
            "HPM_DATA_DIR": str(self.root),
            "HPM_SETTINGS_FILE": str(self.root / "settings.json"),
            "HPM_BOOTSTRAP_FILE": str(self.root / "bootstrap.json"),
            "HPM_LLM_CONFIG": str(self.root / "no-advisor.json"),
            "DB_PATH": str(self.root / "unused.db"),
            "HPM_ADDONS_DIR": str(self.root / "addons"),
            "HPM_ADDON_SELECTION_FILE": str(self.root / "sel.json"),
        }))
        self.http = stack.enter_context(patch("urllib.request.urlopen", side_effect=AssertionError("unexpected HTTP")))
        self.installer = ai.AddonInstaller(addons_dir=lambda: self.root / "addons", requirements_dir=self.root)
        self.get_installer = stack.enter_context(patch.object(ai, "get_installer", return_value=self.installer))
        stack.enter_context(patch.object(ai, "usable_in_environment", return_value=False))
        self.client = TestClient(main.app)
        stack.callback(self.client.close)
        self.headers = {"X-HPM-Token": self.client.get("/api/auth/session").json()["token"]}
        self.path = self.root / "sel.json"

    def get(self):
        response = self.client.get("/api/setup/addons")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def post(self, route, body, status=200, headers=None):
        response = self.client.post(f"/api/setup/addons/{route}", json=body, headers=self.headers if headers is None else headers)
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def test_status_lists_what_the_installer_ticked_and_what_is_pending(self):
        self.path.write_text(json.dumps({"embedding": True}), encoding="utf-8")
        data = self.get()
        self.assertEqual(data["pending"], ["pytorch", "embedding"])
        self.assertEqual(sorted(data["items"]), ["embedding", "pytorch"])
        self.assertTrue(data["items"]["embedding"]["selected"])
        self.assertFalse(data["items"]["embedding"]["installed"])
        self.assertEqual(data["addons_dir"], str(self.root / "addons"))
        self.assertEqual(data["job"]["stage"], "idle")

    def test_changing_anything_needs_the_session_token(self):
        for route, body in (("install", {"names": ["pytorch"]}), ("cancel", {}), ("dismiss", {"names": ["pytorch"]})):
            with self.subTest(route=route):
                response = self.client.post(f"/api/setup/addons/{route}", json=body)
                self.assertEqual(response.status_code, 403)
        self.assertFalse(self.installer.snapshot()["running"])
        self.http.assert_not_called()

    def test_cancelling_a_running_install_stops_it_and_leaves_no_half_installed_addon(self):
        (self.root / "requirements-addons-nn.txt").write_text("torch==2.11.0\n", encoding="utf-8")

        def resolve_until_cancelled(requirements, work, cancel, log, index_url="", extra_path=()):
            cancel.wait(10)
            raise ai.AddonCancelled()

        with patch.object(ai, "resolve_plan", side_effect=resolve_until_cancelled):
            self.assertTrue(self.post("install", {"names": ["pytorch"]})["job"]["running"])
            self.assertTrue(self.post("cancel", {})["job"]["running"])
            self.installer._thread.join(5)
        data = self.get()
        self.assertEqual((data["job"]["running"], data["job"]["stage"], data["job"]["finished"]), (False, "cancelled", []))
        self.assertIn("接着下", data["job"]["message"])
        self.assertFalse(ai.is_installed(self.root / "addons", "pytorch"))

    def test_installing_the_knowledge_base_also_installs_pytorch_and_reports_the_job(self):
        with patch.object(ai, "resolve_plan", side_effect=ai.AddonError("offline")):
            job = self.post("install", {"names": ["embedding"]})["job"]
            self.installer._thread.join(5)
        self.assertEqual(job["requested"], ["pytorch", "embedding"])
        data = self.get()
        self.assertEqual(data["job"]["running"], False)
        self.assertEqual(data["job"]["stage"], "error")
        self.assertIn("找不到依赖清单", data["job"]["error"])

    def test_unknown_names_are_rejected(self):
        self.post("install", {"names": ["cuda"]}, status=400)

    def test_dismissing_stops_the_first_launch_prompt(self):
        self.path.write_text(json.dumps({"pytorch": True}), encoding="utf-8")
        self.assertEqual(self.get()["pending"], ["pytorch"])
        data = self.post("dismiss", {"names": ["pytorch"]})
        self.assertEqual(data["pending"], [])
        self.assertTrue(data["items"]["pytorch"]["dismissed"])
        self.assertEqual(json.loads((self.root / "settings.json").read_text(encoding="utf-8"))["addons_dismissed"], {"pytorch": "pytorch"})


if __name__ == "__main__":
    unittest.main()
