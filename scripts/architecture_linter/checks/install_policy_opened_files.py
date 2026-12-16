"""The policy files the loader opened have one owner (#6475).

* ``policy/opened_files.py`` alone defines the opened-file set and its
  recorder (``note_opened``, ``opened_policy_files``).
* ``policy/discovery.py`` notes every local policy file ``_load_from_file``
  reads and records the files discovery and the chain walk open into the
  composed cache entry.
* ``install/verdict_record.py`` keys the replay record through the owner's
  ``content_identity``; no other module calls ``note_opened``.
"""

from __future__ import annotations

import ast

from scripts.architecture_linter.checks.install_deployment_shared import (
    _facts_for,
    _present,
    _python_paths,
    _summary,
)
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import violation
from scripts.architecture_linter.models import Violation

GUARD_POLICY_OPENED_FILES = "install-deployment-policy-opened-files"

_OWNER = "src/apm_cli/policy/opened_files.py"
_REQUIRED = {
    "src/apm_cli/policy/discovery.py": (
        "_opened_files.note_opened(path)",
        "with _opened_files.recording() as opened:",
        "discovery_opened=opened,",
        "**_opened_files.identities([*(discovery_opened or ()), *opened]),",
    ),
    "src/apm_cli/install/verdict_record.py": (
        "from apm_cli.policy.opened_files import content_identity",
        'digest.put(f"policy-file:{path}", content_identity(path).encode())',
    ),
}
_RECORDER_NAMES = frozenset({"note_opened", "opened_policy_files"})
_CALLERS = frozenset({_OWNER, "src/apm_cli/policy/discovery.py"})


def check_policy_opened_files(provider: FactsProvider) -> tuple[Violation, ...]:
    """Only policy/opened_files.py records the policy files the loader opened."""
    rule = GUARD_POLICY_OPENED_FILES
    findings: list[Violation] = []
    for path, needles in _REQUIRED.items():
        facts, failures = _facts_for(provider, path, rule)
        if failures:
            findings.extend(failures)
            continue
        findings.extend(
            _summary(rule, path, f"The opened policy-file set lost: {needle}")
            for needle in needles
            if not _present(facts, needle)
        )
    for path in _python_paths(provider, "src/apm_cli/"):
        if path == _OWNER:
            continue
        facts, failed = _facts_for(provider, path, rule)
        if failed or facts.tree_index is None:
            findings.extend(failed)
            continue
        for node in facts.tree_index.nodes:
            if isinstance(node, ast.FunctionDef) and node.name in _RECORDER_NAMES:
                findings.append(
                    violation(
                        rule, path, f"{node.name} is defined outside {_OWNER}", line=node.lineno
                    )
                )
            called = isinstance(node, ast.Call) and (
                getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            )
            if called == "note_opened" and path not in _CALLERS:
                findings.append(
                    violation(
                        rule,
                        path,
                        "note_opened is called outside the policy loader",
                        line=node.lineno,
                    )
                )
    return tuple(findings)
