// AETHER content script: reads page information on demand.
//
// Runs at document_idle on http/https pages. The only inbound message type is
// {type: 'aether_page_info'}; the response is a bounded, plain-data snapshot
// (no HTML, no scripts, no credentials) safe to hand to the AI core.
(function () {
  'use strict';

  const TEXT_EXCERPT_LIMIT = 4000;
  const MAX_HEADINGS = 20;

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

  // Exposed for offline unit tests (vm sandbox); harmless in production.
  globalThis.__aetherBuildPageInfo = buildPageInfo;

  if (typeof chrome !== 'undefined' && chrome.runtime && chrome.runtime.onMessage) {
    chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
      if (!msg || msg.type !== 'aether_page_info') return false;
      try {
        sendResponse({ ok: true, info: buildPageInfo(document, location) });
      } catch (err) {
        sendResponse({
          ok: false,
          error: { code: 'PAGE_READ_FAILED', message: String((err && err.message) || err) },
        });
      }
      return true; // async-capable channel (future DOM operations)
    });
  }
})();
