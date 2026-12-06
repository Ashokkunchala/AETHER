"""Website-specific browser skills (Phase 4).

A *skill* is a named, reusable plan builder for one real-world website
workflow (open a GitHub repo, inspect failed Actions runs, open the AWS
billing dashboard, search Gmail, ...). Skills are pure functions: they take
validated parameters and return plan steps for
:func:`aether.chrome_planner.validate_steps` / the ``chrome_run_plan`` tool.

Safety properties (enforced here, asserted by tests):

* Skill plans may only use read/navigate actions — never ``click``,
  ``fill_form``, ``select_option`` or ``close_tab``. Interaction with page
  elements always goes through ``chrome_command``, which keeps the engine's
  approval gates intact.
* Every plan is validated with the planner's validator before it is returned,
  so a malformed plan can never reach execution.
* Parameters are validated strictly (repo slugs, URLs, query lengths);
  anything the browser will re-validate (URL schemes) is still re-validated
  by the engine at execution time.

Usage::

    from aether.browser_skills import list_skills, match_skill, build_plan

    match_skill('https://github.com/AWS/eks-charts')   # -> ['github.open_repo', ...]
    steps = build_plan('github.open_repo', {'repo': 'AWS/eks-charts'})
"""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from aether.chrome_planner import validate_steps

MAX_SKILL_PLAN_STEPS = 20

#: Actions a skill plan is allowed to contain. Everything that can change
#: page state (click/fill/select/close) is deliberately absent.
SKILL_ALLOWED_ACTIONS = frozenset({
    'ping',
    'list_tabs',
    'get_active_tab',
    'get_page_info',
    'find_elements',
    'read_tabs',
    'wait_ready',
    'scroll',
    'screenshot',
    'go_back',
    'go_forward',
    'reload',
    'create_tab',
    'activate_tab',
    'navigate',
})


class SkillError(Exception):
    """Invalid skill name or parameters (before any plan exists)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class SkillSpec:
    name: str
    description: str
    category: str
    url_patterns: tuple[str, ...]
    params: dict[str, str]
    builder: Callable[[dict[str, Any]], list[dict[str, Any]]]
    examples: tuple[str, ...] = field(default_factory=tuple)

    def matches(self, url: str) -> bool:
        if not isinstance(url, str) or not url:
            return False
        return any(re.search(pattern, url, re.IGNORECASE) for pattern in self.url_patterns)


def assert_read_only(steps: list[dict[str, Any]], *, skill: str) -> None:
    """Raise SkillError if a plan contains a page-mutating action."""
    for index, step in enumerate(steps, start=1):
        action = step.get('action')
        if action not in SKILL_ALLOWED_ACTIONS:
            raise SkillError(
                'SKILL_UNSAFE',
                f'skill "{skill}" step {index} uses action "{action}", which is '
                'not allowed in skill plans (interaction must go through '
                'chrome_command so approvals stay enforced)',
            )


def _require_str(params: dict[str, Any], key: str, *, max_len: int = 500, required: bool = True) -> str | None:
    value = params.get(key)
    if value is None:
        if required:
            raise SkillError('INVALID_PARAMS', f'parameter "{key}" is required')
        return None
    if not isinstance(value, str) or not value.strip():
        raise SkillError('INVALID_PARAMS', f'parameter "{key}" must be a non-empty string')
    value = value.strip()
    if len(value) > max_len:
        raise SkillError('INVALID_PARAMS', f'parameter "{key}" exceeds {max_len} characters')
    return value


def _require_http_url(params: dict[str, Any], key: str = 'url') -> str:
    url = _require_str(params, key, max_len=2048)
    assert url is not None
    if not url.lower().startswith(('http://', 'https://')):
        raise SkillError('INVALID_PARAMS', f'parameter "{key}" must be an http/https URL')
    return url


# --------------------------------------------------------------------------
# Registry (populated by the site modules at import time)
# --------------------------------------------------------------------------

SKILLS: dict[str, SkillSpec] = {}


def register(spec: SkillSpec) -> None:
    if spec.name in SKILLS:
        raise SkillError('SKILL_EXISTS', f'skill "{spec.name}" is already registered')
    # Empty url_patterns is allowed: those skills are invoked by name only
    # (e.g. general.search_web), never suggested from a URL match.
    SKILLS[spec.name] = spec


def _register_builtin_skills() -> None:
    from aether.browser_skills import aws_console, general, github, google_workspace

    for module in (general, github, aws_console, google_workspace):
        for spec in module.SPECS:
            if spec.name not in SKILLS:
                register(spec)


_register_builtin_skills()


def list_skills() -> list[dict[str, Any]]:
    """Describe every registered skill (safe to show to the model/user)."""
    return [
        {
            'name': spec.name,
            'description': spec.description,
            'category': spec.category,
            'url_patterns': list(spec.url_patterns),
            'params': dict(spec.params),
            'examples': list(spec.examples),
        }
        for spec in sorted(SKILLS.values(), key=lambda s: s.name)
    ]


def match_skill(url: str) -> list[str]:
    """Skill names whose URL patterns match (ordered by registration)."""
    return [spec.name for spec in SKILLS.values() if spec.matches(url)]


def get_skill(name: str) -> SkillSpec:
    if not isinstance(name, str) or not name:
        raise SkillError('INVALID_PARAMS', 'skill name must be a non-empty string')
    spec = SKILLS.get(name)
    if spec is None:
        raise SkillError(
            'UNKNOWN_SKILL',
            f'unknown skill {name!r}; available: {", ".join(sorted(SKILLS))}',
        )
    return spec


def build_plan(name: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Build and validate the plan steps for a skill.

    Raises :class:`SkillError` for unknown skills or invalid parameters.
    The returned steps always pass ``chrome_planner.validate_steps`` and the
    read-only action policy.
    """
    spec = get_skill(name)
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise SkillError('INVALID_PARAMS', 'params must be an object')
    unknown = sorted(set(params) - set(spec.params))
    if unknown:
        raise SkillError(
            'INVALID_PARAMS',
            f'skill "{name}" got unknown parameters: {", ".join(unknown)}; '
            f'expected: {", ".join(sorted(spec.params)) or "none"}',
        )
    try:
        steps = spec.builder(dict(params))
    except SkillError:
        raise
    except Exception as exc:  # noqa: BLE001 - builder bugs surface as skill errors
        raise SkillError('SKILL_BUILD_FAILED', f'skill "{name}" failed to build a plan: {exc}') from exc
    if not isinstance(steps, list) or not steps:
        raise SkillError('SKILL_BUILD_FAILED', f'skill "{name}" produced no steps')
    if len(steps) > MAX_SKILL_PLAN_STEPS:
        raise SkillError(
            'SKILL_BUILD_FAILED',
            f'skill "{name}" produced {len(steps)} steps (max {MAX_SKILL_PLAN_STEPS})',
        )
    assert_read_only(steps, skill=name)
    try:
        validate_steps(steps)
    except Exception as exc:  # planner's PlanError carries the message
        raise SkillError('SKILL_BUILD_FAILED', f'skill "{name}" produced an invalid plan: {exc}') from exc
    return steps
