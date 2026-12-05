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
    let response;
    try {
      response = await chromeApi.tabs.sendMessage(tabId, { type: 'aether_page_info' });
    } catch {
      let url = null;
      try {
        const tab = await chromeApi.tabs.get(tabId);
        url = tab.url ?? null;
      } catch {
        // Tab vanished between sendMessage and get; fall through with null url.
      }
      throw new DispatcherError(
        'CONTENT_UNAVAILABLE',
        `content script is not available for tab ${tabId}${url ? ` (${url})` : ''}; internal Chrome pages cannot be read`,
      );
    }
    if (!response || response.ok !== true) {
      throw new DispatcherError('PAGE_READ_FAILED', response?.error?.message ?? 'content script returned no data');
    }
    return { tab_id: tabId, page: response.info };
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
