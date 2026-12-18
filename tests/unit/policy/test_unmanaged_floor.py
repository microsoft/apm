"""Tighten-only unmanaged_files.exclude (#7084): a child never widens a parent's check.

Each layer of a policy chain is also evaluated under its own effective rule; a
file's verdict is the most severe action among the layers that surface it
(OpenAPM 0.1.108, req-pl-015 (c)). A single-layer policy is unchanged.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.policy.inheritance import (
    floors_to_cache,
    merge_policies,
    resolve_policy_chain,
    with_cached_floors,
)
from apm_cli.policy.policy_checks import _check_unmanaged_files
from apm_cli.policy.schema import ApmPolicy, UnmanagedFilesPolicy

pytestmark = [pytest.mark.component, pytest.mark.promise("P-OWN-policy-violation-subjects")]


def _layer(action=None, directories=None, exclude=None) -> ApmPolicy:
    return ApmPolicy(
        unmanaged_files=UnmanagedFilesPolicy(
            action=action, directories=directories, exclude=exclude
        )
    )


def _world(tmp_path: Path, *files: str) -> Path:
    for rel in files:
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x\n", encoding="utf-8")
    return tmp_path


def _flagged(result) -> list[str]:
    return [line for line in result.details if "/" in line and "unmanaged" not in line[:3]]


@pytest.mark.parametrize("compose", ["discovered-chain", "explicit-source"])
def test_a_child_exclude_never_suppresses_the_parents_deny(tmp_path: Path, compose: str) -> None:
    root = _world(tmp_path, ".cursor/rules/x.mdc")
    parent = _layer("deny", (".cursor",))
    child = _layer(exclude=(".cursor/rules/x.mdc",))
    # An explicit --policy source is a layer extending the discovered policy.
    merged = (
        resolve_policy_chain([parent, child])
        if compose == "discovered-chain"
        else merge_policies(parent, child)
    )

    result = _check_unmanaged_files(root, None, merged.unmanaged_files)

    assert result.passed is False, result
    assert any(".cursor/rules/x.mdc" in line for line in result.details), result.details


@pytest.mark.parametrize("child_exclude", [("docs/**",), None])
def test_a_parent_exclusion_is_still_honoured(tmp_path: Path, child_exclude) -> None:
    root = _world(tmp_path, "docs/a.md")
    merged = resolve_policy_chain(
        [_layer("deny", ("docs",), ("docs/**",)), _layer(exclude=child_exclude)]
    )

    result = _check_unmanaged_files(root, None, merged.unmanaged_files)

    assert result.passed is True, result
    assert not any("docs/a.md" in line for line in result.details), result.details


def test_an_escalating_child_exclusion_leaves_the_parents_warning(tmp_path: Path) -> None:
    root = _world(tmp_path, "secrets/key.txt")
    merged = resolve_policy_chain(
        [_layer("warn", ("secrets",)), _layer("deny", exclude=("secrets/**",))]
    )

    result = _check_unmanaged_files(root, None, merged.unmanaged_files)

    assert result.passed is True, result
    assert "(warn)" in result.message, result.message
    assert any("secrets/key.txt" in line for line in result.details), result.details
    assert [hit.entry for hit in result.rule_hits] == ["warn"], result.rule_hits


def test_a_middle_layer_still_fires_past_a_repository_exclusion(tmp_path: Path) -> None:
    root = _world(tmp_path, "docs/a.md", "secrets/key.txt")
    enterprise = _layer("warn", ("docs",))
    org = _layer("deny", ("secrets",))
    repo = _layer(exclude=("docs/**", "secrets/**"))

    result = _check_unmanaged_files(
        root, None, resolve_policy_chain([enterprise, org, repo]).unmanaged_files
    )

    assert result.passed is False, result
    joined = "\n".join(result.details)
    assert "docs/a.md" in joined and "secrets/key.txt" in joined, joined
    # The middle layer's effective rule (deny over docs and secrets) surfaces both.
    assert [hit.entry for hit in result.rule_hits] == ["deny", "deny"], result.rule_hits


@pytest.mark.parametrize("child_exclude", [None, ()])
def test_a_child_without_exclusions_changes_nothing(tmp_path: Path, child_exclude) -> None:
    root = _world(tmp_path, "docs/a.md", "docs/skip.md")
    parent = _layer("deny", ("docs",), ("docs/skip.md",))
    merged = resolve_policy_chain([parent, _layer(exclude=child_exclude)])

    chained = _check_unmanaged_files(root, None, merged.unmanaged_files)
    alone = _check_unmanaged_files(root, None, parent.unmanaged_files)

    assert (chained.passed, chained.message, chained.details, chained.notes) == (
        alone.passed,
        alone.message,
        alone.details,
        alone.notes,
    )


def test_a_cached_merged_policy_keeps_its_floor(tmp_path: Path) -> None:
    root = _world(tmp_path, ".cursor/rules/x.mdc")
    merged = resolve_policy_chain([_layer("deny", (".cursor",)), _layer(exclude=(".cursor/**",))])
    # The cache YAML spells out only the merged rule; the sidecar carries the floor.
    reread = with_cached_floors(
        _layer("deny", (".cursor",), (".cursor/**",)), floors_to_cache(merged)
    )

    result = _check_unmanaged_files(root, None, reread.unmanaged_files)

    assert result.passed is False, result
