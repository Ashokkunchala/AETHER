// AETHER browser command dispatcher.
//
// Pure logic: every Chrome API is injected through `chromeApi` so this module
// can be unit-tested in Node without a browser. The background service worker
// imports it and passes the real `chrome` global.

/** Error carrying a stable machine-readable code back to the AETHER backend. */
export class DispatcherError extends Error {
  constructor(code, message) {
    super(message);
    this.name = 'DispatcherError';
    this.code = code;
  }
}

const URL_MAX_LENGTH = 2048;

/**
 * Validate and normalise a URL for navigation. Only http/https, no embedded
 * credentials, bounded length. javascript:/data:/file: etc. are rejected.
 */
export function validateHttpUrl(value) {
  if (typeof value !== 'string' || !value.trim()) {
    throw new DispatcherError('INVALID_ARGS', 'url must be a non-empty string');
  }
  const trimmed = value.trim();
  if (trimmed.length > URL_MAX_LENGTH) {
    throw new DispatcherError('INVALID_ARGS', `url exceeds ${URL_MAX_LENGTH} characters`);
  }
  let parsed;
  try {
    parsed = new URL(trimmed);
  } catch {
    throw new DispatcherError('INVALID_URL', `not a valid URL: ${trimmed.slice(0, 80)}`);
  }
  if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
    throw new DispatcherError('UNSUPPORTED_URL', `only http/https URLs are allowed, got "${parsed.protocol}"`);
  }
  if (parsed.username || parsed.password) {
    throw new DispatcherError('INVALID_URL', 'URLs with embedded credentials are not allowed');
  }
  return parsed.toString();
}

function requireTabId(args) {
  const id = args?.tab_id;
  if (typeof id !== 'number' || !Number.isInteger(id) || id < 0) {
    throw new DispatcherError('INVALID_ARGS', 'tab_id must be a non-negative integer');
  }
  return id;
}

function optionalBool(args, key) {
  if (args?.[key] === undefined) return undefined;
  if (typeof args[key] !== 'boolean') {
    throw new DispatcherError('INVALID_ARGS', `${key} must be a boolean`);
  }
  return args[key];
}

async function resolveTabId(chromeApi, args) {
  if (args && args.tab_id !== undefined) return requireTabId(args);
  const [tab] = await chromeApi.tabs.query({ active: true, lastFocusedWindow: true });
  if (!tab) throw new DispatcherError('NO_TAB', 'no active tab found');
  return tab.id;
}

function tabSummary(tab) {
  return {
    id: tab.id,
    index: tab.index,
    window_id: tab.windowId,
    url: tab.url ?? null,
    title: tab.title ?? null,
    active: Boolean(tab.active),
    pinned: Boolean(tab.pinned),
    group_id: tab.groupId ?? null,
  };
}

function assertNoUnknownFields(args, allowed) {
  if (args === undefined || args === null) return;
  if (typeof args !== 'object' || Array.isArray(args)) {
    throw new DispatcherError('INVALID_ARGS', 'args must be an object');
  }
  const unknown = Object.keys(args).filter((key) => !allowed.includes(key));
  if (unknown.length > 0) {
    throw new DispatcherError('INVALID_ARGS', `unknown fields: ${unknown.sort().join(', ')}`);
  }
}

/** Exactly one of uid/selector, both shape-checked (mirrors the engine). */
function requireTarget(args) {
  const uid = args?.uid;
  const selector = args?.selector;
  if ((uid === undefined) === (selector === undefined)) {
    throw new DispatcherError('INVALID_ARGS', 'exactly one of uid or selector is required');
  }
  if (uid !== undefined) {
    if (typeof uid !== 'number' || !Number.isInteger(uid) || uid < 0) {
      throw new DispatcherError('INVALID_ARGS', 'uid must be a non-negative integer');
    }
  } else if (typeof selector !== 'string' || !selector.trim() || selector.length > 300) {
    throw new DispatcherError('INVALID_ARGS', 'selector must be a non-empty string up to 300 characters');
  }
}

/** True only for normal web pages that can host the manifest content script. */
function isWebUrl(url) {
  return typeof url === 'string' && /^https?:\/\//i.test(url);
}

/** Inject content.js into an existing web tab (opened before the extension loaded). */
async function tryInjectContentScript(chromeApi, tabId, url) {
  if (!isWebUrl(url)) return false;
  if (typeof chromeApi.scripting?.executeScript !== 'function') return false;
  try {
    await chromeApi.scripting.executeScript({ target: { tabId }, files: ['content.js'] });
    return true;
  } catch {
    return false;
  }
}

function contentUnavailableMessage(tabId, url) {
  const where = `tab ${tabId}${url ? ` (${url})` : ''}`;
  if (url && !isWebUrl(url)) {
    return `restricted browser page cannot be read or interacted with (${where}); only http/https pages run the AETHER content script`;
  }
  if (!url) {
    return `content script is not available for ${where}; the tab may still be loading or was closed - reload it and retry`;
  }
  return `content script is not available for ${where}; reload the tab and retry`;
}

/** Send an interaction message to the tab's content script and unwrap it. */
async function sendToContent(chromeApi, tabId, type, args) {
  let response;
  try {
    response = await chromeApi.tabs.sendMessage(tabId, { type, args });
  } catch {
    let url = null;
    try {
      const tab = await chromeApi.tabs.get(tabId);
      url = tab.url ?? null;
    } catch {
      // Tab vanished between sendMessage and get; fall through with null url.
    }
    // Tabs opened before the extension loaded (or was reloaded) have no content
    // script yet: inject on demand for http/https pages and retry once.
    if (await tryInjectContentScript(chromeApi, tabId, url)) {
      try {
        response = await chromeApi.tabs.sendMessage(tabId, { type, args });
      } catch {
        response = undefined;
      }
    }
    if (!response) {
      throw new DispatcherError('CONTENT_UNAVAILABLE', contentUnavailableMessage(tabId, url));
    }
  }
  if (!response || response.ok !== true) {
    throw new DispatcherError(
      response?.error?.code || 'PAGE_INTERACTION_FAILED',
      response?.error?.message || 'content script returned no data',
    );
  }
  return response;
}

function blobToBase64(blob) {
  return blob.arrayBuffer().then((buffer) => {
    const bytes = new Uint8Array(buffer);
    let binary = '';
    const chunk = 0x8000;
    for (let i = 0; i < bytes.length; i += chunk) {
      binary += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
    }
    return btoa(binary);
  });
}

const ACTION_HANDLERS = {
  async ping(chromeApi) {
    const manifest = chromeApi.runtime?.getManifest?.();
    return { version: manifest?.version ?? '0.0.0', protocol: 1 };
  },

  async list_tabs(chromeApi, args) {
    assertNoUnknownFields(args, []);
    const tabs = await chromeApi.tabs.query({});
    return { tabs: tabs.map(tabSummary) };
  },

  async get_active_tab(chromeApi, args) {
    assertNoUnknownFields(args, []);
    const [tab] = await chromeApi.tabs.query({ active: true, lastFocusedWindow: true });
    if (!tab) throw new DispatcherError('NO_TAB', 'no active tab found');
    return { tab: tabSummary(tab) };
  },

  async create_tab(chromeApi, args) {
    assertNoUnknownFields(args, ['url', 'active']);
    const url = validateHttpUrl(args?.url);
    const active = optionalBool(args, 'active') ?? true;
    const tab = await chromeApi.tabs.create({ url, active });
    return { tab: tabSummary(tab) };
  },

  async activate_tab(chromeApi, args) {
    assertNoUnknownFields(args, ['tab_id']);
    const tabId = requireTabId(args);
    let tab;
    try {
      tab = await chromeApi.tabs.get(tabId);
    } catch {
      throw new DispatcherError('NO_TAB', `tab ${tabId} does not exist`);
    }
    if (tab.windowId !== undefined) {
      await chromeApi.windows.update(tab.windowId, { focused: true });
    }
    const updated = await chromeApi.tabs.update(tabId, { active: true });
    return { tab: tabSummary(updated ?? tab) };
  },

  async close_tab(chromeApi, args) {
    assertNoUnknownFields(args, ['tab_id']);
    const tabId = requireTabId(args);
    try {
      await chromeApi.tabs.remove(tabId);
    } catch {
      throw new DispatcherError('NO_TAB', `tab ${tabId} does not exist or is already closed`);
    }
    return { closed_tab_id: tabId };
  },

  async navigate(chromeApi, args) {
    assertNoUnknownFields(args, ['url', 'tab_id']);
    const url = validateHttpUrl(args?.url);
    const tabId = await resolveTabId(chromeApi, args);
    let updated;
    try {
      updated = await chromeApi.tabs.update(tabId, { url });
    } catch {
      throw new DispatcherError('NO_TAB', `tab ${tabId} does not exist`);
    }
    return { tab: tabSummary(updated) };
  },

  async go_back(chromeApi, args) {
    assertNoUnknownFields(args, ['tab_id']);
    const tabId = await resolveTabId(chromeApi, args);
    try {
      await chromeApi.tabs.goBack(tabId);
    } catch (err) {
      throw new DispatcherError('HISTORY_UNAVAILABLE', `cannot go back in tab ${tabId}: ${err?.message ?? err}`);
    }
    return { tab_id: tabId, direction: 'back' };
  },

  async go_forward(chromeApi, args) {
    assertNoUnknownFields(args, ['tab_id']);
    const tabId = await resolveTabId(chromeApi, args);
    try {
      await chromeApi.tabs.goForward(tabId);
    } catch (err) {
      throw new DispatcherError('HISTORY_UNAVAILABLE', `cannot go forward in tab ${tabId}: ${err?.message ?? err}`);
    }
    return { tab_id: tabId, direction: 'forward' };
  },

  async reload(chromeApi, args) {
    assertNoUnknownFields(args, ['tab_id', 'bypass_cache']);
    const tabId = await resolveTabId(chromeApi, args);
    const bypassCache = optionalBool(args, 'bypass_cache') ?? false;
    try {
      await chromeApi.tabs.reload(tabId, { bypassCache });
    } catch {
      throw new DispatcherError('NO_TAB', `tab ${tabId} does not exist`);
    }
    return { tab_id: tabId, reloaded: true, bypass_cache: bypassCache };
  },

  async get_page_info(chromeApi, args) {
    assertNoUnknownFields(args, ['tab_id']);
    const tabId = await resolveTabId(chromeApi, args);
    const response = await sendToContent(chromeApi, tabId, 'aether_page_info', {});
    return { tab_id: tabId, page: response.info };
  },

  async find_elements(chromeApi, args) {
    assertNoUnknownFields(args, ['tab_id', 'selector', 'limit']);
    if (args.limit !== undefined && (typeof args.limit !== 'number' || !Number.isInteger(args.limit) || args.limit < 1)) {
      throw new DispatcherError('INVALID_ARGS', 'limit must be a positive integer');
    }
    const tabId = await resolveTabId(chromeApi, args);
    const response = await sendToContent(chromeApi, tabId, 'aether_find_elements', {
      selector: args.selector,
      limit: args.limit,
    });
    return { tab_id: tabId, elements: response.elements, count: response.count, truncated: response.truncated };
  },

  async click(chromeApi, args) {
    assertNoUnknownFields(args, ['tab_id', 'uid', 'selector', 'approved']);
    requireTarget(args);
    const tabId = await resolveTabId(chromeApi, args);
    const response = await sendToContent(chromeApi, tabId, 'aether_click', {
      uid: args.uid,
      selector: args.selector,
      approved: args.approved === true,
    });
    // needs_approval is surfaced to the engine, which raises a real approval.
    return { tab_id: tabId, ...response };
  },

  async fill_form(chromeApi, args) {
    assertNoUnknownFields(args, ['tab_id', 'fields']);
    if (!Array.isArray(args.fields) || args.fields.length < 1 || args.fields.length > 10) {
      throw new DispatcherError('INVALID_ARGS', 'fields must be an array of 1-10 entries');
    }
    for (const [index, entry] of args.fields.entries()) {
      if (!entry || typeof entry !== 'object' || Array.isArray(entry)) {
        throw new DispatcherError('INVALID_ARGS', `fields[${index}] must be an object`);
      }
      const unknown = Object.keys(entry).filter((key) => !['uid', 'selector', 'value'].includes(key));
      if (unknown.length > 0) {
        throw new DispatcherError('INVALID_ARGS', `fields[${index}] unknown fields: ${unknown.sort().join(', ')}`);
      }
      if (typeof entry.value !== 'string' || entry.value.length > 2000) {
        throw new DispatcherError('INVALID_ARGS', `fields[${index}].value must be a string up to 2000 characters`);
      }
      requireTarget(entry);
    }
    const tabId = await resolveTabId(chromeApi, args);
    const response = await sendToContent(chromeApi, tabId, 'aether_fill', { fields: args.fields });
    return { tab_id: tabId, filled: response.filled, refused: response.refused };
  },

  async select_option(chromeApi, args) {
    assertNoUnknownFields(args, ['tab_id', 'uid', 'selector', 'value']);
    requireTarget(args);
    if (typeof args.value !== 'string' || !args.value.trim() || args.value.length > 200) {
      throw new DispatcherError('INVALID_ARGS', 'value must be a non-empty string up to 200 characters');
    }
    const tabId = await resolveTabId(chromeApi, args);
    const response = await sendToContent(chromeApi, tabId, 'aether_select', {
      uid: args.uid,
      selector: args.selector,
      value: args.value,
    });
    return { tab_id: tabId, ...response };
  },

  async scroll(chromeApi, args) {
    assertNoUnknownFields(args, ['tab_id', 'direction', 'amount']);
    if (!['down', 'up', 'left', 'right'].includes(args.direction)) {
      throw new DispatcherError('INVALID_ARGS', 'direction must be down, up, left or right');
    }
    if (args.amount !== undefined
      && (typeof args.amount !== 'number' || !Number.isInteger(args.amount) || args.amount < 1 || args.amount > 20000)) {
      throw new DispatcherError('INVALID_ARGS', 'amount must be an integer between 1 and 20000');
    }
    const tabId = await resolveTabId(chromeApi, args);
    const response = await sendToContent(chromeApi, tabId, 'aether_scroll', {
      direction: args.direction,
      amount: args.amount,
    });
    return { tab_id: tabId, ...response };
  },

  async wait_ready(chromeApi, args) {
    assertNoUnknownFields(args, ['tab_id', 'timeout_ms']);
    if (args.timeout_ms !== undefined
        && (typeof args.timeout_ms !== 'number' || !Number.isInteger(args.timeout_ms) || args.timeout_ms < 500)) {
      throw new DispatcherError('INVALID_ARGS', 'timeout_ms must be an integer >= 500');
    }
    const tabId = await resolveTabId(chromeApi, args);
    const response = await sendToContent(chromeApi, tabId, 'aether_wait_ready', { timeout_ms: args.timeout_ms });
    return { tab_id: tabId, ...response };
  },

  async read_tabs(chromeApi, args) {
    assertNoUnknownFields(args, ['tab_ids']);
    let tabIds;
    if (Array.isArray(args.tab_ids)) {
      if (args.tab_ids.length > 10) {
        throw new DispatcherError('INVALID_ARGS', 'at most 10 tab_ids per read_tabs call');
      }
      tabIds = [...new Set(args.tab_ids.map((id) => requireTabId({ tab_id: id })))];
    } else if (args.tab_ids !== undefined) {
      throw new DispatcherError('INVALID_ARGS', 'tab_ids must be an array of tab ids');
    } else {
      tabIds = (await chromeApi.tabs.query({})).slice(0, 10).map((tab) => tab.id);
    }

    const pages = [];
    const errors = [];
    for (const tabId of tabIds) {
      try {
        const response = await sendToContent(chromeApi, tabId, 'aether_page_info', {});
        pages.push({ tab_id: tabId, ...response.info });
      } catch (err) {
        let meta = {};
        try {
          const tab = await chromeApi.tabs.get(tabId);
          meta = { url: tab.url ?? null, title: tab.title ?? null };
        } catch {
          // Tab vanished; keep the id-only error entry.
        }
        errors.push({
          tab_id: tabId,
          ...meta,
          code: typeof err?.code === 'string' ? err.code : 'PAGE_READ_FAILED',
          message: String(err?.message ?? err).slice(0, 300),
        });
      }
    }
    return { pages, errors, read: pages.length, failed: errors.length };
  },

  async screenshot(chromeApi, args) {
    assertNoUnknownFields(args, ['tab_id', 'quality', 'max_width']);
    // Validate before any capture so bad args never cost a screenshot round-trip
    // and match aether/chrome_control.py::_v_screenshot exactly.
    if (args.quality !== undefined
      && (typeof args.quality !== 'number' || Number.isNaN(args.quality)
        || args.quality < 0.3 || args.quality > 0.9)) {
      throw new DispatcherError('INVALID_ARGS', 'quality must be a number between 0.3 and 0.9');
    }
    if (args.max_width !== undefined
      && (!Number.isInteger(args.max_width) || args.max_width < 320 || args.max_width > 1920)) {
      throw new DispatcherError('INVALID_ARGS', 'max_width must be an integer between 320 and 1920');
    }
    if (args.tab_id !== undefined) {
      const targetId = requireTabId(args);
      const [active] = await chromeApi.tabs.query({ active: true, lastFocusedWindow: true });
      if (!active || active.id !== targetId) {
        throw new DispatcherError(
          'NOT_ACTIVE',
          'captureVisibleTab only screenshots the active tab; switch to it first',
        );
      }
    }
    const quality = typeof args.quality === 'number' ? args.quality : 0.72;
    const maxWidth = typeof args.max_width === 'number' ? Math.floor(args.max_width) : 1280;

    let dataUrl;
    try {
      dataUrl = await chromeApi.tabs.captureVisibleTab(null, { format: 'png' });
    } catch (err) {
      throw new DispatcherError('CAPTURE_FAILED', `screenshot capture failed: ${err?.message ?? err}`);
    }
    if (typeof dataUrl !== 'string' || !dataUrl.startsWith('data:image/')) {
      throw new DispatcherError('CAPTURE_FAILED', 'captureVisibleTab returned no image data');
    }

    // Prefer a downscaled JPEG to stay well under the 1 MB native-message cap.
    if (typeof createImageBitmap === 'function' && typeof OffscreenCanvas === 'function') {
      try {
        const blob = await (await fetch(dataUrl)).blob();
        const bitmap = await createImageBitmap(blob);
        const scale = Math.min(1, maxWidth / bitmap.width);
        const width = Math.max(1, Math.round(bitmap.width * scale));
        const height = Math.max(1, Math.round(bitmap.height * scale));
        const canvas = new OffscreenCanvas(width, height);
        const context = canvas.getContext('2d');
        context.drawImage(bitmap, 0, 0, width, height);
        const out = await canvas.convertToBlob({ type: 'image/jpeg', quality });
        return {
          mime: 'image/jpeg',
          width,
          height,
          bytes: out.size,
          data_b64: await blobToBase64(out),
        };
      } catch {
        // Fall through to the raw-PNG path below.
      }
    }
    const raw = dataUrl.slice(dataUrl.indexOf(',') + 1);
    if (raw.length > 900_000) {
      throw new DispatcherError(
        'CAPTURE_TOO_LARGE',
        'screenshot too large to transfer and image compression is unavailable in this context',
      );
    }
    return { mime: 'image/png', width: null, height: null, bytes: Math.floor(raw.length * 0.75), data_b64: raw };
  },
};

/** Action names this dispatcher can execute (used for parity checks). */
export const ACTION_NAMES = Object.keys(ACTION_HANDLERS);

/**
 * Build an async dispatcher: `dispatch(action, args) -> Promise<result>`.
 * Unknown actions and validation failures throw DispatcherError.
 */
export function createDispatcher(chromeApi) {
  if (!chromeApi || !chromeApi.tabs) {
    throw new Error('createDispatcher requires a chromeApi with tabs');
  }
  return async function dispatch(action, args = {}) {
    const handler = ACTION_HANDLERS[action];
    if (!handler) {
      throw new DispatcherError(
        'INVALID_ACTION',
        `unknown action "${action}"; allowed: ${ACTION_NAMES.join(', ')}`,
      );
    }
    if (args === undefined || args === null) args = {};
    if (typeof args !== 'object' || Array.isArray(args)) {
      throw new DispatcherError('INVALID_ARGS', 'args must be an object');
    }
    return handler(chromeApi, args);
  };
}
