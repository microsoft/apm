"""One owner for the GitHub-family REST API base (#5575).

``core/host_providers.py`` decides the API base of every GitHub-family host:
``api.github.com`` for github.com, ``https://api.<subdomain>.ghe.com`` for a
GHE.com tenant (strict single-label match, fail closed otherwise), and
``https://<host>/api/v3`` for GitHub Enterprise Server. Call sites obtain it
through ``github_api_base`` or ``classify_host(...).api_base``; an inline
f-string that spells ``/api/v3`` or ``https://api.{...}`` would regrow the
GHE.com routing defect and fails this check.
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

_RULE_ID = "transport-platform-github-api-base-owner"
_PROVIDERS = "src/apm_cli/core/host_providers.py"
# Sites that spell an API prefix on purpose:
# - the generic (Gitea/Gogs) backend's /api/v1 with a legacy /api/v3 fallback;
# - GHES release metadata, which keeps the configured GITHUB_URL (scheme, port, path).
_ALLOWED = frozenset({"src/apm_cli/deps/host_backends.py", "src/apm_cli/utils/version_checker.py"})
_INLINE_API_BASE = re.compile(r"""\bf["'][^"'\n]*(?:/api/v3\b|https://api\.\{)""")


def _check_github_api_base_owner(provider: FactsProvider) -> tuple[Violation, ...]:
    inv = frozenset(provider.inventory)
    findings: list[Violation] = []
    findings.extend(
        _count_checks(
            provider,
            inv,
            _RULE_ID,
            _PROVIDERS,
            (
                ("sub", "def github_api_base(", 1, "eq"),
                ("sub", "def _ghe_cloud_api(", 1, "eq"),
                ("sub", "api_base=_ghe_cloud_api,", 1, "eq"),
                ("sub", "if not _GHE_CLOUD_HOST.fullmatch(host):", 1, "eq"),
                ("sub", 'return f"https://api.{host}"', 1, "eq"),
            ),
            "the GHE.com API base is https://api.<subdomain>.ghe.com, derived only by "
            "core/host_providers._ghe_cloud_api for a single-label tenant",
        )
    )
    findings.extend(
        _forbid_scan(
            provider,
            inv,
            _RULE_ID,
            _src_python(provider, exclude={_PROVIDERS, *_ALLOWED}),
            _INLINE_API_BASE,
            "build GitHub-family API URLs from core/host_providers.github_api_base, "
            "not an inline /api/v3 or https://api.{host} base",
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
            "Every GitHub-family REST API base comes from core/host_providers "
            "(GHE.com: https://api.<subdomain>.ghe.com); no inline /api/v3 or api.{host} base."
        ),
        check=_check_github_api_base_owner,
    ),
)

COLLECTORS: tuple[object, ...] = ()

__all__ = ["COLLECTORS", "RULES"]
