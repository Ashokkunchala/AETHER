#Requires -Version 5.1
<#
.SYNOPSIS
    Stop AETHER running on this Windows laptop.

.DESCRIPTION
    Stops, in order:
      1. The sign-in scheduled task "AETHER Personal AI" if it is currently running.
      2. The terminal assistant (start-aether-terminal.ps1 window and "aether_cli.py robot").
      3. The local backend (uvicorn app.main_enhanced, listening on 127.0.0.1:PORT).

    Only processes whose command line points at this AETHER folder (or the default
    install folder) are stopped. Other Python programs are never touched.
    Nothing is deleted. Logs, .env and data stay in place.

    Add -RemoveAutoStart to also remove the sign-in task and the Startup shortcut,
    so AETHER no longer starts when you sign in. Re-run INSTALL-AETHER.ps1 to restore it.

.PARAMETER RemoveAutoStart
    Also unregister the "AETHER Personal AI" task and delete AETHER.lnk from Startup.

.PARAMETER Port
    Backend port. Defaults to PORT from .env, else 8000.

.EXAMPLE
    .\scripts\stop-aether.ps1

.EXAMPLE
    .\scripts\stop-aether.ps1 -RemoveAutoStart

.EXAMPLE
    .\scripts\stop-aether.ps1 -WhatIf
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [switch]$RemoveAutoStart,
    [int]$Port = 0
)

$ErrorActionPreference = "Continue"

$taskName = "AETHER Personal AI"
$scriptRoot = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$installRoot = Join-Path $env:LOCALAPPDATA "Programs\AETHER"
$roots = @($scriptRoot)
if ($installRoot -and ($installRoot -ne $scriptRoot)) { $roots += $installRoot }

if ($Port -le 0) {
    $Port = 8000
    foreach ($r in $roots) {
        $envFile = Join-Path $r ".env"
        if (Test-Path -LiteralPath $envFile) {
            $line = Get-Content -LiteralPath $envFile | Where-Object { $_ -match '^\s*PORT=\d+' } | Select-Object -Last 1
            if ($line -and $line -match '^\s*PORT=(\d+)') { $Port = [int]$Matches[1]; break }
        }
    }
}

function Test-InAetherFolder {
    param([string]$Text)
    if ([string]::IsNullOrEmpty($Text)) { return $false }
    foreach ($r in $roots) {
        if ($Text.IndexOf($r, [System.StringComparison]::OrdinalIgnoreCase) -ge 0) { return $true }
    }
    return $false
}

function Stop-Pid {
    param([int]$ProcId, [string]$Label)
    if ($ProcId -eq $PID) { return $false }
    if ($PSCmdlet.ShouldProcess("$Label (PID $ProcId)", "Stop process")) {
        # No /F first: ask the process tree to close, then force if still alive.
        & taskkill.exe /PID $ProcId /T *> $null
        Start-Sleep -Milliseconds 800
        if (Get-Process -Id $ProcId -ErrorAction SilentlyContinue) {
            & taskkill.exe /PID $ProcId /T /F *> $null
        }
        Write-Host "Stopped $Label (PID $ProcId)." -ForegroundColor Green
        return $true
    }
    return $false
}

Write-Host ""
Write-Host "AETHER Personal AI - stop" -ForegroundColor Cyan
$stoppedAny = $false

# 1. Running sign-in task ------------------------------------------------------
$task = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
if ($task -and $task.State -eq "Running") {
    if ($PSCmdlet.ShouldProcess($taskName, "Stop running scheduled task")) {
        Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
        Write-Host "Stopped scheduled task run: $taskName" -ForegroundColor Green
        $stoppedAny = $true
    }
}

# 2. Terminal assistant (robot window) ------------------------------------------
$procs = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue)
foreach ($p in $procs) {
    $cmd = $p.CommandLine
    if (-not $cmd) { continue }
    $isTerminalHost = ($p.Name -match '^(powershell|pwsh)\.exe$') -and ($cmd -match 'start-aether-terminal\.ps1' -or $cmd -match 'start-aether-session\.ps1')
    $isRobot = ($p.Name -match '^python(w)?\.exe$') -and ($cmd -match 'aether_cli\.py"?\s+robot')
    if (($isTerminalHost -or $isRobot) -and (Test-InAetherFolder $cmd)) {
        if (Stop-Pid -ProcId $p.ProcessId -Label "terminal assistant ($($p.Name))") { $stoppedAny = $true }
    }
}

# 3. Backend ---------------------------------------------------------------------
$procs = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue)
foreach ($p in $procs) {
    $cmd = $p.CommandLine
    if (-not $cmd) { continue }
    if (($p.Name -match '^python(w)?\.exe$') -and ($cmd -match 'uvicorn' -and $cmd -match 'app\.main_enhanced')) {
        if (Stop-Pid -ProcId $p.ProcessId -Label "AETHER backend") { $stoppedAny = $true }
    }
}
# Fallback: whatever still listens on the AETHER port, only if it is python from an AETHER folder.
foreach ($l in @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)) {
    $proc = Get-CimInstance Win32_Process -Filter "ProcessId = $($l.OwningProcess)" -ErrorAction SilentlyContinue
    if ($proc -and ($proc.Name -match '^python(w)?\.exe$') -and (Test-InAetherFolder ($proc.ExecutablePath + " " + $proc.CommandLine))) {
        if (Stop-Pid -ProcId $proc.ProcessId -Label "process listening on port $Port") { $stoppedAny = $true }
    }
}

if (-not $WhatIfPreference) {
    $still = @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)
    if ($still.Count -gt 0) {
        Write-Host "Something is still listening on port $Port. It was not started from an AETHER folder, so it was left alone." -ForegroundColor Yellow
    }
}

if (-not $stoppedAny -and -not $WhatIfPreference) {
    Write-Host "AETHER was not running." -ForegroundColor DarkGray
}

# 4. Optional: remove auto-start ---------------------------------------------------
if ($RemoveAutoStart) {
    if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) {
        if ($PSCmdlet.ShouldProcess($taskName, "Unregister scheduled task")) {
            Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
            Write-Host "Removed auto-start task: $taskName" -ForegroundColor Green
        }
    } else {
        Write-Host "No auto-start task named '$taskName' found." -ForegroundColor DarkGray
    }
    $linkPath = Join-Path ([Environment]::GetFolderPath("Startup")) "AETHER.lnk"
    if (Test-Path -LiteralPath $linkPath) {
        if ($PSCmdlet.ShouldProcess($linkPath, "Remove startup shortcut")) {
            Remove-Item -LiteralPath $linkPath -Force
            Write-Host "Removed startup shortcut: $linkPath" -ForegroundColor Green
        }
    }
    Write-Host "AETHER will not start at sign-in any more. Re-run INSTALL-AETHER.ps1 to turn it back on." -ForegroundColor Yellow
} else {
    Write-Host "Auto-start at sign-in is unchanged. To remove it too, run STOP-AETHER.bat and answer Y, or add -RemoveAutoStart." -ForegroundColor DarkGray
}
Write-Host "Done." -ForegroundColor Cyan
