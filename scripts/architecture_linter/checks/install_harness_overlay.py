"""Closed-world guard: one owner for a developer's personal harness (S4, #5955).

``install/harness_overlay.py`` owns every overlay decision. Outside it:

* (a) no code names git's ``info/exclude`` file, the one APM keeps personal
  files out of git with, so a second writer cannot rewrite the managed block
  or another worktree's lines;
* (d) no code names the per-clone personal receipt or choice file, so no
  other path can treat personal files as team files or delete them.

The owner must still name both, so gutting it is caught too.
"""

from __future__ import annotations

from collections import defaultdict

from scripts.architecture_linter.checks.install_deployment_shared import _python_paths
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import violation
from scripts.architecture_linter.models import Violation

GUARD_HARNESS_OVERLAY = "install-deployment-harness-overlay-owner"
_OWNER = "src/apm_cli/install/harness_overlay.py"
_STATE_FILES = frozenset({"'personal-receipt.json'", "'personal-harness.json'"})


def _exclude_scopes(facts) -> dict[str, int]:
    """Scopes naming git's info/exclude file, with the first line that does."""
    seen: dict[str, set[str]] = defaultdict(set)
    first: dict[str, int] = {}
    for literal in getattr(facts, "literals", ()):
        value = literal.value_repr
        if "info/exclude" in value or value in ("'info'", "'exclude'"):
            seen[literal.scope].add("both" if "info/exclude" in value else value)
            first.setdefault(literal.scope, literal.line)
    return {
        scope: first[scope]
        for scope, values in seen.items()
        if "both" in values or {"'info'", "'exclude'"} <= values
    }


def check_harness_overlay_owner(provider: FactsProvider) -> tuple[Violation, ...]:
    findings: list[Violation] = []
    owner_names_exclude = owner_names_state = False
    for path in _python_paths(provider, "src/apm_cli/"):
        facts = provider.file_facts(path)
        exclude = _exclude_scopes(facts)
        state = [
            literal
            for literal in getattr(facts, "literals", ())
            if literal.value_repr in _STATE_FILES
        ]
        if path == _OWNER:
            owner_names_exclude = bool(exclude)
            owner_names_state = {lit.value_repr for lit in state} == _STATE_FILES
            continue
        for scope, line in sorted(exclude.items()):
            findings.append(
                violation(
                    GUARD_HARNESS_OVERLAY,
                    path,
                    f"{scope} names git's info/exclude; only {_OWNER} keeps personal "
                    "files out of git",
                    line=line,
                )
            )
        for literal in state:
            findings.append(
                violation(
                    GUARD_HARNESS_OVERLAY,
                    path,
                    f"{literal.value_repr} is personal state; read or write it through {_OWNER}",
                    line=literal.line,
                )
            )
    if not owner_names_exclude or not owner_names_state:
        findings.append(
            violation(
                GUARD_HARNESS_OVERLAY,
                _OWNER,
                "the personal harness owner must name info/exclude, personal-receipt.json "
                "and personal-harness.json",
                line=1,
            )
        )
    return tuple(findings)
