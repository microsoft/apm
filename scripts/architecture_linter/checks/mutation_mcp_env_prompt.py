"""MCP environment prompts ask one owner whether a user can answer (#5822).

Guard ``hooks-integrations-mcp-env-prompt-owner``: ``utils/env_prompt.py``
(``env_prompts_allowed``) decides whether an MCP environment-variable prompt
may run. It refuses one with no terminal on stdin, a CI marker or the E2E
flag. Under ``adapters/`` and ``registry/`` no module reads a TTY or a CI
marker itself, only the listed modules prompt, and every function that
prompts (counting its nested helpers) calls the owner or the adapter's
``_should_skip_env_prompts``. A new prompt site, a prompting function that
skips the owner, or a local TTY or CI check is a violation.

The same owner gives executable admission its one stdout verdict
(``stdout_is_interactive``, pinned by ``core/json_envelope.reserved_stdout``
before JSON output redirects stdout): every ``resolve_bin_skip`` call in
``install/deployment_plan.py`` passes ``non_interactive=not
stdout_is_interactive()``, and that module reads no TTY itself, so the
output format never changes what is executable.

It also gives every trust prompt its one verdict (``trust_prompt_allowed``):
``install/trust_question.asks_trust`` and ``security/executables._is_interactive``
each end by returning it, and neither module reads a TTY, a CI marker or
``APM_NON_INTERACTIVE`` itself, so the two trust questions cannot split again.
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
_BIN_ADMISSION = "src/apm_cli/install/deployment_plan.py"
_STDOUT_PIN = ("src/apm_cli/core/json_envelope.py", "with pinned_stdout_terminal():")
# A new prompt site: the direct calls, the utils/interactive.py askers (#6802), or a
# bare import of those askers (#6928 review).
_PROMPT_CALL = re.compile(
    r"\b(Prompt\.ask|click\.prompt|input|interactive\.prompt|interactive\.rich_prompt"
    r"|rich_prompt)\("
    r"|from [.\w]*interactive import .*\b(prompt|rich_prompt)\b"
)
# Each trust prompt module and the function that must return the owner's verdict.
_TRUST_CONSUMERS = {
    "src/apm_cli/install/trust_question.py": "asks_trust",
    "src/apm_cli/security/executables.py": "_is_interactive",
}
_TRUST_VERDICT = "trust_prompt_allowed"
_GATE_CALLS = frozenset({"env_prompts_allowed", "_should_skip_env_prompts"})
# Asked through utils/interactive.py since #6802: interactive.prompt and rich_prompt.
_PROMPT_NAMES = frozenset({"ask", "prompt", "input", "rich_prompt"})
_LOCAL_GATE = re.compile(
    r"\.isatty\(|(getenv|environ\.get)\(\s*[\"'](CI|GITHUB_ACTIONS|TRAVIS|JENKINS_URL|"
    r"BUILDKITE|APM_E2E_TESTS)[\"']|environ\[\s*[\"'](CI|GITHUB_ACTIONS|APM_E2E_TESTS)[\"']"
)


def _check_mcp_env_prompt_owner(provider: FactsProvider) -> tuple[Violation, ...]:
    """The owner decides; listed prompt sites call it; nothing else gates locally."""
    paths = tuple(sorted(path for tree in _TREES for path in _python_paths(provider, under=tree)))
    facts_by_path, failures = _read_required(
        provider, RULE_ID, (_OWNER, _BIN_ADMISSION, _STDOUT_PIN[0], *_TRUST_CONSUMERS, *paths)
    )
    findings: list[Violation] = list(failures)
    if failures:
        return tuple(findings)
    owner = facts_by_path[_OWNER]
    findings.extend(
        _require(
            _has_fixed(facts_by_path[_STDOUT_PIN[0]], _STDOUT_PIN[1]),
            RULE_ID,
            _STDOUT_PIN[0],
            "reserved_stdout must pin the stdout verdict before redirecting stdout",
        )
    )
    findings.extend(_bin_admission_findings(source_text(facts_by_path[_BIN_ADMISSION])))
    for path, function in _TRUST_CONSUMERS.items():
        findings.extend(_trust_consumer_findings(path, function, source_text(facts_by_path[path])))
    for needle in (
        "CI_ENV_MARKERS = (",
        "def env_prompts_allowed(",
        ".isatty()",
        "def stdout_is_interactive(",
        "def pinned_stdout_terminal(",
        f"def {_TRUST_VERDICT}(",
    ):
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


def _asks_owner(value: ast.AST | None) -> bool:
    """``not stdout_is_interactive()``: the owner's verdict, negated."""
    return (
        isinstance(value, ast.UnaryOp)
        and isinstance(value.op, ast.Not)
        and isinstance(value.operand, ast.Call)
        and getattr(value.operand.func, "id", None) == "stdout_is_interactive"
    )


def _bin_admission_findings(text: str) -> list[Violation]:
    """Every bin admission in deployment_plan asks the owner; none reads a TTY."""
    findings = []
    calls = [
        node
        for node in ast.walk(ast.parse(text))
        if isinstance(node, ast.Call)
        and (getattr(node.func, "id", None) or getattr(node.func, "attr", None))
        == "resolve_bin_skip"
    ]
    if not calls:
        findings.append(violation(RULE_ID, _BIN_ADMISSION, "no resolve_bin_skip admission found"))
    for call in calls:
        value = next((k.value for k in call.keywords if k.arg == "non_interactive"), None)
        if not _asks_owner(value):
            findings.append(
                violation(
                    RULE_ID,
                    _BIN_ADMISSION,
                    "bin admission must pass non_interactive=not stdout_is_interactive() "
                    "(utils/env_prompt.py)",
                    line=call.lineno,
                )
            )
    for index, line in enumerate(text.splitlines(), start=1):
        if ".isatty(" in line:
            findings.append(
                violation(
                    RULE_ID,
                    _BIN_ADMISSION,
                    "read the stdout verdict only through utils/env_prompt.py",
                    line=index,
                )
            )
    return findings


def _returns_trust_verdict(function: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """The function's last statement is ``return trust_prompt_allowed()``."""
    last = function.body[-1]
    return (
        isinstance(last, ast.Return)
        and isinstance(last.value, ast.Call)
        and getattr(last.value.func, "id", None) == _TRUST_VERDICT
        and not last.value.args
        and not last.value.keywords
    )


def _trust_consumer_findings(path: str, function_name: str, text: str) -> list[Violation]:
    """A trust prompt module returns the owner's verdict and reads no TTY or CI marker."""
    findings = []
    function = next((f for f in _outer_functions(ast.parse(text)) if f.name == function_name), None)
    if function is None or not _returns_trust_verdict(function):
        findings.append(
            violation(
                RULE_ID,
                path,
                f"{function_name} must return {_TRUST_VERDICT}() (utils/env_prompt.py)",
                line=function.lineno if function is not None else 1,
            )
        )
    for index, line in enumerate(text.splitlines(), start=1):
        if _LOCAL_GATE.search(line) or "APM_NON_INTERACTIVE" in line:
            findings.append(
                violation(
                    RULE_ID,
                    path,
                    "trust prompts read TTYs and CI markers only through "
                    f"{_TRUST_VERDICT} (utils/env_prompt.py)",
                    line=index,
                )
            )
    return findings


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
        description=(
            "MCP environment prompts ask utils/env_prompt.py whether a user can answer; "
            "executable admission takes its stdout verdict and both trust prompts their "
            "trust_prompt_allowed verdict from the same owner."
        ),
        check=_check_mcp_env_prompt_owner,
    ),
)
COLLECTORS: tuple[object, ...] = ()

__all__ = ["COLLECTORS", "RULES"]
