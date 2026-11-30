"""One owner reads and normalises the GITHUB_HOST environment variable (#5585).

``utils/github_host.configured_github_host`` is the only reader of
``GITHUB_HOST``: it strips an http(s) scheme and a trailing slash or dot,
lowercases, and fails closed on a port, path, query, userinfo or invalid
FQDN. Every GitHub Enterprise Server decision (credential class, default
host, strict-mode host, clone and policy routing) goes through it, so a
token reaches only the normalised host the user named. Any other read form
(``os.environ.get``, ``os.getenv``, ``os.environ[...]`` or a membership
test) outside the owner fails this check.
"""

from __future__ import annotations

import re

from scripts.architecture_linter.checks.transport_platform_shared import (
    GROUP,
    _count_checks,
    _forbid_scan,
    _src_python,
)
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.models import Rule, Violation

_RULE_ID = "transport-platform-github-host-env-owner"
_OWNER = "src/apm_cli/utils/github_host.py"
_Q = "[\"']"
_READ = re.compile(
    rf"(?:\bgetenv|\benviron\.get|\benviron\.pop|\benviron\.setdefault)\(\s*{_Q}GITHUB_HOST{_Q}"
    rf"|\benviron\[\s*{_Q}GITHUB_HOST{_Q}\s*\]"
    rf"|{_Q}GITHUB_HOST{_Q}\s+(?:not\s+)?in\s+(?:os\.)?environ\b"
)


def _check_github_host_env_owner(provider: FactsProvider) -> tuple[Violation, ...]:
    inv = frozenset(provider.inventory)
    findings: list[Violation] = []
    findings.extend(
        _count_checks(
            provider,
            inv,
            _RULE_ID,
            _OWNER,
            (
                ("sub", "def configured_github_host(", 1, "eq"),
                ("sub", 'raw = os.environ.get("GITHUB_HOST", "").strip()', 1, "eq"),
                ("re", _READ.pattern, 1, "eq"),
            ),
            "utils/github_host.configured_github_host reads GITHUB_HOST exactly once",
        )
    )
    findings.extend(
        _forbid_scan(
            provider,
            inv,
            _RULE_ID,
            _src_python(provider, exclude={_OWNER}),
            _READ,
            "read GITHUB_HOST through utils/github_host.configured_github_host, "
            "which normalises it and fails closed on an invalid value",
            exempt=False,
        )
    )
    return tuple(findings)


RULES: tuple[Rule, ...] = (
    Rule(
        id=_RULE_ID,
        group=GROUP,
        guard_ids=(_RULE_ID,),
        description=(
            "GITHUB_HOST is read and normalised only by "
            "utils/github_host.configured_github_host (fail closed on an invalid value)."
        ),
        check=_check_github_host_env_owner,
    ),
)

COLLECTORS: tuple[object, ...] = ()

__all__ = ["COLLECTORS", "RULES"]
