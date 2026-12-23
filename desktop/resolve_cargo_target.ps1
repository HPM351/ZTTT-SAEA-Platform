# Local builds and launchers must agree on the directory containing the desktop executable.
$ErrorActionPreference = "Stop"
if (-not [string]::IsNullOrWhiteSpace($env:CARGO_TARGET_DIR)) {
    return $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($env:CARGO_TARGET_DIR)
}

$repo = Split-Path -Parent $PSScriptRoot
if (Test-Path -LiteralPath (Join-Path $repo ".cargo\config.toml") -PathType Leaf) {
    # Resolve the checkout's Cargo config even when packaging sources in a temporary folder.
    Push-Location -LiteralPath (Join-Path $PSScriptRoot "src-tauri")
    try {
        $json = & cargo metadata --offline --no-deps --format-version 1
        if ($LASTEXITCODE -ne 0) { throw "Cannot resolve the desktop Cargo target directory." }
        $target = ($json | ConvertFrom-Json).target_directory
        if ([string]::IsNullOrWhiteSpace($target)) { throw "Cargo returned an empty target directory." }
        return $target
    } finally {
        Pop-Location
    }
}
return Join-Path $env:LOCALAPPDATA "HPM_Opt_Build\target"
