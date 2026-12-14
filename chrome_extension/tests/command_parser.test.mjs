// Unit tests for the AETHER side-panel command parser (pure Node).
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { parseCommand, resolveTarget } from '../command_parser.js';

const TABS = [
  { id: 101, title: 'Mail' },
  { id: 102, title: 'Docs' },
  { id: 103, title: 'AWS' },
];

test('empty input returns null', () => {
  assert.equal(parseCommand(''), null);
  assert.equal(parseCommand('   '), null);
  assert.equal(parseCommand(null), null);
});

test('tab listing and read commands', () => {
  assert.deepEqual(parseCommand('tabs'), { action: 'list_tabs', args: {} });
  assert.deepEqual(parseCommand('List Tabs'), { action: 'list_tabs', args: {} });
  assert.deepEqual(parseCommand('read'), { action: 'get_page_info', args: {} });
  assert.deepEqual(parseCommand('summarize this page'), { action: 'get_page_info', args: {} });
});

test('navigation commands', () => {
  assert.deepEqual(parseCommand('back'), { action: 'go_back', args: {} });
  assert.deepEqual(parseCommand('go forward'), { action: 'go_forward', args: {} });
  assert.deepEqual(parseCommand('reload'), { action: 'reload', args: {} });
  assert.deepEqual(parseCommand('refresh'), { action: 'reload', args: {} });
});

test('panel-local stop, resume and status', () => {
  assert.deepEqual(parseCommand('stop'), { kind: 'stop', payload: { enabled: true } });
  assert.deepEqual(parseCommand('HALT'), { kind: 'stop', payload: { enabled: true } });
  assert.deepEqual(parseCommand('resume'), { kind: 'stop', payload: { enabled: false } });
  assert.deepEqual(parseCommand('status'), { kind: 'status', payload: {} });
});

test('switch uses the last known tab list', () => {
  assert.deepEqual(parseCommand('switch 2', TABS), { action: 'activate_tab', args: { tab_id: 102 } });
  assert.deepEqual(parseCommand('tab 3', TABS), { action: 'activate_tab', args: { tab_id: 103 } });
});

test('switch beyond the list reports an error', () => {
  const parsed = parseCommand('switch 9', TABS);
  assert.match(parsed.error, /tabs" first/);
});

test('close uses the last known tab list', () => {
  assert.deepEqual(parseCommand('close 1', TABS), { action: 'close_tab', args: { tab_id: 101 } });
});

test('close without a prior tab list reports an error', () => {
  const parsed = parseCommand('close 1');
  assert.match(parsed.error, /tabs" first/);
});

test('search prefix becomes a google search tab', () => {
  const parsed = parseCommand('search AWS EKS pricing');
  assert.equal(parsed.action, 'create_tab');
  assert.equal(parsed.args.url, 'https://www.google.com/search?q=AWS%20EKS%20pricing');
  assert.equal(parsed.args.active, true);
});

test('open with a full url opens a tab', () => {
  const parsed = parseCommand('open https://github.com/Ashokkunchala/AETHER');
  assert.deepEqual(parsed, {
    action: 'create_tab',
    args: { url: 'https://github.com/Ashokkunchala/AETHER', active: true },
  });
});

test('open with a bare domain gets https://', () => {
  const parsed = parseCommand('open example.com/docs');
  assert.equal(parsed.args.url, 'https://example.com/docs');
});

test('bare text becomes a search, bare url becomes open', () => {
  assert.equal(parseCommand('latest AWS EKS documentation').args.url,
    'https://www.google.com/search?q=latest%20AWS%20EKS%20documentation');
  assert.equal(parseCommand('github.com').args.url, 'https://github.com');
});

test('go to prefix resolves targets', () => {
  assert.equal(parseCommand('go to example.org').args.url, 'https://example.org');
  assert.equal(parseCommand('go to weather in hyderabad').action, 'create_tab');
});

test('resolveTarget rejects empty input', () => {
  assert.match(resolveTarget('').error, /nothing to open/);
  assert.match(resolveTarget('   ').error, /nothing to open/);
});

test('screenshot and wait commands', () => {
  assert.deepEqual(parseCommand('screenshot'), { action: 'screenshot', args: {} });
  assert.deepEqual(parseCommand('capture'), { action: 'screenshot', args: {} });
  assert.deepEqual(parseCommand('wait'), { action: 'wait_ready', args: {} });
  assert.deepEqual(parseCommand('wait for the page'), { action: 'wait_ready', args: {} });
});

test('scroll commands with optional amount', () => {
  assert.deepEqual(parseCommand('scroll down'), { action: 'scroll', args: { direction: 'down' } });
  assert.deepEqual(parseCommand('SCROLL UP'), { action: 'scroll', args: { direction: 'up' } });
  assert.deepEqual(parseCommand('scroll left 400'), { action: 'scroll', args: { direction: 'left', amount: 400 } });
  const bad = parseCommand('scroll down 999999');
  assert.match(bad.error, /between 1 and 20000/);
  const negative = parseCommand('scroll down -5');
  assert.ok(negative.error || negative.action !== 'scroll');
});
