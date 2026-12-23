; HPM-OPT Lab installer. This is the NSIS template shipped with tauri-cli 2.13.0
; (crates/tauri-bundler/src/bundle/windows/nsis/installer.nsi) plus the blocks marked "HPM":
; optional component selection, target checks and safe data retention on uninstall.
; When upgrading the Tauri CLI, start from its new default template and re-apply the HPM blocks.
; Keep this file ASCII: the Chinese strings live in hpm-addons.nsh (UTF-8 with BOM).
Target {{installer_target}}
Unicode {{unicode}}
ManifestDPIAware true
; Add in `dpiAwareness` `PerMonitorV2` to manifest for Windows 10 1607+ (note this should not affect lower versions since they should be able to ignore this and pick up `dpiAware` `true` set by `ManifestDPIAware true`)
; Currently undocumented on NSIS's website but is in the Docs folder of source tree, see
; https://github.com/kichik/nsis/blob/5fc0b87b819a9eec006df4967d08e522ddd651c9/Docs/src/attributes.but#L286-L300
; https://github.com/tauri-apps/tauri/pull/10106
ManifestDPIAwareness PerMonitorV2

!if "{{compression}}" == "none"
  SetCompress off
!else
  ; Set the compression algorithm. We default to LZMA.
  SetCompressor /SOLID "{{compression}}"
!endif

; Keep above !include to stay ahead of any plugin command
; see https://github.com/tauri-apps/tauri/pull/15422#discussion_r3289239624
{{#if signed_plugins_path}}
!addplugindir "{{signed_plugins_path}}"
{{else}}
{{#each additional_plugins_paths}}
!addplugindir "{{this}}"
{{/each}}
{{/if}}

!include MUI2.nsh
!include FileFunc.nsh
!include x64.nsh
!include WordFunc.nsh
!include "FileAssociation.nsh"
!include "Win\COM.nsh"
!include "Win\Propkey.nsh"
!include "Win\RestartManager.nsh"

; The tauri directory, i.e. the one holding `tauri.conf.json`. Defined here
; rather than with the other defines below because the installer hooks are
; included on the next line and a hook can only use what is already defined,
; and pointing at a file kept next to the config is what a hook needs it for:
;   !define MUI_UNICON "${TAURIDIR}\nsis\uninstall.ico"
{{#if tauri_dir}}
!define TAURIDIR "{{tauri_dir}}"
{{/if}}

{{#if installer_hooks}}
!include "{{installer_hooks}}"
{{/if}}

!define MANUFACTURER "{{manufacturer}}"
!define PRODUCTNAME "{{product_name}}"
!define VERSION "{{version}}"
!define VERSIONWITHBUILD "{{version_with_build}}"
!define HOMEPAGE "{{homepage}}"
!define INSTALLMODE "{{install_mode}}"
!define LICENSE "{{license}}"
!define INSTALLERICON "{{installer_icon}}"
!define SIDEBARIMAGE "{{sidebar_image}}"
!define HEADERIMAGE "{{header_image}}"
!define UNINSTALLERICON "{{uninstaller_icon}}"
!define UNINSTALLERHEADERIMAGE "{{uninstaller_header_image}}"
!define MAINBINARYNAME "{{main_binary_name}}"
!define MAINBINARYSRCPATH "{{main_binary_path}}"
!define BUNDLEID "{{bundle_id}}"
!define COPYRIGHT "{{copyright}}"
!define OUTFILE "{{out_file}}"
!define ARCH "{{arch}}"
!define ALLOWDOWNGRADES "{{allow_downgrades}}"
!define DISPLAYLANGUAGESELECTOR "{{display_language_selector}}"
!define INSTALLWEBVIEW2MODE "{{install_webview2_mode}}"
!define WEBVIEW2INSTALLERARGS "{{webview2_installer_args}}"
!define WEBVIEW2BOOTSTRAPPERPATH "{{webview2_bootstrapper_path}}"
!define WEBVIEW2INSTALLERPATH "{{webview2_installer_path}}"
!define MINIMUMWEBVIEW2VERSION "{{minimum_webview2_version}}"
!define WINDOWSUNINSTKEY "Software\Microsoft\Windows\CurrentVersion\Uninstall"
!define UNINSTKEY "${WINDOWSUNINSTKEY}\${PRODUCTNAME}"
!define MANUKEY "Software\${MANUFACTURER}"
!define MANUPRODUCTKEY "${MANUKEY}\${PRODUCTNAME}"
!define UNINSTALLERSIGNCOMMAND "{{uninstaller_sign_cmd}}"
!define ESTIMATEDSIZE "{{estimated_size}}"
!define STARTMENUFOLDER "{{start_menu_folder}}"

# additional plugins
;
; Keep above the includes below, they use plugin commands
!addplugindir "${ADDITIONALPLUGINSPATH}"

; Command line flags, set to 1 when the flag was passed to the installer
Var PassiveMode    ; /P
Var UpdateMode     ; /UPDATE
Var NoShortcutMode ; /NS

; Start menu folder picked in the start menu page,
; also used by the uninstaller to find the shortcut to delete
Var AppStartMenuFolder

; Uninstall registry key of a previous WiX installation,
; empty when we are not migrating away from WiX
Var WixUninstallKey

; Install directory of a previous installation, read from the registry
Var PreviousInstallDir

; Main binary name of a previous installation, read from the registry.
; We used to use the product name as main binary name,
; so this is not necessarily `${MAINBINARYNAME}.exe`
Var OldMainBinaryName

; Install directory passed with `/D=`, empty if there is none.
; Kept because `MULTIUSER_INIT` overwrites $INSTDIR when install mode is `both`
Var CmdLineInstallDir

; Version of a previous installation, empty if there is none
Var ExistingVersion

; How ${VERSION} compares to the version of a previous installation,
; 0 if equal, 1 if we are upgrading and -1 if we are downgrading
Var VersionCompareResult

; Macros and variables only, with no instructions and no dependency on installer
; state, so that they stay safe to include from anywhere in a template
!include "console.nsh"
!include "context.nsh"
!include "dpi.nsh"
!include "process.nsh"
!include "shell.nsh"

; Functions built on top of the macros above
!include "shortcuts.nsh"

Name "${PRODUCTNAME}"
BrandingText "${COPYRIGHT}"
OutFile "${OUTFILE}"

; We don't actually use this value as default install path,
; it's just for nsis to append the product name folder in the directory selector
; https://nsis.sourceforge.io/Reference/InstallDir
!define PLACEHOLDER_INSTALL_DIR "placeholder\${PRODUCTNAME}"
InstallDir "${PLACEHOLDER_INSTALL_DIR}"

VIProductVersion "${VERSIONWITHBUILD}"
VIAddVersionKey "ProductName" "${PRODUCTNAME}"
VIAddVersionKey "FileDescription" "${PRODUCTNAME}"
VIAddVersionKey "LegalCopyright" "${COPYRIGHT}"
VIAddVersionKey "FileVersion" "${VERSION}"
VIAddVersionKey "ProductVersion" "${VERSION}"

; Uninstaller signing command
!if "${UNINSTALLERSIGNCOMMAND}" != ""
  !uninstfinalize '${UNINSTALLERSIGNCOMMAND}'
!endif

; Handle install mode, `perUser`, `perMachine` or `both`
!if "${INSTALLMODE}" == "perMachine"
  RequestExecutionLevel admin
!endif

!if "${INSTALLMODE}" == "currentUser"
  RequestExecutionLevel user
!endif

!if "${INSTALLMODE}" == "both"
  !define MULTIUSER_MUI
  !define MULTIUSER_INSTALLMODE_INSTDIR "${PRODUCTNAME}"
  !define MULTIUSER_INSTALLMODE_COMMANDLINE
  !if "${ARCH}" == "x64"
    !define MULTIUSER_USE_PROGRAMFILES64
  !else if "${ARCH}" == "arm64"
    !define MULTIUSER_USE_PROGRAMFILES64
  !endif
  !define MULTIUSER_INSTALLMODE_DEFAULT_REGISTRY_KEY "${UNINSTKEY}"
  !define MULTIUSER_INSTALLMODE_DEFAULT_REGISTRY_VALUENAME "CurrentUser"
  !define MULTIUSER_INSTALLMODEPAGE_SHOWUSERNAME
  !define MULTIUSER_INSTALLMODE_FUNCTION SetMultiUserInstallLocation
  !define MULTIUSER_EXECUTIONLEVEL Highest
  !include MultiUser.nsh
!endif

; Installer icon, unless an installer hook already defined one
!if "${INSTALLERICON}" != ""
  !ifndef MUI_ICON
    !define MUI_ICON "${INSTALLERICON}"
  !endif
!endif

; Installer sidebar image
!if "${SIDEBARIMAGE}" != ""
  !define MUI_WELCOMEFINISHPAGE_BITMAP "${SIDEBARIMAGE}"
!endif

; Enable header images for installer and uninstaller pages when either image is configured.
!if "${HEADERIMAGE}" != ""
  !define MUI_HEADERIMAGE
!else if "${UNINSTALLERHEADERIMAGE}" != ""
  !define MUI_HEADERIMAGE
!endif

; Installer header image
!if "${HEADERIMAGE}" != ""
  !define MUI_HEADERIMAGE_BITMAP "${HEADERIMAGE}"
!endif

; Uninstaller header image
!if "${UNINSTALLERHEADERIMAGE}" != ""
  !define MUI_HEADERIMAGE_UNBITMAP "${UNINSTALLERHEADERIMAGE}"
!endif

; Uninstaller icon, unless an installer hook already defined one
!if "${UNINSTALLERICON}" != ""
  !ifndef MUI_UNICON
    !define MUI_UNICON "${UNINSTALLERICON}"
  !endif
!endif

; Define registry key to store installer language
!define MUI_LANGDLL_REGISTRY_ROOT "HKCU"
!define MUI_LANGDLL_REGISTRY_KEY "${MANUPRODUCTKEY}"
!define MUI_LANGDLL_REGISTRY_VALUENAME "Installer Language"

; Installer pages, must be ordered as they appear
; 1. Welcome Page
!define MUI_PAGE_CUSTOMFUNCTION_PRE SkipIfPassive
!insertmacro MUI_PAGE_WELCOME

; 2. License Page (if defined)
!if "${LICENSE}" != ""
  !define MUI_PAGE_CUSTOMFUNCTION_PRE SkipIfPassive
  !insertmacro MUI_PAGE_LICENSE "${LICENSE}"
!endif

; 3. Install mode (if it is set to `both`)
!if "${INSTALLMODE}" == "both"
  !define MUI_PAGE_CUSTOMFUNCTION_PRE SkipIfPassive
  !insertmacro MULTIUSER_PAGE_INSTALLMODE
!endif

; 4. HPM: always upgrade in place. Tauri's maintenance page defaults to
; launching the previous uninstaller BEFORE the target is confirmed. That
; can remove settings and components even if setup is cancelled afterwards.
; Uninstall remains available in Windows Settings.
Var ExistingVersionKind ; used by the stock Tauri translation files

; 5. Choose install directory page
!define MUI_PAGE_CUSTOMFUNCTION_PRE SkipIfPassive
!define MUI_PAGE_CUSTOMFUNCTION_LEAVE HpmValidateTarget
!insertmacro MUI_PAGE_DIRECTORY

; HPM: optional components page (PyTorch runtime / local knowledge base). Its text and functions
; are in hpm-addons.nsh next to tauri.conf.json. The install section writes the ticked set to
; addon_selection.json and the program downloads those components on its first launch.
Page custom HpmAddonPageCreate HpmAddonPageLeave

; 6. Start menu shortcut page
!if "${STARTMENUFOLDER}" != ""
  !define MUI_PAGE_CUSTOMFUNCTION_PRE SkipIfPassive
  !define MUI_STARTMENUPAGE_DEFAULTFOLDER "${STARTMENUFOLDER}"
!else
  !define MUI_PAGE_CUSTOMFUNCTION_PRE Skip
!endif
!insertmacro MUI_PAGE_STARTMENU Application $AppStartMenuFolder

; 7. Installation page
!insertmacro MUI_PAGE_INSTFILES

; 8. Finish page
;
; Don't auto jump to finish page after installation page,
; because the installation page has useful info that can be used debug any issues with the installer.
!define MUI_FINISHPAGE_NOAUTOCLOSE
; Use show readme button in the finish page as a button create a desktop shortcut
!define MUI_FINISHPAGE_SHOWREADME
!define MUI_FINISHPAGE_SHOWREADME_TEXT "$(createDesktop)"
!define MUI_FINISHPAGE_SHOWREADME_FUNCTION CreateOrUpdateDesktopShortcut
; Show run app after installation.
!define MUI_FINISHPAGE_RUN
!define MUI_FINISHPAGE_RUN_FUNCTION RunMainBinary
!define MUI_PAGE_CUSTOMFUNCTION_PRE SkipIfPassive
; Allow hooks to `!undef` or redefine the finish page defines above
!ifmacrodef NSIS_HOOK_PREFINISHPAGE
  !insertmacro NSIS_HOOK_PREFINISHPAGE
!endif
!insertmacro MUI_PAGE_FINISH

Function RunMainBinary
  nsis_tauri_utils::RunAsUser "$INSTDIR\${MAINBINARYNAME}.exe" ""
FunctionEnd

; Uninstaller Pages
; 1. Confirm uninstall page
!include "pages\uninstall-confirm.nsh"
; HPM: the confirm page's show function is wrapped so that the "delete app data" tick says what it removes for
; this program, and so that the tick also removes the program's data folder (see Section Uninstall)
!define MUI_PAGE_CUSTOMFUNCTION_SHOW un.HpmConfirmShow
!define MUI_PAGE_CUSTOMFUNCTION_LEAVE un.ConfirmLeave
!define MUI_PAGE_CUSTOMFUNCTION_PRE un.SkipIfPassive
!insertmacro MUI_UNPAGE_CONFIRM

; 2. Uninstalling Page
!insertmacro MUI_UNPAGE_INSTFILES

;Languages
{{#each languages}}
!insertmacro MUI_LANGUAGE "{{this}}"
{{/each}}
!insertmacro MUI_RESERVEFILE_LANGDLL
{{#each language_files}}
  !include "{{this}}"
{{/each}}
; HPM: strings and functions of the optional components page (the languages are inserted above)
!include "${TAURIDIR}\hpm-addons.nsh"

; HPM: app and runtime are reserved for our installer. Never merge them with an
; unrelated project. The data directory left by a normal uninstall is reusable.
Function HpmValidateTarget
  Push $0
  Push $1
  ${GetRoot} "$INSTDIR" $0
  StrCmp "$INSTDIR" "$0" invalid
  StrCmp "$INSTDIR" "$0\" invalid
  StrCmp "$INSTDIR" "" invalid
  ; A different installation directory changes the default workspace.
  ; Guard explicit /D as well as the directory picker.
  StrCmp "$PreviousInstallDir" "" check_target
  StrCmp "$PreviousInstallDir" "$INSTDIR" check_target
  IfFileExists "$PreviousInstallDir\${MAINBINARYNAME}.exe" keep_original
  IfFileExists "$PreviousInstallDir\data\*.*" keep_original check_target
  keep_original:
    Pop $1
    Pop $0
    MessageBox MB_OK|MB_ICONSTOP "$(HpmKeepFolder)" /SD IDOK
    Abort
  check_target:
  !insertmacro HpmRejectLink "$INSTDIR"
  !insertmacro HpmRejectLink "$INSTDIR\app"
  !insertmacro HpmRejectLink "$INSTDIR\runtime"
  !insertmacro HpmRejectLink "$INSTDIR\data"
  !insertmacro HpmRejectLink "$INSTDIR\.hpm-program-backups"
  !insertmacro HpmRejectLink "$INSTDIR\.hpm-full-pending"
  ; A patch can leave files in transition after a power interruption.
  ; Re-run that patch to complete its own recovery before replacing files.
  IfFileExists "$INSTDIR\.hpm-update-*" pending_patch
  IfFileExists "$INSTDIR\.hpm-full-pending\*.*" pending_full
  !insertmacro HpmRejectLink "$INSTDIR\addon_selection.json"
  !insertmacro HpmRejectLink "$INSTDIR\${MAINBINARYNAME}.exe"
  !insertmacro HpmRejectLink "$INSTDIR\uninstall.exe"
  IfFileExists "$INSTDIR\${MAINBINARYNAME}.exe" existing
  IfFileExists "$INSTDIR\uninstall.exe" invalid
  IfFileExists "$INSTDIR\app\*.*" invalid
  IfFileExists "$INSTDIR\runtime\*.*" invalid
  ; Only a previous install at this location can claim an existing data folder.
  ; An arbitrary settings.json is not evidence of ownership.
  ReadRegStr $1 SHCTX "${MANUPRODUCTKEY}" ""
  StrCmp "$1" "$INSTDIR" done
  IfFileExists "$INSTDIR\.hpm-program-backups\*.*" invalid
  IfFileExists "$INSTDIR\addon_selection.json" invalid
  IfFileExists "$INSTDIR\data\*.*" invalid done
  existing:
    IfFileExists "$INSTDIR\app\main.py" done
    IfFileExists "$INSTDIR\uninstall.exe" done invalid
  pending_patch:
    Pop $1
    Pop $0
    MessageBox MB_OK|MB_ICONSTOP "$(HpmPendingPatch)" /SD IDOK
    Abort
  pending_full:
    Pop $1
    Pop $0
    MessageBox MB_OK|MB_ICONSTOP "$(HpmPendingFull)" /SD IDOK
    Abort
  invalid:
    Pop $1
    Pop $0
    MessageBox MB_OK|MB_ICONSTOP "$(HpmUnsafeTarget)" /SD IDOK
    Abort
  done:
    Pop $1
    Pop $0
FunctionEnd

; HPM: unlike the standard Tauri install path, never force-stop a running
; simulation. Give the shell time to quit when it launched the installer.
Function HpmRequireStopped
  IfFileExists "$INSTDIR\${MAINBINARYNAME}.exe" 0 done
  !insertmacro RestartManager_StartSession $RestartManagerSession
  StrCmp $RestartManagerSession "" failed
  !insertmacro RestartManager_RegisterFile $RestartManagerSession "$INSTDIR\${MAINBINARYNAME}.exe"
  StrCmp $0 0 +2
  Goto finish
  IfFileExists "$INSTDIR\runtime\python.exe" 0 wait_for_exit
  !insertmacro RestartManager_RegisterFile $RestartManagerSession "$INSTDIR\runtime\python.exe"
  StrCmp $0 0 +2
  Goto finish
  wait_for_exit:
    StrCpy $4 20
  poll:
    System::Call 'RSTRTMGR::RmGetList(i $RestartManagerSession, *i .r1, *i .r2, p 0, *i .r3) i .r0'
    StrCmp $0 234 0 finish
    IntOp $4 $4 - 1
    IntCmp $4 0 finish
    Sleep 250
    Goto poll
  finish:
    !insertmacro RestartManager_EndSession $RestartManagerSession
    StrCmp $0 0 done
  failed:
    MessageBox MB_OK|MB_ICONSTOP "$(HpmCloseBeforeUpgrade)" /SD IDOK
    Abort
  done:
FunctionEnd

; HPM: extract upgrades to a fresh directory on the same volume before
; touching the live programs. Retain old binaries and unrecognised files in
; a separate backup. No data, add-on selections or workspace paths move.
Var HpmTarget
Var HpmStage
Var HpmBackup

Function HpmBeginUpgrade
  IfFileExists "$INSTDIR\${MAINBINARYNAME}.exe" 0 done
  StrCpy $HpmTarget "$INSTDIR"
  ${GetTime} "" "L" $0 $1 $2 $3 $4 $5 $6
  System::Call 'kernel32::GetCurrentProcessId() i.r7'
  StrCpy $HpmBackup "$INSTDIR\.hpm-program-backups\$2$1$0-$4$5$6-$7"
  ClearErrors
  CreateDirectory "$INSTDIR\.hpm-program-backups"
  IfErrors failed
  ; CreateDirectoryW must succeed, including when another installer races us.
  System::Call 'kernel32::CreateDirectoryW(w "$HpmBackup", p 0) i.r0'
  StrCmp $0 1 0 failed
  System::Call 'kernel32::CreateDirectoryW(w "$INSTDIR\.hpm-full-pending", p 0) i.r0'
  StrCmp $0 1 0 failed
  StrCpy $HpmStage "$INSTDIR\.hpm-full-pending"
  StrCpy $INSTDIR "$HpmStage"
  Goto done
  failed:
    MessageBox MB_OK|MB_ICONSTOP "$(HpmBackupFailed)" /SD IDOK
    Abort
  done:
FunctionEnd

!macro HpmKeepItem Name Suffix
  IfFileExists "$INSTDIR\${Name}${Suffix}" 0 +3
  Rename "$INSTDIR\${Name}" "$HpmBackup\${Name}"
  IfErrors rollback
!macroend

!macro HpmRestoreItem Name Suffix
  ; An absent staged entry has just been placed at the destination. Move
  ; it back first. Rename never replaces the backup on a failed restore.
  IfFileExists "$HpmStage\${Name}${Suffix}" +2
  Rename "$INSTDIR\${Name}" "$HpmStage\${Name}"
  IfFileExists "$HpmBackup\${Name}${Suffix}" 0 +2
  Rename "$HpmBackup\${Name}" "$INSTDIR\${Name}"
!macroend

Function HpmCommitUpgrade
  StrCmp "$HpmStage" "" done
  StrCpy $INSTDIR "$HpmTarget"
  SetOutPath "$INSTDIR"
  ; The user may have started the app during extraction.
  Call HpmRequireStopped
  ClearErrors
  !insertmacro HpmKeepItem "${MAINBINARYNAME}.exe" ""
  !insertmacro HpmKeepItem "uninstall.exe" ""
  !insertmacro HpmKeepItem "app" "\*.*"
  !insertmacro HpmKeepItem "runtime" "\*.*"
  Rename "$HpmStage\app" "$INSTDIR\app"
  IfErrors rollback
  Rename "$HpmStage\runtime" "$INSTDIR\runtime"
  IfErrors rollback
  Rename "$HpmStage\uninstall.exe" "$INSTDIR\uninstall.exe"
  IfErrors rollback
  ; Make the new program launchable only after all dependencies are in place.
  Rename "$HpmStage\${MAINBINARYNAME}.exe" "$INSTDIR\${MAINBINARYNAME}.exe"
  IfErrors rollback
  RMDir "$HpmStage"
  StrCpy $HpmStage ""
  Goto done
  rollback:
    ClearErrors
    !insertmacro HpmRestoreItem "runtime" "\*.*"
    !insertmacro HpmRestoreItem "app" "\*.*"
    !insertmacro HpmRestoreItem "uninstall.exe" ""
    IfErrors recovery
    !insertmacro HpmRestoreItem "${MAINBINARYNAME}.exe" ""
    IfErrors recovery
    MessageBox MB_OK|MB_ICONSTOP "$(HpmBackupFailed)" /SD IDOK
    Abort
  recovery:
    ; Keep the pending marker and both copies for manual recovery.
    StrCpy $HpmStage ""
    MessageBox MB_OK|MB_ICONSTOP "$(HpmPendingFull)" /SD IDOK
    Abort
  done:
FunctionEnd

Function .onInstFailed
  ; The live program was either untouched or restored. Never delete partial
  ; files recursively: keep them out of the way of a subsequent retry.
  StrCmp "$HpmStage" "" done
  StrCpy $INSTDIR "$HpmTarget"
  SetOutPath "$INSTDIR"
  Rename "$HpmStage" "$HpmBackup\partial"
  done:
FunctionEnd

; HPM: remove a directory tree without descending into Windows directory
; junctions or symlinks. Use this instead of deleting manifest paths through
; an unchecked parent and instead of a recursive RMDir.
Function un.HpmRemoveTree
  Exch $0
  Push $1
  Push $2
  Push $3
  Push $4
  ; Moving an old Python runtime under a timestamped backup may put its
  ; deepest files over MAX_PATH. Use literal Win32 paths for local drives.
  StrCpy $3 $0 2 1
  StrCmp $3 ":\" 0 +2
  StrCpy $0 "\\?\$0"
  System::Call 'kernel32::GetFileAttributesW(w r0) i.r3'
  IntCmp $3 -1 done
  IntOp $4 $3 & 0x10
  IntCmp $4 0 done
  IntOp $4 $3 & 0x400
  IntCmp $4 0 walk remove remove
  walk:
    ClearErrors
    FindFirst $1 $2 "$0\*.*"
    IfErrors remove
  item:
    StrCmp $2 "" close
    StrCmp $2 "." next
    StrCmp $2 ".." next
    ; Never truncate a long user-supplied name into another deletion target.
    StrLen $3 $0
    StrLen $4 $2
    IntOp $3 $3 + $4
    IntOp $3 $3 + 6
    IntCmp $3 ${NSIS_MAX_STRLEN} next 0 next
    StrCpy $4 "$0\$2"
    System::Call 'kernel32::GetFileAttributesW(w r4) i.r3'
    IntCmp $3 -1 next
    IntOp $3 $3 & 0x10
    IntCmp $3 0 file
    Push $4
    Call un.HpmRemoveTree
    Goto next
  file:
    System::Call 'kernel32::DeleteFileW(w r4)'
  next:
    ClearErrors
    FindNext $1 $2
    IfErrors close item
  close:
    FindClose $1
  remove:
    System::Call 'kernel32::RemoveDirectoryW(w r0)'
  done:
    Pop $4
    Pop $3
    Pop $2
    Pop $1
    Pop $0
FunctionEnd

Function .onInit
  ; This product has only shipped per-user NSIS packages. Tauri's stock
  ; shortcut and language includes still refer to the old page variables.
  StrCpy $WixUninstallKey ""
  StrCpy $ExistingVersionKind "$(older)"
  ${GetOptions} $CMDLINE "/P" $PassiveMode
  ${IfNot} ${Errors}
    StrCpy $PassiveMode 1
  ${EndIf}

  ${GetOptions} $CMDLINE "/NS" $NoShortcutMode
  ${IfNot} ${Errors}
    StrCpy $NoShortcutMode 1
  ${EndIf}

  ${GetOptions} $CMDLINE "/UPDATE" $UpdateMode
  ${IfNot} ${Errors}
    StrCpy $UpdateMode 1
  ${EndIf}

  !if "${DISPLAYLANGUAGESELECTOR}" == "true"
    !insertmacro MUI_LANGDLL_DISPLAY
  !endif

  !insertmacro SetContext

  ; Keep the original path even if only the uninstall key survived.
  ReadRegStr $PreviousInstallDir SHCTX "${MANUPRODUCTKEY}" ""
  ${If} $PreviousInstallDir == ""
    ReadRegStr $PreviousInstallDir SHCTX "${UNINSTKEY}" "InstallLocation"
    StrCpy $0 $PreviousInstallDir 1
    StrCpy $1 $PreviousInstallDir 1 -1
    ${If} $0 == '"'
    ${AndIf} $1 == '"'
      StrCpy $PreviousInstallDir $PreviousInstallDir -1 1
    ${EndIf}
  ${EndIf}

  ${If} $INSTDIR != "${PLACEHOLDER_INSTALL_DIR}"
    ; Remember the install dir passed with `/D=`,
    ; `MULTIUSER_INIT` overwrites $INSTDIR when install mode is `both`
    StrCpy $CmdLineInstallDir $INSTDIR
  ${Else}
    ; Set default install location
    !if "${INSTALLMODE}" == "perMachine"
      ${If} ${RunningX64}
        !if "${ARCH}" == "x64"
          StrCpy $INSTDIR "$PROGRAMFILES64\${PRODUCTNAME}"
        !else if "${ARCH}" == "arm64"
          StrCpy $INSTDIR "$PROGRAMFILES64\${PRODUCTNAME}"
        !else
          StrCpy $INSTDIR "$PROGRAMFILES32\${PRODUCTNAME}"
        !endif
      ${Else}
        StrCpy $INSTDIR "$PROGRAMFILES\${PRODUCTNAME}"
      ${EndIf}
    !else if "${INSTALLMODE}" == "currentUser"
      StrCpy $INSTDIR "$LOCALAPPDATA\${PRODUCTNAME}"
    !endif

    Call RestorePreviousInstallLocation
  ${EndIf}

  !if "${INSTALLMODE}" == "both"
    !insertmacro MULTIUSER_INIT
  !endif

  ; A downgrade can reopen migrated data with an incompatible backend.
  ReadRegStr $ExistingVersion SHCTX "${UNINSTKEY}" "DisplayVersion"
  ${If} $ExistingVersion != ""
    nsis_tauri_utils::SemverCompare "${VERSION}" $ExistingVersion
    Pop $VersionCompareResult
    ${If} $VersionCompareResult = -1
      MessageBox MB_OK|MB_ICONSTOP "$(HpmDowngrade)" /SD IDOK
      Abort
    ${EndIf}
  ${EndIf}
FunctionEnd

; Sections run in the order they are declared,
; so this has to stay above `Section Install`
!include "webview2.nsh"

; Size of the installation in KB and the amount of files and directories
; it contains, only the size is used but `${GetSize}` needs all three
Var InstalledSize
Var InstalledFileCount
Var InstalledDirCount

Section Install
  Call HpmValidateTarget
  Call HpmRequireStopped
  Call HpmBeginUpgrade
  SetOutPath $INSTDIR

  !ifmacrodef NSIS_HOOK_PREINSTALL
    !insertmacro NSIS_HOOK_PREINSTALL
  !endif

  ClearErrors
  ; Copy main executable
  File "${MAINBINARYSRCPATH}"

  ; Copy resources
  {{#each resources_dirs}}
    CreateDirectory "$INSTDIR\\{{this}}"
  {{/each}}
  {{#each resources}}
    File /a "/oname={{this.[1]}}" "{{no-escape @key}}"
  {{/each}}

  ; Copy external binaries
  {{#each binaries}}
    File /a "/oname={{this}}" "{{no-escape @key}}"
  {{/each}}

  WriteUninstaller "$INSTDIR\uninstall.exe"
  IfErrors incomplete
  IfFileExists "$INSTDIR\app\main.py" 0 incomplete
  IfFileExists "$INSTDIR\app\VERSION" 0 incomplete
  IfFileExists "$INSTDIR\app\dist\index.html" 0 incomplete
  IfFileExists "$INSTDIR\runtime\python.exe" 0 incomplete
  IfFileExists "$INSTDIR\uninstall.exe" 0 incomplete
  IfFileExists "$INSTDIR\${MAINBINARYNAME}.exe" ready
  incomplete:
    Abort "$(HpmExtractionFailed)"
  ready:
  Call HpmCommitUpgrade

  ; Create file associations
  {{#each file_associations as |association| ~}}
    {{#each association.ext as |ext| ~}}
       !insertmacro APP_ASSOCIATE "{{ext}}" "{{or association.name ext}}" "{{association-description association.description ext}}" "$\"$INSTDIR\${MAINBINARYNAME}.exe$\",0" "Open with ${PRODUCTNAME}" "$\"$INSTDIR\${MAINBINARYNAME}.exe$\" $\"%1$\""
    {{/each}}
  {{/each}}

  ; Register deep links
  {{#each deep_link_protocols as |protocol| ~}}
    WriteRegStr SHCTX "Software\Classes\\{{protocol}}" "URL Protocol" ""
    WriteRegStr SHCTX "Software\Classes\\{{protocol}}" "" "URL:${BUNDLEID} protocol"
    WriteRegStr SHCTX "Software\Classes\\{{protocol}}\DefaultIcon" "" "$\"$INSTDIR\${MAINBINARYNAME}.exe$\",0"
    WriteRegStr SHCTX "Software\Classes\\{{protocol}}\shell\open\command" "" "$\"$INSTDIR\${MAINBINARYNAME}.exe$\" $\"%1$\""
  {{/each}}

  ; HPM: create a first-install selection only. Preserve existing files
  ; byte for byte, including flags from older optional components.
  ${If} $HpmAddonPageShown = 1
  ${AndIfNot} ${FileExists} "$INSTDIR\addon_selection.json"
    FileOpen $0 "$INSTDIR\addon_selection.json" w
    FileWrite $0 '{"pytorch": '
    ${If} $HpmAddonPytorch = ${BST_CHECKED}
      FileWrite $0 "true"
    ${Else}
      FileWrite $0 "false"
    ${EndIf}
    FileWrite $0 ', "embedding": '
    ${If} $HpmAddonEmbedding = ${BST_CHECKED}
      FileWrite $0 "true"
    ${Else}
      FileWrite $0 "false"
    ${EndIf}
    FileWrite $0 "}"
    FileClose $0
  ${EndIf}

  ; Save $INSTDIR in registry for future installations
  WriteRegStr SHCTX "${MANUPRODUCTKEY}" "" $INSTDIR

  !if "${INSTALLMODE}" == "both"
    ; Save install mode to be selected by default for the next installation such as updating
    ; or when uninstalling
    WriteRegStr SHCTX "${UNINSTKEY}" $MultiUser.InstallMode 1
  !endif

  ; HPM: read the old name only for shortcut resolution. Never use an
  ; arbitrary registry value as a file deletion path.
  ReadRegStr $OldMainBinaryName SHCTX "${UNINSTKEY}" "MainBinaryName"

  ; Save current MAINBINARYNAME for future updates
  WriteRegStr SHCTX "${UNINSTKEY}" "MainBinaryName" "${MAINBINARYNAME}.exe"

  ; Registry information for add/remove programs
  WriteRegStr SHCTX "${UNINSTKEY}" "DisplayName" "${PRODUCTNAME}"
  WriteRegStr SHCTX "${UNINSTKEY}" "DisplayIcon" "$\"$INSTDIR\${MAINBINARYNAME}.exe$\""
  WriteRegStr SHCTX "${UNINSTKEY}" "DisplayVersion" "${VERSION}"
  WriteRegStr SHCTX "${UNINSTKEY}" "Publisher" "${MANUFACTURER}"
  WriteRegStr SHCTX "${UNINSTKEY}" "InstallLocation" "$\"$INSTDIR$\""
  WriteRegStr SHCTX "${UNINSTKEY}" "UninstallString" "$\"$INSTDIR\uninstall.exe$\""
  WriteRegDWORD SHCTX "${UNINSTKEY}" "NoModify" "1"
  WriteRegDWORD SHCTX "${UNINSTKEY}" "NoRepair" "1"

  ${GetSize} "$INSTDIR" "/M=uninstall.exe /S=0K /G=0" $InstalledSize $InstalledFileCount $InstalledDirCount
  IntOp $InstalledSize $InstalledSize + ${ESTIMATEDSIZE}
  IntFmt $InstalledSize "0x%08X" $InstalledSize
  WriteRegDWORD SHCTX "${UNINSTKEY}" "EstimatedSize" "$InstalledSize"

  !if "${HOMEPAGE}" != ""
    WriteRegStr SHCTX "${UNINSTKEY}" "URLInfoAbout" "${HOMEPAGE}"
    WriteRegStr SHCTX "${UNINSTKEY}" "URLUpdateInfo" "${HOMEPAGE}"
    WriteRegStr SHCTX "${UNINSTKEY}" "HelpLink" "${HOMEPAGE}"
  !endif

  ; Create start menu shortcut
  !insertmacro MUI_STARTMENU_WRITE_BEGIN Application
    Call CreateOrUpdateStartMenuShortcut
  !insertmacro MUI_STARTMENU_WRITE_END

  ; Create desktop shortcut for silent and passive installers
  ; because finish page will be skipped
  ${If} $PassiveMode = 1
  ${OrIf} ${Silent}
    Call CreateOrUpdateDesktopShortcut
  ${EndIf}

  !ifmacrodef NSIS_HOOK_POSTINSTALL
    !insertmacro NSIS_HOOK_POSTINSTALL
  !endif

  ; Auto close this page for passive mode
  ${If} $PassiveMode = 1
    SetAutoClose true
  ${EndIf}
SectionEnd

; Arguments passed with the `/ARGS` flag,
; forwarded to the app when it is started by the installer
Var LaunchArgs

Function .onInstSuccess
  ; Check for `/R` flag only in silent and passive installers because
  ; GUI installer has a toggle for the user to (re)start the app
  ${If} $PassiveMode = 1
  ${OrIf} ${Silent}
    ${GetOptions} $CMDLINE "/R" $LaunchArgs
    ${IfNot} ${Errors}
      ${GetOptions} $CMDLINE "/ARGS" $LaunchArgs
      nsis_tauri_utils::RunAsUser "$INSTDIR\${MAINBINARYNAME}.exe" "$LaunchArgs"
    ${EndIf}
  ${EndIf}
FunctionEnd

Function un.onInit
  !insertmacro SetContext

  !if "${INSTALLMODE}" == "both"
    !insertmacro MULTIUSER_UNINIT
  !endif

  !insertmacro MUI_UNGETLANGUAGE

  ; HPM: a copied uninstaller must never delete an unrelated app or data tree.
  !insertmacro HpmRejectLink "$INSTDIR"
  ReadRegStr $1 SHCTX "${MANUPRODUCTKEY}" ""
  StrCmp "$1" "$INSTDIR" verified
  StrCmp "$1" "" 0 invalid
  IfFileExists "$INSTDIR\${MAINBINARYNAME}.exe" 0 invalid
  IfFileExists "$INSTDIR\app\main.py" verified
  invalid:
    MessageBox MB_OK|MB_ICONSTOP "$(HpmUnsafeTarget)" /SD IDOK
    Abort
  verified:

  ${GetOptions} $CMDLINE "/P" $PassiveMode
  ${IfNot} ${Errors}
    StrCpy $PassiveMode 1
  ${EndIf}

  ${GetOptions} $CMDLINE "/UPDATE" $UpdateMode
  ${IfNot} ${Errors}
    StrCpy $UpdateMode 1
  ${EndIf}

  ; Delete app data without user interaction (e.g. in silent or passive mode),
  ; also pre-checks the `Delete app data` check box in interactive mode
  ${GetOptions} $CMDLINE "/DELETEAPPDATA" $DeleteAppDataCheckboxState
  ${IfNot} ${Errors}
    StrCpy $DeleteAppDataCheckboxState 1
  ${EndIf}
FunctionEnd

{{#if deep_link_protocols}}
; Command a deep link protocol is registered to open,
; used to check whether the protocol belongs to this app
Var DeepLinkCommand
{{/if}}

Section Uninstall

  !ifmacrodef NSIS_HOOK_PREUNINSTALL
    !insertmacro NSIS_HOOK_PREUNINSTALL
  !endif

  !insertmacro CheckIfAppIsRunning "$INSTDIR\${MAINBINARYNAME}.exe" "${PRODUCTNAME}"

  ; Delete the app directory and its content from disk
  ; Copy main executable
  Delete "$INSTDIR\${MAINBINARYNAME}.exe"

  ; HPM: all bundled resources are under these two program directories.
  Push "$INSTDIR\app"
  Call un.HpmRemoveTree
  Push "$INSTDIR\runtime"
  Call un.HpmRemoveTree

  ; Delete external binaries
  {{#each binaries}}
    Delete "$INSTDIR\\{{this}}"
  {{/each}}

  ; Delete app associations
  {{#each file_associations as |association| ~}}
    {{#each association.ext as |ext| ~}}
      !insertmacro APP_UNASSOCIATE "{{ext}}" "{{or association.name ext}}"
    {{/each}}
  {{/each}}

  ; Delete deep links
  {{#each deep_link_protocols as |protocol| ~}}
    ReadRegStr $DeepLinkCommand SHCTX "Software\Classes\\{{protocol}}\shell\open\command" ""
    ${If} $DeepLinkCommand == "$\"$INSTDIR\${MAINBINARYNAME}.exe$\" $\"%1$\""
      DeleteRegKey SHCTX "Software\Classes\\{{protocol}}"
    ${EndIf}
  {{/each}}


  ; Delete uninstaller
  Delete "$INSTDIR\uninstall.exe"

  ; HPM: the selection only matters while the program is installed; an update keeps it
  ${If} $UpdateMode <> 1
    Delete "$INSTDIR\addon_selection.json"
  ${EndIf}
  RMDir "$INSTDIR"

  ; Remove shortcuts if not updating
  ${If} $UpdateMode <> 1
    !insertmacro DeleteAppUserModelId

    ; Remove start menu shortcut
    !insertmacro MUI_STARTMENU_GETFOLDER Application $AppStartMenuFolder
    !insertmacro IsShortcutTarget "$SMPROGRAMS\$AppStartMenuFolder\${PRODUCTNAME}.lnk" "$INSTDIR\${MAINBINARYNAME}.exe"
    Pop $ShortcutTargetMatches
    ${If} $ShortcutTargetMatches = 1
      !insertmacro UnpinShortcut "$SMPROGRAMS\$AppStartMenuFolder\${PRODUCTNAME}.lnk"
      Delete "$SMPROGRAMS\$AppStartMenuFolder\${PRODUCTNAME}.lnk"
      RMDir "$SMPROGRAMS\$AppStartMenuFolder"
    ${EndIf}
    !insertmacro IsShortcutTarget "$SMPROGRAMS\${PRODUCTNAME}.lnk" "$INSTDIR\${MAINBINARYNAME}.exe"
    Pop $ShortcutTargetMatches
    ${If} $ShortcutTargetMatches = 1
      !insertmacro UnpinShortcut "$SMPROGRAMS\${PRODUCTNAME}.lnk"
      Delete "$SMPROGRAMS\${PRODUCTNAME}.lnk"
    ${EndIf}

    ; Remove desktop shortcuts
    !insertmacro IsShortcutTarget "$DESKTOP\${PRODUCTNAME}.lnk" "$INSTDIR\${MAINBINARYNAME}.exe"
    Pop $ShortcutTargetMatches
    ${If} $ShortcutTargetMatches = 1
      !insertmacro UnpinShortcut "$DESKTOP\${PRODUCTNAME}.lnk"
      Delete "$DESKTOP\${PRODUCTNAME}.lnk"
    ${EndIf}
  ${EndIf}

  ; Remove registry information for add/remove programs
  !if "${INSTALLMODE}" == "both"
    DeleteRegKey SHCTX "${UNINSTKEY}"
  !else if "${INSTALLMODE}" == "perMachine"
    DeleteRegKey HKLM "${UNINSTKEY}"
  !else
    DeleteRegKey HKCU "${UNINSTKEY}"
  !endif

  ; Removes the Autostart entry for ${PRODUCTNAME} from the HKCU Run key if it exists.
  ; This ensures the program does not launch automatically after uninstallation if it exists.
  ; If it doesn't exist, it does nothing.
  ; We do this when not updating (to preserve the registry value on updates)
  ${If} $UpdateMode <> 1
    DeleteRegValue HKCU "Software\Microsoft\Windows\CurrentVersion\Run" "${PRODUCTNAME}"
  ${EndIf}

  ; Delete app data if the checkbox is selected
  ; and if not updating
  ${If} $DeleteAppDataCheckboxState = 1
  ${AndIf} $UpdateMode <> 1
    ; Clear the install location $INSTDIR from registry
    DeleteRegKey SHCTX "${MANUPRODUCTKEY}"
    DeleteRegKey /ifempty SHCTX "${MANUKEY}"

    ; Clear the install language from registry
    DeleteRegValue HKCU "${MANUPRODUCTKEY}" "Installer Language"
    DeleteRegKey /ifempty HKCU "${MANUPRODUCTKEY}"
    DeleteRegKey /ifempty HKCU "${MANUKEY}"

    SetShellVarContext current
    Push "$APPDATA\${BUNDLEID}"
    Call un.HpmRemoveTree
    Push "$LOCALAPPDATA\${BUNDLEID}"
    Call un.HpmRemoveTree
    ; HPM: the same tick also removes the program's own data folder: the database, the task archives, the
    ; settings, the law library copy and the downloaded optional components. It is <install>\data since this
    ; version and was %LOCALAPPDATA%\HPM_Opt before, so both go. Without the tick they stay, so a later
    ; installation goes on with the same data. A data folder moved elsewhere in the program's settings is not
    ; looked up here and stays.
    Push "$LOCALAPPDATA\HPM_Opt"
    Call un.HpmRemoveTree
    Push "$LOCALAPPDATA\HPM-OPT-Lab-WeChat"
    Call un.HpmRemoveTree
    Push "$INSTDIR\data"
    Call un.HpmRemoveTree
    Push "$INSTDIR\.hpm-program-backups"
    Call un.HpmRemoveTree
    ; With the data gone the install folder itself may be empty now
    RMDir "$INSTDIR"
  ${EndIf}

  !ifmacrodef NSIS_HOOK_POSTUNINSTALL
    !insertmacro NSIS_HOOK_POSTUNINSTALL
  !endif

  ; Auto close if passive mode or updating
  ${If} $PassiveMode = 1
  ${OrIf} $UpdateMode = 1
    SetAutoClose true
  ${EndIf}
SectionEnd

!if "${INSTALLMODE}" == "both"
Function SetMultiUserInstallLocation
  ; MultiUser defaults to the installer's Program Files folder. Use the app's
  ; architecture when a native x64 installer contains a 32-bit application.
  !if "${ARCH}" == "x86"
    ${If} $MultiUser.InstallMode == "AllUsers"
      StrCpy $INSTDIR "$PROGRAMFILES32\${PRODUCTNAME}"
    ${EndIf}
  !endif

  Call RestorePreviousInstallLocation
FunctionEnd
!endif

Function RestorePreviousInstallLocation
  ; Install dir passed with `/D=` takes precedence
  ${If} $CmdLineInstallDir != ""
    StrCpy $INSTDIR $CmdLineInstallDir
    Return
  ${EndIf}

  StrCmp $PreviousInstallDir "" +2 0
    StrCpy $INSTDIR $PreviousInstallDir
FunctionEnd

Function Skip
  Abort
FunctionEnd

Function SkipIfPassive
  ${IfThen} $PassiveMode = 1  ${|} Abort ${|}
FunctionEnd
Function un.SkipIfPassive
  ${IfThen} $PassiveMode = 1  ${|} Abort ${|}
FunctionEnd
