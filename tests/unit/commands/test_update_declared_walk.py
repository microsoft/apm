"""Owner-level cells for update's declared-selection walk (#7419): they write a
lock and package dirs under tmp_path, so they cross the filesystem boundary."""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.deps.lockfile import LockFile
from apm_cli.models.dependency.reference import DependencyReference
from apm_cli.native_plugins.scopes import declared_selections, locked_native_keys
from apm_cli.utils.yaml_io import dump_yaml

pytestmark = [pytest.mark.component, pytest.mark.promise("P-LAW-outcome.status_matches_state")]


def _locked_plugin(root: Path) -> LockFile:
    dump_yaml(
        {
            "lockfile_version": "1",
            "dependencies": [
                {
                    "repo_url": "owner/repo",
                    "resolved_ref": "v1",
                    "package_type": "marketplace_plugin",
                    "skill_subset": ["a"],
                    "target_subset": ["copilot"],
                }
            ],
        },
        root / "apm.lock.yaml",
    )
    return LockFile.read(root / "apm.lock.yaml")


def _ref(target: str) -> DependencyReference:
    return DependencyReference.parse_from_dict(
        {"git": "owner/repo", "ref": "v1", "skills": ["a"], "targets": [target]}
    )


def test_declared_selections_merge_a_dev_edge_with_the_direct_one(tmp_path: Path) -> None:
    lock = _locked_plugin(tmp_path)
    manifest = tmp_path / "apm_modules" / "owner" / "repo" / "apm.yml"
    manifest.parent.mkdir(parents=True)
    manifest.write_text("name: repo\nversion: 1.0.0\n", encoding="utf-8")
    locked = (tmp_path / "apm.lock.yaml").read_bytes()

    declared = declared_selections(
        lock, tmp_path, tmp_path / "apm_modules", [_ref("copilot")], [_ref("claude")]
    )

    assert declared is not None
    assert declared["owner/repo"].target_subset == ["claude", "copilot"]
    assert (tmp_path / "apm.lock.yaml").read_bytes() == locked


def test_an_incomplete_walk_leaves_each_locked_selection_standing(tmp_path: Path) -> None:
    # The package's manifest is missing: the walk cannot prove the merged selection.
    lock = _locked_plugin(tmp_path)
    locked = (tmp_path / "apm.lock.yaml").read_bytes()

    declared = declared_selections(
        lock, tmp_path, tmp_path / "apm_modules", [_ref("copilot")], [_ref("claude")]
    )

    assert declared is None
    assert (tmp_path / "apm.lock.yaml").read_bytes() == locked


@pytest.mark.parametrize(
    ("package_type", "recorded", "walks"),
    [("apm_package", False, 0), ("marketplace_plugin", True, 0), ("marketplace_plugin", False, 1)],
    ids=["not-a-plugin", "recorded-plugin", "recordless-plugin"],
)
def test_the_declared_walk_runs_only_for_a_row_it_could_change(
    tmp_path: Path, package_type: str, recorded: bool, walks: int
) -> None:
    dump_yaml(
        {
            "lockfile_version": "1",
            "dependencies": [
                {"repo_url": f"owner/r{i}", "resolved_ref": "v1", "package_type": package_type}
                for i in range(2)
            ],
        },
        tmp_path / "apm.lock.yaml",
    )
    for i in range(2):
        (tmp_path / "apm_modules" / "owner" / f"r{i}").mkdir(parents=True)
    calls: list[None] = []
    locked = (tmp_path / "apm.lock.yaml").read_bytes()
    lock = LockFile.read(tmp_path / "apm.lock.yaml")
    for dep in lock.dependencies.values():
        dep.native_plugin = object() if recorded else None

    locked_native_keys(
        lock,
        tmp_path / "apm_modules",
        [],
        lambda: calls.append(None),
    )

    assert len(calls) == walks
    assert (tmp_path / "apm.lock.yaml").read_bytes() == locked
