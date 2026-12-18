<#
.SYNOPSIS
  Install or uninstall the AETHER Chrome native messaging host (Windows, user scope).

.DESCRIPTION
  Registers com.aether.browser for Google Chrome under HKCU (no admin required):
    1. Compiles native_host\launcher.cs -> %LOCALAPPDATA%\AETHER\native-host\aether-native-host.exe
       (uses the in-box .NET Framework csc.exe; no extra toolchain needed)
    2. Writes launcher.cfg (python + host script paths) next to the launcher
    3. Writes the Chrome host manifest with allowed_origins pinned to the
       AETHER extension ID (Chrome will refuse any other extension)
    4. Points HKCU\Software\Google\Chrome\NativeMessagingHosts\com.aether.browser
       at the manifest

  After running this script, load the unpacked extension from chrome_extension\
  (chrome://extensions -> Developer mode -> Load unpacked). The bridge connects
  automatically once both the AETHER backend and Chrome are running.

.PARAMETER Uninstall
  Remove the registry entry and installed host files.

.PARAMETER PythonPath
  Python executable for the host. Defaults to the repository .venv interpreter.

.PARAMETER ExtensionId
  Pinned AETHER extension ID allowed to talk to the host.

.EXAMPLE
  .\native_host\install_native_host.ps1
.EXAMPLE
  .\native_host\install_native_host.ps1 -Uninstall
#>
#Requires -Version 5.1
[CmdletBinding()]
param(
    [switch]$Uninstall,
    [string]$PythonPath,
    [string]$ExtensionId = 'lkdkkobmdaklkfdpoahfnfbkommbicpi'
)

$ErrorActionPreference = 'Stop'
$HostPackageName = 'com.aether.browser'
$RepoRoot = Split-Path -Parent $PSScriptRoot
$InstallDir = Join-Path $env:LOCALAPPDATA 'AETHER\native-host'
$ManifestPath = Join-Path $InstallDir "$HostPackageName.json"
$RegistryPath = "HKCU:\Software\Google\Chrome\NativeMessagingHosts\$HostPackageName"

function Test-ValidExtensionId([string]$Id) {
    return $Id -match '^[a-p]{32}$'
}

if (-not (Test-ValidExtensionId $ExtensionId)) {
    throw "ExtensionId must be 32 chars of a-p (got '$ExtensionId')."
}

if ($Uninstall) {
    if (Test-Path $RegistryPath) {
        Remove-Item -Path $RegistryPath -Recurse -Force
        Write-Host "Removed registry key $RegistryPath"
    }
    if (Test-Path $InstallDir) {
        Remove-Item -Path $InstallDir -Recurse -Force
        Write-Host "Removed $InstallDir"
    }
    Write-Host 'AETHER native messaging host uninstalled. The Chrome extension (Load unpacked) can remain.'
    exit 0
}

# --- Preconditions -----------------------------------------------------------
if (-not $PythonPath) {
    $PythonPath = Join-Path $RepoRoot '.venv\Scripts\python.exe'
}
if (-not (Test-Path -LiteralPath $PythonPath)) {
    throw "Python executable not found: $PythonPath (create the venv or pass -PythonPath)."
}
$HostScript = Join-Path $PSScriptRoot 'aether_native_host.py'
if (-not (Test-Path -LiteralPath $HostScript)) {
    throw "Host script not found: $HostScript"
}
$LauncherSource = Join-Path $PSScriptRoot 'launcher.cs'
if (-not (Test-Path -LiteralPath $LauncherSource)) {
    throw "Launcher source not found: $LauncherSource"
}

$cscCandidates = @(
    (Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'),
    (Join-Path $env:WINDIR 'Microsoft.NET\Framework\v4.0.30319\csc.exe')
)
$csc = $cscCandidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
if (-not $csc) {
    throw 'csc.exe not found (.NET Framework 4.x required to compile the native host launcher).'
}

# --- Build -------------------------------------------------------------------
New-Item -ItemType Directory -Path $InstallDir -Force | Out-Null
$LauncherExe = Join-Path $InstallDir 'aether-native-host.exe'
$LauncherOut = & $csc /nologo /optimize+ /target:exe "/out:$LauncherExe" $LauncherSource 2>&1
if ($LASTEXITCODE -ne 0) {
    throw "csc.exe failed to compile launcher.cs:`n$LauncherOut"
}
Write-Host "Compiled launcher -> $LauncherExe"

$cfgLines = @($PythonPath, $HostScript)
[IO.File]::WriteAllLines((Join-Path $InstallDir 'launcher.cfg'), $cfgLines, (New-Object Text.UTF8Encoding($false)))

# --- Chrome host manifest ----------------------------------------------------
$manifest = @{
    name            = $HostPackageName
    description     = 'AETHER browser bridge (local assistant control of Chrome)'
    path            = $LauncherExe
    type            = 'stdio'
    allowed_origins = @("chrome-extension://$ExtensionId/")
} | ConvertTo-Json -Depth 4
# Chrome expects UTF-8 without BOM and native messaging names are ASCII.
[IO.File]::WriteAllText($ManifestPath, $manifest, (New-Object Text.UTF8Encoding($false)))
# Chrome reports "Specified native messaging host not found" when a required
# manifest field (name, description, path, type=stdio, allowed_origins) is
# missing or malformed, so validate exactly what was written.
$written = Get-Content -LiteralPath $ManifestPath -Raw | ConvertFrom-Json
$origins = @($written.allowed_origins)
if ($written.name -ne $HostPackageName -or $written.type -ne 'stdio' -or
    $written.path -ne $LauncherExe -or
    $origins.Count -ne 1 -or $origins[0] -ne "chrome-extension://$ExtensionId/") {
    throw "Chrome native host manifest failed validation: $ManifestPath"
}
Write-Host "Wrote manifest -> $ManifestPath"

# --- Registry (HKCU, per-user, no admin) ------------------------------------
if (-not (Test-Path 'HKCU:\Software\Google\Chrome\NativeMessagingHosts')) {
    New-Item -Path 'HKCU:\Software\Google\Chrome\NativeMessagingHosts' -Force | Out-Null
}
if (-not (Test-Path $RegistryPath)) {
    New-Item -Path $RegistryPath -Force | Out-Null
}
Set-ItemProperty -Path $RegistryPath -Name '(default)' -Value $ManifestPath -Type String
Write-Host "Registered $HostPackageName -> $ManifestPath"

# --- Verify ------------------------------------------------------------------
# The host exits 2 when AETHER_API_TOKEN is missing/placeholder: that is a
# warning at install time (the backend needs it, not the registration itself).
$previousEap = $ErrorActionPreference
$ErrorActionPreference = 'Continue'
$check = & $PythonPath $HostScript --check 2>&1 | Out-String
$checkExit = $LASTEXITCODE
$ErrorActionPreference = $previousEap
if ($checkExit -ne 0) {
    Write-Warning "Host configuration check failed (exit $checkExit). Set a random AETHER_API_TOKEN (>=32 chars) in .env before starting the backend."
} else {
    Write-Host "Host check: $($check.Trim())"
}

Write-Host ''
Write-Host 'AETHER native messaging host installed.'
Write-Host 'Next steps:'
Write-Host '  1. Start the AETHER backend (.venv\Scripts\uvicorn app.main_enhanced:app --port 8000)'
Write-Host "  2. chrome://extensions -> Developer mode -> Load unpacked -> $(Join-Path $RepoRoot 'chrome_extension')"
Write-Host '  3. Open the AETHER side panel from the toolbar; the status dot turns green when connected.'
