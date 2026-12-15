"""An MCP registry field's required marker has one reader (#6634).

Guard ``hooks-integrations-mcp-required-marker``: ``mcp_required_marker.py``
decides whether an MCP registry field (an environment variable, a package or
runtime argument, or an argument variable) is required, reading every registry
spelling in one precedence: ``isRequired``, then ``is_required``, then
``required``. Every module that decides it calls the owner, install names a
disagreement once per server, and no other module under ``src/apm_cli`` reads a
required marker itself.
"""

from __future__ import annotations

import re

from scripts.architecture_linter.checks.mutation_write_shared import (
    GROUP,
    _has_fixed,
    _python_paths,
    _read_required,
    _require,
)
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import violation
from scripts.architecture_linter.models import Rule, Violation

RULE_ID = "mutation_writes.mcp_required_marker"
GUARD_ID = "hooks-integrations-mcp-required-marker"

_OWNER = "src/apm_cli/mcp_required_marker.py"
_OWNER_NEEDLES = (
    'REQUIRED_SPELLINGS = ("isRequired", "is_required", "required")',
    "def registry_required_marker(",
    "def registry_field_is_required(",
    "def required_marker_conflicts(",
)
# Each module that decides a registry field's required marker, and its call.
_DECIDERS = {
    "src/apm_cli/adapters/client/base.py": "registry_required_marker(entry)",
    "src/apm_cli/adapters/client/copilot.py": "registry_field_is_required(env_var)",
    "src/apm_cli/adapters/client/vscode.py": "registry_field_is_required(arg)",
    "src/apm_cli/adapters/client/gemini.py": "registry_required_marker(entry)",
    "src/apm_cli/adapters/client/_mcp_runtime_args.py": "registry_field_is_required(arg)",
    "src/apm_cli/mcp_env_reference.py": "registry_required_marker(argument)",
    "src/apm_cli/registry/operations.py": "registry_field_is_required(env_var)",
    "src/apm_cli/integration/mcp_integrator_install.py": "required_marker_conflicts(",
}
# Whitespace (line breaks included) may separate any token, so a read split across
# lines is caught as one read.
_LOCAL_READ = re.compile(
    r"\.(?:get|pop|setdefault)\(\s*[\"'](?:required|is_required|isRequired)[\"']"
    r"|\[\s*[\"'](?:required|is_required|isRequired)[\"']\s*\]"
    r"|[\"'](?:required|is_required|isRequired)[\"']\s+(?:not\s+)?in\b"
)


def _check_mcp_required_marker(provider: FactsProvider) -> tuple[Violation, ...]:
    """The owner reads every spelling; deciders call it; nothing reads it locally."""
    paths = tuple(
        path for path in sorted(_python_paths(provider, under="src/apm_cli/")) if path != _OWNER
    )
    facts_by_path, failures = _read_required(provider, RULE_ID, (_OWNER, *_DECIDERS, *paths))
    findings: list[Violation] = list(failures)
    if failures:
        return tuple(findings)
    owner = facts_by_path[_OWNER]
    for needle in _OWNER_NEEDLES:
        findings.extend(
            _require(_has_fixed(owner, needle), RULE_ID, _OWNER, f"owner must hold {needle!r}")
        )
    for path, needle in _DECIDERS.items():
        findings.extend(
            _require(
                _has_fixed(facts_by_path[path], needle),
                RULE_ID,
                path,
                f"decide a registry required marker through mcp_required_marker ({needle!r})",
            )
        )
    for path in paths:
        text = "\n".join(facts_by_path[path].lines)
        for match in _LOCAL_READ.finditer(text):
            findings.append(
                violation(
                    RULE_ID,
                    path,
                    "read a registry required marker only through mcp_required_marker",
                    line=text.count("\n", 0, match.start()) + 1,
                )
            )
    return tuple(findings)


RULES = (
    Rule(
        id=RULE_ID,
        group=GROUP,
        guard_ids=(GUARD_ID,),
        description="An MCP registry field's required marker has one reader and one precedence.",
        check=_check_mcp_required_marker,
    ),
)

COLLECTORS: tuple[object, ...] = ()

__all__ = ["COLLECTORS", "RULES"]
