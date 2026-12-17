"""Pure selected-package identity normalization and raw-selector fallback."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.install.package_selection import (
    complete_partial_selection,
    previous_selected_subtree_keys,
    selected_dependency_identity,
    selected_dependency_keys,
    selected_subtree_dependencies,
    unlocked_local_dependencies,
)
from apm_cli.models.dependency.reference import DependencyReference

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("error", [ValueError, TypeError])
def test_selected_keys_preserve_failed_selector_without_losing_valid_keys(
    monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    original_parse = DependencyReference.parse

    def parse(spec: str) -> DependencyReference:
        if spec == "INVALID_REF_NO_SLASH":
            raise error("invalid selector")
        return original_parse(spec)

    monkeypatch.setattr(DependencyReference, "parse", parse)
    assert selected_dependency_keys(["org/pkg#main", "INVALID_REF_NO_SLASH"]) == {
        "org/pkg",
        "INVALID_REF_NO_SLASH",
    }


@pytest.mark.parametrize("ref", ["main", "release/hooks", "v1.2.3"])
def test_selected_keys_and_identity_preserve_interpreted_versioned_paths(ref: str) -> None:
    dependency = DependencyReference.parse_from_dict(
        {"git": "https://github.com/acme/hooks", "path": "plugins/hook-1.2.3", "ref": ref}
    )
    selector = dependency.to_canonical()
    assert selected_dependency_keys([selector, "other/package#main"], [dependency]) == {
        dependency.get_unique_key(),
        "other/package",
    }
    assert selected_dependency_identity(selector, [dependency]) == dependency.get_identity()


@pytest.mark.parametrize(
    ("locked_keys", "expected"),
    [((), ["./local", "./grandchild"]), (("./local",), [])],
    ids=["unlocked-local", "locked-local"],
)
def test_unlocked_local_dependencies_complete_a_partial_install(
    locked_keys: tuple[str, ...], expected: list[str]
) -> None:
    """A partial install also locks direct local deps the lock lacks (#4198)."""
    root = DependencyReference.parse("owner/root")
    local = DependencyReference.parse_from_dict({"path": "./local"})
    grandchild = DependencyReference.parse_from_dict({"path": "./grandchild"})
    nested = DependencyReference.parse_from_dict({"path": "./nested"})
    grandchild_node = SimpleNamespace(dependency_ref=grandchild, children=[], depth=2)
    nodes = [
        SimpleNamespace(dependency_ref=root, children=[], depth=1),
        SimpleNamespace(dependency_ref=local, children=[grandchild_node], depth=1),
        grandchild_node,
        SimpleNamespace(dependency_ref=nested, children=[], depth=2),
    ]
    tree = SimpleNamespace(nodes=dict(enumerate(nodes)))
    refs = [root, local, grandchild, nested]
    assert selected_subtree_dependencies(["owner/root"], tree, refs) == [root]
    extra = unlocked_local_dependencies(tree, refs, locked_keys)
    assert [dependency.get_unique_key() for dependency in extra] == expected


@pytest.mark.parametrize(
    ("folder", "recorded", "implicit"),
    [
        (("SKILL.md",), {"content_hash": "sha256:pin"}, {"./local"}),
        (("apm.yml",), {"content_hash": "sha256:pin"}, {"./local"}),
        (("apm.yml",), {}, set()),
        (("SKILL.md",), {"package_type": "claude_skill", "content_hash": "sha256:1"}, set()),
        (("SKILL.md",), {"package_type": "apm_package"}, set()),
        (
            ("SKILL.md",),
            {"content_hash": "sha256:1", "deployed_files": [".claude/skills/x"]},
            set(),
        ),
    ],
    ids=[
        "init-pin",
        "pin-turned-into-a-package",
        "bare-row-naming-a-package",
        "install-a-collision-blocked",
        "older-install-no-hash",
        "claims-its-files",
    ],
)
def test_a_partial_install_integrates_only_a_pin_init_wrote(
    tmp_path: Path, folder: tuple[str, ...], recorded: dict[str, object], implicit: set[str]
) -> None:
    """A lock row is an init --discover --apply pin (#6550) when init fingerprinted it
    (content_hash) and no install has recorded it (no deployed file, no package type).
    A partial install completes it like an unlocked local (#4198), whatever its folder
    holds now. An install stamps its type beside its hash even when a collision blocked
    every file, so that row stays out and a partial --force install cannot overwrite the
    collision; a bare row nobody fingerprinted stays claimed too."""
    (tmp_path / "local").mkdir()
    for name in folder:
        (tmp_path / "local" / name).write_text("name: local\nversion: 1.0.0\n", "utf-8")
    root = DependencyReference.parse("owner/root")
    local = DependencyReference.parse_from_dict({"path": "./local"})
    nodes = [
        SimpleNamespace(dependency_ref=root, children=[], depth=1),
        SimpleNamespace(dependency_ref=local, children=[], depth=1),
    ]
    tree = SimpleNamespace(nodes=dict(enumerate(nodes)))
    row = LockedDependency.from_dependency_ref(
        local, resolved_commit=None, depth=1, resolved_by=None
    )
    for name, value in recorded.items():
        setattr(row, name, value)
    lock = _lock(row)
    assert set(lock.dependencies) == {"./local"}

    completed, added = complete_partial_selection([root], [root, local], tree, lock)

    assert added == implicit
    assert [dep.get_unique_key() for dep in completed] == ["owner/root", *sorted(implicit)]


def _lock(*entries: LockedDependency) -> LockFile:
    lock = LockFile()
    for entry in entries:
        lock.dependencies[entry.get_unique_key()] = entry
    return lock


def _migrated_lock() -> LockFile:
    """``apm update tool`` migrated root ``acme/market`` (with a child) to its subdir."""
    return _lock(
        LockedDependency(repo_url="acme/market"),
        LockedDependency(repo_url="acme/leaf", depth=2, resolved_by="acme/market"),
        LockedDependency(repo_url="acme/sidecar"),
    )


def test_a_retired_root_is_dropped_with_its_unreached_descendants():
    """#5669: the migrated root and its subtree go when nothing else reaches them."""
    dropped, rescued = previous_selected_subtree_keys(
        ["acme/market/packages/tool"],
        [],
        _migrated_lock(),
        {"acme/market/packages/tool", "acme/sidecar"},
        retired=["acme/market"],
    )
    assert dropped == {"acme/market", "acme/leaf"}
    assert rescued == frozenset()


def test_a_retired_root_with_a_replacement_bound_descendant_is_kept_with_it():
    """#5676 review (R132r): the orphan owner's replacement veto keeps the migrated
    root too, so no kept child row points at a removed parent (red at 9e507644: the
    root was dropped after the owner's decision while its child stayed)."""
    from apm_cli.models.dependency.replacement import ReplacementBinding, parse_replace_block

    block = [{"for": {"git": "https://github.com/acme/leaf"}, "with": {"path": "../leaf"}}]
    original = DependencyReference(repo_url="acme/leaf", host="github.com")
    leaf = LockedDependency(repo_url="acme/leaf", depth=2, resolved_by="acme/market")
    leaf.replacement = ReplacementBinding(original, parse_replace_block(block)[0])
    lock = _lock(
        LockedDependency(repo_url="acme/market"), leaf, LockedDependency(repo_url="acme/sidecar")
    )

    dropped, _rescued = previous_selected_subtree_keys(
        ["acme/market/packages/tool"],
        [],
        lock,
        {"acme/market/packages/tool", "acme/sidecar"},
        retired=["acme/market"],
    )

    assert dropped == frozenset()
    kept = set(lock.dependencies) - dropped
    parents = {lock.dependencies[key].resolved_by for key in kept} - {None}
    assert parents <= kept, (parents, kept)


def test_a_retired_root_another_package_still_needs_is_rescued():
    """#5669 review: a root a retained package still requires is never removed."""
    dropped, rescued = previous_selected_subtree_keys(
        ["acme/market/packages/tool"],
        [],
        _migrated_lock(),
        {"acme/market/packages/tool", "acme/sidecar", "acme/market", "acme/leaf"},
        retired=["acme/market"],
    )
    assert dropped == frozenset()
    assert "acme/market" not in dropped and "acme/leaf" in rescued
