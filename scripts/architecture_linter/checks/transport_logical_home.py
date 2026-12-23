"""Route every HOME rebase through ``utils/path_security.logical_home_path`` (#7488).

A path derived from a resolved root (``ledger.root``, ``deploy_root``) is spelled
under the resolved ``HOME`` when ``HOME`` traverses a link. The receipt lookup
(core/_deployment_queries._matched) and the deploy-path validation
(integration/base_integrator) retry such a path under the configured ``HOME``
through the one owner; no other module rebases ``HOME`` itself.
"""

from __future__ import annotations

import re

from scripts.architecture_linter.checks.transport_platform_shared import (
    GROUP,
    _forbid_scan,
    _require_subs,
    _src_python,
)
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.models import Rule, Violation

_RULE_ID = "transport-platform-logical-home-rebase"
_OWNER = "src/apm_cli/utils/path_security.py"


def _check_logical_home_rebase(provider: FactsProvider) -> tuple[Violation, ...]:
    """Both callers rebase HOME through the owner; nothing else re-derives it."""
    inventory = frozenset(provider.inventory)
    return (
        *_require_subs(
            provider,
            inventory,
            _RULE_ID,
            _OWNER,
            ("def logical_home_path(path: Path, *, allow_home: bool = False)",),
            "utils/path_security.py must own the HOME rebase (logical_home_path)",
        ),
        *_require_subs(
            provider,
            inventory,
            _RULE_ID,
            "src/apm_cli/core/_deployment_queries.py",
            ("logical_root = logical_home_path(root)",),
            "Receipt lookup must retry a missed root under configured HOME "
            "through path_security.logical_home_path",
        ),
        *_require_subs(
            provider,
            inventory,
            _RULE_ID,
            "src/apm_cli/integration/base_integrator.py",
            (
                "logical_root = logical_home_path(project_root, allow_home=True)",
                "(logical_root := logical_home_path(project_root, allow_home=True)) is not None",
            ),
            "Deploy-path validation must rebase HOME through path_security.logical_home_path",
        ),
        *_forbid_scan(
            provider,
            inventory,
            _RULE_ID,
            _src_python(provider, exclude={_OWNER}),
            re.compile(r"\b_home_spellings\(|^\s*def logical_home_path\("),
            "HOME must be rebased only by utils/path_security.logical_home_path",
            exempt=False,
        ),
    )


RULES = (
    Rule(
        id=_RULE_ID,
        group=GROUP,
        guard_ids=(_RULE_ID,),
        description="HOME rebasing has one owner, path_security.logical_home_path.",
        check=_check_logical_home_rebase,
    ),
)
COLLECTORS: tuple[object, ...] = ()
