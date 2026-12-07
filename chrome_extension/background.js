// AETHER background service worker.
//
// Role: talk to the local native messaging host (the only channel to the
// AETHER backend) and execute backend-approved Chrome commands. The side
// panel never talks to Chrome APIs directly; every UI request is validated
// by the backend first, so approvals and audit stay in one place.

import { createDispatcher } from './dispatcher.js';

const NATIVE_HOST = 'com.aether.browser';
const PING_INTERVAL_MS = 20_000;
const UI_TIMEOUT_MS = 60_000;
const RECONNECT_BASE_MS = 1_000;
const RECONNECT_MAX_MS = 30_000;

let port = null;
let reconnectAttempt = 0;
let reconnectTimer = null;
let pingTimer = null;

/** UI requests in flight: id -> {resolve, reject, timer}. */
const pendingUi = new Map();

const dispatch = createDispatcher(chrome);

function manifestVersion() {
  try {
    return chrome.runtime.getManifest().version;
  } catch {
    return '0.0.0';
  }
}

function post(message) {
  if (!port) return false;
  try {
    port.postMessage(message);
    return true;
  } catch (err) {
    console.warn('[AETHER] postMessage failed:', err?.message ?? err);
    return false;
  }
}

function scheduleReconnect() {
  if (reconnectTimer !== null) return;
  const delay = Math.min(RECONNECT_BASE_MS * 2 ** reconnectAttempt, RECONNECT_MAX_MS);
  reconnectAttempt += 1;
  reconnectTimer = setTimeout(() => {
    reconnectTimer = null;
    connect();
  }, delay);
}

function startPing() {
  if (pingTimer !== null) return;
  pingTimer = setInterval(() => {
    if (!port) {
      clearInterval(pingTimer);
      pingTimer = null;
      return;
    }
    post({ type: 'ping' });
  }, PING_INTERVAL_MS);
}

function stopPing() {
  if (pingTimer !== null) {
    clearInterval(pingTimer);
    pingTimer = null;
  }
}

function failAllUi(code, message) {
  for (const [, entry] of pendingUi) {
    clearTimeout(entry.timer);
    entry.resolve({ status: 'error', error: { code, message } });
  }
  pendingUi.clear();
}

function connect() {
  if (port) return;
  let candidate;
  try {
    candidate = chrome.runtime.connectNative(NATIVE_HOST);
  } catch (err) {
    console.warn('[AETHER] connectNative failed:', err?.message ?? err);
    scheduleReconnect();
    return;
  }
  port = candidate;
  reconnectAttempt = 0;

  candidate.onMessage.addListener((msg) => {
    handleHostMessage(msg).catch((err) => {
      console.error('[AETHER] message handling failed:', err?.message ?? err);
    });
  });

  candidate.onDisconnect.addListener(() => {
    const reason = chrome.runtime.lastError?.message ?? 'native host disconnected';
    console.warn('[AETHER] bridge lost:', reason);
    port = null;
    stopPing();
    failAllUi('BRIDGE_DISCONNECTED', `native host disconnected: ${reason}`);
    scheduleReconnect();
  });

  post({
    type: 'hello',
    protocol: 1,
    extension_version: manifestVersion(),
    user_agent: typeof navigator !== 'undefined' ? navigator.userAgent : null,
  });
  startPing();
}

async function handleHostMessage(msg) {
  if (!msg || typeof msg !== 'object' || typeof msg.type !== 'string') return;
  switch (msg.type) {
    case 'execute': {
      let response;
      try {
        const result = await dispatch(msg.action, msg.args ?? {});
        response = { type: 'result', id: msg.id, ok: true, result };
      } catch (err) {
        response = {
          type: 'result',
          id: msg.id,
          ok: false,
          error: {
            code: typeof err?.code === 'string' ? err.code : 'EXECUTION_FAILED',
            message: String(err?.message ?? err),
          },
        };
      }
      post(response);
      break;
    }
    // The backend replies with 'ui_response'; 'ui_result' is accepted as a
    // legacy alias so either name resolves the pending panel request.
    case 'ui_result':
    case 'ui_response': {
      const entry = pendingUi.get(msg.id);
      if (!entry) return;
      clearTimeout(entry.timer);
      pendingUi.delete(msg.id);
      entry.resolve(msg.payload ?? { status: 'error', error: { code: 'EMPTY_RESPONSE', message: 'backend returned no payload' } });
      break;
    }
    case 'ping':
      post({ type: 'pong' });
      break;
    default:
      // Unknown message types are ignored on purpose (forward compatibility).
      break;
  }
}

function forwardUiRequest(msg) {
  if (!port) {
    return Promise.resolve({
      status: 'error',
      error: {
        code: 'BRIDGE_UNAVAILABLE',
        message: 'native host is not connected; run native_host/install_native_host.ps1 and restart Chrome',
      },
    });
  }
  const id = `ui-${crypto.randomUUID()}`;
  const timeoutMs = typeof msg.timeout_ms === 'number' && msg.timeout_ms > 0 ? msg.timeout_ms : UI_TIMEOUT_MS;
  return new Promise((resolve) => {
    const timer = setTimeout(() => {
      pendingUi.delete(id);
      resolve({
        status: 'error',
        error: { code: 'UI_TIMEOUT', message: `no backend response within ${Math.round(timeoutMs / 1000)}s` },
      });
    }, timeoutMs);
    pendingUi.set(id, { resolve, reject: () => {}, timer });
    const sent = post({ type: 'ui_request', id, kind: msg.kind, payload: msg.payload ?? {} });
    if (!sent) {
      clearTimeout(timer);
      pendingUi.delete(id);
      resolve({
        status: 'error',
        error: { code: 'BRIDGE_UNAVAILABLE', message: 'failed to reach native host' },
      });
    }
  });
}

// Side panel -> background request channel.
//
// Origin validation: only messages coming from this extension's own pages
// (chrome.runtime.id match AND a chrome-extension:// sender URL) are
// accepted. Content scripts report the page URL as sender.url and web pages
// cannot spoof sender.id, so both are rejected here (fail closed).
const EXTENSION_URL_PREFIX = `chrome-extension://${chrome.runtime.id}/`;

function isTrustedExtensionPage(sender) {
  if (!sender || typeof sender !== 'object') return false;
  if (sender.id !== chrome.runtime.id) return false;
  return typeof sender.url === 'string' && sender.url.startsWith(EXTENSION_URL_PREFIX);
}

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (!msg || typeof msg !== 'object') return false;
  if (msg.type === 'aether_ui' || msg.type === 'aether_state') {
    if (!isTrustedExtensionPage(sender)) {
      console.warn('[AETHER] rejected message from untrusted sender:', sender?.url ?? sender?.id ?? 'unknown');
      if (msg.type === 'aether_ui') {
        sendResponse({
          status: 'error',
          error: { code: 'UNTRUSTED_SENDER', message: 'message origin is not the AETHER side panel' },
        });
        return false;
      }
      sendResponse({ connected: false, extension_version: manifestVersion(), pending_ui: 0, untrusted: true });
      return false;
    }
  }
  if (msg.type === 'aether_ui') {
    forwardUiRequest(msg)
      .then(sendResponse)
      .catch((err) => {
        sendResponse({ status: 'error', error: { code: 'UI_FAILED', message: String(err?.message ?? err) } });
      });
    return true; // keep the message channel open for the async response
  }
  if (msg.type === 'aether_state') {
    sendResponse({
      connected: Boolean(port),
      extension_version: manifestVersion(),
      pending_ui: pendingUi.size,
    });
    return false;
  }
  return false;
});

// Open the side panel when the toolbar icon is clicked.
function configureSidePanel() {
  if (chrome.sidePanel?.setPanelBehavior) {
    chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: true }).catch(() => {});
  }
}

chrome.runtime.onInstalled.addListener(configureSidePanel);
chrome.runtime.onStartup.addListener(() => {
  configureSidePanel();
  connect();
});
configureSidePanel();
connect();
