"""General website skills: open URLs, web search, multi-tab reading."""
from __future__ import annotations

from typing import Any
from urllib.parse import quote_plus

from aether.browser_skills import SkillError, SkillSpec, _require_http_url, _require_str

MAX_URLS = 5
MAX_QUERY = 200


def _open_url(params: dict[str, Any]) -> list[dict[str, Any]]:
    url = _require_http_url(params, 'url')
    return [
        {'action': 'create_tab', 'args': {'url': url, 'active': True}},
        {'action': 'get_page_info', 'verify': {'url_contains': _host_of(url)}},
    ]


def _host_of(url: str) -> str:
    # Engine re-validates the URL itself; this only shapes the verify check.
    rest = url.split('://', 1)[1]
    return rest.split('/', 1)[0].split('?', 1)[0]


def _search_web(params: dict[str, Any]) -> list[dict[str, Any]]:
    query = _require_str(params, 'query', max_len=MAX_QUERY)
    assert query is not None
    url = f'https://www.google.com/search?q={quote_plus(query)}'
    return [
        {'action': 'create_tab', 'args': {'url': url, 'active': True}},
        {'action': 'get_page_info', 'verify': {'url_contains': 'google.com/search'}},
    ]


def _open_urls(params: dict[str, Any]) -> list[dict[str, Any]]:
    urls = params.get('urls')
    if not isinstance(urls, list) or not 1 <= len(urls) <= MAX_URLS:
        raise SkillError(
            'INVALID_PARAMS',
            f'"urls" must be a list of 1-{MAX_URLS} http/https URLs',
        )
    steps: list[dict[str, Any]] = []
    for index, raw in enumerate(urls, start=1):
        if not isinstance(raw, str):
            raise SkillError('INVALID_PARAMS', f'urls[{index}] must be a string')
        url = raw.strip()
        if not url.lower().startswith(('http://', 'https://')) or len(url) > 2048:
            raise SkillError(
                'INVALID_PARAMS',
                f'urls[{index}] must be an http/https URL up to 2048 characters',
            )
        steps.append({'action': 'create_tab', 'args': {'url': url, 'active': index == 1}})
    steps.append({'action': 'list_tabs', 'verify': {'min_tabs': len(urls)}})
    return steps


def _compare_open_tabs(_params: dict[str, Any]) -> list[dict[str, Any]]:
    # Read every open tab's bounded summary so the AI can compare them.
    return [
        {'action': 'read_tabs', 'args': {}},
        {'action': 'list_tabs', 'verify': {'min_tabs': 1}},
    ]


SPECS: list[SkillSpec] = [
    SkillSpec(
        name='general.open_url',
        description='Open one http/https URL in a new active Chrome tab and verify the page loaded.',
        category='general',
        url_patterns=(),  # invoked by name; not suggested from a URL match
        params={'url': 'Absolute http/https URL to open.'},
        builder=_open_url,
        examples=('general.open_url https://example.com/docs',),
    ),
    SkillSpec(
        name='general.search_web',
        description='Search Google for a query in a new tab (read-only).',
        category='general',
        url_patterns=(),  # matches nothing by URL; invoked by name
        params={'query': 'Search text, 1-200 characters.'},
        builder=_search_web,
        examples=('general.search_web AWS EKS best practices',),
    ),
    SkillSpec(
        name='general.open_urls',
        description=f'Open 1-{MAX_URLS} URLs as tabs in order and verify the tab count grew.',
        category='general',
        url_patterns=(),
        params={'urls': f'List of 1-{MAX_URLS} http/https URLs.'},
        builder=_open_urls,
    ),
    SkillSpec(
        name='general.compare_tabs',
        description='Read bounded summaries of all open tabs so information can be compared across them.',
        category='general',
        url_patterns=(),
        params={},
        builder=_compare_open_tabs,
    ),
]
