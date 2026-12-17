"""Closed-world guard: one judge for a personal skill a team harness cross-reads (#5955 D1).

``install/overlay_cross_read.py`` owns guarded sharing: ``team_readers`` maps each
folder to the team harnesses that read it through the reader catalog, and
``cross_read_denial`` asks the policy owner whether org policy refuses a personal
skill for those readers. The shared-root veto (``install/overlay_shared_root.py``)
takes its default judge from there. So:

* no other ``src/apm_cli`` module defines ``cross_read_denial`` or ``team_readers``;
* the owner still judges each reader through the policy owner's compilation-target
  and dependency checks, so gutting the judge is caught;
* the veto still defaults to that judge.
"""

from __future__ import annotations

from scripts.architecture_linter.checks.install_deployment_shared import (
    _facts_for,
    _present,
    _python_paths,
    _summary,
)
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import violation
from scripts.architecture_linter.models import Violation

GUARD_OVERLAY_CROSS_READ = "install-deployment-overlay-cross-read-judge"

_OWNER = "src/apm_cli/install/overlay_cross_read.py"
_VETO = "src/apm_cli/install/overlay_shared_root.py"
_OWNED = frozenset({"cross_read_denial", "team_readers"})
_OWNER_NEEDLES = (
    "def cross_read_denial(",
    "def team_readers(",
    "EffectiveTargetDecision(reader,",
    "_check_compilation_target(",
    "_check_dependency_allowlist([dependency]",
    "_check_dependency_denylist([dependency]",
)
_VETO_NEEDLE = "judge or cross_read_denial"


def check_overlay_cross_read_judge(provider: FactsProvider) -> tuple[Violation, ...]:
    findings: list[Violation] = []
    for path in _python_paths(provider, "src/apm_cli/"):
        if path == _OWNER:
            continue
        for definition in getattr(provider.file_facts(path), "definitions", ()):
            if definition.name in _OWNED and definition.kind != "class":
                findings.append(
                    violation(
                        GUARD_OVERLAY_CROSS_READ,
                        path,
                        f"{definition.name} is the guarded-sharing judge's; only {_OWNER} "
                        "decides which team harness reads a personal folder and whether "
                        "policy refuses it",
                        line=definition.line,
                    )
                )
    facts, failures = _facts_for(provider, _OWNER, GUARD_OVERLAY_CROSS_READ)
    findings.extend(failures)
    if not failures:
        findings.extend(
            _summary(
                GUARD_OVERLAY_CROSS_READ,
                _OWNER,
                f"the judge must contain {needle!r}: each reading team harness is judged "
                "by the policy owner's compilation-target and dependency checks",
            )
            for needle in _OWNER_NEEDLES
            if not _present(facts, needle)
        )
    veto, failures = _facts_for(provider, _VETO, GUARD_OVERLAY_CROSS_READ)
    findings.extend(failures)
    if not failures and not _present(veto, _VETO_NEEDLE):
        findings.append(
            _summary(
                GUARD_OVERLAY_CROSS_READ,
                _VETO,
                f"the shared-root veto must default to {_OWNER}'s cross_read_denial",
            )
        )
    return tuple(findings)
