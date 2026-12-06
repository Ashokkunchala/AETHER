// Plain-language command parser for the AETHER side panel.
//
// Pure module (no Chrome APIs, no DOM) so it can be unit-tested in Node.
// Maps user text to either an engine command {action, args} or a panel-local
// request {kind, payload} (status/stop), or {error} when input is unusable.

/** Look up a 1-based tab number in the last known tab list. */
function tabByNumber(rawNumber, tabs, verb) {
  const index = Number(rawNumber) - 1;
  const tab = tabs[index];
  if (!tab || typeof tab.id !== 'number') {
    return { error: `no tab #${rawNumber} in the last tab list (run "tabs" first)` };
  }
  return { action: verb, args: { tab_id: tab.id } };
}

function searchTarget(query) {
  return {
    action: 'create_tab',
    args: { url: `https://www.google.com/search?q=${encodeURIComponent(query)}`, active: true },
  };
}

/** Decide whether free text should be opened as a URL or searched. */
export function resolveTarget(target) {
  const value = String(target || '').trim();
  if (!value) return { error: 'nothing to open' };
  const hasScheme = /^[a-z][a-z0-9+.-]*:\/\//i.test(value);
  const looksLikeDomain = /^[^\s/?#]+\.[^\s/?#]+/.test(value) && !value.includes(' ');
  if (hasScheme || looksLikeDomain) {
    const url = hasScheme ? value : `https://${value}`;
    return { action: 'create_tab', args: { url, active: true } };
  }
  return searchTarget(value);
}

/**
 * Map a raw panel command to:
 *   {action, args}          - engine command
 *   {kind, payload}         - panel-local request (status/stop)
 *   {error}                 - unusable input
 *   null                    - empty input
 */
export function parseCommand(raw, tabs = []) {
  const input = String(raw || '').trim();
  if (!input) return null;
  const lower = input.toLowerCase();

  if (/^(tabs|list tabs|list)$/.test(lower)) return { action: 'list_tabs', args: {} };
  if (/^(read|info|page info|summarize this page)$/.test(lower)) return { action: 'get_page_info', args: {} };
  if (/^(back|go back)$/.test(lower)) return { action: 'go_back', args: {} };
  if (/^(forward|go forward)$/.test(lower)) return { action: 'go_forward', args: {} };
  if (/^(reload|refresh)$/.test(lower)) return { action: 'reload', args: {} };
  if (/^(screenshot|capture|screenshot the page)$/.test(lower)) return { action: 'screenshot', args: {} };
  if (/^(wait|wait for (?:the )?page)$/.test(lower)) return { action: 'wait_ready', args: {} };
  if (/^(stop|halt|pause)$/.test(lower)) return { kind: 'stop', payload: { enabled: true } };
  if (/^(resume|continue|start)$/.test(lower)) return { kind: 'stop', payload: { enabled: false } };
  if (/^(status)$/.test(lower)) return { kind: 'status', payload: {} };

  const scrollMatch = lower.match(/^scroll\s+(down|up|left|right)(?:\s+(\d+))?$/);
  if (scrollMatch) {
    const args = { direction: scrollMatch[1] };
    if (scrollMatch[2] !== undefined) {
      const amount = Number(scrollMatch[2]);
      if (!Number.isInteger(amount) || amount < 1 || amount > 20000) {
        return { error: 'scroll amount must be between 1 and 20000' };
      }
      args.amount = amount;
    }
    return { action: 'scroll', args };
  }

  const switchMatch = lower.match(/^(?:switch|tab)\s+(\d+)$/);
  if (switchMatch) return tabByNumber(switchMatch[1], tabs, 'activate_tab');

  const closeMatch = lower.match(/^close\s+(\d+)$/);
  if (closeMatch) return tabByNumber(closeMatch[1], tabs, 'close_tab');

  const searchMatch = input.match(/^(?:search|google)\s+(.+)$/i);
  if (searchMatch) return searchTarget(searchMatch[1].trim());

  const openMatch = input.match(/^(?:open|go to|navigate to)\s+(.+)$/i);
  if (openMatch) return resolveTarget(openMatch[1].trim());

  // Bare input: a URL opens it, anything else becomes a search.
  return resolveTarget(input);
}
