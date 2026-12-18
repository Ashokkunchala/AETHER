# AETHER command and setup reference

Single-page reference for every supported command, flag, setup script, batch
file and environment variable in this repository.

- **Last verified:** 2026-12-18 against `aether_cli.py`, `scripts/*.ps1`,
  `.env.example` and the full test suite.
- **Interface status:** terminal-only. The browser UI was removed; `/`,
  `/dashboard`, `/life` and `/static/*` return 404 from both FastAPI apps.
- **Source of truth:** `aether_cli.py` for commands, `scripts/` for setup
  automation, `.env.example` plus `app/core/config.py` for settings.
- **Keep this page current:** when a command, flag, script parameter, batch
  file, environment variable or setup step is added, renamed or removed,
  update this file in the same change.

Run commands from the repository root unless a step says otherwise. In a new
terminal the global `aether` command works from any folder.

---

## 1. Install

### 1.1 One-file Windows installer (recommended)

1. Download `INSTALL-AETHER.ps1` from the branch you want.
2. Open PowerShell in the download folder.
3. Run:

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\INSTALL-AETHER.ps1
```

What the installer does, in order:

1. Checks Windows 10/11 and PowerShell 5.1+.
2. Finds Python 3.11+ and installs it with `winget` when missing.
3. Downloads the selected branch into `%LOCALAPPDATA%\Programs\AETHER`.
4. Creates `.venv` and installs `requirements.txt` (plus the voice stack).
5. Creates `.env` with random `AETHER_API_TOKEN` and `SECRET_KEY` values.
6. Prompts for the Gemini key (OpenRouter and Groq are optional).
7. Installs the global `aether` terminal command.
8. Registers the per-user sign-in task that opens the terminal assistant.
9. Runs `aether doctor` and reports failures.
10. Never runs as administrator, never starts a browser UI, and keeps any
    optional API backend on `127.0.0.1`.

### 1.2 One-click `.exe` installer

Build once on any Windows 10/11 machine (offline, uses the built-in .NET
Framework compiler; no PyInstaller, ps2exe or Python needed to build):

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\scripts\build-installer-exe.ps1 -SelfTest
```

Then double-click `dist\AETHER-Setup.exe`. It embeds `INSTALL-AETHER.ps1`,
opens one console window, runs the same flow as 1.1, and pauses at the end so
the result stays visible.

- `-SelfTest` builds and self-tests the payload.
- `-OutFile <path>` writes the exe somewhere other than `dist\`.
- The exe installs the branch published on GitHub; push commits before sharing.
- It is unsigned, so SmartScreen may require **More info > Run anyway**.
- `AETHER_SETUP_NO_PAUSE=1` suppresses the final keypress for automation.

### 1.3 Repository checkout (development)

```powershell
git clone https://github.com/Ashokkunchala/AETHER.git
cd AETHER
Set-ExecutionPolicy -Scope Process Bypass
.\scripts\setup-windows.ps1
notepad .env
```

`setup-windows.ps1` creates `.venv`, installs dependencies, writes `.env`,
installs the global command, and ends with `aether doctor`. Flags:

| Flag | Effect |
| --- | --- |
| `-SkipDependencies` | Reuse the existing `.venv` and skip pip installs |
| `-SkipVerify` | Skip the final `aether doctor` run |
| `-NoApiKeyPrompt` | Do not prompt for a provider key (edit `.env` yourself) |

Then run:

```powershell
aether
```

### 1.4 First-run configuration (`.env`)

Minimum for local text chat — set **one** provider key:

```dotenv
AETHER_AI_PROVIDER=auto
GEMINI_API_KEY=your_real_key_here
AETHER_API_TOKEN=replace_with_a_random_secret_at_least_32_characters
HOST=127.0.0.1
```

Generate the token with:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Rules:

- `AETHER_API_TOKEN` and `SECRET_KEY` must be at least 32 characters and must
  not start with `replace_`; authenticated routes fail closed with HTTP 503
  otherwise.
- Real environment variables take precedence over `.env`.
- Relative paths such as `AETHER_DB_PATH` are anchored to the repository root,
  so the global command behaves the same from any working directory.
- Never commit `.env`, paste keys into chats/issues, or bind the API to
  `0.0.0.0`.

Full variable list: section 6.

### 1.5 Android / phone setup (optional)

The phone talks to the optional HTTPS API backend over the private LAN; the
terminal assistant does not need it.

```powershell
# One-shot: environment, HTTPS certificate, APK build, firewall, backend
.\SETUP-MOBILE.bat
# Equivalent PowerShell (add -Install to push the APK over USB)
.\scripts\setup-mobile.ps1

# Later runs: start only the HTTPS backend
.\START-MOBILE.bat
# Equivalent
.\scripts\start-mobile.ps1
```

Phone-side steps:

1. Install `data\tls\aether-ca.crt` on the phone once so the self-signed
   certificate is trusted.
2. Install the debug APK (`android\app\build\outputs\apk\debug\`).
3. Start the HTTPS backend (`start-mobile.ps1`) and copy the master token from
   your local `.env` (the scripts never print it):

   ```powershell
   Set-Clipboard ((Get-Content .env | Where-Object { $_ -match '^AETHER_API_TOKEN=' }) -replace '^AETHER_API_TOKEN=', '')
   ```

4. Open the app, enter `https://<LAN-IP>:8443` as the backend URL, and paste
   the master token into **Backend master token (pairing only)**.
5. Tap **Pair device**. The app calls `POST /api/devices/issue` once and
   receives a random per-device token (`device_id`, `token`), which it stores
   encrypted in Android Keystore. The **Device token** field is filled
   automatically; the master token is never stored.
6. Tap **Connect securely**.
7. Keep the `START-MOBILE.bat` window open; Ctrl+C stops the listener.

The **device token** is issued by the backend — you do not generate it by hand.
To mint one from the PC instead (backend running; no phone needed):

```powershell
$master = ((Get-Content .env | Where-Object { $_ -match '^AETHER_API_TOKEN=' }) -replace '^AETHER_API_TOKEN=', '')
'{"name":"MyPhone"}' | curl.exe -sS --cacert data\tls\aether-ca.crt -X POST "https://<LAN-IP>:8443/api/devices/issue" -H "Authorization: Bearer $master" -H "Content-Type: application/json" --data-binary "@-"
```

The `token` in the JSON response is the device token; paste it into **Device
token** and tap **Connect securely**. Issue is rate-limited to 5/minute.
`GET /api/devices` and `DELETE /api/devices/{device_id}` require the master
token (device tokens get 403). The master token is also accepted by regular
API routes, but per-device tokens are revocable per phone.

Build the APK without starting the backend:

```powershell
.\scripts\setup-android.ps1            # prerequisites + debug APK
.\scripts\setup-android.ps1 -Install   # also install on a USB device
```

Requirements: JDK 17+, Android SDK platform 35 and build-tools 35.0.0.

### 1.6 Docker (optional backend only)

Docker Compose runs the API backend on `127.0.0.1:8000`; it does not provide
TLS, a browser UI or a public deployment profile.

```powershell
docker compose build
docker compose up -d
docker compose ps
docker compose logs -f aether
docker compose down
```

The container runs as non-root with a read-only filesystem, dropped Linux
capabilities and a named volume for SQLite data. Keep the loopback binding.

---

## 2. Global terminal command

### 2.1 Install

`setup-windows.ps1` and `INSTALL-AETHER.ps1` already do this. To install or
repair it manually:

```powershell
.\scripts\install-aether-terminal.ps1
```

The script:

- writes `aether.cmd` (PowerShell/CMD) and a POSIX `aether` launcher (Git Bash)
  into `%LOCALAPPDATA%\Programs\AETHER\bin`;
- prepends that directory to the **per-user** PATH with the registry-backed
  environment API (never `setx`, which truncates long PATH values);
- reflects the change in the current process;
- verifies the generated launcher by running `aether --help`;
- never starts the app, a backend or a browser.

Options:

| Parameter | Effect |
| --- | --- |
| `-Remove` | Remove the launchers and the PATH entry |
| `-BinDir <path>` | Use a different launcher directory |

### 2.2 Verify

Open a **new** terminal, change to any folder, then:

```powershell
aether --help
aether doctor
```

Refresh an already-open terminal instead:

```powershell
$env:Path = "$env:LOCALAPPDATA\Programs\AETHER\bin;$env:Path"
```

### 2.3 Remove

```powershell
.\scripts\install-aether-terminal.ps1 -Remove
```

The full uninstaller also removes the sign-in task and startup shortcut; see
section 4.5.

---

## 3. Command reference

Root usage:

```text
aether [--call] [--no-laptop] [COMMAND] [ARGS...]
```

| Root option | Meaning |
| --- | --- |
| `--call` | Start the live voice call immediately |
| `--no-laptop` | Hide the CPU/RAM/battery/disk gauge |

With no command, `aether` launches the floating robot. Typer also provides
`--install-completion`, `--show-completion` and `--help`.

### 3.1 `aether robot` (alias: `aether tui`)

Launch the animated floating robot.

| Option | Meaning |
| --- | --- |
| `--frames`, `-n <N>` | Render N frames then exit (minimum 1) |
| `--fps <1-60>` | Frames per second (default 20) |
| `--ascii` | Force plain ASCII art |
| `--unicode` | Force Unicode box art |
| `--no-color` | Disable ANSI colour |
| `--dump` | Print frames instead of redrawing |
| `--call` | Dial the live voice call on start |
| `--no-laptop` | Hide the laptop gauge |

`--ascii` and `--unicode` are mutually exclusive (exit code 2). `tui` accepts
only `--call` and `--no-laptop` and is kept for compatibility.

Robot keys: `q`/`Esc`/`Ctrl+C` quit, `space` pauses, `v` starts or ends a live
voice call, `a` toggles ASCII, `h` toggles hints, `+`/`-` change speed.

### 3.2 `aether ask`

Ask AETHER directly through the local tool loop (no backend process).

```text
aether ask [OPTIONS] [MESSAGE]
```

| Argument/Option | Meaning |
| --- | --- |
| `MESSAGE` | One-shot question; omit for an interactive REPL |
| `--model`, `-m <name>` | Override the Gemini model for this run |
| `--history` / `--no-history` | Keep multi-turn context (default: on) |
| `--language`, `-l auto\|en\|te` | Reply language (default `auto`) |

Interactive slash commands:

| Command | Action |
| --- | --- |
| `/help` | Show available slash commands |
| `/clear` | Reset conversation history |
| `/lang` | Print the current language |
| `/lang en\|te\|auto` | Change the reply language |
| `/quit`, `/exit`, `/q` | Leave the REPL |

One-shot mode exits 0 on success and 1 when the turn reports an error.
`Ctrl+C` aborts the current turn without leaving the REPL. Tool calls that need
approval prompt on the terminal with `Allow? [y/N]`.

### 3.3 `aether chat`

Chat through the authenticated HTTP backend. Requires a running
`aether serve` and `AETHER_API_TOKEN`.

```text
aether chat [OPTIONS] [MESSAGE]
```

| Argument/Option | Meaning |
| --- | --- |
| `MESSAGE` | Optional first message; omit for interactive chat |
| `--language`, `-l auto\|en\|te` | Reply language (default `auto`) |

- Backend URL comes from `AETHER_API_URL` (default `http://127.0.0.1:8000`).
- The URL must use HTTPS unless it points to localhost/`127.0.0.1`/`::1`.
- History lives in process memory only; the last 20 messages are sent.
- Slash commands: `/help`, `/clear`, `/lang [en|te|auto]`, `/quit`, `/exit`.
- Exits 1 on a failed one-shot request.

### 3.4 `aether serve`

Start the optional HTTP + WebSocket API backend for Android/remote clients.
There is no browser UI.

```text
aether serve [OPTIONS]
```

| Option | Meaning |
| --- | --- |
| `--host <addr>` | Bind address (default `127.0.0.1`) |
| `--port <n>` | Port (default 8000) |
| `--reload` | Auto-reload on code changes |

- Serves `app.main_enhanced:app`; API docs at `/docs`, WebSocket at `/ws`.
- If `SECRET_KEY` or `AETHER_API_TOKEN` is unset, mints an ephemeral value for
  the process and prints a warning. Put real values in `.env`.
- Never bind to `0.0.0.0` on an untrusted network.

### 3.5 `aether call` and `aether start`

| Command | Behaviour |
| --- | --- |
| `aether call` | Live Gemini voice call; speak immediately, no wake word; Ctrl+C hangs up |
| `aether start` | Realtime voice with the configured local wake detector and idle timeout |

Both require `GEMINI_API_KEY` and the voice stack: `sounddevice`, `webrtcvad`,
`openwakeword`, `numpy`, `scipy`, `google-genai`. Install it with:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-voice.txt
```

Missing key or packages exit 1 with the exact fix command; the microphone is
never opened silently. In the robot, `v` starts the same call as `aether call`.

### 3.6 `aether status`

One-screen status: provider order, active model, tool count, laptop CPU/RAM/
disk/battery, connected Android devices, and whether the HTTP backend answers
`/health`.

```powershell
aether status
```

### 3.7 `aether tools`

List the typed tool registry.

```text
aether tools [CATEGORY] [--schema]
```

| Usage | Result |
| --- | --- |
| `aether tools` | Count plus tools grouped by category |
| `aether tools audio` | Tools in one category with risk level and description |
| `aether tools <tool_name> --schema` | Print one tool's JSON schema |

Current registry: 352 tools in 46 categories (verified 2026-12-18). `--schema`
without a tool name exits 2.

### 3.8 `aether doctor`

Check the local stack: provider keys, voice/audio packages, Android/ADB,
storage, scheduler and configuration.

```powershell
aether doctor
```

Prints a table with `ok`/`warn`/`FAIL`. Exits 1 when a critical check fails.

### 3.9 `aether command-center`

Open the cinematic Rich terminal dashboard and interactive assistant.

```powershell
aether command-center
```

The terminal must be interactive. The microphone stays closed until a voice
session is explicitly started.

### 3.10 `aether laptop` — laptop control

```text
aether laptop COMMAND [ARGS]
```

| Command | Usage | Notes |
| --- | --- | --- |
| `status` | `aether laptop status` | CPU, memory, disk, battery, GPU, OS |
| `open` | `aether laptop open <app_name>` | Launch an application by name |
| `apps` | `aether laptop apps [query]` | Search installed apps; no query lists running apps |
| `volume` | `aether laptop volume [0-100]` | Omit the level to print current volume/mute |
| `mute` | `aether laptop mute` / `--no-mute` | Mute or unmute system audio |
| `windows` | `aether laptop windows` | List top-level windows |
| `focus` | `aether laptop focus <title>` | Focus a window whose title contains the text |
| `screenshot` | `aether laptop screenshot [path]` | Legacy route: fails closed. Use the scoped `screenshot` tool in chat or voice `take_screenshot` (preview → yes → token) |
| `processes` | `aether laptop processes [query]` | List processes (up to 60 shown) |
| `kill` | `aether laptop kill <name> [--force]` | Critical processes are refused |
| `shell` | `aether laptop shell "<command>" [--yes]` | safe / confirm / blocked guardrails |
| `lock` | `aether laptop lock` | Lock the workstation |
| `shutdown` | `aether laptop shutdown [--delay 10]` | Asks first; cancellable |
| `restart` | `aether laptop restart [--delay 10]` | Asks first; cancellable |
| `clipboard` | `aether laptop clipboard [text]` | Omit text to read the clipboard |
| `network` | `aether laptop network` | Local/public IP, Wi-Fi, listening ports |

`laptop shell` refuses blocked patterns with exit 1. Confirm-level commands
prompt unless `--yes` is passed. A confirmed command runs with your full user
rights; the guardrails are classification, not a sandbox.

### 3.11 `aether android` — phone control over ADB

```text
aether android COMMAND [ARGS]
```

| Command | Usage | Notes |
| --- | --- | --- |
| `devices` | `aether android devices` | List attached devices |
| `setup` | `aether android setup` | Find/download ADB, grant permissions, verify the phone |
| `battery` | `aether android battery` | Level, status, temperature |
| `apps` | `aether android apps [query]` | List or search installed apps |
| `launch` | `aether android launch <package>` | Launch an app |
| `screenshot` | `aether android screenshot [path]` | Default `android.png` |
| `tap` | `aether android tap <x> <y>` | Tap coordinates |
| `swipe` | `aether android swipe <x1> <y1> <x2> <y2> [--duration 300]` | Swipe in milliseconds |
| `type` | `aether android type "<text>"` | Type into the focused field |
| `key` | `aether android key <alias>` | `home`, `back`, `volume_up`, `power`, `enter`, ... |
| `sms` | `aether android sms <number> "<body>"` | Confirms first; needs SMS permission from `setup` |
| `notifications` | `aether android notifications [--panel]` | List notifications or open the shade |
| `install` | `aether android install <apk_path>` | Install an APK |
| `pull` | `aether android pull <remote> <local>` | Copy a file off the phone |
| `push` | `aether android push <local> <remote>` | Copy a file onto the phone |

Requires USB debugging (or wireless debugging) and an authorized ADB device.
`setup` provisions platform-tools on demand. Multi-device ambiguity is an error;
disconnect extra devices or set the intended serial.

### 3.12 `aether briefing` — daily briefings

Local data only; nothing is sent externally.

| Command | Usage | Notes |
| --- | --- | --- |
| `now` | `aether briefing now` | Generate today's briefing immediately |
| `schedule` | `aether briefing schedule [--at 07:30] [--tz Asia/Calcutta] [--name daily]` | Persist a daily schedule |
| `status` | `aether briefing status` | Schedules, next runs, recent history |
| `cancel` | `aether briefing cancel [--name daily]` | Cancel a schedule; history is kept |
| `run-due` | `aether briefing run-due` | Generate briefings whose time has passed |

The backend scheduler also checks due briefings roughly once a minute while
`aether serve` runs. `run-due` is for manual or external scheduling.

### 3.13 `aether memory` — local document memory

Read-only SQLite FTS5 index over folders you opt in. Citations include the
source file and line.

| Command | Usage | Notes |
| --- | --- | --- |
| `add` | `aether memory add <folder>` | Index a folder (read-only) |
| `search` | `aether memory search "<query>" [--limit 5]` | Search with citations |
| `list` | `aether memory list` | List indexed folders and document counts |
| `reindex` | `aether memory reindex` | Pick up new, changed or deleted notes |
| `forget` | `aether memory forget <folder>` | Remove a folder from the index; files are untouched |

Secret-shaped files are filtered. `forget` never deletes documents.

### 3.14 Other top-level commands

| Command | Usage | What it does |
| --- | --- | --- |
| `setup-apps` | `aether setup-apps` | Interactively approve installed apps AETHER may open; re-run after app updates |
| `gmail-signin` | `aether gmail-signin` | Open your own browser for read-only Gmail OAuth; token stored locally |
| `gmail-signout` | `aether gmail-signout` | Remove the local Gmail token |
| `setup-live-cloud` | `aether setup-live-cloud` | Interactive opt-in for one exact EC2 start/stop or Kubernetes scale target; writes a local file only |
| `browser-login` | `aether browser-login <url>` | Open a visible browser for you to sign in yourself; requires `AETHER_BROWSER_ENABLED=1` and `AETHER_BROWSER_HOSTS` |

Notes:

- `setup-live-cloud` and `browser-login` refuse non-interactive stdin (exit 1).
- Live cloud actions still need your typed approval on the terminal within 120
  seconds and use your own AWS profile/kubeconfig.
- `browser-login` asks you to type `I SIGN IN MYSELF`; AETHER never reads,
  stores or types credentials.

### 3.15 Exit codes

| Code | Meaning |
| --- | --- |
| 0 | Success |
| 1 | Runtime failure (no provider, failed turn, critical doctor check, blocked shell command, declined setup) |
| 2 | Usage error (unknown command/tool, mutually exclusive flags) |
| 130 | Interrupted with Ctrl+C in most interactive commands |

---

## 4. Setup, start and maintenance scripts

All scripts live in `scripts/` and are run from the repository root unless
noted. Use `powershell -ExecutionPolicy Bypass -File <script>` if your policy
blocks local scripts.

### 4.1 Setup

| Script | Parameters | Purpose |
| --- | --- | --- |
| `setup-windows.ps1` | `-SkipDependencies`, `-SkipVerify`, `-NoApiKeyPrompt` | Create/repair `.venv`, install dependencies, write `.env`, install the global command, run `aether doctor` |
| `setup-and-validate.ps1` | `-SkipDependencyInstall`, `-SkipTests`, `-StartAfterSetup`, `-NoApiKeyPrompt` | Setup plus validation checks; optionally starts the terminal |
| `setup-live-voice.ps1` | `-InstallDependencies`, `-StartAfterSetup` | Configure the realtime voice stack and start the terminal |
| `setup-android.ps1` | `-Install`, `-Reinstall`, `-SkipBuild`, `-SdkRoot <path>` | Check JDK/SDK prerequisites, build the debug APK, optionally install it |
| `setup-mobile.ps1` | `-Install`, `-Start <bool>` (default `$true`), `-SkipBuild`, `-Port 8443`, `-ForceCert` | Full Windows + Android flow: environment, HTTPS certificate, APK, firewall, backend |

### 4.2 Start and stop

| Script | Parameters | Purpose |
| --- | --- | --- |
| `start-aether-terminal.ps1` | `-Call`, `-NoLaptop` | Run the floating robot in the current window |
| `start-aether-session.ps1` | `-Call`, `-NoLaptop` | Open the terminal assistant in a new PowerShell window (sign-in path) |
| `start-command-center.ps1` | none | Open `aether command-center` |
| `start-windows.ps1` | `-Port 8000`, `-BindAddress 127.0.0.1` | Optional loopback HTTP API backend; idempotent, reports the PID holding a busy port |
| `start-aether-local.ps1` | `-Python <path>`, `-BindHost 127.0.0.1`, `-Port 8000` | Minimal non-interactive API launcher using this checkout's `.venv` |
| `start-mobile.ps1` | `-Port 8443`, `-ForceCert`, `-SkipFirewall` | HTTPS LAN listener for the Android app |
| `stop-aether.ps1` | `-RemoveAutoStart`, `-Port 0` | Stop only AETHER's own processes, matched by full path |

### 4.3 Install integrations and autostart

| Script | Parameters | Purpose |
| --- | --- | --- |
| `install-aether-terminal.ps1` | `-Remove`, `-BinDir <path>` | Install/remove the global `aether` launcher and PATH entry |
| `install-aether-startup.ps1` | `-Call`, `-NoLaptop`, `-Remove`, `-Name "AETHER.lnk"`, `-StartupFolder <path>` | Per-user Startup shortcut that opens the terminal at sign-in |
| `install-global-hotkey.ps1` | `-Remove`, `-Hotkey "CTRL+ALT+A"`, `-Name "AETHER Command Center.lnk"` | Start Menu shortcut with a global hotkey for the command centre |
| `install-aether-notifications.ps1` | `-Remove` | Scheduled task "AETHER Personal Assistant Notifications" (`python -m app.windows_notifications` at logon) |
| `install-aether-voice-service.ps1` | `-Action Install\|Uninstall\|Start\|Stop\|Restart\|Status\|Logs\|Doctor`, `-WakeWord hey_jarvis\|hey_mycroft\|alexa\|hey_rhasspy`, `-Threshold 0.02-0.95` (default 0.5), `-CallMode`, `-NoStart` | Always-on voice service scheduled task "AETHER Voice Service" |
| `install-aether-reviewed.ps1` | none | Reviewed fresh-folder installer pinned to a CI commit; no startup, overwrite, secret entry, firewall or device action |

### 4.4 Build and verify

| Script | Parameters | Purpose |
| --- | --- | --- |
| `build-installer-exe.ps1` | `-OutFile <path>`, `-InstallerPath <path>`, `-CscPath <path>`, `-SelfTest`, `-KeepTemp` | Build `dist\AETHER-Setup.exe` offline |
| `https-smoke-test.ps1` | `-Port 8443`, `-StartupTimeoutSeconds 60`, `-ForceCert`, `-KeepRunning` | Boot TLS uvicorn, verify certificate chain/hostname and `/health`, then tear down |
| `verify-mobile-common.ps1` | none | Verify LAN detection, certificate generation and health helpers without starting a server |
| `smoke-test.ps1` | none | With the backend running, check `/health` and send one real Gemini request |

### 4.5 Uninstall

| Script | Parameters | Purpose |
| --- | --- | --- |
| `uninstall-aether.ps1` | `-RemoveFiles`, `-PurgeData`, `-InstallRoot <path>` | Remove the sign-in task, startup shortcut, optional install directory and global launcher PATH entry |

`-RemoveFiles` preserves a copy of `.env` as `.env.removed-<timestamp>` unless
`-PurgeData` is also passed. The uninstaller never touches a source checkout
and never runs as administrator.

---

## 5. Batch files (double-click entry points)

| File | Equivalent | Result |
| --- | --- | --- |
| `INSTALL_AETHER.bat` | `scripts\setup-windows.ps1` | Install and optionally start the terminal assistant |
| `START-AETHER.bat` | `scripts\start-aether-terminal.ps1` | Start the floating robot terminal |
| `SETUP-MOBILE.bat` | `scripts\setup-mobile.ps1` | Full phone setup and HTTPS backend |
| `START-MOBILE.bat` | `scripts\start-mobile.ps1` | Start the phone-facing HTTPS backend |
| `STOP-AETHER.bat` | `scripts\stop-aether.ps1` | Stop AETHER's own processes |

Each batch file sets its own execution policy for the process, so no manual
PowerShell configuration is required.

---

## 6. Environment variables

Settings load from the repository-root `.env`; real environment variables win.
Relative paths are resolved against the repository root.

### 6.1 AI providers

| Variable | Default | Notes |
| --- | --- | --- |
| `AETHER_AI_PROVIDER` | `auto` | `auto`, `gemini`, `openrouter` or `groq`; moves that provider first |
| `GEMINI_API_KEY` | empty | Required for `aether call`/`aether start` and Gemini text |
| `GEMINI_MODEL` | `gemini-3.5-flash` | Primary Gemini text model |
| `GEMINI_MODEL_FALLBACK` | `gemini-3.1-flash-lite,gemini-3.6-flash,gemini-3.7-flash` | Comma-separated fallback chain |
| `GEMINI_LIVE_MODEL` | `gemini-3.8-live` | Bidirectional voice model; must be enabled for the project |
| `GEMINI_LIVE_VOICE` | `Charon` | Live voice name |
| `OPENROUTER_API_KEY` | empty | Optional OpenAI-compatible provider |
| `OPENROUTER_MODEL` | `openai/gpt-4o-mini` | OpenRouter model |
| `GROQ_API_KEY` | empty | Optional Groq provider |
| `GROQ_MODEL` | `llama-3.3-70b-versatile` | Groq model |

### 6.2 Voice and wake word

| Variable | Default | Notes |
| --- | --- | --- |
| `AETHER_WAKEWORD_ENABLED` | `true` | Used by the always-on voice service |
| `AETHER_WAKEWORD_MODEL` | `hey_jarvis` | `hey_jarvis`, `hey_mycroft`, `alexa`, `hey_rhasspy`; `aether` is not a bundled model |
| `AETHER_WAKEWORD_THRESHOLD` | `0.5` | Detection threshold |
| `AETHER_WAKEWORD_MODELS_DIR` | unset | Optional directory containing `<model>.onnx` |
| `AETHER_FIRST_TOKEN_TIMEOUT` | `10` | Seconds before trying the next model |
| `AETHER_CHUNK_TIMEOUT` | `90` | Seconds between stream chunks before failover |
| `AETHER_MODEL_COOLDOWN` | `300` | Seconds a failing model is skipped |

### 6.3 Server and security

| Variable | Default | Notes |
| --- | --- | --- |
| `HOST` | `127.0.0.1` | API bind address |
| `PORT` | `8000` | API port |
| `ENVIRONMENT` | `development` | `development`, `staging`, `production` |
| `CORS_ORIGINS` | localhost:3000/8000 entries | Comma-separated allowed origins |
| `AETHER_API_TOKEN` | empty | Master/legacy bearer token; 32+ chars, not `replace_*` |
| `SECRET_KEY` | empty | 32+ chars; `aether serve` mints an ephemeral one if unset |
| `AETHER_DB_PATH` | `data/aether.sqlite3` | SQLite database path |
| `RATE_LIMIT_ENABLED` | `true` | Per-IP `/api/` sliding window |
| `RATE_LIMIT_DEFAULT` | `100/minute` | Default API limit |
| `AETHER_API_URL` | `http://127.0.0.1:8000` | Backend URL for `aether chat`/`status`; HTTPS or localhost only |
| `AETHER_SECRET_BACKEND` | `legacy-env` | `os-keyring` reads keys from the OS credential store |

### 6.4 Usage metering and budget

| Variable | Default | Notes |
| --- | --- | --- |
| `USAGE_METERING_ENABLED` | `true` | Record token/cost estimates locally |
| `USAGE_BUDGET_DAILY_USD` | `0` | `0` disables the budget |
| `USAGE_BUDGET_MODE` | `warn` | `off`, `warn` or `block` (HTTP 429 on AI routes) |
| `USAGE_RETENTION_DAYS` | `90` | Prune older usage rows |

### 6.5 Features and integrations

| Variable | Default | Notes |
| --- | --- | --- |
| `ENABLE_SERVER_HISTORY` | `false` | Server-side chat history |
| `ENABLE_MEMORY_SUGGESTIONS` | `false` | Memory suggestion prompts |
| `ENABLE_TOOLS` | `true` | Tool loop |
| `RESEARCH_CACHE_TTL` | `300` | Research cache seconds |
| `RESEARCH_TIMEOUT` | `10` | Research request timeout |
| `GOOGLE_OAUTH_CLIENT_ID` | empty | Google OAuth client |
| `GOOGLE_OAUTH_CLIENT_SECRET` | empty | Google OAuth secret |
| `GOOGLE_OAUTH_REDIRECT_URI` | `http://127.0.0.1:8000/api/integrations/google/callback` | OAuth redirect |
| `WHATSAPP_ACCESS_TOKEN` | empty | Meta WhatsApp Cloud API token |
| `WHATSAPP_PHONE_NUMBER_ID` | empty | Meta sender phone number ID |
| `DOCUMENT_ALLOWED_ROOTS` | empty | Semicolon-separated absolute document roots |
| `AETHER_AGENT_TOKEN` | empty | Windows companion agent token (32+ chars) |
| `AETHER_ALLOWED_URL_HOSTS` | `google.com;github.com;youtube.com;stackoverflow.com` | Agent URL allowlist |
| `GITHUB_ALERT_WEBHOOK_SECRET` | empty | HMAC secret for workflow-failure reports |
| `GITHUB_ALERT_REPOSITORIES` | empty | Exact `repository_id=owner/repo` pairs separated by semicolons |
| `AETHER_BROWSER_ENABLED` | unset | Set to `1` for `aether browser-login` and approved signed-in reads |
| `AETHER_BROWSER_HOSTS` | unset | Exact comma-separated host allowlist for signed-in browsing |
| `AETHER_LIVE_MAX_SESSION_SECONDS` | `900` | Live Voice session cap |
| `AETHER_LIVE_IDLE_TIMEOUT_SECONDS` | `120` | Live Voice idle timeout |
| `AETHER_LIVE_MAX_AUDIO_BYTES_PER_MINUTE` | `2880000` | Audio budget per minute |
| `AETHER_LIVE_MAX_CONCURRENT_SESSIONS` | `2` | Global concurrent Live sessions |
| `AETHER_LIVE_APPROVAL_TIMEOUT_SECONDS` | `60` | Live tool approval timeout |

### 6.6 Client/UI overrides

| Variable | Effect |
| --- | --- |
| `AETHER_ROBOT_ASCII=1` | Force ASCII robot art |
| `AETHER_ROBOT_NO_COLOR=1` or `NO_COLOR` | Disable colour |
| `AETHER_ACCESS_POLICY` | Path to the optional owner access-policy JSON |
| `AETHER_SECURITY_DB` | Override the security/approval SQLite path |
| `AETHER_DASHBOARD_DIR` | Owner-configured output directory for the custom dashboard tool |
| `AETHER_SETUP_NO_PAUSE=1` | Suppress the installer's final keypress |

---

## 7. Verification checklist

Run from the repository root after any change:

```powershell
# Lint and compile
.\.venv\Scripts\python.exe -m ruff check .
.\.venv\Scripts\python.exe -m compileall -q app aether windows_agent aether_cli.py

# Full test suite
.\.venv\Scripts\python.exe -m pytest -q

# Runtime checks
aether doctor
aether tools
aether status

# Optional API backend checks (backend must be running)
.\scripts\smoke-test.ps1

# Phone stack: TLS, certificate chain, hostname, /health
.\scripts\https-smoke-test.ps1

# Installer payload self-test
.\scripts\build-installer-exe.ps1 -SelfTest
```

Expected results:

- `ruff check .` prints `All checks passed!`
- `compileall` exits 0 with no output
- `pytest -q` ends with all tests passed and skipped device tests listed
- `aether doctor` shows no `FAIL` rows (warnings are allowed)
- `https-smoke-test.ps1` exits 0

---

## 8. Troubleshooting

| Symptom | Fix |
| --- | --- |
| `aether` is not recognized | Open a new terminal, or prepend `%LOCALAPPDATA%\Programs\AETHER\bin` to PATH; re-run `install-aether-terminal.ps1` |
| `No AI provider configured` | Set `GEMINI_API_KEY`, `OPENROUTER_API_KEY` or `GROQ_API_KEY` in `.env` |
| `Voice stack is not installed` | `.\.venv\Scripts\python.exe -m pip install -r requirements-voice.txt` |
| API returns 503 about `AETHER_API_TOKEN` | Set a random token of 32+ characters that does not start with `replace_` |
| Port 8000 already in use | `.\scripts\start-windows.ps1` prints the owning PID; stop it or pass `-Port 8001` |
| Android cannot connect | Use `start-mobile.ps1`, install `data\tls\aether-ca.crt` once, and keep the window open |
| App asks for a device token / pairing token | The device token is issued by the app: paste `AETHER_API_TOKEN` from `.env` into **Backend master token (pairing only)** and tap **Pair device**. Scripts intentionally do not print the token |
| PowerShell blocks the script | `powershell -ExecutionPolicy Bypass -File <script>` (process scope only) |
| `aether browser-login` refuses | Set `AETHER_BROWSER_ENABLED=1` and `AETHER_BROWSER_HOSTS` first |
| `setup-live-cloud` refuses | Run it in an interactive terminal (not piped/CI) |
| Tests fail only on a device check | Those checks require a real Windows laptop/phone; CI skips them |

---

## 9. Keeping this page current

Documentation is part of the definition of done:

1. Add or change a Typer command/option in `aether_cli.py` → update section 3.
2. Add or change a script parameter in `scripts/*.ps1` → update section 4.
3. Add or change an environment variable in `.env.example`/`app/core/config.py`
   → update section 6.
4. Add or remove a batch entry point → update section 5.
5. Run the section 7 checks and paste the real results in the change
   description.
