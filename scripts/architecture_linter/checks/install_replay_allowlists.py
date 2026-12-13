"""Guard the replay allowlists of the local re-pass record (#5838 L3, AUD Q1 and C2).

``install/static_notices.py`` holds the closed lists of what a replayed no-op may
contain: the static notices it may repeat (``ALLOWED``) and the one socket a
recording run may open (``LOOPBACK_PROBES``). The guard is closed-world:

- ``ALLOWED`` names exactly :data:`ALLOWED_NOTICES` and ``LOOPBACK_PROBES`` holds
  exactly :data:`ALLOWED_PROBES`; growing either needs this guard, its purity
  cell and its mutation cell to change with it;
- only :data:`NOTE_CALLERS` call ``static_notices.note``;
- no other module under ``src/apm_cli`` restates a probe address/port pair.
"""

from __future__ import annotations

import ast

from scripts.architecture_linter.checks.contracts_test_shared import _summary
from scripts.architecture_linter.checks.install_deployment_shared import (
    _SRC_PREFIX,
    _python_paths,
)
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.models import Violation

GUARD_REPLAY_ALLOWLISTS = "install-deployment-replay-allowlists"
OWNER = "src/apm_cli/install/static_notices.py"
ALLOWED_NOTICES = frozenset({"unsupported_user_scope"})
ALLOWED_PROBES = frozenset({("::1", 0)})
NOTE_CALLERS = frozenset({"src/apm_cli/install/phases/targets.py"})


def _assigned(root: ast.AST, name: str) -> ast.AST | None:
    for node in ast.walk(root):
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", None) == name:
            return node.value
        if isinstance(node, ast.Assign) and any(
            getattr(target, "id", None) == name for target in node.targets
        ):
            return node.value
    return None


def _dict_keys(node: ast.AST | None) -> frozenset | None:
    if not isinstance(node, ast.Dict) or not all(
        isinstance(key, ast.Constant) for key in node.keys
    ):
        return None
    return frozenset(key.value for key in node.keys)


def _probe_set(node: ast.AST | None) -> frozenset | None:
    """The literal tuples of ``frozenset({...})``; None for any other shape."""
    if not (
        isinstance(node, ast.Call)
        and getattr(node.func, "id", None) == "frozenset"
        and len(node.args) == 1
        and isinstance(node.args[0], ast.Set)
    ):
        return None
    try:
        return frozenset(ast.literal_eval(item) for item in node.args[0].elts)
    except ValueError:
        return None


def _owner_findings(provider: FactsProvider) -> list[Violation]:
    index = provider.tree_index(OWNER)
    if index is None or index.root is None:
        return [_summary(GUARD_REPLAY_ALLOWLISTS, OWNER, "the replay allowlist owner is missing")]
    findings = []
    if _dict_keys(_assigned(index.root, "ALLOWED")) != ALLOWED_NOTICES:
        findings.append(
            _summary(
                GUARD_REPLAY_ALLOWLISTS,
                OWNER,
                f"ALLOWED must name exactly {sorted(ALLOWED_NOTICES)} (closed list)",
            )
        )
    if _probe_set(_assigned(index.root, "LOOPBACK_PROBES")) != ALLOWED_PROBES:
        findings.append(
            _summary(
                GUARD_REPLAY_ALLOWLISTS,
                OWNER,
                f"LOOPBACK_PROBES must hold exactly {sorted(ALLOWED_PROBES)} (closed list)",
            )
        )
    return findings


def _calls_note(node: ast.AST) -> bool:
    return any(
        isinstance(item, ast.Call)
        and isinstance(item.func, ast.Attribute)
        and item.func.attr == "note"
        and getattr(item.func.value, "id", None) == "static_notices"
        for item in ast.walk(node)
    )


def _restates_probe(node: ast.AST) -> bool:
    """A ``("::1", 0)``-shaped literal: an address/port pair of an allowlisted probe."""
    for item in ast.walk(node):
        if isinstance(item, ast.Tuple) and len(item.elts) == 2:
            try:
                if ast.literal_eval(item) in ALLOWED_PROBES:
                    return True
            except (ValueError, TypeError):  # not a literal, or not hashable
                continue
    return False


def check_replay_allowlists(provider: FactsProvider) -> tuple[Violation, ...]:
    """The replay allowlists stay closed, in one module, with closed call sites."""
    findings = _owner_findings(provider)
    for path in _python_paths(provider, _SRC_PREFIX):
        if path == OWNER:
            continue
        index = provider.tree_index(path)
        if index is None or index.root is None:
            continue
        if path not in NOTE_CALLERS and _calls_note(index.root):
            findings.append(
                _summary(
                    GUARD_REPLAY_ALLOWLISTS,
                    path,
                    "static_notices.note called outside the closed caller list",
                )
            )
        if _restates_probe(index.root):
            findings.append(
                _summary(
                    GUARD_REPLAY_ALLOWLISTS,
                    path,
                    f"the probe address is restated; route it through {OWNER}",
                )
            )
    return tuple(findings)
