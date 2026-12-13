<#
.SYNOPSIS
  Build a standalone Windows NSIS full-package installer for HPM-OPT Lab
  (Tauri 2 shell + built Vue dist + clean Python app + embedded Python 3.10 runtime)
  and generate `latest.json` (GitHub), `latest-gitee.json` (Gitee), and `SHA256SUMS.txt`.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File desktop\build_release.ps1 -Version 0.7.0

.NOTES
  安装器带一页“可选组件”勾选（PyTorch 运行库 / 本地知识库）。安装脚本模板是 desktop\src-tauri\installer.nsi，
  在 tauri-cli 2.13.0 的默认模板上加了标着 HPM 的几段；下面的命令行版本号是钉死的，升级时两处一起动。
  tauri.release.conf.json 里随包带的两个目录要把目录名当键写（"staging/app": "app/"）：这个版本的工具会把
  通配符写法（"staging/app/**/*"）平铺，所有文件落在 app\ 根下，装出来的程序起不来。
#>
[CmdletBinding()]
param(
    [string]$Version = "",
    [string]$Notes = "",
    [string]$NotesFile = "",
    [string]$PythonVersion = "3.10.11",
    [string]$OutputDir = "",
    [switch]$SkipFrontendBuild
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$DesktopDir = Join-Path $RepoRoot "desktop"
$TauriDir = Join-Path $DesktopDir "src-tauri"
$StagingDir = Join-Path $TauriDir "staging"
$StagingAppDir = Join-Path $StagingDir "app"
$StagingRuntimeDir = Join-Path $StagingDir "runtime"
$FrontendDir = Join-Path $RepoRoot "hpm-frontend"

if (-not $OutputDir) {
    $OutputDir = Join-Path $RepoRoot "release_out"
}

function Write-Utf8NoBom([string]$Path, [string]$Text) {
    $enc = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($Path, $Text, $enc)
}

# 1. Resolve and validate version
if (-not $Version) {
    $versionFile = Join-Path $RepoRoot "VERSION"
    if (Test-Path $versionFile) {
        $Version = (Get-Content -Raw -Path $versionFile).Trim()
    } else {
        throw "Missing VERSION file. Supply -Version explicitly."
    }
}
$Version = $Version.Trim().TrimStart("v", "V")
if ($Version -notmatch '^\d+\.\d+\.\d+([\-+][0-9A-Za-z.\-]+)?$') {
    throw "Invalid semver version: $Version"
}

if (-not $Notes -and $NotesFile -and (Test-Path $NotesFile)) {
    $Notes = (Get-Content -Raw -Path $NotesFile -Encoding UTF8).Trim()
}
if (-not $Notes) {
    $Notes = "HPM-OPT Lab v$Version Windows 完整安装包发布。"
}

Write-Host "========================================================" -ForegroundColor Cyan
Write-Host " Building HPM-OPT Lab Full Release v$Version" -ForegroundColor Cyan
Write-Host "========================================================" -ForegroundColor Cyan

# Sync version across VERSION, tauri.conf.json, and Cargo.toml
Write-Utf8NoBom (Join-Path $RepoRoot "VERSION") "$Version`n"

$tauriConfPath = Join-Path $TauriDir "tauri.conf.json"
$tauriConfText = [System.IO.File]::ReadAllText($tauriConfPath, [System.Text.Encoding]::UTF8)
$tauriConfUpdated = [regex]::Replace($tauriConfText, '"version"\s*:\s*"[^"]+"', "`"version`": `"$Version`"", 1)
Write-Utf8NoBom $tauriConfPath $tauriConfUpdated

$cargoTomlPath = Join-Path $TauriDir "Cargo.toml"
$cargoTomlText = [System.IO.File]::ReadAllText($cargoTomlPath, [System.Text.Encoding]::UTF8)
$cargoTomlUpdated = [regex]::Replace($cargoTomlText, '(?m)^version\s*=\s*"[^"]+"', "version = `"$Version`"", 1)
Write-Utf8NoBom $cargoTomlPath $cargoTomlUpdated

# 2. Build Vue frontend -> dist/
if (-not $SkipFrontendBuild) {
    Write-Host "[1/5] Building frontend dist/..." -ForegroundColor Yellow
    Push-Location $FrontendDir
    try {
        if ($env:CI -eq "true" -or -not (Test-Path (Join-Path $FrontendDir "node_modules"))) {
            npm ci
            if ($LASTEXITCODE -ne 0) { throw "npm ci failed with code $LASTEXITCODE" }
        }
        npm run build
        if ($LASTEXITCODE -ne 0) { throw "npm run build failed with code $LASTEXITCODE" }
    } finally {
        Pop-Location
    }
}

$DistDir = Join-Path $RepoRoot "dist"
if (-not (Test-Path (Join-Path $DistDir "index.html"))) {
    throw "Missing built frontend at $DistDir\index.html"
}

# 3. Stage clean application payload -> staging/app/
#    进包的只有运行要用的：后端源码、前端构建产物、规律库 lawlib.db、知识库内容 kb_data、两个内置代理模型。
#    本机的数据库、任务归档、向量库、自己训练的模型、报告和笔记都不在名单里，不会进安装包。
Write-Host "[2/5] Staging clean Python backend & dist/..." -ForegroundColor Yellow
if (Test-Path $StagingDir) {
    Remove-Item -Recurse -Force $StagingDir
}
New-Item -ItemType Directory -Force -Path $StagingAppDir, $StagingRuntimeDir | Out-Null

$rootFiles = @(
    "main.py",
    "database.py",
    "project_config.py",
    "schemas.py",
    "VERSION",
    # 两个选装组件的依赖清单：第一次启动时下载选装组件要用（engine\addon_installer.py）
    "requirements-addons-nn.txt",
    "requirements-addons-rag.txt"
)
foreach ($f in $rootFiles) {
    $src = Join-Path $RepoRoot $f
    if (Test-Path $src) {
        Copy-Item -Path $src -Destination (Join-Path $StagingAppDir $f) -Force
    }
}

function Copy-CleanTree([string]$Source, [string]$Dest, [string[]]$ExcludeDirs = @("__pycache__", ".pytest_cache", "kb_data")) {
    if (-not (Test-Path $Source)) { return }
    New-Item -ItemType Directory -Force -Path $Dest | Out-Null
    $rcArgs = @($Source, $Dest, "/E", "/NFL", "/NDL", "/NJH", "/NJS", "/NC", "/NS", "/XF", "*.pyc", "*.pyo", "*.db", "*.db-shm", "*.db-wal")
    if ($ExcludeDirs.Count -gt 0) {
        $rcArgs += "/XD"
        $rcArgs += $ExcludeDirs
    }
    & robocopy @rcArgs | Out-Null
    if ($LASTEXITCODE -ge 8) {
        throw "robocopy failed ($Source -> $Dest) with exit code $LASTEXITCODE"
    }
}

Copy-CleanTree (Join-Path $RepoRoot "engine") (Join-Path $StagingAppDir "engine")
# dist\download 是下载页（tools\build_download_page.py 的产物），不属于应用；跳过前端构建打包时也不带上
Copy-CleanTree $DistDir (Join-Path $StagingAppDir "dist") @("__pycache__", ".pytest_cache", "kb_data", "download")

# 规律库：仓库里带一份发布快照 knowledge\lawlib.seed.db（只含整理好的规律，由 tools\lawlib_export_seed.py 从本机在用的库导出）。
# CI 打包时只有它——本机在用的 lawlib.db 被入库规则挡着。全新安装时后端会从 app\knowledge\lawlib.db 复制一份到数据目录
# （project_config.get_lawlib_db_path）。审阅笔记和向量库都不进包
$lawlibSource = Join-Path $RepoRoot "knowledge\lawlib.seed.db"
if (-not (Test-Path $lawlibSource)) {
    throw "Missing the law library snapshot knowledge\lawlib.seed.db (run: python tools\lawlib_export_seed.py)"
}
New-Item -ItemType Directory -Force -Path (Join-Path $StagingAppDir "knowledge") | Out-Null
Copy-Item -Path $lawlibSource -Destination (Join-Path $StagingAppDir "knowledge\lawlib.db") -Force

# 知识库内容（向量库 knowledge\kb_data）：装好的程序直接用 app\knowledge\kb_data 这一份（project_config.get_rag_kb_dir）。
# 它不入库（.gitignore 里有 knowledge\kb_data\），所以只有本机出包时带得上；找不到就让构建停下来，不发一个查不到知识的包。
# 这个库是按 SQLite 的 WAL 方式打开的：有还没合并回去的 -wal 文件时不打包，免得打进去一份不完整的库
$kbSource = Join-Path $RepoRoot "knowledge\kb_data"
if (-not (Test-Path (Join-Path $kbSource "chroma.sqlite3"))) {
    throw "Missing the knowledge base knowledge\kb_data (chroma.sqlite3). It is not kept in the repository, so put it next to the checkout before building."
}
$kbWal = @(Get-ChildItem -Path $kbSource -File | Where-Object { $_.Name -match '-(wal|shm)$' -and $_.Length -gt 0 })
if ($kbWal.Count -gt 0) {
    throw "knowledge\kb_data has a write-ahead log that is not merged yet ($($kbWal -join ', ')): close the program and build again"
}
$kbDest = Join-Path $StagingAppDir "knowledge\kb_data"
New-Item -ItemType Directory -Force -Path $kbDest | Out-Null
& robocopy $kbSource $kbDest /E /NFL /NDL /NJH /NJS /NC /NS /XF "*-wal" "*-shm" | Out-Null
if ($LASTEXITCODE -ge 8) {
    throw "robocopy failed ($kbSource -> $kbDest) with exit code $LASTEXITCODE"
}

# 内置的两个代理模型：桌面模式下数据目录里找不到时，后端到 app\models 里找（engine\nn_service.py）。
# 只带这几份；自己训练或微调出来的模型、embedding 模型留在本机
$builtinModels = @(
    "S_Band Six_Cavities.json",
    "S_Band Six_Cavities_meta.pth",
    "S_Band Six_Cavities_traced.pt",
    "trihead_magnetron_model.json",
    "trihead_magnetron_model_meta.pth",
    "trihead_magnetron_model_traced.pt"
)
New-Item -ItemType Directory -Force -Path (Join-Path $StagingAppDir "models") | Out-Null
foreach ($f in $builtinModels) {
    $src = Join-Path $RepoRoot "models\$f"
    if (Test-Path $src) {
        Copy-Item -Path $src -Destination (Join-Path $StagingAppDir "models\$f") -Force
    }
}

# 4. Prepare embedded Python runtime -> staging/runtime/
Write-Host "[3/5] Preparing embedded Python $PythonVersion runtime..." -ForegroundColor Yellow
$cacheDir = Join-Path $env:TEMP "hpm-release-cache"
New-Item -ItemType Directory -Force -Path $cacheDir | Out-Null

$embedZipName = "python-$PythonVersion-embed-amd64.zip"
$embedZipPath = Join-Path $cacheDir $embedZipName
$embedUrl = "https://www.python.org/ftp/python/$PythonVersion/$embedZipName"

if (-not (Test-Path $embedZipPath)) {
    Write-Host "  Downloading $embedUrl ..."
    Invoke-WebRequest -Uri $embedUrl -OutFile $embedZipPath -UseBasicParsing
}
Expand-Archive -Path $embedZipPath -DestinationPath $StagingRuntimeDir -Force

# Configure ._pth so embedded Python sees site-packages and ../app
$pthFile = Get-ChildItem -Path $StagingRuntimeDir -Filter "python*._pth" | Select-Object -First 1
if (-not $pthFile) {
    throw "Could not locate python*._pth inside $StagingRuntimeDir"
}
$pyZipName = (Get-ChildItem -Path $StagingRuntimeDir -Filter "python*.zip" | Select-Object -First 1).Name
$pthContent = @"
$pyZipName
.
../app
Lib/site-packages
import site
"@
Write-Utf8NoBom $pthFile.FullName $pthContent

$embeddedPy = Join-Path $StagingRuntimeDir "python.exe"
$getPipPath = Join-Path $cacheDir "get-pip.py"
if (-not (Test-Path $getPipPath)) {
    Write-Host "  Downloading get-pip.py ..."
    Invoke-WebRequest -Uri "https://bootstrap.pypa.io/get-pip.py" -OutFile $getPipPath -UseBasicParsing
}

# 不用 pip 的下载缓存：12-13 第一次打包时 get-pip 往缓存目录建临时文件被卡住（tempfile 在被拒绝时会一直换名字重试），
# 这一步只在打包时跑一次，缓存本来也用不上
& $embeddedPy $getPipPath --no-warn-script-location --no-cache-dir
if ($LASTEXITCODE -ne 0) { throw "get-pip.py failed with code $LASTEXITCODE" }

function Install-PipPackages([string]$What, [string[]]$PipArgs) {
    # 先走默认的 PyPI，装不上换国内镜像再试一次；镜像只是备用，平时仍走默认的源
    Write-Host "  Installing $What into embedded runtime..."
    & $embeddedPy -m pip @PipArgs
    if ($LASTEXITCODE -ne 0) {
        Write-Host "  pip install of $What from PyPI failed (code $LASTEXITCODE), retrying with the Tsinghua mirror ..." -ForegroundColor Yellow
        & $embeddedPy -m pip @PipArgs --index-url "https://pypi.tuna.tsinghua.edu.cn/simple"
        if ($LASTEXITCODE -ne 0) { throw "pip install $What failed with code $LASTEXITCODE" }
    }
}

$pipCommon = @("install", "--no-cache-dir", "--no-warn-script-location")
Install-PipPackages "requirements-desktop.txt" ($pipCommon + @("-r", (Join-Path $RepoRoot "requirements-desktop.txt")))

# 选装的 PyTorch（requirements-addons-nn.txt 钉的 torch 2.11.0）要求 setuptools<82，get-pip 装进来的是最新版。
# 组件目录排在运行时后面、盖不过它，不降的话第一次启动时 PyTorch 装不上；改了 torch 的版本就同步改这里（12-13）
Install-PipPackages "setuptools<82 for the PyTorch add-on" ($pipCommon + @("setuptools<82"))

# Verify core backend imports inside the embedded runtime
Write-Host "  Verifying embedded runtime imports..."
& $embeddedPy -c "import fastapi, uvicorn, pydantic, sqlalchemy, psutil, PIL, pypdf, numpy, scipy, pandas, openpyxl, sklearn, skopt, geatpy, langchain_core, langchain_openai, langgraph; print('EMBEDDED_PY_OK')"
if ($LASTEXITCODE -ne 0) { throw "Embedded Python import verification failed" }

# Exercise the assistant's actual PDF reader with a one-page document held only in memory.
@'
from io import BytesIO
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from engine.chat_docs import extract_text

writer = PdfWriter()
page = writer.add_blank_page(width=200, height=100)
font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                         NameObject("/Subtype"): NameObject("/Type1"),
                         NameObject("/BaseFont"): NameObject("/Helvetica")})
page[NameObject("/Resources")] = DictionaryObject({
    NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})
})
content = DecodedStreamObject()
content.set_data(b"BT /F1 12 Tf 10 50 Td (HPM PDF check) Tj ET")
page[NameObject("/Contents")] = content
pdf = BytesIO()
writer.write(pdf)
if "HPM PDF check" not in extract_text("check.pdf", pdf.getvalue()):
    raise RuntimeError("Unable to read text from a PDF document")
# -B：这次试跑不写字节码，否则 staging\app\__pycache__ 里会留一个 project_config 的 .pyc 被打进安装包
'@ | & $embeddedPy -B -
if ($LASTEXITCODE -ne 0) { throw "Embedded assistant PDF text extraction failed" }

# Trim unnecessary caches/test trees to keep installer compact (target < 100 MB for Gitee compatibility)
Write-Host "  Trimming __pycache__ and test suites from site-packages..."
$sitePackages = Join-Path $StagingRuntimeDir "Lib\site-packages"
Get-ChildItem -Path $StagingRuntimeDir -Directory -Recurse -ErrorAction SilentlyContinue |
    Where-Object { $_.Name -eq "__pycache__" } |
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
Get-ChildItem -Path $StagingRuntimeDir -File -Recurse -Include "*.pyc", "*.pyo" -ErrorAction SilentlyContinue |
    Remove-Item -Force -ErrorAction SilentlyContinue
foreach ($pkgTest in @("numpy\tests", "scipy\tests", "pandas\tests", "sklearn\tests", "scipy\_lib\tests")) {
    $tp = Join-Path $sitePackages $pkgTest
    if (Test-Path $tp) {
        Remove-Item -Recurse -Force $tp -ErrorAction SilentlyContinue
    }
}

# 5. Build Tauri 2 Windows NSIS installer
Write-Host "[4/5] Building Tauri 2 Windows NSIS installer..." -ForegroundColor Yellow
if (-not $env:CARGO_TARGET_DIR -and $RepoRoot -match '^[Ff]:\\') {
    $env:CARGO_TARGET_DIR = Join-Path $env:LOCALAPPDATA "HPM_Opt_Build\target"
}

Push-Location $DesktopDir
try {
    # 版本钉死：安装脚本模板 desktop\src-tauri\installer.nsi 是在 tauri-cli 2.13.0 的默认模板上改的，
    # 换版本要拿新的默认模板把标着 HPM 的几段重新加一遍
    npx --yes @tauri-apps/cli@2.13.0 build --config src-tauri/tauri.release.conf.json --bundles nsis
    if ($LASTEXITCODE -ne 0) { throw "tauri build failed with code $LASTEXITCODE" }
} finally {
    Pop-Location
}

# Locate generated NSIS installer
$targetBase = if ($env:CARGO_TARGET_DIR) { $env:CARGO_TARGET_DIR } else { Join-Path $TauriDir "target" }
$nsisDir = Join-Path $targetBase "release\bundle\nsis"
$builtExe = Get-ChildItem -Path $nsisDir -Filter "*-setup.exe" -ErrorAction SilentlyContinue |
    Sort-Object LastWriteTime -Descending |
    Select-Object -First 1

if (-not $builtExe) {
    throw "NSIS installer (*-setup.exe) not found in $nsisDir"
}

# 6. Package release outputs + manifests (GitHub + Gitee)
Write-Host "[5/5] Generating release artifacts and update manifests..." -ForegroundColor Yellow
New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null

$releaseExeName = "HPM-OPT-Lab_${Version}_x64-setup.exe"
$releaseExePath = Join-Path $OutputDir $releaseExeName
Copy-Item -Path $builtExe.FullName -Destination $releaseExePath -Force

$sha256 = (Get-FileHash -Path $releaseExePath -Algorithm SHA256).Hash.ToLowerInvariant()
$sizeBytes = (Get-Item $releaseExePath).Length
$sizeMb = [Math]::Round($sizeBytes / 1MB, 2)
$pubDate = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
$tagName = "v$Version"

Write-Utf8NoBom (Join-Path $OutputDir "SHA256SUMS.txt") "$sha256  $releaseExeName`n"

$githubUrl = "https://github.com/HPM351/ZTTT-SAEA-Platform/releases/download/$tagName/$releaseExeName"
$giteeUrl = "https://gitee.com/HPM-ZTTT/ZTTT-SAEA-Platform/releases/download/$tagName/$releaseExeName"

$githubManifest = [ordered]@{
    version          = $Version
    notes            = $Notes
    pub_date         = $pubDate
    release_page_url = "https://github.com/HPM351/ZTTT-SAEA-Platform/releases/tag/$tagName"
    platforms        = [ordered]@{
        "windows-x86_64" = [ordered]@{
            url    = $githubUrl
            sha256 = $sha256
            size   = $sizeBytes
        }
    }
}
Write-Utf8NoBom (Join-Path $OutputDir "latest.json") ($githubManifest | ConvertTo-Json -Depth 5)

$giteeManifest = [ordered]@{
    version          = $Version
    notes            = $Notes
    pub_date         = $pubDate
    release_page_url = "https://gitee.com/HPM-ZTTT/ZTTT-SAEA-Platform/releases/tag/$tagName"
    platforms        = [ordered]@{
        "windows-x86_64" = [ordered]@{
            url    = $giteeUrl
            sha256 = $sha256
            size   = $sizeBytes
        }
    }
}
Write-Utf8NoBom (Join-Path $OutputDir "latest-gitee.json") ($giteeManifest | ConvertTo-Json -Depth 5)

# Clean staging folder so workspace stays tidy
Remove-Item -Recurse -Force $StagingDir -ErrorAction SilentlyContinue

Write-Host ""
Write-Host "========================================================" -ForegroundColor Green
Write-Host " Release build complete!" -ForegroundColor Green
Write-Host "   Installer : $releaseExePath ($sizeMb MB)" -ForegroundColor Green
Write-Host "   SHA256    : $sha256" -ForegroundColor Green
Write-Host "   Manifests : latest.json & latest-gitee.json" -ForegroundColor Green
Write-Host "========================================================" -ForegroundColor Green
