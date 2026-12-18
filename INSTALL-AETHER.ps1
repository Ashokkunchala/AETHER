#requires -Version 5.1
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

Write-Host ""
Write-Host "AETHER Personal AI - Windows installer" -ForegroundColor Cyan

# The per-user pip wheel cache can be locked or owned by another context
# (Errno 13 Permission denied); this installer never reads or writes it.
$env:PIP_NO_CACHE_DIR = "1"

$installRoot = Join-Path $env:LOCALAPPDATA "Programs\AETHER"
$tempRoot = Join-Path $env:TEMP ("aether-install-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Force -Path $tempRoot | Out-Null

function Read-SecretValue {
    param([Parameter(Mandatory = $true)][string]$Prompt)
    $secure = Read-Host -Prompt $Prompt -AsSecureString
    if ($secure.Length -eq 0) {
        $secure.Dispose()
        return ""
    }
    $pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try {
        return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer)
    } finally {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer)
        $secure.Dispose()
    }
}

function Set-EnvValue {
    param(
        [Parameter(Mandatory = $true)][string]$Text,
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)][string]$Value
    )
    $escapedName = [regex]::Escape($Name)
    $line = "$Name=$Value"
    if ($Text -match "(?m)^$escapedName=.*$") {
        return [regex]::Replace($Text, "(?m)^$escapedName=.*$", [System.Text.RegularExpressions.MatchEvaluator]{ param($m) $line })
    }
    return $Text.TrimEnd() + [Environment]::NewLine + $line + [Environment]::NewLine
}

# Return only an executable that actually runs Python 3.11+ (the project minimum).
# Use one invocation so a failed candidate cannot borrow another probe's exit code.
function Test-PythonRuntime {
    param([string]$Executable, [string[]]$LauncherArgs = @())
    try {
        $probeOutput = @(& $Executable @LauncherArgs -c "import sys; sys.exit(1) if sys.version_info < (3, 11) else print(sys.executable)" 2>$null)
        $probeExitCode = $LASTEXITCODE
        $candidate = $probeOutput | Select-Object -First 1
        if ($probeExitCode -eq 0 -and $candidate -and (Test-Path -LiteralPath $candidate.Trim() -PathType Leaf)) {
            return $candidate.Trim()
        }
    } catch {
        # Missing runtimes, Store aliases and launcher errors are failed probes.
    }
    return $null
}

function Find-PythonRuntime {
    $pyCommand = Get-Command py -CommandType Application -ErrorAction SilentlyContinue
    if ($pyCommand) {
        # A launcher's default can be old even when a supported runtime exists.
        # Prefer validated stable Python versions before an unqualified launcher default.
        foreach ($selector in @("-3.14", "-3.13", "-3.12", "-3.11")) {
            $candidate = Test-PythonRuntime -Executable $pyCommand.Source -LauncherArgs @($selector)
            if ($candidate) { return $candidate }
        }
    }
    foreach ($name in @("python", "python3")) {
        foreach ($command in @(Get-Command $name -CommandType Application -All -ErrorAction SilentlyContinue)) {
            $candidate = Test-PythonRuntime -Executable $command.Source
            if ($candidate) { return $candidate }
        }
    }
    # Some existing per-user installs have neither a launcher nor PATH entries.
    foreach ($version in @("314", "313", "312", "311")) {
        $path = Join-Path $env:LOCALAPPDATA "Programs\Python\Python$version\python.exe"
        if (Test-Path -LiteralPath $path -PathType Leaf) {
            $candidate = Test-PythonRuntime -Executable $path
            if ($candidate) { return $candidate }
        }
    }
    return $null
}

function Update-SessionPath {
    # Read the persisted PATH again; keep any process-only entries as fallbacks.
    $paths = @(
        [Environment]::GetEnvironmentVariable("Path", "Machine"),
        [Environment]::GetEnvironmentVariable("Path", "User"),
        $env:Path
    )
    $env:Path = ($paths | Where-Object { -not [string]::IsNullOrWhiteSpace($_) }) -join ";"
}

try {
    $pythonExe = Find-PythonRuntime
    if (-not $pythonExe) {
        # An earlier Python install may not yet be on this PowerShell's PATH.
        Update-SessionPath
        $pythonExe = Find-PythonRuntime
    }

    if (-not $pythonExe) {
        $wingetCommand = Get-Command winget -CommandType Application -ErrorAction SilentlyContinue
        if (-not $wingetCommand) {
            throw "Python 3.11+ is required and winget is unavailable. Install Python from https://www.python.org/downloads/windows/ and rerun this installer."
        }

        Write-Host "No suitable Python runtime was found. Installing Python 3.14 for this Windows user..." -ForegroundColor Yellow
        try {
            & $wingetCommand.Source install --id Python.Python.3.14 -e --scope user --silent --accept-package-agreements --accept-source-agreements
        } catch {
            # Native-command errors must not skip the refresh and runtime check.
            Write-Warning "winget did not finish normally; checking for an existing Python runtime."
        }

        # winget also returns nonzero when the package is already up to date.
        # Runtime availability, not winget's exit code or localized text, decides success.
        Update-SessionPath
        $pythonExe = Find-PythonRuntime
        if (-not $pythonExe) {
            throw "No working Python 3.11+ runtime was found after refreshing PATH and checking py, python and python3. Install Python from https://www.python.org/downloads/windows/ (enable Add python.exe to PATH) and rerun this installer."
        }
    }

    Write-Host "Downloading current AETHER branch..."
    $zipPath = Join-Path $tempRoot "aether.zip"
    Invoke-WebRequest -Uri "https://codeload.github.com/Ashokkunchala/AETHER/zip/refs/heads/main" -OutFile $zipPath
    Expand-Archive -Path $zipPath -DestinationPath $tempRoot -Force

    $sourceRoot = Get-ChildItem $tempRoot -Directory |
        Where-Object { Test-Path (Join-Path $_.FullName "requirements-dev.txt") } |
        Select-Object -First 1 -ExpandProperty FullName

    if (-not $sourceRoot) {
        throw "Could not find the downloaded AETHER source tree."
    }

    New-Item -ItemType Directory -Force -Path $installRoot | Out-Null
    Get-ChildItem $sourceRoot -Force |
        Where-Object { $_.Name -notin @(".env", ".venv", "data", "logs") } |
        ForEach-Object { Copy-Item $_.FullName -Destination $installRoot -Recurse -Force }

    foreach ($folder in @("data", "logs")) {
        New-Item -ItemType Directory -Force -Path (Join-Path $installRoot $folder) | Out-Null
    }

    $venvPath = Join-Path $installRoot ".venv"
    $venvPython = Join-Path $venvPath "Scripts\python.exe"
    if (-not (Test-Path $venvPython)) {
        Write-Host "Creating Python environment..."
        & $pythonExe -m venv $venvPath
        if ($LASTEXITCODE -ne 0) { throw "Could not create Python environment." }
    }

    Write-Host "Installing dependencies; this may take a few minutes..."
    & $venvPython -m pip install --upgrade pip --no-cache-dir
    if ($LASTEXITCODE -ne 0) { throw "pip upgrade failed. Retry in a new PowerShell window; if it persists, run `py -m pip --version` and send the error." }

    & $venvPython -m pip install --no-cache-dir -r (Join-Path $installRoot "requirements-dev.txt")
    if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed. The pip cache is bypassed, so close other Python processes and retry; send the last pip error line if it persists." }

    # Realtime voice stack (sounddevice/webrtcvad/openwakeword/scipy). Separate
    # from requirements.txt so CI stays audio-free; without it the robot's `v`
    # call and `aether start` report VOICE ERR. requirements-voice.txt may be
    # absent means the published package is incomplete; fail instead of shipping a broken voice install.
    $voiceRequirements = Join-Path $installRoot "requirements-voice.txt"
    if (Test-Path -LiteralPath $voiceRequirements) {
        Write-Host "Installing the realtime voice stack (sounddevice, webrtcvad, openwakeword, scipy)..."
        & $venvPython -m pip install --no-cache-dir -r $voiceRequirements
        if ($LASTEXITCODE -ne 0) { throw "Voice stack installation failed (pip exit ${LASTEXITCODE}). The pip cache is bypassed; retry once and send the last pip error line if it persists." }
    } else {
        throw "requirements-voice.txt is missing from the downloaded package; refusing an incomplete installation."
    }
    & $venvPython -c "import sounddevice, webrtcvad, openwakeword, scipy"
    if ($LASTEXITCODE -ne 0) { throw "Voice dependency verification failed." }

    $envPath = Join-Path $installRoot ".env"
    if (-not (Test-Path $envPath)) {
        $token = (& $venvPython -c "import secrets; print(secrets.token_urlsafe(48))").Trim()
        $secret = (& $venvPython -c "import secrets; print(secrets.token_urlsafe(48))").Trim()
        $templatePath = Join-Path $installRoot ".env.example"
        if (-not (Test-Path $templatePath)) { throw ".env.example is missing from the downloaded source." }
        $template = Get-Content $templatePath -Raw

        $template = Set-EnvValue -Text $template -Name "AETHER_API_TOKEN" -Value $token
        $template = Set-EnvValue -Text $template -Name "SECRET_KEY" -Value $secret
        $template = Set-EnvValue -Text $template -Name "HOST" -Value "127.0.0.1"
        $template = Set-EnvValue -Text $template -Name "PORT" -Value "8000"

        Write-Host ""
        Write-Host "Enter API keys. They are saved only in your local .env file." -ForegroundColor Yellow
        Write-Host "Gemini is required for current live voice features." -ForegroundColor Yellow
        $gemini = Read-SecretValue -Prompt "Gemini API key (required; input hidden)"
        if ([string]::IsNullOrWhiteSpace($gemini)) {
            throw "Gemini API key is required for current live voice features. Rerun after obtaining one."
        }
        $openrouter = Read-SecretValue -Prompt "OpenRouter API key (optional; input hidden; press Enter to skip)"
        $groq = Read-SecretValue -Prompt "Groq API key (optional; input hidden; press Enter to skip)"

        $template = Set-EnvValue -Text $template -Name "GEMINI_API_KEY" -Value $gemini.Trim()
        $template = Set-EnvValue -Text $template -Name "OPENROUTER_API_KEY" -Value $openrouter.Trim()
        $template = Set-EnvValue -Text $template -Name "GROQ_API_KEY" -Value $groq.Trim()
        $template = Set-EnvValue -Text $template -Name "AETHER_AI_PROVIDER" -Value "auto"

        [System.IO.File]::WriteAllText($envPath, $template, (New-Object System.Text.UTF8Encoding($false)))
        $gemini = $null
        $openrouter = $null
        $groq = $null
    }
    else {
        Write-Host "Keeping existing .env credentials and settings." -ForegroundColor Green
    }

    $terminalInstaller = Join-Path $installRoot "scripts\install-aether-terminal.ps1"
    if (-not (Test-Path -LiteralPath $terminalInstaller -PathType Leaf)) {
        throw "Terminal launcher installer is missing from the installed package."
    }
    Write-Host ""
    Write-Host "Installing the global 'aether' terminal command..." -ForegroundColor Cyan
    & $terminalInstaller

    $sessionScript = Join-Path $installRoot "scripts\start-aether-session.ps1"
    if (-not (Test-Path $sessionScript)) {
        throw "Startup script is missing from installed package."
    }

    $actionArgs = '-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "' + $sessionScript + '"'
    $action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $actionArgs
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
    $principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited
    $taskSettings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries

    Register-ScheduledTask -TaskName "AETHER Personal AI" -Action $action -Trigger $trigger -Principal $principal -Settings $taskSettings -Description "Starts the local AETHER terminal assistant after this user signs in." -Force | Out-Null

    Write-Host ""
    Write-Host "Verifying the installation (aether doctor)..." -ForegroundColor Cyan
    & $venvPython (Join-Path $installRoot "aether_cli.py") doctor
    if ($LASTEXITCODE -ne 0) {
        Write-Warning "aether doctor reported critical failures. AETHER is installed, but fix the FAIL rows above before relying on it. Rerun any time with: $venvPython aether_cli.py doctor"
    } else {
        Write-Host "Verification passed." -ForegroundColor Green
    }

    Write-Host "Installation complete. Starting AETHER terminal..." -ForegroundColor Green
    & $sessionScript

    Write-Host "AETHER starts in a terminal window when you sign in to Windows."
    Write-Host "Global command: aether (open a new terminal, change to any folder, then run: aether)"
    Write-Host "Installed at: $installRoot"
    Write-Host "Disable auto-start by disabling the AETHER Personal AI task in Task Scheduler."
    Write-Host "Uninstall with: .\scripts\uninstall-aether.ps1 -RemoveFiles"
}
finally {
    Remove-Item $tempRoot -Recurse -Force -ErrorAction SilentlyContinue
}
