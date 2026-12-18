#Requires -Version 5.1
<#
.SYNOPSIS
    Install the global terminal command `aether` for this Windows user.

.DESCRIPTION
    Creates lightweight launchers that run this AETHER checkout's virtual
    environment and aether_cli.py from any directory:

      aether.cmd  Windows PowerShell and CMD (resolved through PATHEXT)
      aether      Git Bash / MSYS POSIX shells

    The launcher directory is placed first in the per-user PATH using the
    registry-backed environment API (never `setx`, which truncates PATH at
    1024 characters). New terminals pick up the command automatically; an
    already-open terminal needs a restart or the printed session refresh.

    The launchers always run the terminal interface; no browser UI or HTTP
    backend is started. Use `aether` for the floating robot terminal, or
    `aether --help` for all terminal commands.

.PARAMETER Remove
    Remove the launchers and take the launcher directory out of the per-user PATH.

.PARAMETER BinDir
    Override the launcher directory. Defaults to:
    %LOCALAPPDATA%\Programs\AETHER\bin

.EXAMPLE
    .\scripts\install-aether-terminal.ps1

.EXAMPLE
    .\scripts\install-aether-terminal.ps1 -Remove
#>
[CmdletBinding()]
param(
    [switch]$Remove,
    [string]$BinDir = ""
)

$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$pythonExe = Join-Path $root ".venv\Scripts\python.exe"
$cli = Join-Path $root "aether_cli.py"

if ([string]::IsNullOrWhiteSpace($BinDir)) {
    if ([string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
        throw "LOCALAPPDATA is not set. Pass -BinDir with a writable directory."
    }
    $BinDir = Join-Path $env:LOCALAPPDATA "Programs\AETHER\bin"
}
$BinDir = [System.IO.Path]::GetFullPath($BinDir).TrimEnd('\')
if ([string]::IsNullOrWhiteSpace($BinDir) -or $BinDir -match '^[A-Za-z]:$') {
    throw "Refusing to use a drive root as the launcher directory: '$BinDir'."
}

function Test-SamePathEntry {
    param([string]$Left, [string]$Right)
    if ([string]::IsNullOrWhiteSpace($Left) -or [string]::IsNullOrWhiteSpace($Right)) { return $false }
    return [string]::Equals($Left.Trim().TrimEnd('\'), $Right.Trim().TrimEnd('\'), [System.StringComparison]::OrdinalIgnoreCase)
}

function Get-UserPathEntries {
    $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
    if ([string]::IsNullOrWhiteSpace($userPath)) { return @() }
    return @($userPath -split ';' | Where-Object { -not [string]::IsNullOrWhiteSpace($_) })
}

function Remove-BinDirFromUserPath {
    $entries = @(Get-UserPathEntries)
    $kept = @($entries | Where-Object { -not (Test-SamePathEntry $_ $BinDir) })
    if ($kept.Count -eq $entries.Count) { return $false }
    [Environment]::SetEnvironmentVariable("Path", ($kept -join ';'), "User")
    return $true
}

function Add-BinDirToUserPath {
    $entries = @(Get-UserPathEntries)
    $kept = @($entries | Where-Object { -not (Test-SamePathEntry $_ $BinDir) })
    $updated = (@($BinDir) + $kept) -join ';'
    if ($updated -ne [Environment]::GetEnvironmentVariable("Path", "User")) {
        [Environment]::SetEnvironmentVariable("Path", $updated, "User")
    }
}

function ConvertTo-ShSingleQuoted {
    param([string]$Value)
    return "'" + $Value.Replace("'", "'\''") + "'"
}

# ------------------------------------------------------------------- remove
if ($Remove) {
    $removed = $false
    foreach ($name in @("aether.cmd", "aether.ps1", "aether")) {
        $path = Join-Path $BinDir $name
        if (Test-Path -LiteralPath $path -PathType Leaf) {
            Remove-Item -LiteralPath $path -Force
            Write-Host "Removed launcher: $path" -ForegroundColor Green
            $removed = $true
        }
    }
    if (Remove-BinDirFromUserPath) {
        Write-Host "Removed $BinDir from the per-user PATH." -ForegroundColor Green
        $removed = $true
    }
    if (Test-Path -LiteralPath $BinDir -PathType Container) {
        $remaining = @(Get-ChildItem -LiteralPath $BinDir -Force -ErrorAction SilentlyContinue)
        if ($remaining.Count -eq 0) {
            Remove-Item -LiteralPath $BinDir -Force
            Write-Host "Removed empty launcher directory: $BinDir" -ForegroundColor DarkGray
        }
    }
    if ($removed) {
        Write-Host "Global 'aether' command removed. Open a new terminal to refresh PATH." -ForegroundColor Green
    } else {
        Write-Host "Global 'aether' command is not installed in $BinDir." -ForegroundColor Yellow
    }
    return
}

# ------------------------------------------------------------------ install
if (-not (Test-Path -LiteralPath $pythonExe -PathType Leaf)) {
    throw "AETHER virtual environment not found at $pythonExe. Run .\scripts\setup-windows.ps1 or INSTALL-AETHER.ps1 first."
}
if (-not (Test-Path -LiteralPath $cli -PathType Leaf)) {
    throw "AETHER CLI not found at $cli."
}

New-Item -ItemType Directory -Force -Path $BinDir | Out-Null

$cmdPath = Join-Path $BinDir "aether.cmd"
$shPath = Join-Path $BinDir "aether"
$legacyPs1Path = Join-Path $BinDir "aether.ps1"

# CMD batch file. Double percent signs so cmd does not expand %NAME% in paths.
$batchPython = $pythonExe.Replace('%', '%%')
$batchCli = $cli.Replace('%', '%%')
$cmdContent = @(
    "@echo off",
    "setlocal",
    "`"$batchPython`" `"$batchCli`" %*",
    "exit /b %ERRORLEVEL%"
) -join "`r`n"
[System.IO.File]::WriteAllText($cmdPath, $cmdContent + "`r`n", [System.Text.Encoding]::Default)

# POSIX shell launcher for Git Bash / MSYS terminals.
$shPython = ConvertTo-ShSingleQuoted ($pythonExe.Replace('\', '/'))
$shCli = ConvertTo-ShSingleQuoted ($cli.Replace('\', '/'))
$shContent = @(
    "#!/usr/bin/env bash",
    "exec $shPython $shCli `"`$@`""
) -join "`n"
[System.IO.File]::WriteAllText($shPath, $shContent + "`n", (New-Object System.Text.UTF8Encoding($false)))

# A .ps1 shim is intentionally not installed: when a directory contains both
# aether.ps1 and aether.cmd, PowerShell prefers the .ps1 file, which fails on
# machines whose execution policy blocks scripts. aether.cmd works under both
# PowerShell and CMD without changing execution policy.
if (Test-Path -LiteralPath $legacyPs1Path -PathType Leaf) {
    Remove-Item -LiteralPath $legacyPs1Path -Force
}

Add-BinDirToUserPath

# Reflect the change in this process too (child processes and same-session checks).
$processEntries = @($env:Path -split ';' | Where-Object { -not [string]::IsNullOrWhiteSpace($_) -and -not (Test-SamePathEntry $_ $BinDir) })
$env:Path = (@($BinDir) + $processEntries) -join ';'

# Verify the generated launcher actually runs the terminal CLI.
$previous = $ErrorActionPreference
$ErrorActionPreference = "Continue"
try {
    $probeOutput = @(& $cmdPath --help 2>&1)
    $probeExit = $LASTEXITCODE
} finally {
    $ErrorActionPreference = $previous
}
if ($probeExit -ne 0) {
    throw "The installed launcher failed verification (exit $probeExit): $($probeOutput -join [Environment]::NewLine)"
}

Write-Host ""
Write-Host "Installed the global terminal command: aether" -ForegroundColor Green
Write-Host "  Launcher: $cmdPath" -ForegroundColor DarkGray
Write-Host "  POSIX:    $shPath (Git Bash)" -ForegroundColor DarkGray
Write-Host "  PATH:     $BinDir is first in your per-user PATH" -ForegroundColor DarkGray
Write-Host ""
Write-Host "Open a NEW terminal, change to any folder, and run:" -ForegroundColor Cyan
Write-Host "  aether           # floating robot terminal (press v for a voice call)" -ForegroundColor Cyan
Write-Host "  aether --help    # all terminal commands" -ForegroundColor Cyan
Write-Host ""
Write-Host "To refresh PATH in a terminal that was already open:" -ForegroundColor Yellow
Write-Host "  `$env:Path = '$BinDir;' + `$env:Path" -ForegroundColor DarkGray
Write-Host "Remove with: .\scripts\install-aether-terminal.ps1 -Remove" -ForegroundColor DarkGray
