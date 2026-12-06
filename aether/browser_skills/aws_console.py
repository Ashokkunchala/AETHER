"""AWS Management Console browser skills (strictly read-only navigation).

These skills only *open* allowlisted read-only console pages and read what is
there. They never build plans that click, type or change anything: resource
modification is always a user-approved ``chrome_command`` flow, never a skill
plan.
"""
from __future__ import annotations

import re
from typing import Any

from aether.browser_skills import SkillError, SkillSpec, _require_str

_REGION_RE = re.compile(r'^[a-z]{2}(-[a-z]+)+-\d$')

# Allowlisted read-only console entry points (path fragment after the region
# host). Anything not in this map cannot be opened by a skill.
CONSOLE_PAGES: dict[str, dict[str, str]] = {
    'billing': {
        'path': 'billing/home',
        'description': 'Billing & Cost Management dashboard',
    },
    'cost_explorer': {
        'path': 'costmanagement/home',
        'description': 'Cost Explorer',
    },
    'cloudwatch': {
        'path': 'cloudwatch/home',
        'description': 'CloudWatch (metrics, alarms, logs)',
    },
    'ec2': {
        'path': 'ec2/home',
        'description': 'EC2 instances (read)',
    },
    's3': {
        'path': 's3/buckets',
        'description': 'S3 buckets list (read)',
    },
    'eks': {
        'path': 'eks/home',
        'description': 'EKS clusters (read)',
    },
    'iam': {
        'path': 'iam/home',
        'description': 'IAM dashboard (read)',
    },
}


def _region(params: dict[str, Any]) -> str:
    region = params.get('region')
    if region is None:
        return 'us-east-1'
    if not isinstance(region, str) or not _REGION_RE.match(region):
        raise SkillError(
            'INVALID_PARAMS',
            'parameter "region" must be an AWS region code like "us-east-1" or "ap-south-1"',
        )
    return region


def _service(params: dict[str, Any]) -> str:
    service = _require_str(params, 'service', max_len=40)
    assert service is not None
    service = service.strip().lower().replace('_', '-')
    if service not in CONSOLE_PAGES:
        raise SkillError(
            'INVALID_PARAMS',
            f'unknown console page {service!r}; allowed: {", ".join(sorted(CONSOLE_PAGES))}',
        )
    return service


def _open_service(params: dict[str, Any]) -> list[dict[str, Any]]:
    service = _service(params)
    region = _region(params)
    entry = CONSOLE_PAGES[service]
    url = f'https://{region}.console.aws.amazon.com/{entry["path"]}?region={region}'
    return [
        {'action': 'create_tab', 'args': {'url': url, 'active': True}},
        {'action': 'get_page_info', 'verify': {'url_contains': 'console.aws.amazon.com'}},
    ]


def _inspect_billing(params: dict[str, Any]) -> list[dict[str, Any]]:
    steps = _open_service({'service': 'billing', 'region': params.get('region')})
    steps.append({'action': 'get_page_info'})
    return steps


def _inspect_cloudwatch(params: dict[str, Any]) -> list[dict[str, Any]]:
    region = _region(params)
    url = f'https://{region}.console.aws.amazon.com/cloudwatch/home?region={region}#alarms:'
    return [
        {'action': 'create_tab', 'args': {'url': url, 'active': True}},
        {'action': 'get_page_info', 'verify': {'url_contains': 'cloudwatch'}},
        # Alarm rows: name/state text is what the AI reads to report problems.
        {'action': 'find_elements', 'args': {'selector': 'a[href*="cloudwatch"]', 'limit': 15}},
    ]


SPECS: list[SkillSpec] = [
    SkillSpec(
        name='aws.open_service',
        description=(
            'Open one allowlisted read-only AWS Management Console page '
            f'({", ".join(sorted(CONSOLE_PAGES))}) in a new tab. Read-only: '
            'never changes infrastructure.'
        ),
        category='aws',
        url_patterns=(r'https?://[a-z0-9-]+\.console\.aws\.amazon\.com/', r'https?://console\.aws\.amazon\.com/'),
        params={
            'service': f'Console page key: {", ".join(sorted(CONSOLE_PAGES))}.',
            'region': 'AWS region code (default us-east-1).',
        },
        builder=_open_service,
        examples=('aws.open_service {"service": "billing"}',),
    ),
    SkillSpec(
        name='aws.inspect_billing',
        description='Open the AWS Billing & Cost Management dashboard and read the page. Strictly read-only.',
        category='aws',
        url_patterns=(r'https?://[a-z0-9-]+\.console\.aws\.amazon\.com/billing',),
        params={'region': 'AWS region code (default us-east-1).'},
        builder=_inspect_billing,
    ),
    SkillSpec(
        name='aws.inspect_cloudwatch_alarms',
        description='Open the CloudWatch alarms view for a region and list visible links. Strictly read-only.',
        category='aws',
        url_patterns=(r'https?://[a-z0-9-]+\.console\.aws\.amazon\.com/cloudwatch',),
        params={'region': 'AWS region code (default us-east-1).'},
        builder=_inspect_cloudwatch,
    ),
]
