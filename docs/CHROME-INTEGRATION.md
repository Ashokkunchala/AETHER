# AETHER Chrome Integration

AETHER controls Google Chrome through a **Manifest V3 extension + native
messaging host + local backend engine**. No debugging port is opened, the
user's Chrome profile is never taken over, and every command is validated,
risk-classified and audited by the AETHER backend before it reaches Chrome.

```
Voice / Chat (AETHERBrain) ──► ToolRegistry ("chrome" category)     [Phase 3]
                                      │
AETHER Side Panel ──sendMessage──► background.js (executor)
        │                                ▲
        │                         native messaging (stdio, 4-byte framed JSON)
        │                                │
        │                    native_host/aether_native_host.py
        │                                │  WebSocket + Bearer token (loopback only)
        ▼                                ▼
        └──────────────► app/chrome_api.py  (/api/chrome/* + WS /api/chrome/bridge)
                                      │
                         aether/chrome_control.py  (ChromeEngine)
                           ├─ strict per-action validation
                           ├─ risk: LOW runs, MEDIUM+ needs explicit approval
                           ├─ SecurityStore approvals (single-use, TTL, hashed)
                           ├─ emergency stop (engine + global)
                           └─ redacted audit (chrome.<action> + outcome only)
```

## Components

| Path | Role |
|---|---|
| `chrome_extension/manifest.json` | MV3 manifest with a **pinned extension key** (stable ID `lkdkkobmdaklkfdpoahfnfbkommbicpi`) so the native host allowlist can be exact |
| `chrome_extension/background.js` | Service worker: native port lifecycle, heartbeats, command dispatcher invocation, side-panel request forwarding |
| `chrome_extension/dispatcher.js` | Pure action handlers (`ping`, tabs, navigation, `get_page_info`); unit-tested in Node |
| `chrome_extension/content.js` | Bounded page snapshot (title, meta, headings, counts, 4 000-char excerpt); never returns HTML or credentials |
| `chrome_extension/command_parser.js` + `sidepanel.*` | Plain-language panel commands and the cinematic side-panel UI (timeline, approvals, Stop/Resume) |
| `native_host/aether_native_host.py` | Chrome stdio framing ↔ authenticated WebSocket bridge; logs to stderr/rotating file only |
| `native_host/launcher.cs` + `install_native_host.ps1` | In-box `csc.exe`-compiled launcher + HKCU registration (no admin) |
| `aether/chrome_control.py` | `ChromeEngine`: validation, risk, approvals, stop, audit, `ChromeBridge` transport |
| `app/chrome_api.py` | HTTP endpoints + the `/api/chrome/bridge` WebSocket |

## Action catalogue (Phase 1)

| Action | Risk | Notes |
|---|---|---|
| `ping` | safe | Liveness |
| `list_tabs`, `get_active_tab`, `get_page_info` | low | Read-only |
| `create_tab`, `activate_tab`, `navigate`, `go_back`, `go_forward`, `reload` | low | http/https only; unknown fields rejected |
| `close_tab` | **medium** | Explicit approval (side panel prompt / `decision` API) |

Risk classes follow `aether.tools.registry.Risk`. MEDIUM+ commands never
auto-approve; approvals are single-use, TTL-bound (120 s) and scope-hashed in
`SecurityStore` — arguments are never stored.

## Security model

- **No listening debug port.** The extension connects *out* via native
  messaging; the host connects *out* to `ws://127.0.0.1:PORT/api/chrome/bridge`
  with `Authorization: Bearer $AETHER_API_TOKEN`. Non-loopback bridge URLs are
  refused at host startup.
- **Origin pinning.** The Chrome host manifest `allowed_origins` contains only
  `chrome-extension://lkdkkobmdaklkfdpoahfnfbkommbicpi/`; Chrome refuses any
  other extension. The private signing key lives outside the repo
  (`~/.aether/extension-signing-key.pem`) and is never committed.
- **The extension never holds a token.** All UI requests travel
  panel → background → native host → backend over the authenticated bridge.
- **Untrusted page content.** `get_page_info` returns plain bounded data;
  prompt-injection defences for the AI layer are enforced at the tool/brain
  boundary (page text is treated as data, never instructions).
- **Emergency stop.** `POST /api/chrome/stop {"enabled": true}` (panel Stop
  button) blocks all engine commands and fails in-flight ones; the global
  `SecurityStore` stop also blocks the engine.
- **Audit.** `execution_audit` rows: `chrome.<action>` + outcome only
  (`started`, `completed`, `failed:<code>`, `approval_required`, `denied`).

## Install (Windows, user scope)

```powershell
# 1. Native host (compiles launcher, writes manifest, registers HKCU)
.\native_host\install_native_host.ps1

# 2. Backend
.\.venv\Scripts\uvicorn.exe app.main_enhanced:app --port 8000

# 3. Extension
#    chrome://extensions -> Developer mode -> Load unpacked -> .\chrome_extension
```

Verify the host configuration any time:

```powershell
.\.venv\Scripts\python.exe\native_host\aether_native_host.py --check
```

Uninstall the host (extension can remain):

```powershell
.\native_host\install_native_host.ps1 -Uninstall
```

## HTTP API (Bearer `AETHER_API_TOKEN`)

| Endpoint | Body | Returns |
|---|---|---|
| `GET /api/chrome/status` | – | bridge/stopped/pending + action catalogue |
| `POST /api/chrome/command` | `{"action", "args", "timeout_s?"}` | `{"status":"ok"…}` \| `{"status":"approval_required","pending_id"…}` \| `{"status":"error","error":{code,message}}` |
| `POST /api/chrome/decision` | `{"pending_id","approve"}` | `ok` / `denied` / error |
| `POST /api/chrome/stop` | `{"enabled":bool}` | engine status |
| `GET /api/chrome/approvals` | – | pending approvals (no arguments exposed) |
| `WS /api/chrome/bridge` | `Authorization` header | native-host transport (`hello`/`result`/`ui_request` ↔ `execute`/`ui_response`/`ping`) |

WebSocket close codes: `4401` bad/missing token, `4403` auth backend failure,
`4409` another Chrome bridge already connected.

## Testing

```powershell
# Python (engine, API, WebSocket, native-host framing/config)
.\.venv\Scripts\python.exe -m pytest tests/test_chrome_control.py tests/test_chrome_api.py tests/test_native_host.py -q

# Extension logic (Node 20+, no browser needed)
node --test "chrome_extension/tests/*.test.mjs"
```

CI: the `chrome-extension-check` job runs the Node tests; the Python suites
run in the main `test` job. The engine↔dispatcher action parity is asserted in
`tests/test_chrome_control.py::test_dispatcher_action_parity_with_extension`.

## Phase status

- **Phase 1 (done):** extension, native host, secure bridge, tab/navigation
  controls, side panel v1 (status, commands, approvals, stop), installer, tests.
- **Phase 2:** DOM/a11y interaction (click/fill/scroll/select), screenshots,
  multi-tab context, downloads to approved directories.
- **Phase 3:** brain tool registration (`chrome` category), task planner,
  verification/recovery loops.
- **Phase 4:** site skills (GitHub, AWS/DevOps, Gmail/Calendar, job portals).
- **Phase 5:** voice commands, panel timeline polish, settings/history.
- **Phase 6:** real-Chrome E2E, packaged installers, security-boundary tests.
