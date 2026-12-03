"""Read-only observation owner for ``apm list`` (``lens-observation``).

``src/apm_cli/lens`` observes agent configuration and never changes it. This
rule keeps the static shape that promise depends on:

* ``lens/model.py`` is the dependency-free contract: it imports only the
  standard library, so readers, renderers and the CLI fast path share it
  without import cost.
* ``lens/verdict.py`` is the only evidence -> state judgment: it defines
  ``state(``, and no other lens module writes an APM health state
  (``state="ok"``, ``"modified"``, ...) as a literal; non-APM observations
  may only say ``state="found"``.
* No lens module writes, deletes, spawns or opens a socket.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from scripts.architecture_linter.checks.registry_shared import GROUP, _python_paths
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import checked_facts, source_text, violation
from scripts.architecture_linter.models import Rule, Violation

_RULE_ID = "registry_delegation.lens_observation"
_LENS = "src/apm_cli/lens/"
_MODEL = "src/apm_cli/lens/model.py"
_VERDICT = "src/apm_cli/lens/verdict.py"

_MODEL_APM_IMPORT = re.compile(r"^\s*(?:from\s+(?:\.|apm_cli\b)|import\s+apm_cli\b)")
_HEALTH_LITERAL = re.compile(
    r"""\bstate\s*=\s*["'](?:ok|modified|missing|orphaned|unverifiable)["']"""
)
_SIDE_EFFECT = re.compile(
    r"\.(?:write_text|write_bytes|mkdir|unlink|rmdir|touch|rename|replace|symlink_to)\("
    r"|\bos\.(?:remove|unlink|mkdir|makedirs|rmdir|rename|replace|symlink)\("
    r"|\bshutil\.|^\s*(?:import|from)\s+(?:subprocess|socket|urllib|requests|http)\b"
)


def _line_violations(
    lines: Iterable[str], path: str, pattern: re.Pattern[str], message: str
) -> list[Violation]:
    return [
        violation(_RULE_ID, path, message, line=number)
        for number, line in enumerate(lines, start=1)
        if pattern.search(line) is not None
    ]


def _check_lens_observation(provider: FactsProvider) -> Iterable[Violation]:
    """Keep ``apm list`` a read-only observation with one state owner."""
    findings: list[Violation] = []
    verdict, failures = checked_facts(provider, _VERDICT, _RULE_ID, require_python=True)
    findings.extend(failures)
    if not failures and "def state(" not in source_text(verdict):
        findings.append(
            violation(_RULE_ID, _VERDICT, "lens/verdict.py must define the state() judgment")
        )
    for path in _python_paths(provider, under=_LENS):
        facts, path_failures = checked_facts(provider, path, _RULE_ID, require_python=True)
        if path_failures:
            findings.extend(path_failures)
            continue
        if path == _MODEL:
            findings.extend(
                _line_violations(
                    facts.lines,
                    path,
                    _MODEL_APM_IMPORT,
                    "lens/model.py imports only the standard library",
                )
            )
        if path != _VERDICT:
            findings.extend(
                _line_violations(
                    facts.lines,
                    path,
                    _HEALTH_LITERAL,
                    "only lens/verdict.py judges state; ask verdict.state(evidence)",
                )
            )
        findings.extend(
            _line_violations(
                facts.lines,
                path,
                _SIDE_EFFECT,
                "lens modules are read-only: no write, delete, spawn or socket",
            )
        )
    return tuple(findings)


RULES: tuple[Rule, ...] = (
    Rule(
        id=_RULE_ID,
        group=GROUP,
        guard_ids=("registry-delegation-lens-observation",),
        description=(
            "apm list observes without side effects: lens/model.py is stdlib-only and "
            "lens/verdict.py is the only evidence -> state judgment."
        ),
        check=_check_lens_observation,
    ),
)


COLLECTORS: tuple[object, ...] = ()


__all__ = ["COLLECTORS", "RULES"]
