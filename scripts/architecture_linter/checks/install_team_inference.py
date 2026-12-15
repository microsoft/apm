"""Guard: the inferred team harness set has one owner, and it stays pure (#5955).

``core/team_inference.py`` decides which harnesses are TEAM on a shared project
that declares no ``targets:``: the committed lock's harness rows plus the
harnesses whose root marker git tracks. The guard keeps that decision single
and side-effect free:

* the owner takes its markers from ``SIGNAL_WHITELIST``, its non-harness rows
  from ``_NON_HARNESS_LEDGER_TARGETS`` and alias folding from
  ``canonical_target_token``, never from a re-spelled copy;
* the owner does no I/O, so an untracked folder or a home directory can never
  reach the team set;
* no other product module builds an ``InferredTeam``.
"""

from __future__ import annotations

import re

from scripts.architecture_linter.checks.install_deployment_shared import _facts_for, _python_paths
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import violation
from scripts.architecture_linter.models import Violation

GUARD_TEAM_INFERENCE = "install-deployment-team-inference"
_OWNER = "src/apm_cli/core/team_inference.py"
_REQUIRED = (
    ("def infer_team_set(", "define infer_team_set"),
    ("SIGNAL_WHITELIST", "take harness root markers from SIGNAL_WHITELIST"),
    ("_NON_HARNESS_LEDGER_TARGETS", "take non-harness lock rows from _NON_HARNESS_LEDGER_TARGETS"),
    ("canonical_target_token(", "fold recorded aliases through canonical_target_token"),
)
_IO = re.compile(
    r"\b(subprocess|os\.environ|Path\.home|expanduser)\b"
    r"|\bopen\(|\.(read_text|read_bytes|is_dir|is_file|exists|iterdir|glob)\("
)
_CONSTRUCTOR = re.compile(r"\bInferredTeam\(")


def check_team_inference(provider: FactsProvider) -> tuple[Violation, ...]:
    """One pure owner infers the team set; no module builds a second one."""
    rule_id = GUARD_TEAM_INFERENCE
    facts, failures = _facts_for(provider, _OWNER, rule_id)
    if failures:
        return tuple(failures)
    lines = tuple(getattr(facts, "lines", ()))
    findings = [
        violation(rule_id, _OWNER, f"the team inference owner must {purpose}")
        for needle, purpose in _REQUIRED
        if not any(needle in line for line in lines)
    ]
    findings.extend(
        violation(rule_id, _OWNER, "the team inference owner must stay pure (no I/O)", line=index)
        for index, line in enumerate(lines, start=1)
        if _IO.search(line)
    )
    for path in _python_paths(provider, "src/apm_cli/"):
        if path == _OWNER:
            continue
        other, other_failures = _facts_for(provider, path, rule_id)
        if other_failures:
            findings.extend(other_failures)
            continue
        findings.extend(
            violation(
                rule_id,
                path,
                "build the team set only through core/team_inference.infer_team_set",
                line=index,
            )
            for index, line in enumerate(getattr(other, "lines", ()), start=1)
            if _CONSTRUCTOR.search(line)
        )
    return tuple(findings)
