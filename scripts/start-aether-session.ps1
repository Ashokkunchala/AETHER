#Requires -Version 5.1
<#
.SYNOPSIS
    Open the AETHER terminal assistant in a new PowerShell window.

.DESCRIPTION
    Terminal-only sign-in/session launcher. It starts the floating robot
    terminal (`scripts\start-aether-terminal.ps1`); no HTTP backend is started
    and no browser is opened. The optional API backend remains available via
    `aether serve` for Android/remote clients.

.PARAMETER Call
    Dial a live Gemini voice call as soon as the terminal opens.

.PARAMETER NoLaptop
    Hide the laptop CPU/RAM/battery/disk gauge.
#>
[CmdletBinding()]
param(
    [switch]$Call,
    [switch]$NoLaptop
)

$ErrorActionPreference = "Stop"

$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$pythonExe = Join-Path $root ".venv\Scripts\python.exe"
$envFile = Join-Path $root ".env"
$terminalScript = Join-Path $root "scripts\start-aether-terminal.ps1"

if (-not (Test-Path -LiteralPath $pythonExe)) {
    throw "AETHER environment missing. Run INSTALL-AETHER.ps1 again."
}
if (-not (Test-Path -LiteralPath $envFile)) {
    throw "AETHER .env missing. Run INSTALL-AETHER.ps1 again."
}
if (-not (Test-Path -LiteralPath $terminalScript)) {
    throw "Missing terminal launcher: $terminalScript"
}

$terminalArgs = '-NoExit -NoProfile -ExecutionPolicy Bypass -File "' + $terminalScript + '"'
if ($Call) { $terminalArgs += " -Call" }
if ($NoLaptop) { $terminalArgs += " -NoLaptop" }
Start-Process -FilePath "powershell.exe" -ArgumentList $terminalArgs -WorkingDirectory $root
