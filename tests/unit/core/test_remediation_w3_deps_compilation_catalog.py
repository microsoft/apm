"""Catalog remediations printed by ``deps/`` and ``compilation/`` are true (#4090).

Every entry in the W3 deps-compilation block of ``core/remediation.py`` names
the state it clears and renders a command line that resolves in the real Click
tree. Entries whose state an installed-CLI test can induce are executed end to
end in ``tests/integration/test_remediation_advice_lifecycle.py``
(:data:`EXECUTED`); the rest are listed in :data:`COMPONENT_ONLY` with the
reason an executed proof is out of reach.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-OWN-remediation-advice"),
]

_OWNER = Path(__file__).resolve().parents[3] / "src" / "apm_cli" / "core" / "remediation.py"
_BLOCK = re.compile(
    r"# -- W3 deps-compilation --\n(?P<body>.*?)# -- end W3 deps-compilation --",
    re.S,
)

# Executed installed-CLI proofs: test_area_remediation_clears_the_reported_state.
EXECUTED = frozenset(
    {
        "claude-agents-md-blocked",
        "claude-directory-instruction-single-file",
        "orphaned-agents-md",
        "root-context-hand-authored",
    }
)

_LOCK_CONFLICT = (
    "needs two manifests pinning one package to different commits of a live remote; "
    "covered by the immutable requirements unit tests"
)

_RANGE_CONFLICT = (
    "needs a live tagged remote and two manifests requiring disjoint version ranges; "
    "executed by tests/lifecycle/scenarios/test_graph_version.py, whose range-conflict "
    "scenarios change the range and rerun apm install"
)

COMPONENT_ONLY: dict[str, str] = {
    "compile-same-name-instruction": "needs two packages shipping a same-name instruction; "
    "the installed CLI prints it in tests/integration/test_claude_agents_md_pack_lifecycle.py"
    "::test_compile_names_the_instruction_a_same_name_winner_dropped",
    "same-repo-child-unpinned": "needs a remote package whose fetch records no full commit and "
    "no lock row; every git fetch the installed CLI makes records one; covered by "
    "tests/unit/deps/test_same_repo_pin.py::test_a_same_repo_file_with_no_knowable_commit_is_refused",
    "frozen-lockfile-stale": "needs a lockfile row hand-edited away from the resolved graph; "
    "covered by the immutable requirements unit tests",
    "immutable-requirements-conflict": _LOCK_CONFLICT,
    "immutable-requirements-conflict-frozen": _LOCK_CONFLICT,
    "mcp-registry-url-set": "needs PROXY_REGISTRY_ONLY and a proxied MCP registry; executed "
    "by the E03 journey's refusal step (#6745)",
    "nested-repository-skipped": "needs a nested Git worktree; covered by "
    "test_compile_clean_nested_worktree.py",
    "protocol-fallback-disallowed": "needs a strict clone failure against a real git remote",
    "root-instructions-hand-authored": "needs a hand-authored Copilot root instructions file "
    "under a copilot target; same compile loop as root-context-hand-authored",
    "single-agents-compilation": "alternative mode named in the distributed compile summary, "
    "not a reported state",
    "version-ranges-conflict": _RANGE_CONFLICT,
    "version-ranges-conflict-frozen": _RANGE_CONFLICT,
}


def _block_ids() -> list[str]:
    match = _BLOCK.search(_OWNER.read_text(encoding="utf-8"))
    assert match, "W3 deps-compilation block markers missing from core/remediation.py"
    return re.findall(r'_entry\(\s*"([a-z0-9-]+)"', match.group("body"))


_IDS = _block_ids()


def test_executed_ids_match_the_installed_cli_proofs() -> None:
    from tests.integration.test_remediation_advice_lifecycle import (
        W3_DEPS_COMPILATION_PROOFS,
    )

    assert {proof.remediation_id for proof in W3_DEPS_COMPILATION_PROOFS} == EXECUTED
