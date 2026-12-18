"""Interactive questions have one owner (#6802).

``utils/interactive.py`` (owner ``console-construction``) asks every question
APM puts to a user in a terminal: ``confirm`` / ``prompt`` (Click) and
``rich_confirm`` / ``rich_prompt`` (Rich), each under ``question_visible()``,
which pauses any live progress display so the question stays on screen. The
world is closed: no other code under ``src/apm_cli`` calls ``click.confirm``,
``click.prompt``, ``Confirm.ask``, ``Prompt.ask``, ``input`` or
``getpass.getpass`` itself.
"""

from __future__ import annotations

from collections.abc import Iterable

from scripts.architecture_linter.checks.registry_shared import GROUP, _python_paths
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import checked_facts, violation
from scripts.architecture_linter.models import Rule, Violation

RULE_INTERACTIVE_QUESTIONS = "registry_delegation.interactive_questions"
GUARD_INTERACTIVE_QUESTIONS = "registry-delegation-interactive-questions"
_OWNER = "src/apm_cli/utils/interactive.py"
_ASKERS = ("confirm", "prompt", "rich_confirm", "rich_prompt")
_OWNER_DECISION = "with question_visible():"
# A question asked anywhere else runs under a live display that keeps painting.
_DIRECT_QUESTIONS = frozenset(
    {
        "click.confirm",
        "click.prompt",
        "Confirm.ask",
        "Prompt.ask",
        "input",
        "getpass",
        "getpass.getpass",
    }
)


def _owner_findings(provider: FactsProvider, rule_id: str) -> list[Violation]:
    facts, failures = checked_facts(provider, _OWNER, rule_id, require_python=True)
    if failures or facts is None:
        return list(failures)
    findings: list[Violation] = []
    for name in _ASKERS:
        definitions = [
            item
            for item in facts.definitions
            if item.name == name and item.kind == "function" and item.scope == "<module>"
        ]
        if len(definitions) != 1:
            findings.append(violation(rule_id, _OWNER, f"{name} must have one definition"))
            continue
        body = facts.lines[definitions[0].line - 1 : definitions[0].end_line]
        if not any(_OWNER_DECISION in line for line in body):
            findings.append(
                violation(
                    rule_id,
                    _OWNER,
                    f"{name} must ask under question_visible() so live displays pause",
                    line=definitions[0].line,
                )
            )
    return findings


def _caller_findings(provider: FactsProvider, rule_id: str) -> list[Violation]:
    findings: list[Violation] = []
    for path in _python_paths(provider, under="src/apm_cli/"):
        if path == _OWNER:
            continue
        facts, failures = checked_facts(provider, path, rule_id, require_python=True)
        if failures or facts is None:
            findings.extend(failures)
            continue
        findings.extend(
            violation(
                rule_id,
                path,
                f"{call.scope} asks with {call.qualname}; ask through "
                "apm_cli.utils.interactive so a live progress display pauses",
                line=call.line,
                column=call.column + 1,
            )
            for call in facts.calls
            if call.qualname in _DIRECT_QUESTIONS
        )
    return findings


def check_interactive_questions(provider: FactsProvider) -> Iterable[Violation]:
    """Every interactive question goes through ``utils/interactive.py``."""
    rule_id = RULE_INTERACTIVE_QUESTIONS
    return tuple(_owner_findings(provider, rule_id) + _caller_findings(provider, rule_id))


RULES: tuple[Rule, ...] = (
    Rule(
        id=RULE_INTERACTIVE_QUESTIONS,
        group=GROUP,
        guard_ids=(GUARD_INTERACTIVE_QUESTIONS,),
        description="Interactive questions go through utils/interactive.py, which pauses live displays.",
        check=check_interactive_questions,
    ),
)
