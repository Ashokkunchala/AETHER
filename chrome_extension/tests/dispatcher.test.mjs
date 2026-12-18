// Unit tests for the AETHER extension dispatcher (pure Node, no browser).
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { ACTION_NAMES, createDispatcher, DispatcherError, validateHttpUrl } from '../dispatcher.js';

function makeChrome(overrides = {}) {
  const tabs = new Map([
    [1, { id: 1, index: 0, windowId: 10, url: 'https://aether.local/one', title: 'One', active: true, pinned: false, groupId: -1 }],
    [2, { id: 2, index: 1, windowId: 10, url: 'https://aether.local/two', title: 'Two', active: false, pinned: false, groupId: -1 }],
  ]);
  const calls = [];
  const chromeApi = {
    calls,
    tabs: {
      async query(query) {
        calls.push(['query', query]);
        const all = [...tabs.values()];
        if (query && query.active) return all.filter((t) => t.active);
        return all;
      },
      async get(id) {
        calls.push(['get', id]);
        const tab = tabs.get(id);
        if (!tab) throw new Error('No tab with id: ' + id);
        return tab;
      },
      async create(opts) {
        calls.push(['create', opts]);
        const tab = { id: 99, index: 2, windowId: 10, active: opts.active, pinned: false, groupId: -1, url: opts.url, title: opts.url };
        tabs.set(tab.id, tab);
        return tab;
      },
      async update(id, opts) {
        calls.push(['update', id, opts]);
        const tab = tabs.get(id);
        if (!tab) throw new Error('No tab with id: ' + id);
        const next = { ...tab, ...opts };
        if (opts.active) for (const t of tabs.values()) t.active = false;
        tabs.set(id, next);
        return next;
      },
      async remove(id) {
        calls.push(['remove', id]);
        if (!tabs.has(id)) throw new Error('No tab with id: ' + id);
        tabs.delete(id);
      },
      async goBack(id) {
        calls.push(['goBack', id]);
        if (!tabs.has(id)) throw new Error('No tab with id: ' + id);
      },
      async goForward(id) {
        calls.push(['goForward', id]);
        if (!tabs.has(id)) throw new Error('No tab with id: ' + id);
      },
      async reload(id, opts) {
        calls.push(['reload', id, opts]);
        if (!tabs.has(id)) throw new Error('No tab with id: ' + id);
      },
      async sendMessage(id, message) {
        calls.push(['sendMessage', id, message]);
        if (!tabs.has(id)) throw new Error('Could not establish connection');
        if (overrides.onMessage) return overrides.onMessage(id, message);
        return overrides.pageResponse ?? { ok: true, info: { title: 'Page', url: 'https://aether.local/' } };
      },
      async captureVisibleTab(windowId, opts) {
        calls.push(['captureVisibleTab', windowId, opts]);
        if (overrides.captureError) throw new Error(overrides.captureError);
        return overrides.captureUrl ?? 'data:image/png;base64,iVBORw0KGgo=';
      },
    },
    windows: {
      async update(windowId, opts) {
        calls.push(['windows.update', windowId, opts]);
        return { id: windowId, ...opts };
      },
    },
    scripting: {
      async executeScript(injection) {
        calls.push(['executeScript', injection]);
        if (overrides.executeScriptError) throw new Error(overrides.executeScriptError);
        return [{ result: undefined }];
      },
    },
    runtime: {
      getManifest: () => ({ version: '0.1.0' }),
    },
  };
  return chromeApi;
}

async function expectDispatcherError(promise, code) {
  await assert.rejects(promise, (err) => {
    assert.ok(err instanceof DispatcherError, `expected DispatcherError, got ${err}`);
    assert.equal(err.code, code);
    return true;
  });
}

test('action names mirror the engine catalogue', () => {
  assert.deepEqual([...ACTION_NAMES].sort(), [
    'activate_tab', 'click', 'close_tab', 'create_tab', 'fill_form', 'find_elements',
    'get_active_tab', 'get_page_info', 'go_back', 'go_forward', 'list_tabs',
    'navigate', 'ping', 'read_tabs', 'reload', 'screenshot', 'scroll',
    'select_option', 'wait_ready',
  ]);
});

test('ping returns protocol and version', async () => {
  const dispatch = createDispatcher(makeChrome());
  assert.deepEqual(await dispatch('ping', {}), { version: '0.1.0', protocol: 1 });
});

test('list_tabs returns tab summaries', async () => {
  const dispatch = createDispatcher(makeChrome());
  const result = await dispatch('list_tabs', {});
  assert.equal(result.tabs.length, 2);
  assert.deepEqual(Object.keys(result.tabs[0]).sort(), [
    'active', 'group_id', 'id', 'index', 'pinned', 'title', 'url', 'window_id',
  ]);
});

test('get_active_tab returns the focused tab', async () => {
  const dispatch = createDispatcher(makeChrome());
  const result = await dispatch('get_active_tab', {});
  assert.equal(result.tab.id, 1);
  assert.equal(result.tab.active, true);
});

test('create_tab validates and opens urls', async () => {
  const chrome = makeChrome();
  const dispatch = createDispatcher(chrome);
  const result = await dispatch('create_tab', { url: 'https://example.com/docs', active: false });
  assert.equal(result.tab.url, 'https://example.com/docs');
  assert.deepEqual(chrome.calls.at(-1), ['create', { url: 'https://example.com/docs', active: false }]);
});

test('create_tab rejects dangerous schemes', async () => {
  const dispatch = createDispatcher(makeChrome());
  for (const url of ['javascript:alert(1)', 'data:text/html,x', 'file:///etc/passwd', 'chrome://settings']) {
    await expectDispatcherError(dispatch('create_tab', { url }), 'UNSUPPORTED_URL');
  }
});

test('create_tab rejects embedded credentials and non-http', async () => {
  const dispatch = createDispatcher(makeChrome());
  await expectDispatcherError(dispatch('create_tab', { url: 'https://user:pass@example.com/' }), 'INVALID_URL');
  await expectDispatcherError(dispatch('create_tab', { url: 'example.com' }), 'INVALID_URL');
  await expectDispatcherError(dispatch('create_tab', {}), 'INVALID_ARGS');
});

test('create_tab rejects unknown fields', async () => {
  const dispatch = createDispatcher(makeChrome());
  await expectDispatcherError(dispatch('create_tab', { url: 'https://a.com', foo: 1 }), 'INVALID_ARGS');
});

test('activate_tab focuses window and tab', async () => {
  const chrome = makeChrome();
  const dispatch = createDispatcher(chrome);
  const result = await dispatch('activate_tab', { tab_id: 2 });
  assert.equal(result.tab.id, 2);
  assert.ok(chrome.calls.some((c) => c[0] === 'windows.update'));
  assert.deepEqual(chrome.calls.at(-1), ['update', 2, { active: true }]);
});

test('activate_tab missing tab reports NO_TAB', async () => {
  const dispatch = createDispatcher(makeChrome());
  await expectDispatcherError(dispatch('activate_tab', { tab_id: 12345 }), 'NO_TAB');
});

test('activate_tab validates tab_id types', async () => {
  const dispatch = createDispatcher(makeChrome());
  await expectDispatcherError(dispatch('activate_tab', { tab_id: '1' }), 'INVALID_ARGS');
  await expectDispatcherError(dispatch('activate_tab', {}), 'INVALID_ARGS');
});

test('close_tab removes the tab', async () => {
  const chrome = makeChrome();
  const dispatch = createDispatcher(chrome);
  const result = await dispatch('close_tab', { tab_id: 2 });
  assert.deepEqual(result, { closed_tab_id: 2 });
  assert.ok(chrome.calls.some((c) => c[0] === 'remove' && c[1] === 2));
});

test('navigate defaults to the active tab', async () => {
  const chrome = makeChrome();
  const dispatch = createDispatcher(chrome);
  const result = await dispatch('navigate', { url: 'https://example.org/page' });
  assert.equal(result.tab.url, 'https://example.org/page');
  assert.deepEqual(chrome.calls.at(-1), ['update', 1, { url: 'https://example.org/page' }]);
});

test('navigate with explicit tab_id', async () => {
  const chrome = makeChrome();
  const dispatch = createDispatcher(chrome);
  const result = await dispatch('navigate', { url: 'https://example.org/two', tab_id: 2 });
  assert.equal(result.tab.id, 2);
  assert.deepEqual(chrome.calls.at(-1), ['update', 2, { url: 'https://example.org/two' }]);
});

test('go_back and go_forward report history errors cleanly', async () => {
  const chrome = makeChrome();
  const dispatch = createDispatcher(chrome);
  assert.deepEqual(await dispatch('go_back', { tab_id: 1 }), { tab_id: 1, direction: 'back' });
  assert.deepEqual(await dispatch('go_forward', { tab_id: 1 }), { tab_id: 1, direction: 'forward' });
  chrome.tabs.goBack = async () => { throw new Error('No previous entry'); };
  await expectDispatcherError(dispatch('go_back', { tab_id: 1 }), 'HISTORY_UNAVAILABLE');
});

test('reload passes bypass_cache', async () => {
  const chrome = makeChrome();
  const dispatch = createDispatcher(chrome);
  const result = await dispatch('reload', { bypass_cache: true });
  assert.equal(result.reloaded, true);
  assert.deepEqual(chrome.calls.at(-1), ['reload', 1, { bypassCache: true }]);
  await expectDispatcherError(dispatch('reload', { bypass_cache: 'yes' }), 'INVALID_ARGS');
});

test('get_page_info returns content script payload', async () => {
  const dispatch = createDispatcher(makeChrome());
  const result = await dispatch('get_page_info', {});
  assert.equal(result.tab_id, 1);
  assert.equal(result.page.title, 'Page');
});

test('get_page_info maps missing content script to CONTENT_UNAVAILABLE', async () => {
  const chrome = makeChrome();
  chrome.tabs.sendMessage = async () => { throw new Error('Could not establish connection'); };
  const dispatch = createDispatcher(chrome);
  await expectDispatcherError(dispatch('get_page_info', {}), 'CONTENT_UNAVAILABLE');
});

test('unknown action lists allowed actions', async () => {
  const dispatch = createDispatcher(makeChrome());
  await assert.rejects(dispatch('delete_everything', {}), (err) => {
    assert.equal(err.code, 'INVALID_ACTION');
    assert.ok(err.message.includes('list_tabs'));
    return true;
  });
});

test('non-object args rejected', async () => {
  const dispatch = createDispatcher(makeChrome());
  await expectDispatcherError(dispatch('list_tabs', []), 'INVALID_ARGS');
});

test('validateHttpUrl normalises and bounds input', () => {
  assert.equal(validateHttpUrl('https://example.com'), 'https://example.com/');
  assert.equal(validateHttpUrl('  https://example.com/a  '), 'https://example.com/a');
  awaitRejectsSync(() => validateHttpUrl('x'.repeat(3000)), 'INVALID_ARGS');
});

function awaitRejectsSync(fn, code) {
  try {
    fn();
    assert.fail('expected throw');
  } catch (err) {
    assert.equal(err.code, code);
  }
}

// ---------------------------------------------------------------------------
// Phase 2: interaction actions
// ---------------------------------------------------------------------------

test('find_elements forwards to the content script', async () => {
  const chrome = makeChrome({
    onMessage: () => ({ ok: true, elements: [{ uid: 1, tag: 'button', text: 'Save' }], count: 1, truncated: false }),
  });
  const dispatch = createDispatcher(chrome);
  const result = await dispatch('find_elements', { selector: 'form', limit: 5 });
  assert.equal(result.tab_id, 1);
  assert.equal(result.count, 1);
  assert.equal(result.elements[0].tag, 'button');
  const sent = chrome.calls.find((c) => c[0] === 'sendMessage');
  assert.deepEqual(sent[2], { type: 'aether_find_elements', args: { selector: 'form', limit: 5 } });
});

test('find_elements validates limit and unknown fields', async () => {
  const dispatch = createDispatcher(makeChrome());
  await expectDispatcherError(dispatch('find_elements', { limit: 0 }), 'INVALID_ARGS');
  await expectDispatcherError(dispatch('find_elements', { limit: 1.5 }), 'INVALID_ARGS');
  await expectDispatcherError(dispatch('find_elements', { foo: 1 }), 'INVALID_ARGS');
});

test('click forwards uid/selector and approved flag', async () => {
  const chrome = makeChrome({
    onMessage: (_id, message) => {
      if (message.args.approved) return { ok: true, clicked: true, label: 'Delete account' };
      return { ok: true, needs_approval: true, matched: 'delete', label: 'Delete account' };
    },
  });
  const dispatch = createDispatcher(chrome);
  const first = await dispatch('click', { selector: 'button.danger' });
  assert.equal(first.needs_approval, true);
  const second = await dispatch('click', { selector: 'button.danger', approved: true });
  assert.equal(second.clicked, true);
});

test('click requires exactly one of uid or selector', async () => {
  const dispatch = createDispatcher(makeChrome());
  await expectDispatcherError(dispatch('click', {}), 'INVALID_ARGS');
  await expectDispatcherError(dispatch('click', { uid: 1, selector: 'a' }), 'INVALID_ARGS');
  await expectDispatcherError(dispatch('click', { uid: -1 }), 'INVALID_ARGS');
});

test('fill_form validates fields and forwards them', async () => {
  const chrome = makeChrome({
    onMessage: () => ({ ok: true, filled: [{ selector: '#q', chars: 5 }], refused: [] }),
  });
  const dispatch = createDispatcher(chrome);
  const result = await dispatch('fill_form', { fields: [{ selector: '#q', value: 'hello' }] });
  assert.equal(result.filled[0].chars, 5);
  await expectDispatcherError(dispatch('fill_form', { fields: 'nope' }), 'INVALID_ARGS');
  await expectDispatcherError(dispatch('fill_form', {}), 'INVALID_ARGS');
  await expectDispatcherError(dispatch('fill_form', { fields: [], extra: 1 }), 'INVALID_ARGS');
});

test('select_option validates target and value', async () => {
  const chrome = makeChrome({
    onMessage: () => ({ ok: true, selected: 'us-east-1', label: 'US East' }),
  });
  const dispatch = createDispatcher(chrome);
  const result = await dispatch('select_option', { selector: '#region', value: 'us-east-1' });
  assert.equal(result.selected, 'us-east-1');
  await expectDispatcherError(dispatch('select_option', { selector: '#r' }), 'INVALID_ARGS');
  await expectDispatcherError(dispatch('select_option', { selector: '#r', value: 5 }), 'INVALID_ARGS');
});

test('scroll validates direction and forwards amount', async () => {
  const chrome = makeChrome({
    onMessage: () => ({ ok: true, scroll_y: 600, direction: 'down', amount: 600 }),
  });
  const dispatch = createDispatcher(chrome);
  const result = await dispatch('scroll', { direction: 'down', amount: 800 });
  assert.equal(result.direction, 'down');
  await expectDispatcherError(dispatch('scroll', { direction: 'north' }), 'INVALID_ARGS');
  await expectDispatcherError(dispatch('scroll', {}), 'INVALID_ARGS');
});

test('wait_ready validates timeout and unwraps async content response', async () => {
  const chrome = makeChrome({
    onMessage: () => ({ ok: true, ready_state: 'complete', waited_ms: 10 }),
  });
  const dispatch = createDispatcher(chrome);
  const result = await dispatch('wait_ready', { timeout_ms: 2000 });
  assert.equal(result.ready_state, 'complete');
  await expectDispatcherError(dispatch('wait_ready', { timeout_ms: 100 }), 'INVALID_ARGS');
  await expectDispatcherError(dispatch('wait_ready', { timeout_ms: 'soon' }), 'INVALID_ARGS');
});

test('read_tabs reads every tab by default and honours tab_ids', async () => {
  const chrome = makeChrome({
    onMessage: (id, message) => {
      if (id === 2) return { ok: false, error: { code: 'CONTENT_UNAVAILABLE', message: 'chrome:// page' } };
      return { ok: true, info: { title: 'Page', url: 'https://aether.local/' } };
    },
  });
  const dispatch = createDispatcher(chrome);
  const all = await dispatch('read_tabs', {});
  assert.equal(all.read, 1);
  assert.equal(all.failed, 1);
  assert.equal(all.pages[0].tab_id, 1);
  assert.equal(all.errors[0].tab_id, 2);
  assert.equal(all.errors[0].code, 'CONTENT_UNAVAILABLE');

  const scoped = await dispatch('read_tabs', { tab_ids: [1] });
  assert.equal(scoped.read, 1);
  assert.equal(scoped.failed, 0);

  await expectDispatcherError(dispatch('read_tabs', { tab_ids: Array.from({ length: 11 }, (_, i) => i) }), 'INVALID_ARGS');
  await expectDispatcherError(dispatch('read_tabs', { tab_ids: 'all' }), 'INVALID_ARGS');
});

test('screenshot returns raw image data when compression is unavailable', async () => {
  const chrome = makeChrome();
  const dispatch = createDispatcher(chrome);
  const result = await dispatch('screenshot', {});
  assert.equal(result.mime, 'image/png');
  assert.equal(result.data_b64, 'iVBORw0KGgo=');
  assert.ok(chrome.calls.some((c) => c[0] === 'captureVisibleTab'));
});

test('screenshot requires the target tab to be active', async () => {
  const dispatch = createDispatcher(makeChrome());
  await expectDispatcherError(dispatch('screenshot', { tab_id: 2 }), 'NOT_ACTIVE');
});

test('screenshot maps capture failures and rejects unknown fields', async () => {
  const dispatch = createDispatcher(makeChrome({ captureError: 'permission denied' }));
  await expectDispatcherError(dispatch('screenshot', {}), 'CAPTURE_FAILED');
  await expectDispatcherError(dispatch('screenshot', { quality: 2 }), 'INVALID_ARGS');
});

test('content script errors surface their own codes', async () => {
  const chrome = makeChrome({
    onMessage: () => ({ ok: false, error: { code: 'NO_ELEMENT', message: 'uid 9 missing' } }),
  });
  const dispatch = createDispatcher(chrome);
  await expectDispatcherError(dispatch('click', { uid: 9 }), 'NO_ELEMENT');
});

test('missing content script maps to CONTENT_UNAVAILABLE for interactions', async () => {
  const chrome = makeChrome();
  chrome.tabs.sendMessage = async () => { throw new Error('Could not establish connection'); };
  const dispatch = createDispatcher(chrome);
  await expectDispatcherError(dispatch('find_elements', {}), 'CONTENT_UNAVAILABLE');
  await expectDispatcherError(dispatch('scroll', { direction: 'down' }), 'CONTENT_UNAVAILABLE');
});

test('get_page_info injects content.js once for web tabs without a content script', async () => {
  const chrome = makeChrome();
  let attempts = 0;
  chrome.tabs.sendMessage = async () => {
    attempts += 1;
    if (attempts === 1) throw new Error('Could not establish connection. Receiving end does not exist.');
    return { ok: true, info: { title: 'Injected', url: 'https://aether.local/one' } };
  };
  const dispatch = createDispatcher(chrome);
  const result = await dispatch('get_page_info', {});
  assert.equal(result.page.title, 'Injected');
  assert.equal(attempts, 2);
  const injects = chrome.calls.filter((c) => c[0] === 'executeScript');
  assert.equal(injects.length, 1);
  assert.deepEqual(injects[0][1], { target: { tabId: 1 }, files: ['content.js'] });
});

test('restricted browser pages are never injected and say so', async () => {
  const chrome = makeChrome();
  chrome.tabs.get = async (id) => ({ id, url: 'chrome://extensions/', title: 'Extensions', windowId: 10 });
  chrome.tabs.sendMessage = async () => { throw new Error('Could not establish connection'); };
  const dispatch = createDispatcher(chrome);
  await assert.rejects(dispatch('get_page_info', {}), (err) => {
    assert.equal(err.code, 'CONTENT_UNAVAILABLE');
    assert.match(err.message, /restricted browser page/i);
    assert.ok(err.message.includes('chrome://extensions/'));
    assert.ok(!/internal/i.test(err.message));
    return true;
  });
  assert.ok(!chrome.calls.some((c) => c[0] === 'executeScript'));
});

test('web tabs that still fail after injection suggest a reload, not an internal page', async () => {
  const chrome = makeChrome({ executeScriptError: 'Cannot access contents of the page' });
  chrome.tabs.sendMessage = async () => { throw new Error('Could not establish connection'); };
  const dispatch = createDispatcher(chrome);
  await assert.rejects(dispatch('find_elements', {}), (err) => {
    assert.equal(err.code, 'CONTENT_UNAVAILABLE');
    assert.match(err.message, /reload the tab/i);
    assert.ok(!/internal/i.test(err.message));
    return true;
  });
  assert.ok(chrome.calls.some((c) => c[0] === 'executeScript'));
});

test('read_tabs error entries include the tab url and title', async () => {
  const chrome = makeChrome({ executeScriptError: 'Cannot access contents of the page' });
  chrome.tabs.sendMessage = async (id) => {
    if (id === 2) throw new Error('Could not establish connection');
    return { ok: true, info: { title: 'Page', url: 'https://aether.local/one' } };
  };
  const dispatch = createDispatcher(chrome);
  const result = await dispatch('read_tabs', {});
  assert.equal(result.read, 1);
  assert.equal(result.failed, 1);
  assert.equal(result.errors[0].tab_id, 2);
  assert.equal(result.errors[0].url, 'https://aether.local/two');
  assert.equal(result.errors[0].title, 'Two');
  assert.equal(result.errors[0].code, 'CONTENT_UNAVAILABLE');
});
