// AETHER content script: page reading and interaction on demand.
//
// Runs at document_idle on http/https pages. Inbound message types:
//   aether_page_info      - bounded text/DOM snapshot (no HTML, no credentials)
//   aether_find_elements  - interactive elements with stable data-aether-uid ids
//   aether_click          - click by uid/selector; dangerous targets escalate
//                           to an approval the backend must grant first
//   aether_fill           - type into safe text fields only (sensitive fields
//                           refused with the same pattern as profile_browser)
//   aether_select         - choose a dropdown option by value or label
//   aether_scroll         - window scrolling
//   aether_wait_ready     - wait for document readiness (bounded)
// Every response is plain structured data safe to hand to the AI core.
(function () {
  'use strict';

  // chrome.scripting.executeScript can inject this file into an existing tab;
  // never register a second message listener in the same isolated world.
  if (globalThis.__aetherContentInstalled) return;
  globalThis.__aetherContentInstalled = true;

  const TEXT_EXCERPT_LIMIT = 4000;
  const MAX_HEADINGS = 20;
  const MAX_ELEMENTS = 50;
  const MAX_FIELDS = 10;
  const MAX_FIELD_VALUE = 2000;
  const MAX_SELECTOR_LENGTH = 300;
  const DEFAULT_WAIT_MS = 10_000;
  const MAX_WAIT_MS = 15_000;

  // Mirrors aether/profile_browser.py FORBIDDEN_NAME (single source pattern:
  // tests/test_chrome_control.py asserts this literal matches the Python one).
  const FORBIDDEN_NAME =
    /(^|[^a-z])(pass(word)?|pwd|passcode|cvv|cvc|csc|ccn|card[-_ ]?(number|num|no)|otp|one[-_ ]?time[-_ ]?code|secret|ssn|social[-_ ]?security|security[-_ ]?code|auth[-_ ]?code|verification[-_ ]?code|token)([^a-z]|$)/i;

  // Elements whose activation can move money, data or state: a click on these
  // returns needs_approval unless the backend approved this exact command.
  const DANGEROUS_CLICK =
    /\b(buy|purchase|pay|checkout|place order|order now|submit|delete|remove|erase|withdraw|transfer|send|publish|post|reply|confirm|approve|authorize|apply|subscribe|donate|revoke|cancel|close account|sign out|log out)\b/i;

  const TEXT_INPUT_TYPES = ['text', 'search', 'email', 'tel', 'url', 'number'];
  const INTERACTIVE_SELECTOR =
    'a[href], button, input, select, textarea, [role="button"], [role="link"], ' +
    '[role="tab"], [role="menuitem"], [role="checkbox"], [role="radio"], ' +
    '[role="switch"], [role="option"], [onclick]';

  let uidCounter = 0;

  // ------------------------------------------------------------------ helpers

  function collapseWhitespace(text) {
    return String(text).replace(/\s+/g, ' ').trim();
  }

  function safeUrl(value) {
    try {
      const parsed = new URL(value, location.href);
      if (parsed.protocol === 'http:' || parsed.protocol === 'https:') return parsed.toString();
    } catch {
      // Fall through: return null for anything unparsable or non-http(s).
    }
    return null;
  }

  function isVisible(el) {
    if (!el || !el.getClientRects) return false;
    try {
      const rects = el.getClientRects();
      if (rects.length === 0) return false;
      const style = window.getComputedStyle ? window.getComputedStyle(el) : null;
      if (style && (style.visibility === 'hidden' || style.display === 'none')) return false;
      return true;
    } catch {
      return false;
    }
  }

  function isEnabled(el) {
    return !(el.disabled || el.readOnly || el.getAttribute?.('aria-disabled') === 'true');
  }

  function elementLabel(el) {
    const parts = [
      el.getAttribute?.('aria-label'),
      el.getAttribute?.('title'),
      el.getAttribute?.('name'),
      el.getAttribute?.('id'),
      el.getAttribute?.('placeholder'),
      el.value,
      el.textContent,
    ];
    return collapseWhitespace(parts.filter(Boolean).join(' ')).slice(0, 300);
  }

  function errorCode(code, message) {
    return { ok: false, error: { code, message } };
  }

  function ok(payload) {
    return Object.assign({ ok: true }, payload);
  }

  /** Resolve an element by data-aether-uid or a CSS selector (exactly one hit). */
  function resolveElement(args) {
    const uid = args.uid;
    const selector = args.selector;
    if (uid !== undefined && selector !== undefined) {
      return { error: 'provide uid or selector, not both' };
    }
    if (uid === undefined && selector === undefined) {
      return { error: 'uid or selector is required' };
    }
    let el = null;
    if (uid !== undefined) {
      if (typeof uid !== 'number' || !Number.isInteger(uid) || uid < 0) {
        return { error: 'uid must be a non-negative integer' };
      }
      el = document.querySelector(`[data-aether-uid="${uid}"]`);
      if (!el) return { error: `no element with uid ${uid}; run find_elements again` };
      return { el };
    }
    if (typeof selector !== 'string' || !selector.trim() || selector.length > MAX_SELECTOR_LENGTH) {
      return { error: `selector must be a non-empty string up to ${MAX_SELECTOR_LENGTH} chars` };
    }
    let matches;
    try {
      matches = document.querySelectorAll(selector);
    } catch {
      return { error: `invalid selector: ${selector.slice(0, 80)}` };
    }
    if (matches.length === 0) return { error: `selector matched nothing: ${selector.slice(0, 80)}` };
    if (matches.length > 1) {
      return { error: `selector matched ${matches.length} elements; must match exactly one` };
    }
    return { el: matches[0] };
  }

  // ------------------------------------------------------------- page info

  function buildPageInfo(doc, loc) {
    const body = doc.body;
    const meta = (name) => {
      const el = doc.querySelector(`meta[name="${name}"]`) || doc.querySelector(`meta[property="${name}"]`);
      return el ? collapseWhitespace(el.getAttribute('content') || '').slice(0, 500) : null;
    };

    const headings = [];
    if (body) {
      for (const el of doc.querySelectorAll('h1, h2, h3')) {
        if (headings.length >= MAX_HEADINGS) break;
        const text = collapseWhitespace(el.textContent || '');
        if (text) headings.push({ level: el.tagName.toLowerCase(), text: text.slice(0, 300) });
      }
    }

    const links = body ? doc.querySelectorAll('a[href]').length : 0;
    const forms = body ? doc.querySelectorAll('form').length : 0;
    const inputs = body ? doc.querySelectorAll('input, textarea, select').length : 0;
    const buttons = body ? doc.querySelectorAll('button, input[type="submit"], input[type="button"]').length : 0;
    const images = body ? doc.querySelectorAll('img').length : 0;
    const passwordFields = body ? doc.querySelectorAll('input[type="password"]').length : 0;

    let excerpt = '';
    if (body) {
      const raw = body.innerText || body.textContent || '';
      excerpt = collapseWhitespace(raw).slice(0, TEXT_EXCERPT_LIMIT);
    }

    const canonicalEl = doc.querySelector('link[rel="canonical"]');
    const title = collapseWhitespace(doc.title || '').slice(0, 500);

    return {
      title,
      url: safeUrl(loc.href) ?? String(loc.href).slice(0, 2048),
      description: meta('description'),
      lang: doc.documentElement ? String(doc.documentElement.lang || '').slice(0, 32) : '',
      canonical_url: canonicalEl ? safeUrl(canonicalEl.getAttribute('href') || '') : null,
      og_title: meta('og:title'),
      ready_state: String(doc.readyState || ''),
      headings,
      counts: { links, forms, inputs, buttons, images, password_fields: passwordFields },
      has_password_field: passwordFields > 0,
      text_excerpt: excerpt,
    };
  }

  // ------------------------------------------------------- element finding

  function findElements(args) {
    const limit = Math.min(
      MAX_ELEMENTS,
      typeof args.limit === 'number' && args.limit > 0 ? Math.floor(args.limit) : MAX_ELEMENTS,
    );
    let roots = [document];
    if (typeof args.selector === 'string' && args.selector.trim()) {
      if (args.selector.length > MAX_SELECTOR_LENGTH) {
        return errorCode('INVALID_ARGS', `selector exceeds ${MAX_SELECTOR_LENGTH} characters`);
      }
      try {
        roots = [...document.querySelectorAll(args.selector)];
      } catch {
        return errorCode('INVALID_ARGS', `invalid selector: ${args.selector.slice(0, 80)}`);
      }
      if (roots.length === 0) {
        return errorCode('NO_ELEMENT', `selector matched nothing: ${args.selector.slice(0, 80)}`);
      }
    }

    const elements = [];
    for (const root of roots) {
      let found;
      try {
        found = root.querySelectorAll(INTERACTIVE_SELECTOR);
      } catch {
        continue;
      }
      for (const el of found) {
        if (elements.length >= limit) break;
        const visible = isVisible(el);
        const enabled = isEnabled(el);
        if (!visible) continue;
        // Assign the uid before the enabled check so a disabled element stays
        // addressable (fill/click then refuse it with a precise reason instead
        // of "no element with uid"); it is still excluded from the results.
        if (!el.hasAttribute('data-aether-uid')) {
          uidCounter += 1;
          try {
            el.setAttribute('data-aether-uid', String(uidCounter));
          } catch {
            continue;
          }
        }
        if (!enabled) continue;
        const tag = el.tagName.toLowerCase();
        elements.push({
          uid: Number(el.getAttribute('data-aether-uid')),
          tag,
          type: (el.getAttribute('type') || '').toLowerCase() || null,
          role: el.getAttribute('role') || null,
          text: collapseWhitespace(el.textContent || '').slice(0, 120),
          aria_label: el.getAttribute('aria-label') || null,
          placeholder: el.getAttribute('placeholder') || null,
          href: tag === 'a' ? safeUrl(el.getAttribute('href') || '') : null,
          disabled: !enabled,
        });
      }
      if (elements.length >= limit) break;
    }
    return ok({ elements, count: elements.length, truncated: elements.length >= limit });
  }

  // -------------------------------------------------------------- clicking

  function clickElement(args) {
    const resolved = resolveElement(args);
    if (resolved.error) return errorCode('NO_ELEMENT', resolved.error);
    const el = resolved.el;
    if (!isVisible(el)) return errorCode('NOT_VISIBLE', 'element is not visible');
    if (!isEnabled(el)) return errorCode('DISABLED', 'element is disabled or read-only');

    const label = elementLabel(el);
    if (!args.approved && DANGEROUS_CLICK.test(label)) {
      const matched = label.match(DANGEROUS_CLICK);
      return ok({
        needs_approval: true,
        matched: matched ? matched[0].toLowerCase() : 'sensitive action',
        label: label.slice(0, 160),
      });
    }
    try {
      el.scrollIntoView?.({ block: 'center', inline: 'nearest' });
      el.click();
    } catch (err) {
      return errorCode('CLICK_FAILED', String((err && err.message) || err));
    }
    return ok({ clicked: true, label: label.slice(0, 160), url: safeUrl(location.href) });
  }

  // ------------------------------------------------------------ form fill

  function nativeSet_value(el, value) {
    const tag = el.tagName.toLowerCase();
    const proto = tag === 'textarea' ? window.HTMLTextAreaElement : window.HTMLInputElement;
    const descriptor = proto && Object.getOwnPropertyDescriptor(proto.prototype, 'value');
    if (descriptor && descriptor.set) descriptor.set.call(el, value);
    else el.value = value;
  }

  function fillFields(args) {
    const fields = args.fields;
    if (!Array.isArray(fields) || fields.length === 0) {
      return errorCode('INVALID_ARGS', 'fields must be a non-empty array');
    }
    if (fields.length > MAX_FIELDS) {
      return errorCode('INVALID_ARGS', `at most ${MAX_FIELDS} fields per call`);
    }
    const filled = [];
    const refused = [];

    for (const field of fields) {
      if (!field || typeof field !== 'object') {
        refused.push({ selector: null, reason: 'field entry must be an object' });
        continue;
      }
      const unknown = Object.keys(field).filter((k) => !['uid', 'selector', 'value'].includes(k));
      if (unknown.length) {
        refused.push({ selector: field.selector || null, reason: `unknown fields: ${unknown.join(', ')}` });
        continue;
      }
      if (typeof field.value !== 'string' || field.value.length > MAX_FIELD_VALUE) {
        refused.push({
          selector: field.selector || (field.uid !== undefined ? `uid:${field.uid}` : null),
          reason: `value must be a string up to ${MAX_FIELD_VALUE} characters`,
        });
        continue;
      }
      const resolved = resolveElement(field);
      if (resolved.error) {
        refused.push({ selector: field.selector || (field.uid !== undefined ? `uid:${field.uid}` : null), reason: resolved.error });
        continue;
      }
      const el = resolved.el;
      const tag = el.tagName.toLowerCase();
      const type = (el.getAttribute('type') || 'text').toLowerCase();
      const isText = tag === 'textarea' || (tag === 'input' && TEXT_INPUT_TYPES.includes(type));
      const haystack = [
        el.getAttribute('name'), el.getAttribute('id'), el.getAttribute('autocomplete'),
        el.getAttribute('placeholder'), el.getAttribute('aria-label'),
      ].filter(Boolean).join(' ');

      if (!isText) {
        refused.push({ selector: describeEl(el), reason: `not a safe text input (tag ${tag}, type ${type})` });
      } else if (!isEnabled(el)) {
        refused.push({ selector: describeEl(el), reason: 'disabled or read-only' });
      } else if (!isVisible(el)) {
        refused.push({ selector: describeEl(el), reason: 'not visible' });
      } else if (type === 'password') {
        refused.push({ selector: describeEl(el), reason: 'password fields are never filled' });
      } else if (FORBIDDEN_NAME.test(haystack)) {
        refused.push({ selector: describeEl(el), reason: 'field attributes match the sensitive-field pattern' });
      } else {
        try {
          nativeSet_value(el, field.value);
          el.dispatchEvent(new Event('input', { bubbles: true }));
          el.dispatchEvent(new Event('change', { bubbles: true }));
          filled.push({ selector: describeEl(el), chars: field.value.length });
        } catch (err) {
          refused.push({ selector: describeEl(el), reason: String((err && err.message) || err) });
        }
      }
    }
    return ok({ filled, refused, filled_count: filled.length, refused_count: refused.length });
  }

  function describeEl(el) {
    const id = el.id ? `#${el.id}` : '';
    const name = el.getAttribute('name') ? `[name="${el.getAttribute('name')}"]` : '';
    return `${el.tagName.toLowerCase()}${id}${name}`.slice(0, 160);
  }

  // -------------------------------------------------------------- select

  function selectOption(args) {
    const resolved = resolveElement(args);
    if (resolved.error) return errorCode('NO_ELEMENT', resolved.error);
    const el = resolved.el;
    if (el.tagName.toLowerCase() !== 'select') {
      return errorCode('INVALID_ELEMENT', 'target is not a <select> element');
    }
    if (!isEnabled(el)) return errorCode('DISABLED', 'select is disabled');
    const value = args.value;
    if (typeof value !== 'string' || !value) {
      return errorCode('INVALID_ARGS', 'value must be a non-empty string');
    }
    const options = [...el.options];
    const match = options.find((o) => o.value === value) || options.find((o) => collapseWhitespace(o.label || o.textContent) === value);
    if (!match) {
      const available = options.slice(0, 20).map((o) => o.value || collapseWhitespace(o.label || o.textContent));
      return errorCode('NO_OPTION', `no option matches "${value.slice(0, 80)}"; available: ${available.join(', ')}`);
    }
    try {
      el.value = match.value;
      match.selected = true;
      el.dispatchEvent(new Event('change', { bubbles: true }));
    } catch (err) {
      return errorCode('SELECT_FAILED', String((err && err.message) || err));
    }
    return ok({ selected: match.value, label: collapseWhitespace(match.label || match.textContent).slice(0, 120) });
  }

  // -------------------------------------------------------------- scroll

  function scrollPage(args) {
    const direction = args.direction;
    const amount = typeof args.amount === 'number' && args.amount > 0 ? Math.floor(args.amount) : 600;
    const deltas = { down: [0, amount], up: [0, -amount], right: [amount, 0], left: [-amount, 0] };
    const delta = deltas[direction];
    if (!delta) return errorCode('INVALID_ARGS', 'direction must be down, up, left or right');
    try {
      window.scrollBy({ left: delta[0], top: delta[1], behavior: 'auto' });
    } catch (err) {
      return errorCode('SCROLL_FAILED', String((err && err.message) || err));
    }
    return ok({ scroll_x: Math.round(window.scrollX), scroll_y: Math.round(window.scrollY), direction, amount });
  }

  // ---------------------------------------------------------- wait ready

  function waitReady(args) {
    const timeoutMs = typeof args.timeout_ms === 'number'
      ? Math.min(MAX_WAIT_MS, Math.max(500, Math.floor(args.timeout_ms)))
      : DEFAULT_WAIT_MS;
    const started = Date.now();
    return new Promise((resolve) => {
      const check = () => {
        const ready = document.readyState === 'complete' && !!document.body;
        if (ready) {
          resolve(ok({ ready_state: String(document.readyState), waited_ms: Date.now() - started }));
          return;
        }
        if (Date.now() - started >= timeoutMs) {
          resolve(errorCode('WAIT_TIMEOUT', `page not ready within ${timeoutMs}ms (state: ${document.readyState})`));
          return;
        }
        setTimeout(check, 100);
      };
      check();
    });
  }

  // ---------------------------------------------------------- dispatching

  const handlers = {
    aether_page_info: () => ok({ info: buildPageInfo(document, location) }),
    aether_find_elements: (args) => findElements(args || {}),
    aether_click: (args) => clickElement(args || {}),
    aether_fill: (args) => fillFields(args || {}),
    aether_select: (args) => selectOption(args || {}),
    aether_scroll: (args) => scrollPage(args || {}),
    aether_wait_ready: (args) => waitReady(args || {}),
  };

  // Exposed for offline unit tests (vm sandbox); harmless in production.
  globalThis.__aetherBuildPageInfo = buildPageInfo;
  globalThis.__aetherContentHandlers = handlers;
  globalThis.__aetherConstants = {
    FORBIDDEN_NAME: FORBIDDEN_NAME.source,
    DANGEROUS_CLICK: DANGEROUS_CLICK.source,
    MAX_FIELDS,
    MAX_ELEMENTS,
  };

  if (typeof chrome !== 'undefined' && chrome.runtime && chrome.runtime.onMessage) {
    chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
      if (!msg || typeof handlers[msg.type] !== 'function') return false;
      const finish = (result) => {
        try {
          sendResponse(result);
        } catch {
          // Page went away before the response could be delivered.
        }
      };
      try {
        const result = handlers[msg.type](msg.args || {});
        if (result && typeof result.then === 'function') result.then(finish);
        else finish(result);
      } catch (err) {
        finish(errorCode('PAGE_INTERACTION_FAILED', String((err && err.message) || err)));
      }
      return true; // response may be async (wait_ready)
    });
  }
})();
