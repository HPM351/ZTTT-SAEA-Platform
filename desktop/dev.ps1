<#
.SYNOPSIS
    HPM-OPT Lab 桌面端热重载开发启动脚本（方法 1）
.DESCRIPTION
    一键启动桌面壳窗口并连接本地热重载环境：
    - 前端 Vue/CSS/Naive UI：通过 Vite HMR 毫秒级热更新（不重启窗口）
    - 后端 Python/FastAPI：自动监听代码改动重载（不重启桌面窗口）
    - 如果你已经在 PyCharm 中启动了 8000 后端，或已手动启动 5173 前端，本脚本会自动复用且退出时不关闭它们。
.EXAMPLE
    .\desktop\dev.ps1
    .\desktop\dev.ps1 -RebuildShell
#>
param(
    [int]$BackendPort = 8000,
    [int]$VitePort = 5173,
    [switch]$Release,
    [switch]$RebuildShell,
    [switch]$NoReloadBackend
)

$ErrorActionPreference = "Stop"

$DesktopDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = Split-Path -Parent $DesktopDir
$FrontendDir = Join-Path $RepoRoot "hpm-frontend"
$TauriDir = Join-Path $DesktopDir "src-tauri"
$VenvPython = Join-Path $RepoRoot ".venv\Scripts\python.exe"
$LauncherLog = Join-Path $env:TEMP "hpm_desktop_dev_launcher.log"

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

function Show-LauncherError {
    param([string]$Message)
    try {
        Set-Content -Path $LauncherLog -Value ("[{0}] {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $Message) -Encoding UTF8
    } catch {}
    try {
        $ws = New-Object -ComObject WScript.Shell
        $null = $ws.Popup("HPM-OPT Lab 热重载模式启动失败：`n`n$Message`n`n详情日志：$LauncherLog", 0, "HPM-OPT Lab 启动提示", 16)
    } catch {}
}

function Test-HttpAlive {
    param([string]$Url)
    try {
        $resp = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 1 -ErrorAction Stop
        return ($resp.StatusCode -lt 500)
    } catch {
        if ($_.Exception.Response) {
            try {
                return ([int]$_.Exception.Response.StatusCode -lt 500)
            } catch {}
        }
        return $false
    }
}

function Stop-ProcessTree {
    param([int]$ProcessId)
    if ($ProcessId -le 0) { return }
    try {
        & taskkill /PID $ProcessId /T /F 2>$null | Out-Null
    } catch {}
}

function Test-ShellNeedsRebuild {
    param([string]$ExePath)
    if (-not (Test-Path $ExePath)) { return $true }
    $exeTime = (Get-Item $ExePath).LastWriteTimeUtc
    $watchPaths = @(
        (Join-Path $TauriDir "src"),
        (Join-Path $TauriDir "capabilities"),
        (Join-Path $TauriDir "icons"),
        (Join-Path $DesktopDir "splash"),
        (Join-Path $TauriDir "Cargo.toml"),
        (Join-Path $TauriDir "build.rs"),
        (Join-Path $TauriDir "tauri.conf.json")
    )
    foreach ($p in $watchPaths) {
        if (-not (Test-Path $p)) { continue }
        $item = Get-Item $p
        if ($item.PSIsContainer) {
            $newer = Get-ChildItem -Path $p -File -Recurse -ErrorAction SilentlyContinue |
                Where-Object { $_.LastWriteTimeUtc -gt $exeTime } |
                Select-Object -First 1
            if ($newer) { return $true }
        } else {
            if ($item.LastWriteTimeUtc -gt $exeTime) { return $true }
        }
    }
    return $false
}

$spawnedBackend = $null
$spawnedVite = $null

$BackendHealthUrl = "http://127.0.0.1:$BackendPort/api/health"
$ViteUrl = "http://127.0.0.1:$VitePort"

try {
    # 1. Backend FastAPI (reuse existing if PyCharm / terminal already started it)
    if (Test-HttpAlive $BackendHealthUrl) {
        Write-Host "[1/3] 复用已有后端：$BackendHealthUrl" -ForegroundColor Green
    } else {
        Write-Host "[1/3] 正在启动本地 FastAPI 后端 (127.0.0.1:$BackendPort)..." -ForegroundColor Yellow
        $backendArgs = @("-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", "$BackendPort")
        if (-not $NoReloadBackend) {
            # Note: Do NOT pass wildcard "desktop/*" here; Click/Python on Windows glob-expands it into extra args.
            $backendArgs += @(
                "--reload",
                "--reload-exclude", "desktop",
                "--reload-exclude", "hpm-frontend",
                "--reload-exclude", "dist",
                "--reload-exclude", "backups",
                "--reload-exclude", "task_projects",
                "--reload-exclude", "logs",
                "--reload-exclude", ".venv"
            )
        }
        $spawnedBackend = Start-Process -FilePath $VenvPython `
            -ArgumentList $backendArgs `
            -WorkingDirectory $RepoRoot `
            -WindowStyle Hidden `
            -PassThru

        $deadline = (Get-Date).AddSeconds(30)
        while ((Get-Date) -lt $deadline) {
            if ($spawnedBackend.HasExited) {
                throw "后端进程意外退出（退出码: $($spawnedBackend.ExitCode)），请检查端口 $BackendPort 或单独运行 python main.py 排查。"
            }
            if (Test-HttpAlive $BackendHealthUrl) {
                break
            }
            Start-Sleep -Milliseconds 250
        }
        if (-not (Test-HttpAlive $BackendHealthUrl)) {
            throw "等待后端就绪超时 ($BackendHealthUrl)。"
        }
        Write-Host "      后端已就绪：$BackendHealthUrl" -ForegroundColor Green
    }

    # 2. Frontend Vite HMR dev server
    if (Test-HttpAlive $ViteUrl) {
        Write-Host "[2/3] 复用已有 Vite 热更新服务器：$ViteUrl" -ForegroundColor Green
    } else {
        Write-Host "[2/3] 正在启动 Vite 前端热更新服务器 ($ViteUrl)..." -ForegroundColor Yellow
        $viteCmd = "npm run dev -- --host 127.0.0.1 --port $VitePort --strictPort"
        $spawnedVite = Start-Process -FilePath "cmd.exe" `
            -ArgumentList @("/c", $viteCmd) `
            -WorkingDirectory $FrontendDir `
            -WindowStyle Hidden `
            -PassThru

        $deadline = (Get-Date).AddSeconds(25)
        while ((Get-Date) -lt $deadline) {
            if ($spawnedVite.HasExited) {
                throw "Vite 进程意外退出（退出码: $($spawnedVite.ExitCode)）。"
            }
            if (Test-HttpAlive $ViteUrl) {
                break
            }
            Start-Sleep -Milliseconds 250
        }
        if (-not (Test-HttpAlive $ViteUrl)) {
            throw "等待 Vite 就绪超时 ($ViteUrl)。"
        }
        Write-Host "      Vite HMR 已就绪：$ViteUrl" -ForegroundColor Green
    }

    # 3. Build Tauri shell only when needed, then launch directly for instant startup
    $ProfileDir = if ($Release) { "release" } else { "debug" }
    $DesktopExe = Join-Path $env:CARGO_TARGET_DIR "$ProfileDir\hpm-opt-desktop.exe"

    if ($RebuildShell -or (Test-ShellNeedsRebuild $DesktopExe)) {
        if (-not (Get-Command cargo -ErrorAction SilentlyContinue)) {
            throw "未找到 cargo，请确认 Rust 工具链已安装并加入 PATH。"
        }
        Write-Host "[3/3] 检测到桌面壳源码有更新，正在增量编译..." -ForegroundColor Yellow
        Push-Location $TauriDir
        try {
            if ($Release) {
                & cargo build --release
            } else {
                & cargo build
            }
            if ($LASTEXITCODE -ne 0) {
                throw "Rust 桌面壳编译失败（退出码: $LASTEXITCODE）。如果已有桌面窗口在运行，请先从托盘彻底退出后重试。"
            }
        } finally {
            Pop-Location
        }
    }

    $env:HPM_DESKTOP_DEV = "1"
    $env:HPM_DEV_URL = $ViteUrl
    $env:HPM_PORT = "$BackendPort"
    $env:HPM_APP_DIR = $RepoRoot
    $env:HPM_PYTHON_EXE = $VenvPython

    Write-Host "[3/3] 正在启动 HPM-OPT Lab 桌面窗口..." -ForegroundColor Green
    $proc = Start-Process -FilePath $DesktopExe -WorkingDirectory $RepoRoot -PassThru
    $proc.WaitForExit()
} catch {
    $errMsg = $_.Exception.Message
    Write-Error $errMsg
    Show-LauncherError $errMsg
    exit 1
} finally {
    # Clean up ONLY processes started by this script
    if ($spawnedVite -and (-not $spawnedVite.HasExited)) {
        Stop-ProcessTree -ProcessId $spawnedVite.Id
    }
    if ($spawnedBackend -and (-not $spawnedBackend.HasExited)) {
        Stop-ProcessTree -ProcessId $spawnedBackend.Id
    }
}
