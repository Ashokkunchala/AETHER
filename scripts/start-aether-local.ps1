#Requires -Version 5.1
<#
.SYNOPSIS
    Start the optional AETHER HTTP API backend with this checkout's virtual environment.

.DESCRIPTION
    Minimal, non-interactive launcher used by scripts and scheduled jobs. It runs
    uvicorn against app.main_enhanced:app from the repository's .venv and never
    starts a browser UI (there is none).

    Use scripts\start-windows.ps1 when you want the guarded launcher with
    idempotent "already running" detection and port-conflict diagnostics; use
    scripts\start-mobile.ps1 for the private-LAN HTTPS listener the Android app
    needs.

.PARAMETER Python
    Python interpreter to run. Defaults to <repo>\.venv\Scripts\python.exe.

.PARAMETER BindHost
    Bind address. Keep 127.0.0.1 unless a reviewed private-LAN TLS listener is
    intended. Do not bind 0.0.0.0 on an untrusted network.

.PARAMETER Port
    TCP port for the API. Default 8000.

.EXAMPLE
    .\scripts\start-aether-local.ps1

.EXAMPLE
    .\scripts\start-aether-local.ps1 -Port 8001

.EXAMPLE
    .\scripts\start-aether-local.ps1 -Python "C:\Python311\python.exe" -Port 8000
#>
[CmdletBinding()]
param(
    [string]$Python = "",
    [string]$BindHost = "127.0.0.1",
    [int]$Port = 8000
)

$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent $PSScriptRoot
if ([string]::IsNullOrWhiteSpace($Python)) {
    $Python = Join-Path $RepoRoot ".venv\Scripts\python.exe"
}
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
    throw "Python interpreter not found: $Python. Run .\scripts\setup-windows.ps1 first."
}

$envFile = Join-Path $RepoRoot ".env"
if (-not (Test-Path -LiteralPath $envFile -PathType Leaf)) {
    throw "AETHER .env not found at $envFile. Run .\scripts\setup-windows.ps1 first."
}

if ($Port -lt 1 -or $Port -gt 65535) {
    throw "Port must be between 1 and 65535 (received $Port)."
}

Set-Location -LiteralPath $RepoRoot

Write-Host "AETHER API backend: http://${BindHost}:${Port} (docs: /docs, WebSocket: /ws; no browser UI)" -ForegroundColor Cyan
Write-Host "The terminal assistant does not need this process; run 'aether' for the robot." -ForegroundColor DarkGray

& $Python -m uvicorn app.main_enhanced:app --host $BindHost --port $Port --no-access-log
exit $LASTEXITCODE
