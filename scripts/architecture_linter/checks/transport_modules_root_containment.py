"""A project's ``apm_modules`` link is judged by one owner, compile included (#7508).

Install reads and writes a linked ``apm_modules`` through the link; compile
accepts the same store through ``utils/path_security.ensure_modules_root_within``,
which keeps the plain containment check first and, only on a miss, accepts the
project's own top-level ``apm_modules`` entry when ``user_owned_link`` holds.
Every link below it is still judged by the existing rules.

* The owner defines ``ensure_modules_root_within`` and decides through
  ``user_owned_link`` for the top-level entry only.
* The compile sites that check the modules root (primitive discovery and the
  CLAUDE.md dependency walk) route through it.
* Closed world over ``src/apm_cli``: no module checks the modules root against
  its project with a bare ``ensure_path_within`` (a second, stricter rule).
"""

from __future__ import annotations

import re

from scripts.architecture_linter.checks.lexical_shared import python_paths
from scripts.architecture_linter.checks.transport_platform_shared import GROUP
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import checked_facts, source_text, violation
from scripts.architecture_linter.models import Rule, Violation

_RULE_ID = "transport-platform-modules-root-containment"
_OWNER = "src/apm_cli/utils/path_security.py"
_OWNER_CONTRACT: tuple[str, ...] = (
    "def ensure_modules_root_within(modules_root: Path, base_dir: Path) -> Path:",
    'text == os.path.join(os.path.abspath(base_dir), "apm_modules")',
    "and user_owned_link(Path(text))",
)
_CONSUMERS: tuple[str, ...] = (
    "src/apm_cli/primitives/discovery.py",
    "src/apm_cli/compilation/claude_formatter.py",
)
_ROUTED = "ensure_modules_root_within(modules_root, installed_root)"
_BYPASS = re.compile(r"^(?!\s*#).*\bensure_path_within\(\s*modules_root\s*,\s*installed_root\b")


def _required(provider: FactsProvider, path: str, needles: tuple[str, ...], message: str):
    facts, failures = checked_facts(provider, path, _RULE_ID, require_python=True)
    if failures:
        return list(failures)
    text = source_text(facts)
    return [
        violation(_RULE_ID, path, f"{message}; missing: {n!r}") for n in needles if n not in text
    ]


def _check_modules_root_containment(provider: FactsProvider) -> tuple[Violation, ...]:
    findings = _required(
        provider,
        _OWNER,
        _OWNER_CONTRACT,
        "path_security must own the linked apm_modules decision through user_owned_link",
    )
    for path in _CONSUMERS:
        findings.extend(
            _required(
                provider,
                path,
                (_ROUTED,),
                "compile must judge the modules root through ensure_modules_root_within",
            )
        )
    for path in python_paths(provider, under="src/apm_cli/"):
        facts, failures = checked_facts(provider, path, _RULE_ID, require_python=True)
        findings.extend(failures)
        if failures:
            continue
        for number, line in enumerate(source_text(facts).splitlines(), start=1):
            if _BYPASS.search(line):
                findings.append(
                    violation(
                        _RULE_ID,
                        path,
                        "the modules root is checked with a bare ensure_path_within; "
                        "route it through path_security.ensure_modules_root_within",
                        line=number,
                    )
                )
    return tuple(findings)


RULES: tuple[Rule, ...] = (
    Rule(
        id=_RULE_ID,
        group=GROUP,
        guard_ids=(_RULE_ID,),
        description=(
            "A linked project apm_modules is judged by path_security."
            "ensure_modules_root_within (user_owned_link) at every compile site (#7508)."
        ),
        check=_check_modules_root_containment,
    ),
)

COLLECTORS: tuple[object, ...] = ()

__all__ = ["COLLECTORS", "RULES"]
