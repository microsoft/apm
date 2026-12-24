"""Owner-level cells for update's native-route decision (#7419)."""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.commands.update import _pipeline_native_route, _update_native_keys
from apm_cli.deps.lockfile import LockFile
from apm_cli.models.dependency.reference import DependencyReference
from apm_cli.models.results import InstallResult
from apm_cli.native_plugins.scopes import declared_selections
from apm_cli.utils.yaml_io import dump_yaml

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-outcome.status_matches_state")]


def test_a_named_update_keeps_an_untouched_parked_plugin_native() -> None:
    # An --only run: the pipeline processed the named package alone, while the
    # graph it recorded before the filter holds every locked row.
    result = InstallResult(
        package_types={"named": "apm_package"},
        active_package_keys=frozenset({"named", "parked"}),
        claude_native_keys=frozenset(),
    )
    route = _pipeline_native_route(result, None, None)

    keys = _update_native_keys(route, locked_keys=frozenset({"parked"}))

    assert keys == frozenset({"parked"})


def test_a_row_this_run_processed_is_decided_by_this_run_alone() -> None:
    result = InstallResult(
        package_types={"narrowed": "marketplace_plugin"},
        active_package_keys=frozenset({"narrowed"}),
        claude_native_keys=frozenset(),
    )

    keys = _update_native_keys(
        _pipeline_native_route(result, None, None), locked_keys=frozenset({"narrowed"})
    )

    assert keys == frozenset()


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

    declared = declared_selections(
        lock, tmp_path, tmp_path / "apm_modules", [_ref("copilot")], [_ref("claude")]
    )

    assert declared is not None
    assert declared["owner/repo"].target_subset == ["claude", "copilot"]


def test_an_incomplete_walk_leaves_each_locked_selection_standing(tmp_path: Path) -> None:
    # The package's manifest is missing: the walk cannot prove the merged selection.
    lock = _locked_plugin(tmp_path)

    declared = declared_selections(
        lock, tmp_path, tmp_path / "apm_modules", [_ref("copilot")], [_ref("claude")]
    )

    assert declared is None


@pytest.mark.parametrize(
    ("package_type", "recorded", "walks"),
    [("apm_package", False, 0), ("marketplace_plugin", True, 0), ("marketplace_plugin", False, 1)],
    ids=["not-a-plugin", "recorded-plugin", "recordless-plugin"],
)
def test_the_declared_walk_runs_only_for_a_row_it_could_change(
    tmp_path: Path, package_type: str, recorded: bool, walks: int
) -> None:
    from apm_cli.native_plugins.scopes import locked_native_keys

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
