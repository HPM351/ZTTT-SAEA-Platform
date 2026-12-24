[CmdletBinding()]
param(
    [string]$Project,
    [string]$Reference,
    [string]$HistoryDb,
    [string]$ExportDir,
    [string]$EnginePython,
    [string]$McpPython = (Join-Path $PSScriptRoot '.venv\Scripts\python.exe')
)

$ErrorActionPreference = 'Stop'
if (-not (Test-Path -LiteralPath $McpPython -PathType Leaf)) {
    throw "MCP Python not found. See tools/bo_mcp/README.md"
}
$arguments = @('-I', '-B', '-X', 'utf8', (Join-Path $PSScriptRoot 'server.py'))
if ($Project) {
    $arguments += @('--project', $Project)
    if ($Reference) { $arguments += @('--reference', $Reference) }
    if ($HistoryDb) { $arguments += @('--db', $HistoryDb) }
} else {
    if ($Reference) { throw 'Pass the reference JSON to inspect_project in workspace mode.' }
    $arguments += '--workspace'
    if ($HistoryDb) { $arguments += @('--history-db', $HistoryDb) }
}
if ($ExportDir) { $arguments += @('--export-dir', $ExportDir) }
if ($EnginePython) { $arguments += @('--engine-python', $EnginePython) }
& $McpPython @arguments
exit $LASTEXITCODE
