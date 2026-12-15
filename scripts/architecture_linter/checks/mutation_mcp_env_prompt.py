"""MCP environment prompts ask one owner whether a user can answer (#5822).

Guard ``hooks-integrations-mcp-env-prompt-owner``: ``utils/env_prompt.py``
(``env_prompts_allowed``) decides whether an MCP environment-variable prompt
may run. It refuses one with no terminal on stdin, a CI marker or the E2E
flag. Under ``adapters/`` and ``registry/`` no module reads a TTY or a CI
marker itself, only the listed modules prompt, and every function that
prompts (counting its nested helpers) calls the owner or the adapter's
``_should_skip_env_prompts``. A new prompt site, a prompting function that
skips the owner, or a local TTY or CI check is a violation.
"""

from __future__ import annotations

import ast
import re

from scripts.architecture_linter.checks.mutation_write_shared import (
    GROUP,
    _has_fixed,
    _python_paths,
    _read_required,
    _require,
)
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import source_text, violation
from scripts.architecture_linter.models import Rule, Violation

RULE_ID = "mutation_writes.mcp_env_prompt_owner"
GUARD_ID = "hooks-integrations-mcp-env-prompt-owner"

_OWNER = "src/apm_cli/utils/env_prompt.py"
_TREES = ("src/apm_cli/adapters/", "src/apm_cli/registry/")
# Each prompting module and the call that routes it through the owner.
_PROMPT_SITES = {
    "src/apm_cli/registry/operations.py": "if not env_prompts_allowed():",
    "src/apm_cli/adapters/client/base.py": "not env_prompts_allowed(require_stdout_tty=True)",
    "src/apm_cli/adapters/client/copilot.py": "self._should_skip_env_prompts(env_overrides)",
}
_PROMPT_CALL = re.compile(r"\b(Prompt\.ask|click\.prompt|input)\(")
_GATE_CALLS = frozenset({"env_prompts_allowed", "_should_skip_env_prompts"})
_PROMPT_NAMES = frozenset({"ask", "prompt", "input"})
_LOCAL_GATE = re.compile(
    r"\.isatty\(|(getenv|environ\.get)\(\s*[\"'](CI|GITHUB_ACTIONS|TRAVIS|JENKINS_URL|"
    r"BUILDKITE|APM_E2E_TESTS)[\"']|environ\[\s*[\"'](CI|GITHUB_ACTIONS|APM_E2E_TESTS)[\"']"
)


def _check_mcp_env_prompt_owner(provider: FactsProvider) -> tuple[Violation, ...]:
    """The owner decides; listed prompt sites call it; nothing else gates locally."""
    paths = tuple(sorted(path for tree in _TREES for path in _python_paths(provider, under=tree)))
    facts_by_path, failures = _read_required(provider, RULE_ID, (_OWNER, *paths))
    findings: list[Violation] = list(failures)
    if failures:
        return tuple(findings)
    owner = facts_by_path[_OWNER]
    for needle in ("CI_ENV_MARKERS = (", "def env_prompts_allowed(", ".isatty()"):
        findings.extend(
            _require(_has_fixed(owner, needle), RULE_ID, _OWNER, f"owner must hold {needle!r}")
        )
    for path, needle in _PROMPT_SITES.items():
        facts = facts_by_path.get(path)
        findings.extend(
            _require(
                facts is not None and _has_fixed(facts, needle),
                RULE_ID,
                path,
                f"MCP env prompts must route through env_prompts_allowed ({needle!r})",
            )
        )
    for path in paths:
        for index, line in enumerate(facts_by_path[path].lines, start=1):
            if _LOCAL_GATE.search(line):
                findings.append(
                    violation(
                        RULE_ID,
                        path,
                        "read TTYs and CI markers only through utils/env_prompt.py",
                        line=index,
                    )
                )
            if path not in _PROMPT_SITES and _PROMPT_CALL.search(line):
                findings.append(
                    violation(
                        RULE_ID,
                        path,
                        "a new prompt site must be listed and gated by env_prompts_allowed",
                        line=index,
                    )
                )
    for path in _PROMPT_SITES:
        if path in facts_by_path:
            findings.extend(_ungated_prompting_functions(path, source_text(facts_by_path[path])))
    return tuple(findings)


def _call_names(node: ast.AST) -> list[tuple[str, int]]:
    names = []
    for call in ast.walk(node):
        if isinstance(call, ast.Call):
            name = getattr(call.func, "id", None) or getattr(call.func, "attr", None)
            if name:
                names.append((name, call.lineno))
    return names


def _outer_functions(tree: ast.Module) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    """Module-level functions and class methods; nested helpers stay inside them."""
    found: list[ast.FunctionDef | ast.AsyncFunctionDef] = []
    for node in tree.body:
        members = node.body if isinstance(node, ast.ClassDef) else [node]
        found.extend(m for m in members if isinstance(m, ast.FunctionDef | ast.AsyncFunctionDef))
    return found


def _ungated_prompting_functions(path: str, text: str) -> tuple[Violation, ...]:
    """Each function that prompts must itself ask the owner (directly or via the adapter)."""
    findings = []
    for function in _outer_functions(ast.parse(text)):
        calls = _call_names(function)
        prompts = [line for name, line in calls if name in _PROMPT_NAMES]
        if prompts and not any(name in _GATE_CALLS for name, _ in calls):
            findings.append(
                violation(
                    RULE_ID,
                    path,
                    f"{function.name} prompts without asking env_prompts_allowed",
                    line=prompts[0],
                )
            )
    return tuple(findings)


RULES = (
    Rule(
        id=RULE_ID,
        group=GROUP,
        guard_ids=(GUARD_ID,),
        description="MCP environment prompts ask utils/env_prompt.py whether a user can answer.",
        check=_check_mcp_env_prompt_owner,
    ),
)
COLLECTORS: tuple[object, ...] = ()

__all__ = ["COLLECTORS", "RULES"]
