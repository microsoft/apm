"""Closed-world guard: Python bytecode caches leave skill folders through one owner (#5829).

``integration/skill_bytecode.py`` decides which files are interpreter caches
(``security.gate.is_python_bytecode_cache_path``) and removes them. Install and
update call it for every skill folder they write or refresh
(``SkillIntegrator._copy_skill_bundle`` through ``prune_deployed_skill_caches``), and uninstall calls it before it
removes a skill folder (``cleanup._remove_emptied_tree``). No other function in
scope may both match bytecode caches and delete files.
"""

from __future__ import annotations

from collections import defaultdict

from scripts.architecture_linter.checks.install_deployment_shared import (
    _facts_for,
    _python_paths,
)
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import violation
from scripts.architecture_linter.models import Violation

GUARD_SKILL_BYTECODE_CACHE = "install-deployment-skill-bytecode-cache"
_OWNER = "src/apm_cli/integration/skill_bytecode.py"
_OWNER_FUNCTION = "prune_python_bytecode_caches"
# (path, function, owner entry point it must call)
_CALLERS = (
    (
        "src/apm_cli/integration/skill_integrator.py",
        "_copy_skill_bundle",
        "prune_deployed_skill_caches",
    ),
    ("src/apm_cli/integration/cleanup.py", "_remove_emptied_tree", _OWNER_FUNCTION),
)
_SCOPES = ("src/apm_cli/integration/", "src/apm_cli/install/", "src/apm_cli/commands/uninstall/")
# Removes a whole verified skill folder (caches included), not caches alone.
_WHOLE_FOLDER_REMOVALS = frozenset(
    {("src/apm_cli/integration/cleanup.py", "_safe_remove_skill_directory")}
)
_PREDICATE = "is_python_bytecode_cache_path"
_DELETES = frozenset({"unlink", "remove", "rmtree"})


def check_skill_bytecode_cache(provider: FactsProvider) -> tuple[Violation, ...]:
    """Keep bytecode-cache deletion in its owner, called by install and uninstall."""
    rule_id = GUARD_SKILL_BYTECODE_CACHE
    findings: list[Violation] = []
    facts, failures = _facts_for(provider, _OWNER, rule_id)
    findings.extend(failures)
    if not failures and not any(item.name == _OWNER_FUNCTION for item in facts.definitions):
        findings.append(violation(rule_id, _OWNER, f"the owner must define {_OWNER_FUNCTION}"))
    for path, function, entry_point in _CALLERS:
        facts, failures = _facts_for(provider, path, rule_id)
        findings.extend(failures)
        if not failures and not any(
            call.scope == function and call.qualname.endswith(entry_point) for call in facts.calls
        ):
            findings.append(violation(rule_id, path, f"{function} must call {entry_point}"))
    for scope in _SCOPES:
        for path in _python_paths(provider, scope):
            if path == _OWNER:
                continue
            facts, failures = _facts_for(provider, path, rule_id)
            findings.extend(failures)
            if failures:
                continue
            calls: dict[str, set[str]] = defaultdict(set)
            for call in facts.calls:
                calls[call.scope].add(call.qualname.rsplit(".", 1)[-1])
            findings.extend(
                violation(
                    rule_id,
                    path,
                    f"{function or '<module>'} deletes Python bytecode caches outside {_OWNER}",
                )
                for function, names in sorted(calls.items())
                if _PREDICATE in names
                and names & _DELETES
                and (path, function) not in _WHOLE_FOLDER_REMOVALS
            )
    return tuple(findings)
