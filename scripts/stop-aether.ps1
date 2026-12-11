#Requires -Version 5.1
<#
.SYNOPSIS
    Stop AETHER running on this Windows laptop.

.DESCRIPTION
    Stops only the processes that can be positively identified as AETHER's own:

      1. The running "AETHER Personal AI" sign-in task.
      2. Any process whose executable is this install's own interpreter,
         <root>\.venv\Scripts\python.exe or <root>\.venv\Scripts\pythonw.exe,
         matched on the full path. That covers the backend (uvicorn
         app.main_enhanced) and the terminal assistant (aether_cli.py robot).
      3. The PowerShell window running this install's own
         start-aether-session.ps1 or start-aether-terminal.ps1, matched on the
         full path of that script.

    Identity is always a full path. The script never ends processes by image
    name: ending every python.exe or pythonw.exe on the machine would also stop
    unrelated Python programs the user is running.

    When something cannot be identified - the process list cannot be read, or
    another program is listening on AETHER's port - the script prints what it
    found and leaves it running. It does not guess.

    Nothing is deleted. Logs, .env and data stay in place.

    Add -RemoveAutoStart to also remove the sign-in task and the Startup
    shortcut, so AETHER no longer starts when you sign in. Re-run
    INSTALL-AETHER.ps1 to restore it.

.PARAMETER RemoveAutoStart
    Also unregister the "AETHER Personal AI" task and delete AETHER.lnk from Startup.

.PARAMETER Port
    Backend port. Defaults to PORT from .env, else 8000. Used only to describe a
    listener that is not AETHER's own; it never decides what is stopped.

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
$exitCode = 0

function Resolve-FullPath {
    param([string]$Path)
    if ([string]::IsNullOrWhiteSpace($Path)) { return $null }
    try {
        return [System.IO.Path]::GetFullPath($Path).TrimEnd('\')
    } catch {
        return $null
    }
}

function Test-SamePath {
    param([string]$Left, [string]$Right)
    if ([string]::IsNullOrEmpty($Left) -or [string]::IsNullOrEmpty($Right)) { return $false }
    return [string]::Equals($Left, $Right, [System.StringComparison]::OrdinalIgnoreCase)
}

function Add-UniquePath {
    param([string[]]$Items, [string]$Candidate)
    if ([string]::IsNullOrWhiteSpace($Candidate)) { return $Items }
    foreach ($item in $Items) {
        if (Test-SamePath $item $Candidate) { return $Items }
    }
    return @($Items) + $Candidate
}

# --- What counts as AETHER's own -------------------------------------------------
# Roots that belong to AETHER: the folder this script sits in (a source checkout)
# and the default per-user install folder.
$roots = @()
$roots = Add-UniquePath $roots (Resolve-FullPath (Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)))
if (-not [string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
    $roots = Add-UniquePath $roots (Resolve-FullPath (Join-Path $env:LOCALAPPDATA "Programs\AETHER"))
}

# Full paths that only this AETHER install owns. A process is AETHER's own only
# when its executable path or its start-script path is one of these, exactly.
$ownedExePaths = @()
$ownedScriptPaths = @()
foreach ($root in $roots) {
    foreach ($relative in @(".venv\Scripts\python.exe", ".venv\Scripts\pythonw.exe", "aether.exe")) {
        $candidate = Join-Path $root $relative
        if (Test-Path -LiteralPath $candidate -PathType Leaf) {
            $ownedExePaths = Add-UniquePath $ownedExePaths $candidate
        }
    }
    foreach ($relative in @("scripts\start-aether-session.ps1", "scripts\start-aether-terminal.ps1")) {
        $candidate = Join-Path $root $relative
        if (Test-Path -LiteralPath $candidate -PathType Leaf) {
            $ownedScriptPaths = Add-UniquePath $ownedScriptPaths $candidate
        }
    }
}

if ($Port -le 0) {
    $Port = 8000
    foreach ($root in $roots) {
        $envFile = Join-Path $root ".env"
        if (-not (Test-Path -LiteralPath $envFile -PathType Leaf)) { continue }
        $line = Get-Content -LiteralPath $envFile | Where-Object { $_ -match '^\s*PORT=\d+' } | Select-Object -Last 1
        if ($line -and $line -match '^\s*PORT=(\d+)') { $Port = [int]$Matches[1]; break }
    }
}

# Returns the AETHER label for a process, or $null when it is not provably AETHER's.
function Get-OwnedLabel {
    param($Process)
    $exe = [string]$Process.ExecutablePath
    foreach ($owned in $ownedExePaths) {
        if (Test-SamePath $exe $owned) {
            $commandLine = [string]$Process.CommandLine
            if ($commandLine -match 'app\.main_enhanced') { return "AETHER backend" }
            if ($commandLine -match 'aether_cli\.py') { return "AETHER terminal assistant" }
            return "AETHER process"
        }
    }
    if ([string]$Process.Name -match '^(powershell|pwsh)\.exe$') {
        $commandLine = [string]$Process.CommandLine
        foreach ($owned in $ownedScriptPaths) {
            if ($commandLine.IndexOf($owned, [System.StringComparison]::OrdinalIgnoreCase) -ge 0) {
                if ($owned -match 'start-aether-terminal\.ps1$') { return "AETHER terminal window" }
                return "AETHER session window"
            }
        }
    }
    return $null
}

function Format-ProcessDetail {
    param($Process)
    $exe = [string]$Process.ExecutablePath
    if ([string]::IsNullOrWhiteSpace($exe)) { $exe = "(executable path not readable)" }
    $commandLine = [string]$Process.CommandLine
    if ([string]::IsNullOrWhiteSpace($commandLine)) { $commandLine = "(command line not readable)" }
    if ($commandLine.Length -gt 150) { $commandLine = $commandLine.Substring(0, 150) + "..." }
    return "$exe | $commandLine"
}

Write-Host ""
Write-Host "AETHER Personal AI - stop" -ForegroundColor Cyan

if ($ownedExePaths.Count -eq 0 -and $ownedScriptPaths.Count -eq 0) {
    Write-Host "No AETHER install was found in these folders:" -ForegroundColor Yellow
    foreach ($root in $roots) { Write-Host "  $root" -ForegroundColor Yellow }
    Write-Host "Nothing was stopped. Run this script from the AETHER folder, or install AETHER with INSTALL-AETHER.ps1 first." -ForegroundColor Yellow
    exit 1
}

# 1. Running sign-in task ---------------------------------------------------------
$task = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
if ($task) {
    if ($task.State -eq "Running") {
        if ($PSCmdlet.ShouldProcess($taskName, "Stop the running scheduled task")) {
            Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
            Write-Host "Stopped the running task: $taskName" -ForegroundColor Green
        }
    } else {
        Write-Host "Sign-in task '$taskName' is not running." -ForegroundColor DarkGray
    }
}

# 2. AETHER's own processes --------------------------------------------------------
$processes = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue)
if ($processes.Count -eq 0) {
    Write-Host "The process list could not be read, so nothing was stopped." -ForegroundColor Yellow
    exit 1
}

$owned = @()
$unidentified = @()
foreach ($process in $processes) {
    if ($process.ProcessId -eq $PID) { continue }
    $label = Get-OwnedLabel $process
    if ($label) {
        $owned += [pscustomobject]@{
            ProcessId = $process.ProcessId
            Label     = $label
            Detail    = (Format-ProcessDetail $process)
        }
        continue
    }
    # Report-only: a process that mentions an AETHER folder but cannot be proven
    # to be AETHER's is never stopped. It is printed instead.
    $text = ([string]$process.ExecutablePath) + " " + ([string]$process.CommandLine)
    foreach ($root in $roots) {
        if ($text.IndexOf($root, [System.StringComparison]::OrdinalIgnoreCase) -ge 0) {
            $unidentified += [pscustomobject]@{
                ProcessId = $process.ProcessId
                Label     = [string]$process.Name
                Detail    = (Format-ProcessDetail $process)
            }
            break
        }
    }
}

$stopped = @()
$failed = @()
if ($owned.Count -eq 0) {
    Write-Host "No AETHER processes found." -ForegroundColor DarkGray
} else {
    Write-Host "AETHER processes found:" -ForegroundColor Cyan
    foreach ($item in $owned) {
        Write-Host ("  {0} (PID {1})" -f $item.Label, $item.ProcessId)
        Write-Host ("    {0}" -f $item.Detail) -ForegroundColor DarkGray
    }
}

foreach ($item in $owned) {
    if ($PSCmdlet.ShouldProcess(("{0} (PID {1})" -f $item.Label, $item.ProcessId), "Stop this one process")) {
        # One specific PID. No process tree, no image name, no other program.
        Stop-Process -Id $item.ProcessId -Force -ErrorAction SilentlyContinue
        Start-Sleep -Milliseconds 300
        if (Get-Process -Id $item.ProcessId -ErrorAction SilentlyContinue) {
            Write-Host ("Could not stop {0} (PID {1})." -f $item.Label, $item.ProcessId) -ForegroundColor Yellow
            $failed += $item
        } else {
            Write-Host ("Stopped {0} (PID {1})." -f $item.Label, $item.ProcessId) -ForegroundColor Green
            $stopped += $item.ProcessId
        }
    }
}

# 3. Whatever still holds the AETHER port -------------------------------------------
$listenerCheck = Get-Command Get-NetTCPConnection -ErrorAction SilentlyContinue
$unidentifiedListeners = @()
if (-not $listenerCheck) {
    Write-Host "Port check skipped: this Windows build has no Get-NetTCPConnection." -ForegroundColor DarkGray
} else {
    foreach ($connection in @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)) {
        $ownerPid = $connection.OwningProcess
        if ($ownerPid -eq $PID) { continue }
        # Already AETHER's own: either stopped above, or listed there and not yet
        # stopped (a -WhatIf preview or a failed stop is reported by that pass).
        if ($stopped -contains $ownerPid) { continue }
        if (@($owned | Where-Object { $_.ProcessId -eq $ownerPid }).Count -gt 0) { continue }
        $listener = Get-CimInstance Win32_Process -Filter "ProcessId = $ownerPid" -ErrorAction SilentlyContinue
        $name = "(details not readable)"
        $detail = "(process details not readable)"
        if ($listener) {
            $label = Get-OwnedLabel $listener
            if ($label) { $name = $label } else { $name = [string]$listener.Name }
            $detail = Format-ProcessDetail $listener
        }
        $unidentifiedListeners += [pscustomobject]@{ ProcessId = $ownerPid; Label = $name; Detail = $detail }
    }
}

if ($unidentifiedListeners.Count -gt 0) {
    foreach ($item in $unidentifiedListeners) {
        Write-Host ("Port {0} is still held by PID {1} ({2}):" -f $Port, $item.ProcessId, $item.Label) -ForegroundColor Yellow
        Write-Host ("  {0}" -f $item.Detail) -ForegroundColor DarkGray
        Write-Host "  This is not a process this script can identify as AETHER's own, so it was left running." -ForegroundColor Yellow
    }
}

if ($unidentified.Count -gt 0) {
    foreach ($item in $unidentified) {
        Write-Host ("Not stopped: PID {0} ({1}) mentions an AETHER folder but is not provably AETHER's:" -f $item.ProcessId, $item.Label) -ForegroundColor Yellow
        Write-Host ("  {0}" -f $item.Detail) -ForegroundColor DarkGray
    }
    Write-Host "  Close it yourself if it is AETHER. This script only stops processes it can prove are AETHER's." -ForegroundColor Yellow
}

if ($stopped.Count -eq 0 -and $owned.Count -eq 0 -and $unidentified.Count -eq 0 -and $unidentifiedListeners.Count -eq 0) {
    Write-Host "AETHER was not running." -ForegroundColor DarkGray
}

$attention = $unidentified.Count + $unidentifiedListeners.Count
if ($failed.Count -gt 0) {
    $exitCode = 1
} elseif ($stopped.Count -eq 0 -and $attention -gt 0) {
    $exitCode = 1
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
    $startupFolder = [Environment]::GetFolderPath("Startup")
    $linkPath = $null
    if (-not [string]::IsNullOrWhiteSpace($startupFolder)) {
        $linkPath = Join-Path $startupFolder "AETHER.lnk"
    }
    if ($linkPath -and (Test-Path -LiteralPath $linkPath)) {
        if ($PSCmdlet.ShouldProcess($linkPath, "Remove startup shortcut")) {
            Remove-Item -LiteralPath $linkPath -Force
            Write-Host "Removed startup shortcut: $linkPath" -ForegroundColor Green
        }
    }
    Write-Host "AETHER will not start at sign-in any more. Re-run INSTALL-AETHER.ps1 to turn it back on." -ForegroundColor Yellow
} else {
    Write-Host "Auto-start at sign-in is unchanged. To remove it too, run STOP-AETHER.bat and answer Y, or add -RemoveAutoStart." -ForegroundColor DarkGray
}

if ($exitCode -eq 0) {
    Write-Host "Done." -ForegroundColor Cyan
} else {
    Write-Host "AETHER may still be running. See the PIDs listed above." -ForegroundColor Yellow
}

exit $exitCode
