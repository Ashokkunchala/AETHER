// Unit tests for the AETHER content script (vm sandbox with DOM stubs).
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { runInNewContext } from 'node:vm';
import { test } from 'node:test';

const here = dirname(fileURLToPath(import.meta.url));
const source = readFileSync(join(here, '..', 'content.js'), 'utf8');

function makeElement(tag, text) {
  return { tagName: tag.toUpperCase(), textContent: text };
}

function makeDocument(overrides = {}) {
  const headings = overrides.headings ?? [
    makeElement('h1', 'Main heading'),
    makeElement('h2', 'Sub heading'),
  ];
  const meta = {
    'meta[name="description"]': { getAttribute: () => 'Page description' },
    'meta[property="og:title"]': { getAttribute: () => 'OG title' },
    'link[rel="canonical"]': { getAttribute: () => 'https://example.com/canonical' },
  };
  return {
    title: overrides.title ?? 'Test page',
    readyState: 'complete',
    documentElement: { lang: overrides.lang ?? 'en' },
    body: {
      innerText: overrides.innerText ?? 'Hello   world\n\nfrom AETHER',
      textContent: overrides.innerText ?? 'Hello world from AETHER',
    },
    querySelector(selector) {
      if (overrides.querySelector) {
        const custom = overrides.querySelector(selector);
        if (custom !== undefined) return custom;
      }
      return meta[selector] ?? null;
    },
    querySelectorAll(selector) {
      if (selector === 'h1, h2, h3') return headings;
      if (selector === 'a[href]') return new Array(overrides.linkCount ?? 3);
      if (selector === 'form') return new Array(overrides.formCount ?? 1);
      if (selector === 'input, textarea, select') return new Array(overrides.inputCount ?? 2);
      if (selector === 'button, input[type="submit"], input[type="button"]') return new Array(overrides.buttonCount ?? 1);
      if (selector === 'img') return new Array(overrides.imageCount ?? 4);
      if (selector === 'input[type="password"]') return new Array(overrides.passwordCount ?? 0);
      return [];
    },
  };
}

test('re-injection does not register a second message listener', () => {
  const { sandbox, listeners } = loadContentScript();
  assert.equal(listeners.length, 1);
  runInNewContext(source, sandbox, { filename: 'content.js' });
  assert.equal(listeners.length, 1);
});

function loadContentScript({ document, location, window: windowOverride } = {}) {
  const listeners = [];
  const sandbox = {
    chrome: {
      runtime: {
        onMessage: {
          addListener(fn) {
            listeners.push(fn);
          },
        },
      },
    },
    document: document ?? makeDocument(),
    location: location ?? { href: 'https://example.com/page?x=1' },
    window: windowOverride ?? makeWindow(),
    Event: class Event {
      constructor(type, init) {
        this.type = type;
        this.bubbles = !!(init && init.bubbles);
      }
    },
    setTimeout,
    clearTimeout,
    URL,
    console,
  };
  sandbox.globalThis = sandbox;
  runInNewContext(source, sandbox, { filename: 'content.js' });
  return { sandbox, listeners };
}

function makeWindow(overrides = {}) {
  return {
    scrollX: 0,
    scrollY: overrides.scrollY ?? 0,
    HTMLTextAreaElement: { prototype: {} },
    HTMLInputElement: { prototype: {} },
    getComputedStyle: () => ({ visibility: 'visible', display: 'block' }),
    scrollBy(opts) {
      this.scrollX += opts.left ?? 0;
      this.scrollY += opts.top ?? 0;
    },
  };
}

/** Build a minimal interactive element usable by the content handlers. */
function makeInteractive(tag, opts = {}) {
  const attrs = { ...(opts.attrs ?? {}) };
  if (opts.type) attrs.type = opts.type;
  const events = [];
  const el = {
    tagName: tag.toUpperCase(),
    id: opts.id ?? '',
    value: opts.value ?? '',
    textContent: opts.textContent ?? opts.label ?? '',
    label: opts.label ?? '',
    disabled: !!opts.disabled,
    readOnly: !!opts.readOnly,
    options: opts.options ?? [],
    selected: false,
    events,
    clicks: 0,
    getClientRects: () => (opts.hidden ? [] : [{ width: 10, height: 10 }]),
    getAttribute(name) {
      return name in attrs ? attrs[name] : null;
    },
    setAttribute(name, value) {
      attrs[name] = String(value);
    },
    hasAttribute(name) {
      return name in attrs;
    },
    addEventListener(type, fn) {
      events.push({ type, fn });
    },
    dispatchEvent(event) {
      events.push({ type: event.type });
      return true;
    },
    click() {
      el.clicks += 1;
    },
    scrollIntoView() {},
  };
  return el;
}

function makeInteractionDoc(elements) {
  return {
    title: 'Interactive',
    readyState: 'complete',
    documentElement: { lang: 'en' },
    body: { innerText: '', textContent: '' },
    querySelector(selector) {
      const uid = selector.match(/^\[data-aether-uid="(\d+)"\]$/);
      if (uid) return elements.find((e) => e.getAttribute('data-aether-uid') === uid[1]) ?? null;
      return null;
    },
    querySelectorAll(selector) {
      if (selector === 'h1, h2, h3') return [];
      return elements;
    },
  };
}

test('script registers exactly one message listener', () => {
  const { listeners } = loadContentScript();
  assert.equal(listeners.length, 1);
});

test('responds to aether_page_info with a bounded snapshot', () => {
  const { listeners } = loadContentScript();
  let response;
  const keep = listeners[0]({ type: 'aether_page_info' }, {}, (value) => { response = value; });
  assert.equal(keep, true);
  assert.equal(response.ok, true);
  const info = response.info;
  assert.equal(info.title, 'Test page');
  assert.equal(info.url, 'https://example.com/page?x=1');
  assert.equal(info.description, 'Page description');
  assert.equal(info.lang, 'en');
  assert.equal(info.canonical_url, 'https://example.com/canonical');
  assert.equal(info.og_title, 'OG title');
  assert.equal(info.ready_state, 'complete');
  assert.equal(info.counts.links, 3);
  assert.equal(info.counts.password_fields, 0);
  assert.equal(info.has_password_field, false);
  assert.equal(info.text_excerpt, 'Hello world from AETHER');
  // JSON round-trip: vm-realm arrays/objects fail prototype-strict comparisons.
  assert.deepEqual(JSON.parse(JSON.stringify(info.headings)), [
    { level: 'h1', text: 'Main heading' },
    { level: 'h2', text: 'Sub heading' },
  ]);
});

test('ignores unrelated message types', () => {
  const { listeners } = loadContentScript();
  let called = false;
  const keep = listeners[0]({ type: 'something_else' }, {}, () => { called = true; });
  assert.equal(keep, false);
  assert.equal(called, false);
});

test('detects login pages via password fields', () => {
  const { listeners } = loadContentScript({ document: makeDocument({ passwordCount: 2 }) });
  let response;
  listeners[0]({ type: 'aether_page_info' }, {}, (value) => { response = value; });
  assert.equal(response.info.has_password_field, true);
  assert.equal(response.info.counts.password_fields, 2);
});

test('caps the text excerpt at 4000 characters', () => {
  const longText = 'word '.repeat(3000); // 15000 chars
  const { listeners } = loadContentScript({ document: makeDocument({ innerText: longText }) });
  let response;
  listeners[0]({ type: 'aether_page_info' }, {}, (value) => { response = value; });
  assert.equal(response.info.text_excerpt.length, 4000);
});

test('caps the heading list at 20 entries', () => {
  const headings = Array.from({ length: 30 }, (_, i) => makeElement(i % 2 ? 'h2' : 'h1', `Heading ${i}`));
  const { listeners } = loadContentScript({ document: makeDocument({ headings }) });
  let response;
  listeners[0]({ type: 'aether_page_info' }, {}, (value) => { response = value; });
  assert.equal(response.info.headings.length, 20);
});

test('canonical link with a non-http scheme becomes null', () => {
  const doc = makeDocument({
    querySelector: (selector) => {
      if (selector === 'link[rel="canonical"]') {
        return { getAttribute: () => 'javascript:void(0)' };
      }
      return undefined;
    },
  });
  const { listeners } = loadContentScript({ document: doc });
  let response;
  listeners[0]({ type: 'aether_page_info' }, {}, (value) => { response = value; });
  assert.equal(response.info.canonical_url, null);
});

test('page read failure is reported with a stable code', () => {
  const brokenDoc = makeDocument();
  brokenDoc.body = null;
  brokenDoc.querySelectorAll = () => { throw new Error('detached'); };
  const { listeners } = loadContentScript({ document: brokenDoc });
  let response;
  listeners[0]({ type: 'aether_page_info' }, {}, (value) => { response = value; });
  // body null -> counts guarded; if a throw happens it must be structured.
  if (response.ok === false) {
    assert.equal(response.error.code, 'PAGE_READ_FAILED');
  } else {
    assert.equal(response.info.counts.links, 0);
  }
});

// ---------------------------------------------------------------------------
// Phase 2: interaction handlers
// ---------------------------------------------------------------------------

function loadWith(elements, windowOverrides) {
  return loadContentScript({
    document: makeInteractionDoc(elements),
    window: makeWindow(windowOverrides),
  });
}

function callHandler(listeners, type, args) {
  let response;
  listeners[0]({ type, args }, {}, (value) => { response = value; });
  return response;
}

test('find_elements assigns stable uids and skips disabled elements', () => {
  const save = makeInteractive('button', { textContent: 'Save' });
  const off = makeInteractive('button', { textContent: 'Off', disabled: true });
  const link = makeInteractive('a', { textContent: 'Docs', attrs: { href: 'https://example.com/docs' } });
  const { listeners } = loadWith([save, off, link]);
  const response = callHandler(listeners, 'aether_find_elements', {});
  assert.equal(response.ok, true);
  assert.equal(response.count, 2); // disabled button skipped
  const plain = JSON.parse(JSON.stringify(response.elements));
  assert.equal(plain[0].tag, 'button');
  assert.equal(plain[0].text, 'Save');
  assert.equal(typeof plain[0].uid, 'number');
  assert.equal(plain[1].tag, 'a');
  assert.equal(plain[1].href, 'https://example.com/docs');
  // Stable uid: a second call reuses the same attribute, no renumbering.
  const again = JSON.parse(JSON.stringify(callHandler(listeners, 'aether_find_elements', {}).elements));
  assert.deepEqual(again.map((e) => e.uid), plain.map((e) => e.uid));
});

test('click on a benign element reports clicked', () => {
  const btn = makeInteractive('button', { textContent: 'Save draft' });
  const { listeners } = loadWith([btn]);
  const response = callHandler(listeners, 'aether_click', { selector: 'button' });
  assert.equal(response.ok, true);
  assert.equal(response.clicked, true);
  assert.equal(btn.clicks, 1);
});

test('click on a dangerous label escalates unless approved', () => {
  const btn = makeInteractive('button', { textContent: 'Delete account forever' });
  const { listeners } = loadWith([btn]);
  const response = callHandler(listeners, 'aether_click', { selector: 'button' });
  assert.equal(response.ok, true);
  assert.equal(response.needs_approval, true);
  assert.equal(response.matched, 'delete');
  assert.match(response.label, /Delete account/);
  assert.equal(btn.clicks, 0); // nothing clicked before approval

  const approved = callHandler(listeners, 'aether_click', { selector: 'button', approved: true });
  assert.equal(approved.clicked, true);
  assert.equal(btn.clicks, 1);
});

test('click by uid works and unknown uid is a structured error', () => {
  const btn = makeInteractive('button', { textContent: 'Next' });
  const { listeners } = loadWith([btn]);
  callHandler(listeners, 'aether_find_elements', {});
  const uid = Number(btn.getAttribute('data-aether-uid'));
  const hit = callHandler(listeners, 'aether_click', { uid });
  assert.equal(hit.clicked, true);
  const miss = callHandler(listeners, 'aether_click', { uid: 9999 });
  assert.equal(miss.ok, false);
  assert.equal(miss.error.code, 'NO_ELEMENT');
});

test('fill refuses password, forbidden-name, non-text and disabled fields', () => {
  const password = makeInteractive('input', { type: 'password', attrs: { name: 'pw' } });
  const token = makeInteractive('input', { type: 'text', attrs: { name: 'csrf_token' } });
  const checkbox = makeInteractive('input', { type: 'checkbox', attrs: { name: 'agree' } });
  const disabled = makeInteractive('input', { type: 'text', disabled: true, attrs: { name: 'notes' } });
  const { listeners } = loadWith([password, token, checkbox, disabled]);
  const response = callHandler(listeners, 'aether_fill', {
    fields: [
      { selector: '[name="pw"]', value: 'hunter2' },
      { selector: '[name="csrf_token"]', value: 'abc' },
      { selector: '[name="agree"]', value: 'on' },
      { selector: '[name="notes"]', value: 'hi' },
    ],
  });
  // resolveElement only knows uid/selector via document.querySelector; our doc
  // only resolves data-aether-uid, so targets are addressed by uid below.
  assert.ok(Array.isArray(response.refused) || response.ok === false);

  // Same refusal behaviour addressed by uid (assign uids first).
  const { listeners: listeners2 } = loadWith([password, token, checkbox, disabled]);
  callHandler(listeners2, 'aether_find_elements', {});
  const uidOf = (el) => Number(el.getAttribute('data-aether-uid'));
  const response2 = callHandler(listeners2, 'aether_fill', {
    fields: [
      { uid: uidOf(password), value: 'hunter2' },
      { uid: uidOf(token), value: 'abc' },
      { uid: uidOf(checkbox), value: 'on' },
      { uid: uidOf(disabled), value: 'hi' },
    ],
  });
  assert.equal(response2.ok, true);
  assert.equal(response2.filled_count, 0);
  assert.equal(response2.refused_count, 4);
  const reasons = JSON.parse(JSON.stringify(response2.refused)).map((r) => r.reason).join(' | ');
  assert.match(reasons, /safe text input/);          // password + checkbox
  assert.match(reasons, /sensitive-field pattern/);  // csrf_token
  assert.match(reasons, /disabled or read-only/);
  assert.equal(password.value, '');
  assert.equal(token.value, '');
});

test('fill types into a safe text field with native setter and events', () => {
  const input = makeInteractive('input', { type: 'text', attrs: { name: 'search_query', id: 'q' } });
  const { listeners } = loadWith([input]);
  callHandler(listeners, 'aether_find_elements', {});
  const uid = Number(input.getAttribute('data-aether-uid'));
  const response = callHandler(listeners, 'aether_fill', { fields: [{ uid, value: 'aether docs' }] });
  assert.equal(response.ok, true);
  assert.equal(response.filled_count, 1);
  assert.equal(input.value, 'aether docs');
  const types = input.events.map((e) => e.type);
  assert.ok(types.includes('input'));
  assert.ok(types.includes('change'));
});

test('select chooses by value and reports missing options', () => {
  const select = makeInteractive('select', {
    attrs: { name: 'region' },
    options: [
      { value: '', label: 'Choose...' },
      { value: 'us-east-1', label: 'US East' },
      { value: 'eu-west-1', label: 'EU West' },
    ],
  });
  const { listeners } = loadWith([select]);
  const okResponse = callHandler(listeners, 'aether_select', { selector: 'select', value: 'us-east-1' });
  assert.equal(okResponse.ok, true);
  assert.equal(okResponse.selected, 'us-east-1');
  assert.equal(select.value, 'us-east-1');
  const missing = callHandler(listeners, 'aether_select', { selector: 'select', value: 'mars-1' });
  assert.equal(missing.ok, false);
  assert.equal(missing.error.code, 'NO_OPTION');
});

test('scroll moves the window by the requested amount', () => {
  const win = makeWindow({ scrollY: 0 });
  const { listeners } = loadWith([], win);
  const response = callHandler(listeners, 'aether_scroll', { direction: 'down', amount: 400 });
  assert.equal(response.ok, true);
  assert.equal(response.scroll_y, 400);
  const bad = callHandler(listeners, 'aether_scroll', { direction: 'north' });
  assert.equal(bad.ok, false);
  assert.equal(bad.error.code, 'INVALID_ARGS');
});

test('wait_ready resolves immediately when the page is complete', async () => {
  const { listeners } = loadWith([makeInteractive('button')]);
  const response = await new Promise((resolve) => {
    const keep = listeners[0]({ type: 'aether_wait_ready', args: {} }, {}, resolve);
    assert.equal(keep, true);
  });
  assert.equal(response.ok, true);
  assert.equal(response.ready_state, 'complete');
});

test('wait_ready times out on an unfinished page', async () => {
  const loadingDoc = { ...makeInteractionDoc([]), readyState: 'loading', body: null };
  const listeners = [];
  const sandbox = {
    chrome: { runtime: { onMessage: { addListener(fn) { listeners.push(fn); } } } },
    document: loadingDoc,
    location: { href: 'https://example.com/' },
    window: makeWindow(),
    Event: class Event { constructor(type) { this.type = type; } },
    setTimeout,
    clearTimeout,
    URL,
    console,
  };
  sandbox.globalThis = sandbox;
  runInNewContext(source, sandbox, { filename: 'content.js' });

  const response = await new Promise((resolve) => {
    listeners[0]({ type: 'aether_wait_ready', args: { timeout_ms: 500 } }, {}, resolve);
  });
  assert.equal(response.ok, false);
  assert.equal(response.error.code, 'WAIT_TIMEOUT');
});

test('exposes constants for the Python parity test', () => {
  const { sandbox } = loadWith([]);
  const constants = sandbox.__aetherConstants;
  assert.ok(constants.FORBIDDEN_NAME.length > 50);
  assert.ok(constants.DANGEROUS_CLICK.includes('delete'));
  assert.equal(constants.MAX_FIELDS, 10);
  assert.equal(constants.MAX_ELEMENTS, 50);
});
