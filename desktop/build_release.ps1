<#
.SYNOPSIS
  Build a standalone Windows NSIS full-package installer for HPM-OPT Lab
  (Tauri 2 shell + built Vue dist + clean Python app + embedded Python 3.10 runtime)
  and generate `latest.json` (GitHub), `latest-gitee.json` (Gitee), and `SHA256SUMS.txt`.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File desktop\build_release.ps1 -Version 0.7.0

.EXAMPLE
  .\desktop\build_release.ps1 -Version 0.7.4 -PatchFrom 0.7.3,0.7.2 -BaseDir D:\hpm-bases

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
    [switch]$SkipFrontendBuild,
    [string[]]$PatchFrom = @(),
    [string]$BaseDir = "",
    [string]$SevenZip = ""
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$PayloadTool = Join-Path $RepoRoot "tools\release_payload.py"
$builder = Join-Path $RepoRoot ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $builder)) { $builder = "python" }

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

# Stage only release inputs. Versioning, npm, Tauri and embedded Python all run outside the checkout.
$tempRoot = [IO.Path]::GetFullPath([IO.Path]::GetTempPath())
# Leave space for long wheel paths on Windows machines with MAX_PATH enabled.
$work = Join-Path $tempRoot ("hpm-" + [Guid]::NewGuid().ToString("N").Substring(0, 12))
$DesktopDir = Join-Path $work "desktop"
$TauriDir = Join-Path $DesktopDir "src-tauri"
$StagingDir = Join-Path $TauriDir "staging"
$StagingAppDir = Join-Path $StagingDir "app"
$StagingRuntimeDir = Join-Path $StagingDir "runtime"
$FrontendDir = Join-Path $work "hpm-frontend"
$oldTarget = $env:CARGO_TARGET_DIR
$oldFlags = $env:CARGO_ENCODED_RUSTFLAGS
$oldVite = @(Get-ChildItem Env: | Where-Object { $_.Name -like 'VITE_*' })
$frontendArgs = @()
if ($SkipFrontendBuild) { $frontendArgs += "--skip-frontend" }

function Build-DesktopRelease {
    foreach ($v in $oldVite) { [Environment]::SetEnvironmentVariable($v.Name, $null, "Process") }
    & $builder -I -B -X utf8 (Join-Path $RepoRoot "tools\check_source.py") --release
    if ($LASTEXITCODE -ne 0) { throw "Source check failed. Build from a reviewed clean checkout." }
    & $builder -I -B $PayloadTool prepare $work @frontendArgs
    if ($LASTEXITCODE -ne 0) { throw "Unable to prepare release sources and committed data" }
    Write-Utf8NoBom (Join-Path $StagingAppDir "VERSION") "$Version`n"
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
            npm ci --no-audit --no-fund
            if ($LASTEXITCODE -ne 0) { throw "npm ci failed with code $LASTEXITCODE" }
            npm run build
            if ($LASTEXITCODE -ne 0) { throw "npm run build failed with code $LASTEXITCODE" }
        } finally {
            Pop-Location
        }
    }

    Write-Host "[2/5] Checking application resources..." -ForegroundColor Yellow
    & $builder -I -B $PayloadTool dist $work @frontendArgs
    if ($LASTEXITCODE -ne 0) { throw "Missing or invalid frontend build" }
    foreach ($list in @("requirements-addons-nn.txt", "requirements-addons-rag.txt")) {
        if (-not (Test-Path -LiteralPath (Join-Path $StagingAppDir $list) -PathType Leaf)) {
            throw "Missing add-on requirements: $list"
        }
    }
    $kbDest = Join-Path $StagingAppDir "knowledge\kb_data"
    if (-not (Test-Path -LiteralPath (Join-Path $kbDest "chroma.sqlite3") -PathType Leaf)) {
        throw "Missing the knowledge base snapshot"
    }
    New-Item -ItemType Directory -Path $StagingRuntimeDir | Out-Null

    # 3. Prepare embedded Python runtime -> staging/runtime/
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
    # Use the two-argument .NET API in both Windows PowerShell and PowerShell 7.
    # The directory was just created. Never overwrite a preexisting runtime.
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [System.IO.Compression.ZipFile]::ExtractToDirectory($embedZipPath, $StagingRuntimeDir)

    # Explicit paths only. Automatic site initialization on Python 3.10 can pick up
    # packages from the developer's roaming profile, even with an embedded ._pth.
    # The MCP process separately enables its own SDK with site.addsitedir().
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
"@
    Write-Utf8NoBom $pthFile.FullName $pthContent

    $embeddedPy = Join-Path $StagingRuntimeDir "python.exe"
    & $embeddedPy -B -c "import sys; sys.exit(0 if sys.flags.isolated and sys.flags.no_site else 1)"
    if ($LASTEXITCODE -ne 0) { throw "Embedded interpreter did not isolate its package paths" }
    $getPipPath = Join-Path $cacheDir "get-pip.py"
    if (-not (Test-Path $getPipPath)) {
        Write-Host "  Downloading get-pip.py ..."
        Invoke-WebRequest -Uri "https://bootstrap.pypa.io/get-pip.py" -OutFile $getPipPath -UseBasicParsing
    }

    # 不用 pip 的下载缓存：12-13 第一次打包时 get-pip 往缓存目录建临时文件被卡住（tempfile 在被拒绝时会一直换名字重试），
    # 这一步只在打包时跑一次，缓存本来也用不上
    & $embeddedPy -B $getPipPath --isolated --no-compile --no-warn-script-location --no-cache-dir
    if ($LASTEXITCODE -ne 0) { throw "get-pip.py failed with code $LASTEXITCODE" }

    function Install-PipPackages([string]$What, [string[]]$PipArgs) {
        # 先走默认的 PyPI，装不上换国内镜像再试一次；镜像只是备用，平时仍走默认的源
        Write-Host "  Installing $What into embedded runtime..."
        & $embeddedPy -B -m pip --isolated @PipArgs
        if ($LASTEXITCODE -ne 0) {
            Write-Host "  pip install of $What from PyPI failed (code $LASTEXITCODE), retrying with the Tsinghua mirror ..." -ForegroundColor Yellow
            & $embeddedPy -B -m pip --isolated @PipArgs --index-url "https://pypi.tuna.tsinghua.edu.cn/simple"
            if ($LASTEXITCODE -ne 0) { throw "pip install $What failed with code $LASTEXITCODE" }
        }
    }

    $pipCommon = @("install", "--no-compile", "--no-cache-dir", "--no-warn-script-location")
    Install-PipPackages "requirements-desktop.txt" ($pipCommon + @("-r", (Join-Path $work "requirements-desktop.txt")))

    # Keep MCP's independently resolved SDK out of Lib/site-packages and python*._pth.
    # Only the stdio process adds this directory. Solver and API continue using the desktop pins.
    $sdkPackages = Join-Path $StagingRuntimeDir "bo-mcp"
    $sdkRequirements = Join-Path $work "tools\bo_mcp\requirements.txt"
    Install-PipPackages "BO MCP SDK" ($pipCommon + @("--target", $sdkPackages, "--only-binary=:all:",
        "--no-warn-conflicts", "-r", $sdkRequirements))

    # 选装的 PyTorch（requirements-addons-nn.txt 钉的 torch 2.11.0）要求 setuptools<82，get-pip 装进来的是最新版。
    # 组件目录排在运行时后面、盖不过它，不降的话第一次启动时 PyTorch 装不上；改了 torch 的版本就同步改这里（12-13）
    Install-PipPackages "setuptools<82 for the PyTorch add-on" ($pipCommon + @("setuptools<82"))

    # Verify core backend imports inside the embedded runtime
    Write-Host "  Verifying embedded runtime imports..."
    & $embeddedPy -B -c "import fastapi, uvicorn, pydantic, sqlalchemy, psutil, PIL, pypdf, numpy, scipy, pandas, openpyxl, sklearn, skopt, geatpy, langchain_core, langchain_openai, langgraph; print('EMBEDDED_PY_OK')"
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

    & $builder -I -B $PayloadTool trim $work
    if ($LASTEXITCODE -ne 0) { throw "Unable to trim the embedded runtime" }
    & $embeddedPy -B -m pip --isolated check
    if ($LASTEXITCODE -ne 0) { throw "Embedded Python package requirements conflict" }
    & $embeddedPy -B -X utf8 $PayloadTool smoke $work --version $Version
    if ($LASTEXITCODE -ne 0) { throw "Staged desktop application failed startup checks" }
    & $builder -I -B $PayloadTool verify $work
    if ($LASTEXITCODE -ne 0) { throw "Private or unexpected file in package" }

    # 4. Build Tauri 2 Windows NSIS installer
    Write-Host "[4/5] Building Tauri 2 Windows NSIS installer..." -ForegroundColor Yellow
    if (-not $env:CARGO_TARGET_DIR) {
        if ($env:GITHUB_ACTIONS -eq "true") {
            $env:CARGO_TARGET_DIR = Join-Path $RepoRoot "desktop\src-tauri\target"
        } else {
            $env:CARGO_TARGET_DIR = & (Join-Path $PSScriptRoot "resolve_cargo_target.ps1")
        }
    }
    $env:CARGO_TARGET_DIR = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($env:CARGO_TARGET_DIR)
    $flags = @()
    if ($oldFlags) { $flags += $oldFlags }
    elseif ($env:RUSTFLAGS) { $flags += $env:RUSTFLAGS.Split(" ", [StringSplitOptions]::RemoveEmptyEntries) }
    # Keep crate source and panic strings independent of local absolute paths.
    foreach ($prefix in @($env:USERPROFILE, $env:CARGO_HOME, $env:RUSTUP_HOME, $RepoRoot, $env:CARGO_TARGET_DIR, $tempRoot.TrimEnd('\'))) {
        if ($prefix) { $flags += "--remap-path-prefix=$prefix=/build" }
    }
    $env:CARGO_ENCODED_RUSTFLAGS = $flags -join [char]31
    $buildStarted = [DateTime]::UtcNow.AddSeconds(-2)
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
    $targetBase = $env:CARGO_TARGET_DIR
    $nsisDir = Join-Path $targetBase "release\bundle\nsis"
    $builtExe = Get-Item -LiteralPath (Join-Path $nsisDir "HPM-OPT Lab_$($Version)_x64-setup.exe")
    if ($builtExe.LastWriteTimeUtc -lt $buildStarted -or $builtExe.Length -eq 0) {
        throw "NSIS did not produce a fresh installer for $Version"
    }
    & $builder -I -B $PayloadTool shell $work --binary (Join-Path $targetBase "release\hpm-opt-desktop.exe")
    if ($LASTEXITCODE -ne 0) { throw "Build path leaked into desktop binary" }

    # 5. Package release outputs + manifests (GitHub + Gitee)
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

    if ($PatchFrom.Count) {
        $patchTool = Join-Path $RepoRoot "tools\build_patches.py"
        $patchArgs = @("--output", $OutputDir, "--version", $Version, "--from-versions", ($PatchFrom -join ","))
        if ($BaseDir) { $patchArgs += @("--base-dir", $BaseDir) }
        if ($SevenZip) { $patchArgs += @("--seven-zip", $SevenZip) }
        $signer = $null
        foreach ($candidate in @($builder, "python")) {
            & $candidate -B -c "import importlib.util, importlib.metadata, sys; sys.exit(0 if importlib.util.find_spec('cryptography') and int(importlib.metadata.version('cryptography').split('.')[0]) >= 40 else 1)"
            if ($LASTEXITCODE -eq 0) { $signer = $candidate; break }
        }
        if (-not $signer) { throw "Install cryptography >= 40 in the release Python environment first." }
        try {
            $env:HPM_UPDATE_SIGNING_KEY = $signingKey
            & $signer -B -X utf8 $patchTool @patchArgs
            if ($LASTEXITCODE -ne 0) { throw "Unable to build and sign desktop patches" }
        } finally {
            Remove-Item Env:HPM_UPDATE_SIGNING_KEY -ErrorAction SilentlyContinue
        }
        & $signer -B -X utf8 (Join-Path $RepoRoot "tools\check_release.py") --folder $OutputDir --version $Version --require-signature
        if ($LASTEXITCODE -ne 0) { throw "Invalid signed desktop release" }
    }

    Write-Host ""
    Write-Host "========================================================" -ForegroundColor Green
    Write-Host " Release build complete!" -ForegroundColor Green
    Write-Host "   Installer : $releaseExePath ($sizeMb MB)" -ForegroundColor Green
    Write-Host "   SHA256    : $sha256" -ForegroundColor Green
    Write-Host "   Manifests : latest.json & latest-gitee.json" -ForegroundColor Green
    Write-Host "========================================================" -ForegroundColor Green
}

New-Item -ItemType Directory -Path $work -ErrorAction Stop | Out-Null
# Keep npm, package installers, Rust and smoke tests out of the signing environment.
$signingKey = $env:HPM_UPDATE_SIGNING_KEY
try {
    Remove-Item Env:HPM_UPDATE_SIGNING_KEY -ErrorAction SilentlyContinue
    Build-DesktopRelease
} finally {
    if ($null -ne $signingKey) { $env:HPM_UPDATE_SIGNING_KEY = $signingKey }
    $env:CARGO_TARGET_DIR = $oldTarget
    $env:CARGO_ENCODED_RUSTFLAGS = $oldFlags
    foreach ($v in $oldVite) { [Environment]::SetEnvironmentVariable($v.Name, $v.Value, "Process") }
    $folder = Get-Item -LiteralPath $work -Force -ErrorAction SilentlyContinue
    if ($folder -and $folder.Parent.FullName.TrimEnd('\') -eq $tempRoot.TrimEnd('\') -and
        $folder.Name -match '^hpm-[0-9a-f]{12}$' -and
        -not ($folder.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        Remove-Item -LiteralPath $folder.FullName -Recurse -Force
    }
}
