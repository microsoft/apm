"""Intentional stdout: one writer, one caller (#6775).

``utils/console.py`` (owner ``console-construction``) owns
``emit_intentional_stdout``, the single writer of output a command prints on
purpose for a caller to consume. It writes to the current fd 1 with
``os.write``, never through a stream holding a console handle from earlier,
so ``apm auth --export``'s line survives the fd 1 re-pointing on a native
Windows console. The world is closed: its only caller is the ``--export``
path, and ``commands/auth.py`` neither writes fd 1 itself nor echoes the line.
"""

from __future__ import annotations

from collections.abc import Iterable

from scripts.architecture_linter.checks.registry_shared import GROUP, _python_paths
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import checked_facts, violation
from scripts.architecture_linter.models import Rule, Violation

RULE_INTENTIONAL_STDOUT = "registry_delegation.intentional_stdout"
GUARD_INTENTIONAL_STDOUT = "registry-delegation-intentional-stdout"
_CONSOLE = "src/apm_cli/utils/console.py"
_AUTH = "src/apm_cli/commands/auth.py"
_WRITER = "emit_intentional_stdout"
_CALLERS = frozenset({(_AUTH, "_run_auth_for_export")})
_OWNER_DECISION = "data = data[os.write(1, data) :]"


def _owner_findings(provider: FactsProvider, rule_id: str) -> list[Violation]:
    facts, failures = checked_facts(provider, _CONSOLE, rule_id, require_python=True)
    if failures or facts is None:
        return list(failures)
    findings: list[Violation] = []
    definitions = [
        item
        for item in facts.definitions
        if item.name == _WRITER and item.kind == "function" and item.scope == "<module>"
    ]
    if len(definitions) != 1:
        findings.append(
            violation(rule_id, _CONSOLE, f"{_WRITER} must have one module-level definition")
        )
    elif not any(
        _OWNER_DECISION in line
        for line in facts.lines[definitions[0].line - 1 : definitions[0].end_line]
    ):
        findings.append(
            violation(
                rule_id,
                _CONSOLE,
                f"{_WRITER} must write to the current fd 1 with os.write",
                line=definitions[0].line,
            )
        )
    return findings


def _caller_findings(provider: FactsProvider, rule_id: str) -> list[Violation]:
    findings: list[Violation] = []
    seen: set[tuple[str, str]] = set()
    for path in _python_paths(provider, under="src/apm_cli/"):
        facts, failures = checked_facts(provider, path, rule_id, require_python=True)
        if failures or facts is None:
            if path != _CONSOLE:  # the owner check already reports an unreadable owner
                findings.extend(failures)
            continue
        for call in facts.calls:
            if call.qualname.rsplit(".", 1)[-1] != _WRITER:
                continue
            key = (path, call.scope)
            if key not in _CALLERS:
                findings.append(
                    violation(
                        rule_id,
                        path,
                        f"{call.scope} calls {_WRITER}; only the apm auth --export path may",
                        line=call.line,
                        column=call.column + 1,
                    )
                )
            elif key in seen:
                findings.append(
                    violation(
                        rule_id,
                        path,
                        f"{call.scope} must call {_WRITER} once",
                        line=call.line,
                    )
                )
            seen.add(key)
        if path == _AUTH:
            findings.extend(
                violation(
                    rule_id,
                    path,
                    f"{call.scope} writes stdout with {call.qualname}; the export line "
                    f"goes through {_WRITER} only",
                    line=call.line,
                    column=call.column + 1,
                )
                for call in facts.calls
                if call.qualname == "os.write"
                or (call.scope == "_run_auth_for_export" and call.qualname == "click.echo")
            )
    findings.extend(
        violation(rule_id, path, f"{function} must write its output through {_WRITER}")
        for path, function in sorted(_CALLERS - seen)
    )
    return findings


def check_intentional_stdout(provider: FactsProvider) -> Iterable[Violation]:
    """``emit_intentional_stdout`` writes fd 1 and has exactly the ``--export`` caller."""
    rule_id = RULE_INTENTIONAL_STDOUT
    return tuple(_owner_findings(provider, rule_id) + _caller_findings(provider, rule_id))


RULES: tuple[Rule, ...] = (
    Rule(
        id=RULE_INTENTIONAL_STDOUT,
        group=GROUP,
        guard_ids=(GUARD_INTENTIONAL_STDOUT,),
        description="Intentional stdout is written to fd 1 by one writer for one caller.",
        check=check_intentional_stdout,
    ),
)
