// Unit tests for the AETHER background service worker: origin validation on
// the side-panel message channel. The service worker is the only component
// that can reach the native messaging host, so every inbound message must
// come from this extension's own pages (never from content scripts or web
// pages).
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { runInNewContext } from 'node:vm';
import { test } from 'node:test';

const here = dirname(fileURLToPath(import.meta.url));
const EXTENSION_ID = 'lkdkkobmdaklkfdpoahfnfbkommbicpi';
const EXTENSION_PREFIX = `chrome-extension://${EXTENSION_ID}/`;

function loadBackground() {
  let source = readFileSync(join(here, '..', 'background.js'), 'utf8');
  // background.js is an ES module; strip the dispatcher import and inject a
  // stub so the worker can run inside a plain vm sandbox.
  source = source.replace(
    /^import\s*\{[^}]*\}\s*from\s*'\.\/dispatcher\.js';\s*$/m,
    '',
  );
  assert.ok(!source.includes("from './dispatcher.js'"), 'import should be stripped');

  const nativePort = {
    posted: [],
    messageListeners: [],
    onMessage: {
      addListener(fn) {
        nativePort.messageListeners.push(fn);
      },
    },
    onDisconnect: { addListener() {} },
    postMessage(msg) {
      this.posted.push(msg);
    },
  };

  const messageListeners = [];
  let uuidSeq = 0;
  // Fake timers: the worker schedules a 20 s ping and 60 s UI timeouts, which
  // would otherwise keep the node:test process alive after the suite ends.
  let timerSeq = 0;
  const timers = new Map();
  const fakeSetTimeout = (fn, ms) => {
    timerSeq += 1;
    timers.set(timerSeq, { fn, ms, kind: 'timeout' });
    return timerSeq;
  };
  const fakeSetInterval = (fn, ms) => {
    timerSeq += 1;
    timers.set(timerSeq, { fn, ms, kind: 'interval' });
    return timerSeq;
  };
  const fakeClear = (id) => {
    timers.delete(id);
    return true;
  };
  const sandbox = {
    console: { log() {}, warn() {}, error() {} },
    crypto: { randomUUID: () => `test-uuid-${++uuidSeq}` },
    setTimeout: fakeSetTimeout,
    clearTimeout: fakeClear,
    setInterval: fakeSetInterval,
    clearInterval: fakeClear,
    createDispatcher: () => async () => ({ ok: true }),
    navigator: { userAgent: 'node-test' },
    chrome: {
      runtime: {
        id: EXTENSION_ID,
        lastError: null,
        getManifest: () => ({ version: '0.1.0' }),
        connectNative: () => nativePort,
        onMessage: {
          addListener(fn) {
            messageListeners.push(fn);
          },
        },
        onInstalled: { addListener() {} },
        onStartup: { addListener() {} },
      },
      sidePanel: {
        setPanelBehavior: () => Promise.resolve(),
      },
    },
  };

  runInNewContext(source, sandbox, { filename: 'background.js' });
  assert.equal(messageListeners.length, 1, 'background registers one onMessage listener');
  return { dispatchToPanel: messageListeners[0], nativePort, timers };
}

/** Deliver a host -> background frame (as the native port would). */
function fromHost(nativePort, msg) {
  for (const fn of nativePort.messageListeners) fn(msg);
}

function trustedSender() {
  return { id: EXTENSION_ID, url: `${EXTENSION_PREFIX}sidepanel.html` };
}

test('aether_ui from the side panel is forwarded to the native host', () => {
  const { dispatchToPanel, nativePort } = loadBackground();
  const response = dispatchToPanel(
    { type: 'aether_ui', kind: 'command', payload: { action: 'list_tabs' } },
    trustedSender(),
    () => {},
  );
  assert.equal(response, true); // async channel kept open
  const forwarded = nativePort.posted.find((m) => m.type === 'ui_request');
  assert.ok(forwarded, 'ui_request must reach the native port');
  assert.equal(forwarded.kind, 'command');
});

test('aether_ui from a content script (page URL) is rejected', () => {
  const { dispatchToPanel, nativePort } = loadBackground();
  let captured;
  const response = dispatchToPanel(
    { type: 'aether_ui', kind: 'command', payload: { action: 'close_tab', args: { tab_id: 1 } } },
    { id: EXTENSION_ID, url: 'https://evil.example/page' },
    (r) => {
      captured = r;
    },
  );
  assert.equal(response, false);
  assert.equal(captured.status, 'error');
  assert.equal(captured.error.code, 'UNTRUSTED_SENDER');
  assert.equal(
    nativePort.posted.filter((m) => m.type === 'ui_request').length,
    0,
    'nothing must reach the native host',
  );
});

test('aether_ui from another extension id is rejected', () => {
  const { dispatchToPanel, nativePort } = loadBackground();
  let captured;
  dispatchToPanel(
    { type: 'aether_ui', kind: 'stop', payload: {} },
    { id: 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', url: `${EXTENSION_PREFIX}sidepanel.html` },
    (r) => {
      captured = r;
    },
  );
  assert.equal(captured.error.code, 'UNTRUSTED_SENDER');
  assert.equal(nativePort.posted.filter((m) => m.type === 'ui_request').length, 0);
});

test('aether_ui without a sender is rejected (fail closed)', () => {
  const { dispatchToPanel } = loadBackground();
  let captured;
  dispatchToPanel({ type: 'aether_ui', kind: 'status', payload: {} }, undefined, (r) => {
    captured = r;
  });
  assert.equal(captured.error.code, 'UNTRUSTED_SENDER');
});

test('aether_state from the side panel reports real bridge state', () => {
  const { dispatchToPanel } = loadBackground();
  let captured;
  const keepOpen = dispatchToPanel({ type: 'aether_state' }, trustedSender(), (r) => {
    captured = r;
  });
  assert.equal(keepOpen, false);
  assert.equal(captured.connected, true);
  assert.equal(captured.extension_version, '0.1.0');
  assert.equal(captured.untrusted, undefined);
});

test('aether_state from an untrusted sender is flagged and leaks nothing', () => {
  const { dispatchToPanel } = loadBackground();
  let captured;
  dispatchToPanel({ type: 'aether_state' }, { id: EXTENSION_ID, url: 'https://evil.example/' }, (r) => {
    captured = r;
  });
  assert.equal(captured.untrusted, true);
  assert.equal(captured.connected, false);
  assert.equal(captured.pending_ui, 0);
});

// ---------------------------------------------------------------------------
// Side-panel round trip: ui_request -> native host -> ui_response -> panel.
// The backend answers with 'ui_response'; a mismatch here silently turned
// every panel command into a 60 s UI_TIMEOUT (approval banner never showed).
// ---------------------------------------------------------------------------

function requestUi(dispatchToPanel, nativePort) {
  let captured;
  const keepOpen = dispatchToPanel(
    { type: 'aether_ui', kind: 'status', payload: {} },
    trustedSender(),
    (r) => {
      captured = r;
    },
  );
  assert.equal(keepOpen, true);
  const forwarded = nativePort.posted.find((m) => m.type === 'ui_request');
  assert.ok(forwarded, 'ui_request must reach the native port');
  return { forwarded, result: () => captured };
}

test('ui_response from the backend resolves the pending panel request', async () => {
  const { dispatchToPanel, nativePort } = loadBackground();
  const { forwarded, result } = requestUi(dispatchToPanel, nativePort);
  assert.equal(result(), undefined, 'response is pending until the backend answers');

  fromHost(nativePort, {
    type: 'ui_response',
    id: forwarded.id,
    payload: { status: 'ok', bridge_connected: true, stopped: false },
  });
  await new Promise((resolve) => setImmediate(resolve)); // flush microtasks

  assert.deepEqual(result(), { status: 'ok', bridge_connected: true, stopped: false });
  assert.equal(nativePort.posted.filter((m) => m.type === 'ui_request').length, 1);
});

test('legacy ui_result frames still resolve the pending panel request', async () => {
  const { dispatchToPanel, nativePort } = loadBackground();
  const { forwarded, result } = requestUi(dispatchToPanel, nativePort);

  fromHost(nativePort, { type: 'ui_result', id: forwarded.id, payload: { status: 'ok' } });
  await new Promise((resolve) => setImmediate(resolve));

  assert.deepEqual(result(), { status: 'ok' });
});

test('a ui_response with an unknown id is ignored (no crash, no misroute)', async () => {
  const { dispatchToPanel, nativePort } = loadBackground();
  const { result } = requestUi(dispatchToPanel, nativePort);

  fromHost(nativePort, { type: 'ui_response', id: 'ui-someone-else', payload: { status: 'ok' } });
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(result(), undefined, 'our request must stay pending');
});

test('an error payload from the backend reaches the panel as an error status', async () => {
  const { dispatchToPanel, nativePort } = loadBackground();
  const { forwarded, result } = requestUi(dispatchToPanel, nativePort);

  fromHost(nativePort, {
    type: 'ui_response',
    id: forwarded.id,
    payload: { status: 'error', error: { code: 'STOPPED', message: 'paused' } },
  });
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(result().status, 'error');
  assert.equal(result().error.code, 'STOPPED');
});

test('host ping is answered with pong (heartbeat survives the native host)', async () => {
  const { nativePort } = loadBackground();
  fromHost(nativePort, { type: 'ping' });
  await new Promise((resolve) => setImmediate(resolve));
  assert.ok(nativePort.posted.some((m) => m.type === 'pong'), 'pong must be posted back');
});

test('execute frames from the host are dispatched and answered with result', async () => {
  const { nativePort } = loadBackground();
  fromHost(nativePort, { type: 'execute', id: 'cmd-1', action: 'list_tabs', args: {} });
  await new Promise((resolve) => setImmediate(resolve));
  const response = nativePort.posted.find((m) => m.type === 'result' && m.id === 'cmd-1');
  assert.ok(response, 'result frame must be posted back');
  assert.equal(response.ok, true);
});
