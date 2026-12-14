"""GitHub browser skills (read-only): repos, Actions runs, issues, PRs, code."""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote

from aether.browser_skills import SkillError, SkillSpec, _require_str

_REPO_RE = re.compile(r'^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$')
_NUMBER_RE = re.compile(r'^\d{1,7}$')
MAX_PATH = 300


def _repo(params: dict[str, Any]) -> str:
    repo = _require_str(params, 'repo', max_len=200)
    assert repo is not None
    repo = repo.strip().removesuffix('.git')
    if not _REPO_RE.match(repo):
        raise SkillError(
            'INVALID_PARAMS',
            'parameter "repo" must be an owner/name slug, e.g. "AWS/eks-charts"',
        )
    return repo


def _open_repo(params: dict[str, Any]) -> list[dict[str, Any]]:
    repo = _repo(params)
    return [
        {'action': 'create_tab', 'args': {'url': f'https://github.com/{repo}', 'active': True}},
        {'action': 'get_page_info', 'verify': {'url_contains': f'github.com/{repo}'}},
    ]


def _inspect_actions(params: dict[str, Any]) -> list[dict[str, Any]]:
    repo = _repo(params)
    return [
        {
            'action': 'create_tab',
            'args': {'url': f'https://github.com/{repo}/actions', 'active': True},
        },
        {'action': 'get_page_info', 'verify': {'url_contains': f'github.com/{repo}/actions'}},
        # Workflow run links: their text carries branch/status context the AI
        # reads; hrefs identify the exact run to open next.
        {
            'action': 'find_elements',
            'args': {'selector': f'a[href*="/{repo}/actions/runs/"]', 'limit': 15},
        },
    ]


def _inspect_issues(params: dict[str, Any]) -> list[dict[str, Any]]:
    repo = _repo(params)
    state = params.get('state', 'open')
    if state not in ('open', 'closed', 'all'):
        raise SkillError('INVALID_PARAMS', 'parameter "state" must be open, closed or all')
    return [
        {
            'action': 'create_tab',
            'args': {'url': f'https://github.com/{repo}/issues?q=is%3Aissue+is%3A{state}', 'active': True},
        },
        {'action': 'get_page_info', 'verify': {'url_contains': f'github.com/{repo}/issues'}},
        {
            'action': 'find_elements',
            'args': {'selector': f'a[href*="/{repo}/issues/"]', 'limit': 15},
        },
    ]


def _inspect_pull_request(params: dict[str, Any]) -> list[dict[str, Any]]:
    repo = _repo(params)
    number = params.get('number')
    if not isinstance(number, (int, str)) or not _NUMBER_RE.match(str(number)):
        raise SkillError('INVALID_PARAMS', 'parameter "number" must be the PR number, e.g. 42')
    return [
        {
            'action': 'create_tab',
            'args': {'url': f'https://github.com/{repo}/pull/{int(number)}', 'active': True},
        },
        {'action': 'get_page_info', 'verify': {'url_contains': f'github.com/{repo}/pull/{int(number)}'}},
        # Conversation/changeset anchors give the AI the PR structure to read.
        {
            'action': 'find_elements',
            'args': {'selector': 'a[href*="#discussion"]', 'limit': 10},
        },
    ]


def _read_file(params: dict[str, Any]) -> list[dict[str, Any]]:
    repo = _repo(params)
    path = _require_str(params, 'path', max_len=MAX_PATH)
    assert path is not None
    path = path.strip().lstrip('/')
    if not path or '..' in path.split('/'):
        raise SkillError('INVALID_PARAMS', 'parameter "path" must be a repo-relative file path')
    branch = params.get('branch', 'HEAD')
    if not isinstance(branch, str) or not branch.strip() or len(branch) > 200:
        raise SkillError('INVALID_PARAMS', 'parameter "branch" must be a non-empty string')
    branch = branch.strip()
    if branch == 'HEAD':
        url = f'https://github.com/{repo}/blob/{quote(path)}'
    else:
        url = f'https://github.com/{repo}/blob/{quote(branch, safe="")}/{quote(path)}'
    return [
        {'action': 'create_tab', 'args': {'url': url, 'active': True}},
        {'action': 'get_page_info', 'verify': {'url_contains': 'github.com'}},
    ]


SPECS: list[SkillSpec] = [
    SkillSpec(
        name='github.open_repo',
        description='Open a GitHub repository page in a new tab and verify it loaded.',
        category='github',
        url_patterns=(r'https?://(?:www\.)?github\.com/[^/]+/[^/]+',),
        params={'repo': 'owner/name slug, e.g. "AWS/eks-charts".'},
        builder=_open_repo,
        examples=('github.open_repo {"repo": "Ashokkunchala/AETHER"}',),
    ),
    SkillSpec(
        name='github.inspect_actions',
        description=(
            'Open the Actions tab of a repository, verify it loaded, and list '
            'workflow-run links (text + href) so failed runs can be identified '
            'and opened next. Read-only.'
        ),
        category='github',
        url_patterns=(r'https?://(?:www\.)?github\.com/[^/]+/[^/]+/actions',),
        params={'repo': 'owner/name slug.'},
        builder=_inspect_actions,
        examples=('github.inspect_actions {"repo": "Ashokkunchala/AETHER"}',),
    ),
    SkillSpec(
        name='github.inspect_issues',
        description='Open a repository issue list (open/closed/all) and extract issue links. Read-only.',
        category='github',
        url_patterns=(r'https?://(?:www\.)?github\.com/[^/]+/[^/]+/issues',),
        params={'repo': 'owner/name slug.', 'state': 'open (default), closed or all.'},
        builder=_inspect_issues,
    ),
    SkillSpec(
        name='github.inspect_pull_request',
        description='Open one pull request by number and extract conversation anchors. Read-only.',
        category='github',
        url_patterns=(r'https?://(?:www\.)?github\.com/[^/]+/[^/]+/pull/\d+',),
        params={'repo': 'owner/name slug.', 'number': 'PR number, e.g. 42.'},
        builder=_inspect_pull_request,
    ),
    SkillSpec(
        name='github.read_file',
        description='Open one file in the GitHub code viewer (optionally at a branch) for reading. Read-only.',
        category='github',
        url_patterns=(r'https?://(?:www\.)?github\.com/[^/]+/[^/]+/blob/',),
        params={
            'repo': 'owner/name slug.',
            'path': 'Repo-relative file path, e.g. ".github/workflows/tests.yml".',
            'branch': 'Branch or tag (default HEAD = default branch).',
        },
        builder=_read_file,
    ),
]
