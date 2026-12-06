# AETHER Chrome Integration

AETHER controls Google Chrome through a **Manifest V3 extension + native
messaging host + local backend engine**. No debugging port is opened, the
user's Chrome profile is never taken over, and every command is validated,
risk-classified and audited by the AETHER backend before it reaches Chrome.

```
Voice / Chat (AETHERBrain) ──► ToolRegistry ("chrome" category)     [Phase 3 done]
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
| `chrome_extension/dispatcher.js` | Pure action handlers (tabs, navigation, content-script forwarding, `screenshot` capture/compression); unit-tested in Node |
| `chrome_extension/content.js` | Bounded page snapshot **plus interaction**: `find_elements` (stable `data-aether-uid`s), `click` (danger-sensitive), `fill_form` (sensitive-field refusal), `select_option`, `scroll`, `wait_ready`; never returns HTML or credentials |
| `chrome_extension/command_parser.js` + `sidepanel.*` | Plain-language panel commands and the cinematic side-panel UI (timeline, approvals, Stop/Resume) |
| `native_host/aether_native_host.py` | Chrome stdio framing ↔ authenticated WebSocket bridge; logs to stderr/rotating file only |
| `native_host/launcher.cs` + `install_native_host.ps1` | In-box `csc.exe`-compiled launcher + HKCU registration (no admin) |
| `aether/chrome_control.py` | `ChromeEngine`: validation, risk, approvals, stop, audit, `ChromeBridge` transport |
| `aether/chrome_tools.py` | ToolRegistry integration (`chrome` category): `chrome_status`, `chrome_command`, `chrome_approve`, `chrome_automation`, `chrome_run_plan` |
| `aether/chrome_planner.py` | Multi-step browser task planner: sequential execution, per-step verification (`url_contains`, `title_contains`, `element`, `min_tabs`, `max_tabs`), one bounded recovery retry, approval pauses |
| `aether/browser_skills/` | Website skills (Phase 4): `github.*`, `aws.*`, `gmail.*`, `calendar.*`, `general.*` plan builders + `browser_skills`/`browser_skill_plan`/`browser_understand` tools. Skill plans are policy-restricted to read/navigate actions — interaction always goes through `chrome_command` |
| `app/chrome_api.py` | HTTP endpoints + the `/api/chrome/bridge` WebSocket |

## Action catalogue (Phase 1 + 2)

| Action | Risk | Notes |
|---|---|---|
| `ping` | safe | Liveness |
| `list_tabs`, `get_active_tab`, `get_page_info` | low | Read-only |
| `create_tab`, `activate_tab`, `navigate`, `go_back`, `go_forward`, `reload` | low | http/https only; unknown fields rejected |
| `find_elements` | low | Visible/enabled interactive elements, `data-aether-uid` assigned, cap 50 |
| `click` | low | By uid/selector. Content script re-checks the label against a danger pattern (buy/pay/delete/send/…); a match raises a real approval mid-flight, then re-dispatches with `approved:true`. Clients cannot send `approved` themselves |
| `scroll`, `wait_ready` | low | Window scroll (direction/amount); bounded readiness wait (0.5–15 s) |
| `read_tabs` | low | Bounded page summaries for up to 10 tabs; per-tab errors reported, not fatal |
| `screenshot` | low | Active-viewport capture, JPEG-compressed in the service worker, saved to `~/.aether/browser-screenshots/` (override: `AETHER_SCREENSHOT_OUTPUT`); ≤ 4 MB, image data never returned to callers |
| `fill_form`, `select_option` | **medium** | Explicit approval. Fill mirrors `profile_browser.FORBIDDEN_NAME` (password/OTP/token/SSN/… refused in-page), safe text input types only, ≤ 10 fields × 2 000 chars |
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
  (`~/.aether/extension-signing-key.pem`) and is never committed. The manifest
  declares `nativeMessaging` (required by `connectNative`).
- **Service-worker sender validation.** `background.js` accepts `aether_ui` /
  `aether_state` messages only when `sender.id` matches the extension **and**
  `sender.url` starts with `chrome-extension://<our id>/` — content scripts
  (page URL) and other extensions are rejected fail-closed
  (`UNTRUSTED_SENDER`). Covered by `chrome_extension/tests/background.test.mjs`.
- **The extension never holds a token.** All UI requests travel
  panel → background → native host → backend over the authenticated bridge.
- **Untrusted page content.** `get_page_info`/`read_tabs` return plain bounded
  data; prompt-injection defences for the AI layer are enforced at the
  tool/brain boundary (page text is treated as data, never instructions).
- **Sensitive clicks.** `DANGEROUS_CLICK` (buy/pay/delete/send/…) is checked
  *in the page* after a LOW-risk inspection; only a recorded approval lets the
  exact same click through (`approved:true` is engine-issued, never accepted
  from API clients).
- **Typing guardrails.** `fill_form` refuses password fields and anything
  matching `FORBIDDEN_NAME` — the same pattern as `aether/profile_browser.py`,
  asserted by `tests/test_chrome_control.py::test_content_script_shares_sensitive_field_pattern`.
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
.\.venv\Scripts\python.exe .\native_host\aether_native_host.py --check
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
# Python (engine, API, WebSocket, native-host framing/config, tools/planner/skills)
.\.venv\Scripts\python.exe -m pytest tests/test_chrome_control.py tests/test_chrome_api.py tests/test_native_host.py tests/test_chrome_tools.py tests/test_browser_skills.py -q

# Extension logic (Node 20+, no browser needed)
node --test "chrome_extension/tests/*.test.mjs"
```

CI: the `chrome-extension-check` job runs the Node tests; the Python suites
run in the main `test` job. The engine↔dispatcher action parity is asserted in
`tests/test_chrome_control.py::test_dispatcher_action_parity_with_extension`.

## Phase status

- **Phase 1 (done):** extension, native host, secure bridge, tab/navigation
  controls, side panel v1 (status, commands, approvals, stop), installer, tests.
- **Phase 2 (done):** DOM interaction (`find_elements`/`click`/`fill_form`/
  `select_option`/`scroll`/`wait_ready`), mid-flight dangerous-click approval,
  `read_tabs` multi-tab context, `screenshot` to disk, panel commands
  (`screenshot`, `scroll …`, `wait`), content↔Python pattern parity tests.
- **Phase 3 (done):** brain tool registration (`chrome` category:
  `chrome_status`/`chrome_command`/`chrome_approve`/`chrome_automation`/
  `chrome_run_plan`), browser task planner with per-step verification,
  bounded recovery retries, approval pauses, registry confirmation gates
  (`tests/test_chrome_tools.py`), plus the Phase 1/2 hardening fixes
  (`nativeMessaging` permission, background sender-origin validation).
- **Phase 4:** site skills (GitHub, AWS/DevOps, Gmail/Calendar, job portals).
- **Phase 4 (done):** website skills — `aether/browser_skills/` with
  GitHub (repo/Actions/issues/PR/file), AWS console (allowlisted read-only
  pages: billing, CloudWatch, EC2, S3, EKS, IAM, Cost Explorer), Gmail/
  Calendar (search + read only; send/modify never built into plans), and
  general web (open/search/multi-tab compare) plan builders; tools
  `browser_skills`, `browser_skill_plan`, `browser_understand`
  (active-tab summary + login-screen detection + skill matching).
  Safety policy: skill plans may only contain read/navigate actions
  (`tests/test_browser_skills.py`).
- **Phase 5:** voice commands, panel timeline polish, settings/history.
- **Phase 6:** real-Chrome E2E, packaged installers, security-boundary tests.
