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
        return overrides.pageResponse ?? { ok: true, info: { title: 'Page', url: 'https://aether.local/' } };
      },
    },
    windows: {
      async update(windowId, opts) {
        calls.push(['windows.update', windowId, opts]);
        return { id: windowId, ...opts };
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
    'activate_tab', 'close_tab', 'create_tab', 'get_active_tab', 'get_page_info',
    'go_back', 'go_forward', 'list_tabs', 'navigate', 'ping', 'reload',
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
