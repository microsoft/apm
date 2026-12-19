"""Guard: one predicate decides whether a journal store is a kept one (#6470).

A recovery that cannot put every path back keeps its deploy journal store: it
writes the ``RETAINED`` marker inside it and renames it ``retained-*``.
Replay, the replay precheck and the reader gate must all skip and name the
same stores, so they ask one owner,
``install/retained_journal.py::is_retained``. Closed world: outside that
module, no line under ``src/apm_cli`` tests the marker or the prefix itself
(an existence, status or prefix check on ``RETAINED``, ``RETAINED_MARKER`` or
``retained-``); writing the marker stays with the journal that keeps the store.
"""

from __future__ import annotations

import re

from scripts.architecture_linter.checks.install_deployment_shared import (
    _SRC_PREFIX,
    _facts_for,
    _python_paths,
)
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import violation
from scripts.architecture_linter.models import Violation

GUARD_RETAINED_JOURNAL_PREDICATE = "install-deployment-retained-journal-predicate"
_OWNER = "src/apm_cli/install/retained_journal.py"
_KEPT = re.compile(r"RETAINED_MARKER|[\"']RETAINED[\"']|[\"']retained-")
_TEST = re.compile(r"\b(?:lexists|exists|startswith|is_file|is_dir|status_or_none|present)\(")


def check_retained_journal_predicate(provider: FactsProvider) -> tuple[Violation, ...]:
    """No module but the owner decides by itself whether a store was kept."""
    rule_id = GUARD_RETAINED_JOURNAL_PREDICATE
    findings: list[Violation] = []
    for path in _python_paths(provider, _SRC_PREFIX):
        if path == _OWNER:
            continue
        facts, failures = _facts_for(provider, path, rule_id)
        if failures:
            findings.extend(failures)
            continue
        findings.extend(
            violation(
                rule_id,
                path,
                "tests whether a journal store was kept by itself; ask "
                "install/retained_journal.py::is_retained",
                line=number,
            )
            for number, line in enumerate(facts.lines, start=1)
            if _KEPT.search(line) and _TEST.search(line) and not line.lstrip().startswith("#")
        )
    return tuple(findings)
