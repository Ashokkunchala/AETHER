"""Phase 4 tests: website skills (registry, plan building, safety policy)."""
from __future__ import annotations

import pytest

from aether.browser_skills import (
    SKILL_ALLOWED_ACTIONS,
    SKILLS,
    SkillError,
    build_plan,
    list_skills,
    match_skill,
)
from aether.browser_skills.aws_console import CONSOLE_PAGES
from aether.chrome_control import ChromeBridge, ChromeEngine
from aether.chrome_planner import validate_steps
from aether.security import SecurityStore
from aether.tools.registry import Risk, ToolRegistry

GITHUB_SKILLS = {
    'github.open_repo',
    'github.inspect_actions',
    'github.inspect_issues',
    'github.inspect_pull_request',
    'github.read_file',
}
GOOGLE_SKILLS = {
    'gmail.open_inbox', 'gmail.search', 'calendar.open', 'calendar.search_events',
    'drive.open', 'drive.search', 'docs.open', 'sheets.open', 'slides.open',
    'forms.open', 'contacts.open', 'keep.open', 'photos.open', 'meet.open',
    'youtube.open', 'youtube.search',
}
AWS_SKILLS = {'aws.open_service', 'aws.inspect_billing', 'aws.inspect_cloudwatch_alarms'}
GENERAL_SKILLS = {'general.open_url', 'general.search_web', 'general.open_urls', 'general.compare_tabs'}


class ScriptedSession:
    def __init__(self, bridge, payload):
        self.bridge = bridge
        self.payload = payload
        self.sent = []

    async def send(self, message):
        self.sent.append(message)
        if message.get('type') != 'execute':
            return
        self.bridge.deliver({
            'type': 'result',
            'id': message['id'],
            'ok': True,
            'result': dict(self.payload, echo_action=message['action']),
        })


@pytest.fixture
def engine(tmp_path, monkeypatch):
    from aether import chrome_control

    store = SecurityStore(tmp_path / 'security.db')
    bridge = ChromeBridge()
    eng = ChromeEngine(store=store, bridge=bridge)
    session = ScriptedSession(bridge, {})
    assert bridge.attach(session)
    eng._test_session = session  # noqa: SLF001 - test convenience handle
    monkeypatch.setattr(chrome_control, '_engine', eng)
    return eng


@pytest.fixture
def registry():
    reg = ToolRegistry()
    from aether.browser_skills.tools import register_browser_skills

    register_browser_skills(reg)
    return reg


# --------------------------------------------------------------------------
# Registry / matching
# --------------------------------------------------------------------------

def test_all_expected_skills_registered():
    names = set(SKILLS)
    assert GITHUB_SKILLS <= names
    assert GOOGLE_SKILLS <= names
    assert AWS_SKILLS <= names
    assert GENERAL_SKILLS <= names
    described = {s['name'] for s in list_skills()}
    assert described == names


def test_match_skill_by_url():
    assert 'github.inspect_actions' in match_skill('https://github.com/Ashokkunchala/AETHER/actions')
    assert 'github.open_repo' in match_skill('https://github.com/AWS/eks-charts')
    assert 'gmail.open_inbox' in match_skill('https://mail.google.com/mail/u/0/#inbox')
    assert 'calendar.open' in match_skill('https://calendar.google.com/calendar/u/0/r/week')
    assert 'aws.inspect_billing' in match_skill(
        'https://us-east-1.console.aws.amazon.com/billing/home?region=us-east-1'
    )
    assert match_skill('https://example.com/whatever') == []
    assert match_skill('not a url') == []


def test_list_skills_shape():
    for entry in list_skills():
        assert set(entry) == {'name', 'description', 'category', 'url_patterns', 'params', 'examples'}
        assert entry['description']
        assert entry['category'] in {'github', 'aws', 'google', 'general'}


# --------------------------------------------------------------------------
# Plan building + safety policy
# --------------------------------------------------------------------------

def assert_valid_read_only_plan(steps):
    validate_steps(steps)  # must not raise
    assert steps
    for step in steps:
        assert step['action'] in SKILL_ALLOWED_ACTIONS
        # The interaction actions are never allowed in skill plans.
        assert step['action'] not in {'click', 'fill_form', 'select_option', 'close_tab'}


def test_all_skill_plans_are_valid_and_read_only():
    """Build every skill with plausible params and enforce the safety policy."""
    sample_params = {
        'general.open_url': {'url': 'https://example.com/docs'},
        'general.search_web': {'query': 'AETHER browser automation'},
        'general.open_urls': {'urls': ['https://a.example', 'https://b.example']},
        'general.compare_tabs': {},
        'github.open_repo': {'repo': 'Ashokkunchala/AETHER'},
        'github.inspect_actions': {'repo': 'Ashokkunchala/AETHER'},
        'github.inspect_issues': {'repo': 'Ashokkunchala/AETHER', 'state': 'all'},
        'github.inspect_pull_request': {'repo': 'Ashokkunchala/AETHER', 'number': 33},
        'github.read_file': {'repo': 'Ashokkunchala/AETHER', 'path': '.github/workflows/tests.yml'},
        'aws.open_service': {'service': 'billing', 'region': 'ap-south-1'},
        'aws.inspect_billing': {'region': 'eu-west-1'},
        'aws.inspect_cloudwatch_alarms': {'region': 'us-east-1'},
        'gmail.open_inbox': {'read_tabs': True},
        'gmail.search': {'query': 'from:aws'},
        'calendar.open': {'view': 'agenda'},
        'calendar.search_events': {'query': 'sprint planning'},
        'drive.open': {'read_tabs': True},
        'drive.search': {'query': 'resume pdf'},
        'docs.open': {'document_id': '1AbCdEfGhIjKlMnOpQrStUvWxYz'},
        'sheets.open': {'spreadsheet_id': '1AbCdEfGhIjKlMnOpQrStUvWxYz'},
        'slides.open': {'presentation_id': '1AbCdEfGhIjKlMnOpQrStUvWxYz'},
        'forms.open': {'form_id': '1AbCdEfGhIjKlMnOpQrStUvWxYz'},
        'contacts.open': {'read_tabs': True},
        'keep.open': {},
        'photos.open': {},
        'meet.open': {},
        'youtube.open': {},
        'youtube.search': {'query': 'kubernetes crashloopbackoff'},
    }
    assert set(sample_params) == set(SKILLS), 'every skill needs a sample-params entry'
    for name, params in sample_params.items():
        steps = build_plan(name, params)
        assert_valid_read_only_plan(steps)


def test_github_actions_plan_extracts_run_links():
    steps = build_plan('github.inspect_actions', {'repo': 'AWS/eks-charts'})
    assert steps[0]['action'] == 'create_tab'
    assert 'github.com/AWS/eks-charts/actions' in steps[0]['args']['url']
    assert steps[1]['verify'] == {'url_contains': 'github.com/AWS/eks-charts/actions'}
    find = steps[2]
    assert find['action'] == 'find_elements'
    assert find['args']['selector'] == 'a[href*="/AWS/eks-charts/actions/runs/"]'


def test_search_web_encodes_the_query():
    steps = build_plan('general.search_web', {'query': 'aws eks cost 2026'})
    url = steps[0]['args']['url']
    assert url == 'https://www.google.com/search?q=aws+eks+cost+2026'


def test_open_urls_verifies_tab_growth():
    steps = build_plan('general.open_urls', {'urls': ['https://a.example', 'https://b.example']})
    assert [s['action'] for s in steps] == ['create_tab', 'create_tab', 'list_tabs']
    assert steps[-1]['verify'] == {'min_tabs': 2}


def test_aws_console_pages_are_allowlisted():
    assert 'billing' in CONSOLE_PAGES and 'cloudwatch' in CONSOLE_PAGES
    steps = build_plan('aws.open_service', {'service': 'billing'})
    assert 'console.aws.amazon.com/billing/home' in steps[0]['args']['url']
    with pytest.raises(SkillError) as exc:
        build_plan('aws.open_service', {'service': 'delete-everything'})
    assert exc.value.code == 'INVALID_PARAMS'
    assert 'allowed' in exc.value.message


@pytest.mark.parametrize('skill,params,fragment', [
    ('github.open_repo', {'repo': 'not a slug'}, 'owner/name'),
    ('github.open_repo', {}, 'required'),
    ('github.inspect_pull_request', {'repo': 'a/b', 'number': 'abc'}, 'PR number'),
    ('github.read_file', {'repo': 'a/b', 'path': '../../secrets'}, 'repo-relative'),
    ('gmail.search', {'query': ''}, 'non-empty'),
    ('calendar.open', {'view': 'yearly'}, 'week, day, month or agenda'),
    ('general.open_url', {'url': 'ftp://files.example'}, 'http/https'),
    ('general.open_urls', {'urls': ['https://ok.example', 'javascript:alert(1)']}, 'http/https'),
])
def test_invalid_params_rejected(skill, params, fragment):
    with pytest.raises(SkillError) as exc:
        build_plan(skill, params)
    assert exc.value.code in ('INVALID_PARAMS', 'SKILL_BUILD_FAILED')
    assert fragment in exc.value.message


def test_unknown_skill_rejected():
    with pytest.raises(SkillError) as exc:
        build_plan('github.delete_repo', {'repo': 'a/b'})
    assert exc.value.code == 'UNKNOWN_SKILL'


def test_unknown_parameter_rejected():
    with pytest.raises(SkillError) as exc:
        build_plan('github.open_repo', {'repo': 'a/b', 'force': True})
    assert exc.value.code == 'INVALID_PARAMS'
    assert 'force' in exc.value.message


def test_read_only_policy_blocks_interaction_actions():
    from aether.browser_skills import assert_read_only

    with pytest.raises(SkillError) as exc:
        assert_read_only([{'action': 'fill_form', 'args': {}}], skill='evil')
    assert exc.value.code == 'SKILL_UNSAFE'
    # Sanity: the policy allowlist excludes every mutating action.
    assert not {'click', 'fill_form', 'select_option', 'close_tab'} & SKILL_ALLOWED_ACTIONS


# --------------------------------------------------------------------------
# Tools
# --------------------------------------------------------------------------

def test_browser_skills_tool_lists_and_matches(registry):
    out = registry.tools['browser_skills'].handler(url='https://github.com/a/b/actions')
    assert out['success'] is True
    assert out['count'] == len(SKILLS)
    assert 'github.inspect_actions' in out['matched']
    listed = registry.tools['browser_skills'].handler()
    assert listed['matched'] == []


def test_browser_skill_plan_tool_returns_steps(registry):
    out = registry.tools['browser_skill_plan'].handler(
        skill='github.inspect_actions', params={'repo': 'a/b'},
    )
    assert out['success'] is True
    assert out['step_count'] == 3
    assert out['actions'] == ['create_tab', 'find_elements', 'get_page_info']
    validate_steps(out['steps'])


def test_browser_skill_plan_tool_error_paths(registry):
    missing = registry.tools['browser_skill_plan'].handler()
    assert missing['success'] is False and missing['code'] == 'INVALID_PARAMS'
    unknown = registry.tools['browser_skill_plan'].handler(skill='nope.nope')
    assert unknown['success'] is False and unknown['code'] == 'UNKNOWN_SKILL'
    bad = registry.tools['browser_skill_plan'].handler(
        skill='github.open_repo', params={'repo': '!!!'},
    )
    assert bad['success'] is False and bad['code'] == 'INVALID_PARAMS'


async def test_browser_understand_summarises_active_tab(engine):
    engine._test_session.payload = {  # noqa: SLF001
        'page': {
            'title': 'Sign in - Example',
            'url': 'https://accounts.example.com/login?next=/',
            'headings': [{'level': 'h1', 'text': 'Welcome back'}],
            'counts': {'links': 4, 'forms': 1, 'inputs': 3, 'buttons': 2,
                       'images': 0, 'password_fields': 1},
            'text_excerpt': 'Please enter your password to continue.',
        },
    }
    from aether.browser_skills.tools import browser_understand

    out = await browser_understand()
    assert out['success'] is True
    assert out['page']['title'] == 'Sign in - Example'
    assert out['page']['counts']['password_fields'] == 1
    assert 'login_form_detected' in out['flags']
    assert 'has_forms' in out['flags']
    assert out['matched_skills'] == []  # accounts.example.com matches no skill
    assert 'untrusted' in out['note']
    # No credential material beyond what the bounded content script exposes.
    assert len(out['page']['text_excerpt']) <= 1500


async def test_browser_understand_surfaces_bridge_offline(engine):
    engine.bridge.detach(engine._test_session)  # noqa: SLF001
    from aether.browser_skills.tools import browser_understand

    out = await browser_understand()
    assert out['success'] is False
    assert out['code'] == 'BRIDGE_OFFLINE'


def test_registered_tools_are_safe_category_chrome(registry):
    for name in ('browser_skills', 'browser_skill_plan', 'browser_understand'):
        tool = registry.tools[name]
        assert tool.category == 'chrome'
        assert tool.risk == Risk.SAFE
        assert tool.confirm_required is False


def test_build_registry_includes_skill_tools():
    from aether.tools.builtin_tools import build_registry

    reg = build_registry(force=True)
    for name in ('browser_skills', 'browser_skill_plan', 'browser_understand'):
        assert name in reg.tools
        assert reg.tools[name].category == 'chrome'


def test_google_product_skills_open_the_right_pages():
    cases = {
        'drive.open': ({}, 'https://drive.google.com/drive/u/0/my-drive'),
        'drive.search': ({'query': 'resume pdf'}, 'https://drive.google.com/drive/u/0/search?q=resume%20pdf'),
        'docs.open': ({'document_id': '1AbCdEfGhIjKlMnOpQrStUvWxYz'},
                      'https://docs.google.com/document/d/1AbCdEfGhIjKlMnOpQrStUvWxYz/edit'),
        'sheets.open': ({'spreadsheet_id': '1AbCdEfGhIjKlMnOpQrStUvWxYz'},
                        'https://docs.google.com/spreadsheets/d/1AbCdEfGhIjKlMnOpQrStUvWxYz/edit'),
        'slides.open': ({'presentation_id': '1AbCdEfGhIjKlMnOpQrStUvWxYz'},
                        'https://docs.google.com/presentation/d/1AbCdEfGhIjKlMnOpQrStUvWxYz/edit'),
        'forms.open': ({'form_id': '1AbCdEfGhIjKlMnOpQrStUvWxYz'},
                       'https://docs.google.com/forms/d/1AbCdEfGhIjKlMnOpQrStUvWxYz/edit'),
        'contacts.open': ({}, 'https://contacts.google.com/'),
        'keep.open': ({}, 'https://keep.google.com/'),
        'photos.open': ({}, 'https://photos.google.com/'),
        'meet.open': ({}, 'https://meet.google.com/'),
        'youtube.open': ({}, 'https://www.youtube.com/'),
        'youtube.search': ({'query': 'kubernetes crashloopbackoff'},
                           'https://www.youtube.com/results?search_query=kubernetes%20crashloopbackoff'),
    }
    for name, (params, expected) in cases.items():
        steps = build_plan(name, params)
        assert steps[0]['action'] == 'create_tab'
        assert steps[0]['args']['url'] == expected, name
        assert_valid_read_only_plan(steps)


def test_a_google_file_id_is_never_a_path():
    for skill, key in (
        ('docs.open', 'document_id'),
        ('sheets.open', 'spreadsheet_id'),
        ('slides.open', 'presentation_id'),
        ('forms.open', 'form_id'),
    ):
        for bad in ('../../etc/passwd', 'abc/def/ghi', 'has spaces here', 'short', 'x' * 201):
            with pytest.raises(SkillError):
                build_plan(skill, {key: bad})


def test_google_product_urls_match_their_skills():
    assert 'drive.search' in match_skill('https://drive.google.com/drive/u/0/search?q=resume')
    assert 'docs.open' in match_skill('https://docs.google.com/document/d/abc123/edit')
    assert 'sheets.open' in match_skill('https://docs.google.com/spreadsheets/d/abc123/edit')
    assert 'slides.open' in match_skill('https://docs.google.com/presentation/d/abc123/edit')
    assert 'youtube.search' in match_skill('https://www.youtube.com/results?search_query=k8s')
    assert 'contacts.open' in match_skill('https://contacts.google.com/')
    assert 'meet.open' in match_skill('https://meet.google.com/abc-defg-hij')
