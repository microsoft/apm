"""SIGTERM termination request: one recorder, consulted at install's safe points (#6457).

``core/termination.py`` (owner ``process-interrupt-signals``) records that a
SIGTERM asked the process to stop. Only ``cli.py``'s SIGTERM handler requests
it; Python can drop the handler's ``KeyboardInterrupt`` inside a finalizer, so
every install safe point before anything durable must call
``raise_if_terminated``: the phase boundary (``install/pipeline.py``), the
lockfile commit point before the journals are marked and again before
publication (``deps/lockfile_write_authority.py``), the transaction commit
before it settles a journal no lockfile commit settled (``--frozen``,
``install/transaction.py``) and the fast apply before its journal settles
(``install/diff_apply.py``). Each point costs one bool read.
"""

from __future__ import annotations

from collections.abc import Iterable

from scripts.architecture_linter.checks.registry_shared import (
    _SRC,
    GROUP,
    _count_regex_lines,
    _python_paths,
    _read_required,
)
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import (
    EXEMPT_MARKER,
    line_pattern_violations,
    violation,
)
from scripts.architecture_linter.models import Rule, Violation

RULE_TERMINATION_REQUEST = "registry_delegation.sigterm_termination_request"
GUARD_TERMINATION_REQUEST = "registry-delegation-sigterm-termination-request"
_CLI_ENTRY = "src/apm_cli/cli.py"
_OWNER = "src/apm_cli/core/termination.py"
# Each safe point and how many raise_if_terminated() calls it must hold.
_SAFE_POINTS = {
    "src/apm_cli/deps/lockfile_write_authority.py": 3,
    "src/apm_cli/install/diff_apply.py": 1,
    "src/apm_cli/install/pipeline.py": 1,
    "src/apm_cli/install/transaction.py": 1,
}


def _check_termination_request(provider: FactsProvider) -> Iterable[Violation]:
    rule_id = RULE_TERMINATION_REQUEST
    facts_by_path, failures = _read_required(provider, rule_id, (_CLI_ENTRY, *_SAFE_POINTS))
    if failures:
        return failures
    findings: list[Violation] = []
    if _count_regex_lines(facts_by_path[_CLI_ENTRY], r"^\s+request_termination\(\)") != 1:
        findings.append(
            violation(rule_id, _CLI_ENTRY, "the SIGTERM handler must call request_termination")
        )
    findings.extend(
        violation(rule_id, path, f"must call raise_if_terminated at its {need} safe point(s)")
        for path, need in _SAFE_POINTS.items()
        if _count_regex_lines(facts_by_path[path], r"^\s+raise_if_terminated\(\)") < need
    )
    findings.extend(
        line_pattern_violations(
            provider,
            rule_id=rule_id,
            paths=tuple(
                p for p in _python_paths(provider, under=_SRC) if p not in (_CLI_ENTRY, _OWNER)
            ),
            pattern=r"\brequest_termination\(",
            message="only cli.py's SIGTERM handler may request termination",
            exempt_marker=EXEMPT_MARKER,
        )
    )
    return tuple(findings)


RULES = (
    Rule(
        id=RULE_TERMINATION_REQUEST,
        group=GROUP,
        guard_ids=(GUARD_TERMINATION_REQUEST,),
        description=(
            "Only cli.py's SIGTERM handler requests termination; every install safe "
            "point before a durable commit raises it again."
        ),
        check=_check_termination_request,
    ),
)

COLLECTORS: tuple[object, ...] = ()

__all__ = ["COLLECTORS", "RULES"]
