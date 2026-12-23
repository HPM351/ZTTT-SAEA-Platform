"""NSIS upgrade invariants. Actual installs run on disposable Windows CI workers."""
import re
import unittest
from pathlib import Path


TAURI = Path(__file__).resolve().parents[1] / "desktop" / "src-tauri"
TEMPLATE = (TAURI / "installer.nsi").read_text("ascii")
ADDONS = (TAURI / "hpm-addons.nsh").read_text("utf-8-sig")
INSTALL = TEMPLATE.split("Section Install\n", 1)[1].split("SectionEnd", 1)[0]


def function(name, source=TEMPLATE):
    return source.split(f"Function {name}\n", 1)[1].split("FunctionEnd", 1)[0]


class FullUpgradeTests(unittest.TestCase):
    def test_no_legacy_uninstaller_or_forced_task_shutdown(self):
        self.assertNotIn(r'!include "pages\reinstall.nsh"', TEMPLATE)
        self.assertNotIn("PageLeaveReinstall", TEMPLATE)
        self.assertNotIn("CheckIfAppIsRunning", INSTALL)
        self.assertNotRegex(INSTALL, r"(?m)^\s*(?:Delete|RMDir|ExecWait)\s")
        self.assertLess(INSTALL.index("Call HpmRequireStopped"), INSTALL.index("Call HpmBeginUpgrade"))
        guard = function("HpmRequireStopped")
        self.assertIn(r"$INSTDIR\${MAINBINARYNAME}.exe", guard)
        self.assertIn(r"$INSTDIR\runtime\python.exe", guard)
        self.assertIn("RmGetList", guard)
        self.assertNotIn("RmShutdown", guard)
        self.assertIn("Abort", guard)

    def test_keep_registered_path_and_block_an_unfinished_update(self):
        init = function(".onInit")
        self.assertIn('ReadRegStr $PreviousInstallDir SHCTX "${MANUPRODUCTKEY}" ""', init)
        self.assertIn('ReadRegStr $PreviousInstallDir SHCTX "${UNINSTKEY}" "InstallLocation"', init)
        self.assertIn('StrCpy $PreviousInstallDir $PreviousInstallDir -1 1', init)
        self.assertIn("$(HpmDowngrade)", init)
        guard = function("HpmValidateTarget")
        self.assertIn('StrCmp "$PreviousInstallDir" "$INSTDIR" check_target', guard)
        self.assertIn(r'IfFileExists "$INSTDIR\.hpm-update-*" pending_patch', guard)
        for folder in (".hpm-program-backups", ".hpm-full-pending"):
            self.assertIn(f'!insertmacro HpmRejectLink "$INSTDIR\\{folder}"', guard)
        for key in re.findall(r"\$\((Hpm\w+)\)", TEMPLATE):
            for language in ("LANG_ENGLISH", "LANG_SIMPCHINESE"):
                self.assertIn(f"LangString {key} ${{{language}}}", ADDONS)

    def test_extract_before_swapping_and_back_up_only_program_files(self):
        begin = function("HpmBeginUpgrade")
        self.assertIn(r"$INSTDIR\.hpm-program-backups", begin)
        self.assertIn('CreateDirectoryW(w "$INSTDIR\\.hpm-full-pending"', begin)
        self.assertIn('StrCpy $INSTDIR "$HpmStage"', begin)
        order = [INSTALL.index(token) for token in (
            "Call HpmBeginUpgrade", "SetOutPath $INSTDIR", 'File "${MAINBINARYSRCPATH}"',
            "{{#each resources}}", "WriteUninstaller", "IfErrors incomplete",
            "Call HpmCommitUpgrade", 'WriteRegStr SHCTX "${MANUPRODUCTKEY}"')]
        self.assertEqual(order, sorted(order))
        commit = function("HpmCommitUpgrade")
        managed = ["${MAINBINARYNAME}.exe", "uninstall.exe", "app", "runtime"]
        self.assertEqual(re.findall(r'!insertmacro HpmKeepItem "([^"]+)"', commit), managed)
        self.assertEqual(re.findall(r'!insertmacro HpmRestoreItem "([^"]+)"', commit), managed[::-1])
        self.assertEqual(re.findall(r'Rename "\$HpmStage\\([^"]+)"', commit),
                         ["app", "runtime", "uninstall.exe", "${MAINBINARYNAME}.exe"])
        self.assertLess(commit.index("Call HpmRequireStopped"), commit.index("HpmKeepItem"))
        self.assertEqual(commit.count("IfErrors rollback"), len(managed))
        self.assertNotRegex(commit, r'(?i)\\(?:data|addons|addon_selection|settings|bootstrap)\b')

    def test_existing_selection_and_previous_program_survive_normal_install(self):
        page = function("HpmAddonPageCreate", ADDONS)
        self.assertIn(r'IfFileExists "$INSTDIR\addon_selection.json" skip_page', page)
        self.assertIn(r'IfFileExists "$INSTDIR\${MAINBINARYNAME}.exe" skip_page', page)
        removal = TEMPLATE.index('Push "$INSTDIR\\.hpm-program-backups"')
        conditional = TEMPLATE.index("${If} $DeleteAppDataCheckboxState = 1")
        self.assertIn("${AndIf} $UpdateMode <> 1", TEMPLATE[conditional:removal])
        self.assertLess(removal, TEMPLATE.index("${EndIf}", conditional))
        cleanup = function("un.HpmRemoveTree")
        self.assertIn(r'StrCpy $0 "\\?\$0"', cleanup)
        self.assertLess(cleanup.index("${NSIS_MAX_STRLEN}"), cleanup.index("DeleteFileW"))
        self.assertLess(cleanup.index("0x400"), cleanup.index("FindFirst"))
