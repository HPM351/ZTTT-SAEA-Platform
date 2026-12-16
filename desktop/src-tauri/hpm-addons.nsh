; HPM 选装组件勾选页（PyTorch 运行库 / 本地知识库）。
; 由同目录的 installer.nsi（tauri-cli 2.13.0 的默认 NSIS 模板加了几处标着 HPM 的改动）在语言文件之后引入。
; 勾选结果写在安装目录的 addon_selection.json 里，程序第一次启动时照它下载（engine/addon_installer.py）。
; 这个文件里有中文：必须存成带 BOM 的 UTF-8，否则安装器里是乱码。

LangString HpmUnsafeTarget ${LANG_SIMPCHINESE} "这个位置是磁盘根目录、目录链接，或含有其他程序的数据。请选择一个新的空文件夹，或原有 HPM-OPT Lab 安装目录。"
LangString HpmUnsafeTarget ${LANG_ENGLISH} "Select an empty folder or an existing HPM-OPT Lab installation. Drive roots, linked directories and unrelated application folders cannot be used."

!macro HpmRejectLink Path
  StrCpy $0 "${Path}"
  System::Call 'kernel32::GetFileAttributesW(w r0) i.r1'
  ${If} $1 != -1
    IntOp $1 $1 & 0x400
    ${If} $1 != 0
      Goto invalid
    ${EndIf}
  ${EndIf}
!macroend

LangString HpmAddonTitle ${LANG_SIMPCHINESE} "可选组件"
LangString HpmAddonSubtitle ${LANG_SIMPCHINESE} "安装包里不带这两样，勾选的在程序第一次启动时从网上下载"
LangString HpmAddonIntro ${LANG_SIMPCHINESE} "不勾也能用：CST 扫参、混合 BO、数据库和 LLM 助手都不受影响，以后可以在程序的设置页里再装。"
LangString HpmAddonPytorch ${LANG_SIMPCHINESE} "PyTorch 运行库（神经网络代理模型要用）"
LangString HpmAddonPytorchHint ${LANG_SIMPCHINESE} "下载约 120 MB，装好后约 550 MB"
LangString HpmAddonEmbedding ${LANG_SIMPCHINESE} "本地知识库运行库和向量模型（收尾复盘时大模型查手册要用，需要 PyTorch）"
LangString HpmAddonEmbeddingHint ${LANG_SIMPCHINESE} "下载约 1.3 GB，装好后约 1.5 GB"

LangString HpmAddonTitle ${LANG_ENGLISH} "Optional components"
LangString HpmAddonSubtitle ${LANG_ENGLISH} "Not included in this setup. Ticked components download when the program first starts"
LangString HpmAddonIntro ${LANG_ENGLISH} "Both are optional: CST sweeps, hybrid BO, the database and the LLM assistant work without them. You can add them later in Settings."
LangString HpmAddonPytorch ${LANG_ENGLISH} "PyTorch runtime (used by the neural network surrogate models)"
LangString HpmAddonPytorchHint ${LANG_ENGLISH} "About 120 MB to download, 550 MB once installed"
LangString HpmAddonEmbedding ${LANG_ENGLISH} "Local knowledge base runtime and embedding model (used by the LLM review; needs PyTorch)"
LangString HpmAddonEmbeddingHint ${LANG_ENGLISH} "About 1.3 GB to download, 1.5 GB once installed"

!include nsDialogs.nsh

; 两个勾选框的窗口句柄
Var HpmAddonPytorchBox
Var HpmAddonEmbeddingBox

; 勾选状态：${BST_CHECKED} 是勾了，0 是没勾
Var HpmAddonPytorch
Var HpmAddonEmbedding

; 这次安装有没有给用户看过这一页；没看过（静默、被动、更新）就不改原来的勾选结果
Var HpmAddonPageShown

; 上一次安装时勾了什么：1 是勾了，0 是没勾。安装器一启动就读进这两个变量（installer.nsi 的 .onInit 调
; HpmAddonRememberPrevious），因为升级时旧版本会先被卸掉，等这一页出现，安装目录里已经没有那个文件了
Var HpmAddonPreviousPytorch
Var HpmAddonPreviousEmbedding

Function HpmAddonRememberPrevious
  ClearErrors
  FileOpen $0 "$INSTDIR\addon_selection.json" r
  ${If} ${Errors}
    Return
  ${EndIf}
  FileRead $0 $1
  FileClose $0
  ${If} $1 == ""
    Return
  ${EndIf}
  ${StrLoc} $2 $1 '$\"pytorch$\": true' ">"
  ${If} $2 != ""
    StrCpy $HpmAddonPreviousPytorch 1
  ${EndIf}
  ${StrLoc} $2 $1 '$\"embedding$\": true' ">"
  ${If} $2 != ""
    StrCpy $HpmAddonPreviousEmbedding 1
  ${EndIf}
FunctionEnd

Function HpmAddonPageCreate
  ${If} ${Silent}
  ${OrIf} $PassiveMode = 1
  ${OrIf} $UpdateMode = 1
    Abort
  ${EndIf}
  StrCpy $HpmAddonPageShown 1

  !insertmacro MUI_HEADER_TEXT_PAGE "$(HpmAddonTitle)" "$(HpmAddonSubtitle)"

  nsDialogs::Create 1018
  Pop $0
  ${If} $0 == error
    Abort
  ${EndIf}

  ${NSD_CreateLabel} 0 0 100% 30u "$(HpmAddonIntro)"
  Pop $0
  ${NSD_CreateCheckbox} 0 36u 100% 12u "$(HpmAddonPytorch)"
  Pop $HpmAddonPytorchBox
  ${NSD_CreateLabel} 17u 49u 100% 10u "$(HpmAddonPytorchHint)"
  Pop $0
  ${NSD_CreateCheckbox} 0 68u 100% 12u "$(HpmAddonEmbedding)"
  Pop $HpmAddonEmbeddingBox
  ${NSD_CreateLabel} 17u 81u 100% 10u "$(HpmAddonEmbeddingHint)"
  Pop $0
  ${NSD_OnClick} $HpmAddonPytorchBox HpmAddonPytorchClicked
  ${NSD_OnClick} $HpmAddonEmbeddingBox HpmAddonEmbeddingClicked

  ; 上次安装时勾过的，这次先勾上
  ${If} $HpmAddonPreviousPytorch = 1
    ${NSD_Check} $HpmAddonPytorchBox
  ${EndIf}
  ${If} $HpmAddonPreviousEmbedding = 1
    ${NSD_Check} $HpmAddonEmbeddingBox
  ${EndIf}

  nsDialogs::Show
FunctionEnd

Function HpmAddonEmbeddingClicked
  ; 本地知识库离不开 PyTorch：勾它就把 PyTorch 一起勾上
  ${NSD_GetState} $HpmAddonEmbeddingBox $0
  ${If} $0 = ${BST_CHECKED}
    ${NSD_Check} $HpmAddonPytorchBox
  ${EndIf}
FunctionEnd

Function HpmAddonPytorchClicked
  ; 取消 PyTorch 就把本地知识库也取消
  ${NSD_GetState} $HpmAddonPytorchBox $0
  ${If} $0 != ${BST_CHECKED}
    ${NSD_Uncheck} $HpmAddonEmbeddingBox
  ${EndIf}
FunctionEnd

Function HpmAddonPageLeave
  ${NSD_GetState} $HpmAddonPytorchBox $HpmAddonPytorch
  ${NSD_GetState} $HpmAddonEmbeddingBox $HpmAddonEmbedding
FunctionEnd

; -------------------------------- 卸载确认页 --------------------------------
; Tauri 的确认页上有一个“删除应用程序数据”的勾选框，原来只删窗口的缓存目录。installer.nsi 把这一页的显示函数
; 换成了下面的 un.HpmConfirmShow：先照原样建页，再把勾选框的文字说清楚、在下面加一行说明；卸载段里勾了才删数据目录。

LangString HpmDeleteDataBox ${LANG_SIMPCHINESE} "同时删除数据目录（数据库、任务归档、设置、已下载的组件）"
LangString HpmDeleteDataNote ${LANG_SIMPCHINESE} "数据目录在安装目录的 data 里，旧版本在 AppData\Local\HPM_Opt。删了恢复不了；不勾就原样留着，重新安装后还能接着用。"

LangString HpmDeleteDataBox ${LANG_ENGLISH} "Also delete the data folder of this program"
LangString HpmDeleteDataNote ${LANG_ENGLISH} "It is the data subfolder of the install folder, previously AppData\Local\HPM_Opt. Deleting cannot be undone. Untick to keep it."

!ifndef WS_CHILD
  !define WS_CHILD 0x40000000
!endif
!ifndef WS_VISIBLE
  !define WS_VISIBLE 0x10000000
!endif
!ifndef SS_LEFT
  !define SS_LEFT 0x00000000
!endif
!ifndef SS_NOPREFIX
  !define SS_NOPREFIX 0x00000080
!endif
!ifndef SS_EDITCONTROL
  !define SS_EDITCONTROL 0x00002000
!endif

Var HpmNoteLabel
Var HpmNoteTop
Var HpmNoteHeight

Function un.HpmConfirmShow
  Call un.ConfirmShow
  SendMessage $DeleteAppDataCheckbox ${WM_SETTEXT} 0 "STR:$(HpmDeleteDataBox)"

  ; 勾选框下方的一行说明，宽度同勾选框，文字放不下自动换行
  ${ScaleToDpi} 128 $ConfirmPageDpi $HpmNoteTop
  ${ScaleToDpi} 46 $ConfirmPageDpi $HpmNoteHeight
  System::Call 'user32::CreateWindowExW(i 0, w "STATIC", w "$(HpmDeleteDataNote)", i ${WS_CHILD}|${WS_VISIBLE}|${SS_LEFT}|${SS_NOPREFIX}|${SS_EDITCONTROL}, i $CheckboxX, i $HpmNoteTop, i $CheckboxWidth, i $HpmNoteHeight, p $ConfirmPageDialog, p0, p0, p0) p .s'
  Pop $HpmNoteLabel
  SendMessage $HpmNoteLabel ${WM_SETFONT} $ConfirmPageFont 1
FunctionEnd
