// AETHER side panel logic.
//
// The panel is a thin client: every action is sent to the background service
// worker, which forwards it to the native host -> AETHER backend. The backend
// validates the action, applies risk classification and approvals, and only
// then pushes an execution command back to the extension.

import { parseCommand } from './command_parser.js';

const MAX_ENTRIES = 100;
const COMMAND_TIMEOUT_MS = 60_000;

const els = {
  dot: document.getElementById('bridge-dot'),
  label: document.getElementById('bridge-label'),
  timeline: document.getElementById('timeline'),
  form: document.getElementById('command-form'),
  input: document.getElementById('command-input'),
  stopBtn: document.getElementById('stop-btn'),
  approvalBanner: document.getElementById('approval-banner'),
  approvalText: document.getElementById('approval-text'),
  approveBtn: document.getElementById('approve-btn'),
  denyBtn: document.getElementById('deny-btn'),
};

/** Tab list from the last `list_tabs`/`get_active_tab`, used by switch/close. */
let knownTabs = [];
let engineStopped = false;
let pendingDecision = null;
let entryCounter = 0;

function now() {
  return new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
}

function addEntry(action, body, kind = '') {
  const empty = els.timeline.querySelector('.ap-empty');
  if (empty) empty.remove();
  entryCounter += 1;
  const entry = document.createElement('div');
  entry.className = `ap-entry ${kind}`.trim();
  const head = document.createElement('div');
  head.className = 'ap-entry-head';
  const actionEl = document.createElement('span');
  actionEl.className = 'ap-entry-action';
  actionEl.textContent = action;
  const timeEl = document.createElement('span');
  timeEl.textContent = now();
  head.append(actionEl, timeEl);
  entry.appendChild(head);
  if (body) {
    const bodyEl = document.createElement('div');
    bodyEl.className = 'ap-entry-body';
    bodyEl.textContent = body;
    entry.appendChild(bodyEl);
  }
  els.timeline.appendChild(entry);
  while (els.timeline.children.length > MAX_ENTRIES) {
    els.timeline.removeChild(els.timeline.firstChild);
  }
  els.timeline.scrollTop = els.timeline.scrollHeight;
}

function setBridgeStatus(connected, note = '') {
  els.dot.classList.toggle('ok', connected);
  els.dot.classList.toggle('err', !connected);
  els.label.textContent = connected ? 'connected' : (note || 'offline');
}

function ui(kind, payload = {}, timeoutMs = COMMAND_TIMEOUT_MS) {
  return chrome.runtime.sendMessage({ type: 'aether_ui', kind, payload, timeout_ms: timeoutMs });
}

function describeResult(payload) {
  if (!payload || typeof payload !== 'object') return JSON.stringify(payload);
  if (payload.status === 'ok') return JSON.stringify(payload.result ?? {}, null, 2);
  if (payload.status === 'approval_required') return `approval required (${payload.risk ?? 'medium'} risk)`;
  if (payload.status === 'denied') return 'denied by user';
  if (payload.status === 'error') return `${payload.error?.code ?? 'ERROR'}: ${payload.error?.message ?? 'unknown error'}`;
  return JSON.stringify(payload, null, 2);
}

function kindFor(payload) {
  if (!payload || typeof payload !== 'object') return 'error';
  if (payload.status === 'ok') return 'ok';
  if (payload.status === 'approval_required') return 'warn';
  if (payload.status === 'denied') return 'warn';
  return 'error';
}

function rememberTabs(payload) {
  const result = payload?.result;
  if (result?.tabs) knownTabs = result.tabs;
  else if (result?.tab) knownTabs = [result.tab];
}

function showApproval(payload) {
  pendingDecision = payload.pending_id;
  els.approvalText.textContent =
    `Approve "${payload.action}"? (${payload.risk ?? 'medium'} risk — expires in ${payload.expires_in_s ?? 120}s)`;
  els.approvalBanner.hidden = false;
}

function hideApproval() {
  pendingDecision = null;
  els.approvalBanner.hidden = true;
}

async function runCommand(action, args = {}) {
  addEntry(action, JSON.stringify(args), '');
  let payload;
  try {
    payload = await ui('command', { action, args });
  } catch (err) {
    addEntry(action, String(err?.message ?? err), 'error');
    return null;
  }
  rememberTabs(payload);
  addEntry(action, describeResult(payload), kindFor(payload));
  if (payload?.status === 'approval_required') showApproval(payload);
  return payload;
}

async function submitForm(raw) {
  const parsed = parseCommand(raw, knownTabs);
  if (!parsed) return;
  if (parsed.error) {
    addEntry('command', parsed.error, 'error');
    return;
  }
  if (parsed.kind) {
    addEntry(parsed.kind, JSON.stringify(parsed.payload), '');
    let payload;
    try {
      payload = await ui(parsed.kind, parsed.payload);
    } catch (err) {
      addEntry(parsed.kind, String(err?.message ?? err), 'error');
      return;
    }
    if (parsed.kind === 'stop') {
      engineStopped = Boolean(parsed.payload.enabled);
      renderStopButton();
    }
    if (parsed.kind === 'status') setBridgeStatus(payload?.bridge_connected === true, payload?.stopped ? 'stopped' : '');
    addEntry(parsed.kind, describeResult(payload), kindFor(payload));
    return;
  }
  await runCommand(parsed.action, parsed.args);
}

function renderStopButton() {
  els.stopBtn.textContent = engineStopped ? 'Resume' : 'Stop';
  els.stopBtn.classList.toggle('active', engineStopped);
}

async function refreshState() {
  try {
    const state = await chrome.runtime.sendMessage({ type: 'aether_state' });
    setBridgeStatus(Boolean(state?.connected), 'offline');
  } catch {
    setBridgeStatus(false, 'offline');
  }
  try {
    const payload = await ui('status', {}, 15_000);
    if (payload?.status === 'ok' || payload?.bridge_connected !== undefined) {
      const stopped = Boolean(payload.stopped);
      engineStopped = stopped;
      renderStopButton();
      setBridgeStatus(payload.bridge_connected === true, stopped ? 'stopped' : 'offline');
      addEntry('status', `bridge ${payload.bridge_connected ? 'connected' : 'disconnected'}${stopped ? ' · automation stopped' : ''}`,
        payload.bridge_connected ? 'ok' : 'warn');
    }
  } catch {
    // Backend unreachable; the header dot already reflects native-host state.
  }
}

els.form.addEventListener('submit', (event) => {
  event.preventDefault();
  const raw = els.input.value;
  els.input.value = '';
  submitForm(raw).catch((err) => addEntry('command', String(err?.message ?? err), 'error'));
});

els.stopBtn.addEventListener('click', () => {
  const next = !engineStopped;
  ui('stop', { enabled: next })
    .then((payload) => {
      engineStopped = next;
      renderStopButton();
      addEntry('stop', describeResult(payload), kindFor(payload));
    })
    .catch((err) => addEntry('stop', String(err?.message ?? err), 'error'));
});

els.approveBtn.addEventListener('click', async () => {
  if (!pendingDecision) return;
  const id = pendingDecision;
  hideApproval();
  addEntry('approval', 'approved by user', 'ok');
  try {
    const payload = await ui('decision', { pending_id: id, approve: true });
    addEntry('decision', describeResult(payload), kindFor(payload));
  } catch (err) {
    addEntry('decision', String(err?.message ?? err), 'error');
  }
});

els.denyBtn.addEventListener('click', async () => {
  if (!pendingDecision) return;
  const id = pendingDecision;
  hideApproval();
  try {
    const payload = await ui('decision', { pending_id: id, approve: false });
    addEntry('decision', 'denied by user', 'warn');
  } catch (err) {
    addEntry('decision', String(err?.message ?? err), 'error');
  }
});

addEntry('aether', 'panel ready — type a command below', 'ok');
refreshState();
setInterval(refreshState, 30_000);
