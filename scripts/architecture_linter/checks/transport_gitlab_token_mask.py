"""Only ``utils/credential_rendering.py`` spells a GitLab token prefix.

GitLab documents one prefix per token type, and a routable token runs on
through ``.`` and ``-`` segments. Separate copies of the mask drifted: one
covered a single prefix, two stopped at the first ``.``. Closed world over
``src/apm_cli``: outside the owner, no string literal may name a GitLab token
prefix (``glpat-``, ``gldt-``, ... or a ``gl(?:`` alternation); build the
pattern with ``gitlab_token_pattern`` instead. A best-effort static guard: the
owner and its cells are the authority.
"""

from __future__ import annotations

import ast
import re

from scripts.architecture_linter.checks.lexical_shared import python_paths
from scripts.architecture_linter.checks.transport_platform_shared import GROUP
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import checked_facts, source_text, violation
from scripts.architecture_linter.models import Rule, Violation

_RULE_ID = "transport-platform-gitlab-token-mask-owner"
_OWNER = "src/apm_cli/utils/credential_rendering.py"
_PREFIX = re.compile(
    r"gl(?:pat|oas|dt|rtr|rt|cbt|jsrt|ptt|ft|imt|agent|wt|soat|ffct)(?:[-_]|\[)|gl\(\?:"
)


def _check_gitlab_token_mask(provider: FactsProvider) -> tuple[Violation, ...]:
    findings: list[Violation] = []
    for path in python_paths(provider, under="src/apm_cli/"):
        if path == _OWNER:
            continue
        facts, failures = checked_facts(provider, path, _RULE_ID, require_python=True)
        findings.extend(failures)
        if failures:
            continue
        text = source_text(facts)
        if "gl" not in text:
            continue
        for node in ast.walk(ast.parse(text, filename=path)):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and _PREFIX.search(node.value)
            ):
                findings.append(
                    violation(
                        _RULE_ID,
                        path,
                        "a string names a GitLab token prefix; build the mask with "
                        "utils/credential_rendering.gitlab_token_pattern",
                        line=node.lineno,
                    )
                )
    return tuple(findings)


RULES: tuple[Rule, ...] = (
    Rule(
        id=_RULE_ID,
        group=GROUP,
        guard_ids=(_RULE_ID,),
        description=(
            "Only utils/credential_rendering.py names GitLab token prefixes; every other "
            "redactor builds its mask with gitlab_token_pattern (closed world)."
        ),
        check=_check_gitlab_token_mask,
    ),
)

COLLECTORS: tuple[object, ...] = ()

__all__ = ["COLLECTORS", "RULES"]
