"""Guard the team install transcript's one renderer (S7, #5955, #6637).

The install transcript's fixed lines -- ``N packages from apm.lock.yaml
(lockfile unchanged)``, ``Up to date: ...`` and ``Done in Xs`` -- are printed
by ``InstallLogger`` and ``up_to_date_line`` in ``core/command_logger.py``
only. ``install/local_repass_record.py`` reads the converged line back to
re-time a recorded run, so it may name it. Any other module that spells one
of them is a second renderer.
"""

from __future__ import annotations

import re

from scripts.architecture_linter.checks.install_deployment_shared import (
    _facts_for,
    _line_findings,
    _python_paths,
)
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.models import Violation

GUARD_TEAM_TRANSCRIPT = "install-deployment-team-transcript"
_OWNER = "src/apm_cli/core/command_logger.py"
_READERS = frozenset({_OWNER, "src/apm_cli/install/local_repass_record.py"})
_MESSAGE = "The install transcript's lines are rendered only by core/command_logger.py"
# A string literal (or f-string) that opens one of the transcript's fixed lines.
_LITERAL = re.compile(r"""["'](?:Up to date\b|Done in \{)|lockfile unchanged\)""")


def check_team_transcript(provider: FactsProvider) -> tuple[Violation, ...]:
    """No module but the owner (and the replay reader) spells a transcript line."""
    findings: list[Violation] = []
    for path in _python_paths(provider, "src/apm_cli/"):
        if path in _READERS:
            continue
        facts, failures = _facts_for(provider, path, GUARD_TEAM_TRANSCRIPT)
        findings.extend(failures)
        if not failures:
            findings.extend(
                _line_findings(
                    facts, path, GUARD_TEAM_TRANSCRIPT, _LITERAL, _MESSAGE, respect_exempt=False
                )
            )
    return tuple(findings)
