<#
.SYNOPSIS
    HPM-OPT Lab 独立隔离沙盒桌面端预览脚本
.DESCRIPTION
    使用本地源码和开发 Python 环境预览生产模式桌面窗口。
    - 使用独立临时数据目录（数据库、设置、窗口状态、日志全部隔离）
    - 由 Tauri 桌面壳自动拉起隐藏的 Python 生产模式后端（随机空闲端口 + 静态 dist/）
    - 完整体验莱茵生命风格启动画面、首次启动 CST + 数据库配置向导、托盘驻留与多分辨率适配
.EXAMPLE
    .\desktop\run_sandbox.ps1
    .\desktop\run_sandbox.ps1 -KeepData
    .\desktop\run_sandbox.ps1 -RebuildFrontend
#>
param(
    [string]$SandboxDir = "",
    [switch]$KeepData,
    [switch]$RebuildFrontend,
    [switch]$RebuildShell,
    [switch]$Release
)

$ErrorActionPreference = "Stop"

$DesktopDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = Split-Path -Parent $DesktopDir
$FrontendDir = Join-Path $RepoRoot "hpm-frontend"
$DistIndex = Join-Path $RepoRoot "dist\index.html"
$TauriDir = Join-Path $DesktopDir "src-tauri"
$VenvPython = Join-Path $RepoRoot ".venv\Scripts\python.exe"

if (-not (Test-Path $VenvPython)) {
    $VenvPython = "python"
}

$CargoBin = Join-Path $env:USERPROFILE ".cargo\bin"
if ((Test-Path $CargoBin) -and ($env:PATH -notlike "*$CargoBin*")) {
    $env:PATH = "$CargoBin;$env:PATH"
}
if ([string]::IsNullOrWhiteSpace($env:CARGO_TARGET_DIR)) {
    $env:CARGO_TARGET_DIR = Join-Path $env:LOCALAPPDATA "HPM_Opt_Build\target"
}

# 1. Ensure production frontend dist/ exists
if ($RebuildFrontend -or (-not (Test-Path $DistIndex))) {
    Write-Host "[1/3] 正在构建前端静态产物 (dist/)..." -ForegroundColor Yellow
    Push-Location $FrontendDir
    try {
        & npm run build
        if ($LASTEXITCODE -ne 0) {
            throw "前端构建失败 (exit $LASTEXITCODE)"
        }
    } finally {
        Pop-Location
    }
} else {
    Write-Host "[1/3] 复用已有前端静态产物：$DistIndex" -ForegroundColor Green
}

# 2. Ensure desktop shell exe is compiled
$ProfileDir = if ($Release) { "release" } else { "debug" }
$DesktopExe = Join-Path $env:CARGO_TARGET_DIR "$ProfileDir\hpm-opt-desktop.exe"

if ($RebuildShell -or (-not (Test-Path $DesktopExe))) {
    Write-Host "[2/3] 正在编译 Tauri 2 桌面壳 ($ProfileDir)..." -ForegroundColor Yellow
    Push-Location $TauriDir
    try {
        if ($Release) {
            & cargo build --release
        } else {
            & cargo build
        }
        if ($LASTEXITCODE -ne 0) {
            throw "Rust 桌面壳编译失败 (exit $LASTEXITCODE)"
        }
    } finally {
        Pop-Location
    }
} else {
    Write-Host "[2/3] 复用已编译桌面壳：$DesktopExe" -ForegroundColor Green
}

# 3. Prepare isolated sandbox directory
$AutoCreated = $false
if ([string]::IsNullOrWhiteSpace($SandboxDir)) {
    $Stamp = [Guid]::NewGuid().ToString("N")
    $SandboxDir = Join-Path $env:TEMP "hpm_desktop_sandbox_$Stamp"
    $AutoCreated = $true
}

$DataDir = Join-Path $SandboxDir "data"
$AddonsDir = Join-Path $SandboxDir "addons"
$BootstrapFile = Join-Path $SandboxDir "bootstrap.json"
$SettingsFile = Join-Path $DataDir "settings.json"

New-Item -ItemType Directory -Path $DataDir -Force | Out-Null
New-Item -ItemType Directory -Path $AddonsDir -Force | Out-Null

$BootstrapPayload = @{
    data_dir   = $DataDir
    addons_dir = $AddonsDir
    sandbox    = $true
} | ConvertTo-Json -Depth 3
Set-Content -Path $BootstrapFile -Value $BootstrapPayload -Encoding UTF8

Write-Host ""
Write-Host "========================================================" -ForegroundColor Cyan
Write-Host "  HPM-OPT Lab · 独立隔离沙盒桌面预览" -ForegroundColor Cyan
Write-Host "========================================================" -ForegroundColor Cyan
Write-Host "  沙盒目录 : $SandboxDir" -ForegroundColor Gray
Write-Host "  沙盒日志 : $DataDir\logs\backend.log" -ForegroundColor Gray
Write-Host "  退出清理 : $(if ($KeepData -or (-not $AutoCreated)) { '保留沙盒数据' } else { '退出后自动删除沙盒目录' })" -ForegroundColor Gray
Write-Host "  数据位置 : 本次预览使用上面指定的沙盒数据库和设置" -ForegroundColor Green
Write-Host ""

# Build isolated environment (explicitly clear dev hot-reload flags)
$prevVars = @{}
$varsToClear = @("HPM_DESKTOP_DEV", "HPM_DEV_URL", "HPM_PORT", "HPM_HOST")
$varsToSet = @{
    "HPM_DESKTOP_MODE"   = "1"
    "HPM_PRODUCTION"     = "1"
    "HPM_APP_DIR"        = $RepoRoot
    "HPM_PYTHON_EXE"     = $VenvPython
    "HPM_DATA_DIR"       = $DataDir
    "HPM_BOOTSTRAP_FILE" = $BootstrapFile
    "HPM_SETTINGS_FILE"  = $SettingsFile
}

foreach ($k in ($varsToClear + $varsToSet.Keys)) {
    $prevVars[$k] = [Environment]::GetEnvironmentVariable($k, "Process")
}

try {
    foreach ($k in $varsToClear) {
        [Environment]::SetEnvironmentVariable($k, $null, "Process")
    }
    foreach ($kv in $varsToSet.GetEnumerator()) {
        [Environment]::SetEnvironmentVariable($kv.Key, $kv.Value, "Process")
    }

    Write-Host "[3/3] 正在拉起独立桌面窗口（退出请点击托盘“彻底退出”或关闭窗口）..." -ForegroundColor Yellow
    $proc = Start-Process -FilePath $DesktopExe -WorkingDirectory $RepoRoot -PassThru
    $proc.WaitForExit()
    Write-Host "桌面端沙盒已退出（退出码: $($proc.ExitCode)）。" -ForegroundColor Cyan
} finally {
    foreach ($kv in $prevVars.GetEnumerator()) {
        [Environment]::SetEnvironmentVariable($kv.Key, $kv.Value, "Process")
    }

    if ($AutoCreated -and (-not $KeepData)) {
        Start-Sleep -Milliseconds 400
        try {
            $folder = Get-Item -LiteralPath $SandboxDir -Force -ErrorAction Stop
            if ($folder.Parent.FullName -ne [IO.Path]::GetFullPath($env:TEMP).TrimEnd('\') -or
                $folder.Name -ne "hpm_desktop_sandbox_$Stamp" -or
                ($folder.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
                throw "Unexpected sandbox path, leaving it intact."
            }
            Remove-Item -LiteralPath $folder.FullName -Recurse -Force -ErrorAction Stop
            Write-Host "已自动清理临时沙盒目录：$SandboxDir" -ForegroundColor DarkGray
        } catch {
            Write-Host "提示：临时沙盒目录未能完全删除，可手动清理：$SandboxDir" -ForegroundColor DarkYellow
        }
    } else {
        Write-Host "沙盒目录已保留，可查看配置与日志：$SandboxDir" -ForegroundColor Green
    }
}
