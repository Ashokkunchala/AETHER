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

function loadContentScript({ document, location } = {}) {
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
    URL,
    console,
  };
  sandbox.globalThis = sandbox;
  runInNewContext(source, sandbox, { filename: 'content.js' });
  return { sandbox, listeners };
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
