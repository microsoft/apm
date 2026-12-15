"""A hook file uninstall cannot remove keeps its lock claim (#4851)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from apm_cli.cli import cli
from apm_cli.commands.uninstall.hook_absence import no_follow_handles

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-OWN-file-level-deploy-sync-cleanup"),
]

_HOOK = {
    "hooks": {
        "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "echo t"}]}]
    }
}


def _hook_package(root: Path) -> None:
    hooks = root / ".apm" / "hooks"
    hooks.mkdir(parents=True)
    (root / "apm.yml").write_text("name: hooked\nversion: 1.0.0\n", encoding="ascii")
    (hooks / "pretool.json").write_text(json.dumps(_HOOK), encoding="ascii")


def _claims(project: Path) -> dict[str, list[str]]:
    data = yaml.safe_load((project / "apm.lock.yaml").read_text(encoding="utf-8")) or {}
    return {
        row.get("name") or row.get("repo_url"): row.get("deployed_files") or []
        for row in data.get("dependencies") or []
    }


@pytest.mark.usefixtures("_path_operation_deletes")
def test_uninstall_keeps_the_claim_of_a_hook_sync_could_not_remove(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _hook_package(tmp_path / "pkg")
    project = tmp_path / "app"
    project.mkdir()
    (project / "apm.yml").write_text(
        "name: app\nversion: 1.0.0\ntargets: [copilot]\n"
        "dependencies:\n  apm:\n    - path: ../pkg\n",
        encoding="ascii",
    )
    monkeypatch.chdir(project)
    runner = CliRunner()
    install = runner.invoke(cli, ["install", "--target", "copilot"])
    assert install.exit_code == 0, install.output
    hooks = [path for path in _claims(project).get("hooked", []) if "/hooks/" in path]
    assert hooks, _claims(project)
    targets = {(project / path).resolve() for path in hooks}
    unlink = Path.unlink
    attempts: list[Path] = []

    def race_then_fail(self: Path, *args, **kwargs) -> None:
        # Selected cleanup's unlink is undone (the hook reappears), and the
        # later hook-sync unlink of the same file is denied.
        if self.resolve() in targets:
            attempts.append(self)
            if len(attempts) > 1:
                raise PermissionError(13, "Permission denied", str(self))
            return
        unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", race_then_fail)

    uninstall = runner.invoke(cli, ["uninstall", "../pkg"])

    monkeypatch.undo()
    assert len(attempts) >= 2, uninstall.output
    assert uninstall.exit_code == 1, uninstall.output
    assert all((project / path).is_file() for path in hooks)
    assert set(hooks) <= set(_claims(project).get("hooked", [])), _claims(project)


def _fail_second_unlink(monkeypatch: pytest.MonkeyPatch, targets: set[Path]) -> list[Path]:
    unlink = Path.unlink
    attempts: list[Path] = []

    def race_then_fail(self: Path, *args, **kwargs) -> None:
        if self.resolve() in targets:
            attempts.append(self)
            if len(attempts) > 1:
                raise PermissionError(13, "Permission denied", str(self))
            return
        unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", race_then_fail)
    return attempts


@pytest.mark.usefixtures("_path_operation_deletes")
def test_a_retained_hook_claim_does_not_keep_its_mcp_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _hook_package(tmp_path / "pkg")
    (tmp_path / "pkg" / "apm.yml").write_text(
        "name: hooked\nversion: 1.0.0\ndependencies:\n  mcp:\n"
        "    - name: hooked-srv\n      registry: false\n      transport: stdio\n"
        "      command: echo\n",
        encoding="ascii",
    )
    project = tmp_path / "app"
    project.mkdir()
    (project / "apm.yml").write_text(
        "name: app\nversion: 1.0.0\ntargets: [copilot]\n"
        "dependencies:\n  apm:\n    - path: ../pkg\n",
        encoding="ascii",
    )
    monkeypatch.chdir(project)
    runner = CliRunner()
    install = runner.invoke(cli, ["install", "--target", "copilot"])
    assert install.exit_code == 0, install.output
    lock = yaml.safe_load((project / "apm.lock.yaml").read_text(encoding="utf-8"))
    assert "hooked-srv" in lock["mcp_servers"]
    hooks = [path for path in _claims(project)["hooked"] if "/hooks/" in path]
    attempts = _fail_second_unlink(monkeypatch, {(project / path).resolve() for path in hooks})

    uninstall = runner.invoke(cli, ["uninstall", "../pkg"])

    monkeypatch.undo()
    assert len(attempts) >= 2, uninstall.output
    assert uninstall.exit_code == 1, uninstall.output
    assert set(hooks) <= set(_claims(project).get("hooked", [])), _claims(project)
    lock = yaml.safe_load((project / "apm.lock.yaml").read_text(encoding="utf-8"))
    assert "hooked-srv" not in (lock.get("mcp_servers") or []), lock
    # The emptied config APM created is deleted outright (#4862).
    config = project / ".mcp.json"
    servers = json.loads(config.read_text(encoding="utf-8")) if config.exists() else {}
    assert "hooked-srv" not in servers.get("mcpServers", {}), servers


@pytest.mark.parametrize("row_hashes", [{}, {".github/hooks/h.json": "sha256:" + "b" * 64}])
def test_a_retained_claim_keeps_the_canonical_hash_baseline(
    tmp_path: Path, row_hashes: dict
) -> None:
    from apm_cli.commands.uninstall.lockfile_state import retain_failed_claims
    from apm_cli.deps.lockfile import LockedDependency, LockFile

    path = ".github/hooks/h.json"
    canonical = "sha256:" + "a" * 64
    row = LockedDependency(
        repo_url="owner/pkg", deployed_files=[path], deployed_file_hashes=dict(row_hashes)
    )
    lock = LockFile()

    assert retain_failed_claims(lock, {"owner/pkg": row}, [path], {path: canonical})

    lock.write(tmp_path / "apm.lock.yaml")
    persisted = yaml.safe_load((tmp_path / "apm.lock.yaml").read_text(encoding="utf-8"))
    (row_data,) = persisted["dependencies"]
    assert row_data["deployed_file_hashes"] == {path: canonical}
    assert [record["content_hash"] for record in persisted["deployments"]] == [canonical]


def test_a_retained_claim_whose_parent_was_also_removed_still_persists(tmp_path: Path) -> None:
    from apm_cli.commands.uninstall.lockfile_state import retain_failed_claims
    from apm_cli.deps.lockfile import LockedDependency, LockFile
    from apm_cli.models.dependency.reference import DependencyReference
    from apm_cli.models.dependency.replacement import (
        build_replacement_index,
        parse_replace_block,
        replacement_rule_to_dict,
    )

    rule = parse_replace_block(
        [{"for": {"git": "https://github.com/owner/child"}, "with": {"path": "../child"}}]
    )[0]
    selected = build_replacement_index([rule]).bind(
        DependencyReference.parse("https://github.com/owner/child#v1"),
        consumer_root=tmp_path,
        modules_dir=tmp_path / "apm_modules",
        parent="owner/parent",
        is_dev=False,
    )
    child = LockedDependency.from_dependency_ref(selected, None, 2, "owner/parent")
    hook = ".github/hooks/child.json"
    child.deployed_files = [hook]
    parent = LockedDependency(repo_url="owner/parent")
    plain = LockedDependency(
        repo_url="owner/plain", resolved_by="owner/parent", depth=2, deployed_files=[".x/y.md"]
    )
    lock = LockFile(replacements=[replacement_rule_to_dict(rule)])
    removed = {
        "owner/parent": parent,
        child.get_unique_key(): child,
        "owner/plain": plain,
    }

    assert retain_failed_claims(lock, removed, [hook, ".x/y.md"], {})

    lock.write(tmp_path / "apm.lock.yaml")
    persisted = LockFile.from_yaml((tmp_path / "apm.lock.yaml").read_text(encoding="utf-8"))
    assert set(persisted.dependencies) == {child.get_unique_key(), "owner/plain"}
    assert persisted.dependencies[child.get_unique_key()].parent_keys == (None,)
    assert persisted.dependencies[child.get_unique_key()].deployed_files == [hook]
    assert persisted.dependencies["owner/plain"].resolved_by is None


@pytest.mark.usefixtures("_path_operation_deletes")
def test_a_parent_swapped_for_a_symlink_keeps_the_hook_claim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _hook_package(tmp_path / "pkg")
    project = tmp_path / "app"
    project.mkdir()
    (project / "apm.yml").write_text(
        "name: app\nversion: 1.0.0\ntargets: [copilot]\n"
        "dependencies:\n  apm:\n    - path: ../pkg\n",
        encoding="ascii",
    )
    monkeypatch.chdir(project)
    runner = CliRunner()
    install = runner.invoke(cli, ["install", "--target", "copilot"])
    assert install.exit_code == 0, install.output
    hooks = [path for path in _claims(project)["hooked"] if "/hooks/" in path]
    hook = project / hooks[0]
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / hook.name).write_text("outside bytes", encoding="ascii")
    moved = hook.parent.with_name("hooks-moved")
    unlink = Path.unlink
    target = hook.resolve()

    def swap_parent(self: Path, *args, **kwargs) -> None:
        # Selected cleanup's unlink is undone, and the hook's parent is swapped
        # for a symlink to an outside directory before hook sync runs.
        if self.resolve() == target and not moved.exists():
            hook.parent.rename(moved)
            hook.parent.symlink_to(outside, target_is_directory=True)
            return
        unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", swap_parent)

    uninstall = runner.invoke(cli, ["uninstall", "../pkg"])

    monkeypatch.undo()
    assert moved.is_dir(), uninstall.output
    assert uninstall.exit_code == 1, uninstall.output
    assert ".github/hooks" in uninstall.output
    assert "Error uninstalling packages" not in uninstall.output
    assert (moved / hook.name).is_file()
    assert (outside / hook.name).read_text(encoding="ascii") == "outside bytes"
    assert set(hooks) <= set(_claims(project).get("hooked", [])), _claims(project)


def _swap_hooks_parent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, deny_inspection: bool
) -> tuple[Path, list[str], Path]:
    _hook_package(tmp_path / "pkg")
    project = tmp_path / "app"
    project.mkdir()
    (project / "apm.yml").write_text(
        "name: app\nversion: 1.0.0\ntargets: [copilot]\n"
        "dependencies:\n  apm:\n    - path: ../pkg\n",
        encoding="ascii",
    )
    monkeypatch.chdir(project)
    install = CliRunner().invoke(cli, ["install", "--target", "copilot"])
    assert install.exit_code == 0, install.output
    hooks = [path for path in _claims(project)["hooked"] if "/hooks/" in path]
    hook = project / hooks[0]
    hooks_dir = hook.parent
    moved = hooks_dir.with_name("hooks-moved")
    empty = tmp_path / "empty-outside"
    empty.mkdir()
    unlink, lstat = Path.unlink, os.lstat
    target = hook.resolve()

    def swap_parent(self: Path, *args, **kwargs) -> None:
        if self.resolve() == target and not moved.exists():
            hooks_dir.rename(moved)
            hooks_dir.symlink_to(empty, target_is_directory=True)
            return
        unlink(self, *args, **kwargs)

    def denied(path, *args, **kwargs):
        if moved.exists() and str(path).startswith(str(hooks_dir)):
            raise PermissionError(13, "Permission denied", str(path))
        return lstat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", swap_parent)
    if deny_inspection:
        monkeypatch.setattr(os, "lstat", denied)
    return project, hooks, moved


@pytest.mark.usefixtures("_path_operation_deletes")
@pytest.mark.parametrize("deny_inspection", [False, True], ids=["empty-target", "denied"])
def test_an_aborted_sync_keeps_a_claim_whose_absence_is_unproven(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, deny_inspection: bool
) -> None:
    project, hooks, moved = _swap_hooks_parent(
        tmp_path, monkeypatch, deny_inspection=deny_inspection
    )

    uninstall = CliRunner().invoke(cli, ["uninstall", "../pkg"])

    monkeypatch.undo()
    assert moved.is_dir(), uninstall.output
    assert uninstall.exit_code == 1, uninstall.output
    assert (moved / Path(hooks[0]).name).is_file()
    assert set(hooks) <= set(_claims(project).get("hooked", [])), _claims(project)


@pytest.mark.usefixtures("_path_operation_deletes")
def test_a_retained_local_claim_keeps_naming_its_source_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.deps.path_anchoring import resolve_local_dep_dir

    project = tmp_path / "app"
    parent = project / "packages" / "parent"
    parent.mkdir(parents=True)
    (parent / "apm.yml").write_text(
        "name: parent\nversion: 1.0.0\ndependencies:\n  apm:\n    - path: ../sibling\n",
        encoding="ascii",
    )
    _hook_package(project / "packages" / "sibling")
    (project / "apm.yml").write_text(
        "name: app\nversion: 1.0.0\ntargets: [copilot]\n"
        "dependencies:\n  apm:\n    - path: ./packages/parent\n",
        encoding="ascii",
    )
    monkeypatch.chdir(project)
    install = CliRunner().invoke(cli, ["install", "--target", "copilot"])
    assert install.exit_code == 0, install.output
    hooks = [path for path in _claims(project)["hooked"] if "/hooks/" in path]
    attempts = _fail_second_unlink(monkeypatch, {(project / path).resolve() for path in hooks})

    uninstall = CliRunner().invoke(cli, ["uninstall", "./packages/parent"])

    monkeypatch.undo()
    assert len(attempts) >= 2, uninstall.output
    assert uninstall.exit_code == 1, uninstall.output
    lock = LockFile.from_yaml((project / "apm.lock.yaml").read_text(encoding="utf-8"))
    (row,) = [dep for dep in lock.dependencies.values() if set(hooks) <= set(dep.deployed_files)]
    assert row.resolved_by is None
    resolved = resolve_local_dep_dir(row, lock, project)
    assert resolved == (project / "packages" / "sibling").resolve()


def _local_row(local_path: str, name: str, parent: str | None, files: list[str]):
    from apm_cli.deps.lockfile import LockedDependency

    return LockedDependency(
        repo_url=f"_local/{name}",
        source="local",
        local_path=local_path,
        resolved_by=parent,
        depth=1 if parent is None else 2,
        deployed_files=files,
    )


def test_two_retained_legacy_local_generations_stay_a_valid_graph(tmp_path: Path) -> None:
    from apm_cli.commands.uninstall.lockfile_state import retain_failed_claims
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.deps.path_anchoring import resolve_local_dep_dir

    for name in ("a", "b", "c"):
        (tmp_path / "packages" / name).mkdir(parents=True)
    removed = {
        "./packages/a": _local_row("./packages/a", "a", None, []),
        "../b": _local_row("../b", "b", "./packages/a", [".github/hooks/b.json"]),
        "../c": _local_row("../c", "c", "../b", [".github/hooks/c.json"]),
    }
    lock = LockFile(replacements=[])

    retain_failed_claims(
        lock, removed, [".github/hooks/b.json", ".github/hooks/c.json"], {}, tmp_path
    )

    lock.write(tmp_path / "apm.lock.yaml")
    restored = LockFile.from_yaml((tmp_path / "apm.lock.yaml").read_text(encoding="utf-8"))
    assert set(restored.dependencies) == {"./packages/b", "../c"}
    assert restored.dependencies["../c"].resolved_by == "./packages/b"
    resolved = resolve_local_dep_dir(restored.dependencies["../c"], restored, tmp_path)
    assert resolved == (tmp_path / "packages" / "c").resolve()


def test_a_retained_claim_with_a_survivors_identity_joins_that_survivor(tmp_path: Path) -> None:
    from apm_cli.commands.uninstall.lockfile_state import retain_failed_claims
    from apm_cli.deps.lockfile import LockFile

    for name in ("parent", "sibling"):
        (tmp_path / "packages" / name).mkdir(parents=True)
    lock = LockFile()
    lock.add_dependency(_local_row("./packages/sibling", "sibling", None, [".x/kept.md"]))
    removed = {
        "./packages/parent": _local_row("./packages/parent", "parent", None, []),
        "../sibling": _local_row(
            "../sibling", "sibling", "_local/parent", [".github/hooks/s.json"]
        ),
    }

    retain_failed_claims(lock, removed, [".github/hooks/s.json"], {}, tmp_path)

    lock.write(tmp_path / "apm.lock.yaml")
    restored = LockFile.from_yaml((tmp_path / "apm.lock.yaml").read_text(encoding="utf-8"))
    (row,) = restored.dependencies.values()
    assert row.depth == 1
    assert row.resolved_by is None
    assert set(row.deployed_files) == {".x/kept.md", ".github/hooks/s.json"}


@pytest.mark.usefixtures("_path_operation_deletes")
def test_a_retained_hook_claim_survives_the_removal_of_an_emptied_mcp_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Clash cell: #4862 deletes the .mcp.json APM created once its last
    # server leaves, in the same uninstall that keeps a hook claim (#4851).
    _hook_package(tmp_path / "pkg")
    (tmp_path / "pkg" / "apm.yml").write_text(
        "name: hooked\nversion: 1.0.0\ndependencies:\n  mcp:\n"
        "    - name: hooked-srv\n      registry: false\n      transport: stdio\n"
        "      command: echo\n",
        encoding="ascii",
    )
    project = tmp_path / "app"
    project.mkdir()
    (project / "apm.yml").write_text(
        "name: app\nversion: 1.0.0\ntargets: [copilot]\n"
        "dependencies:\n  apm:\n    - path: ../pkg\n",
        encoding="ascii",
    )
    monkeypatch.chdir(project)
    install = CliRunner().invoke(cli, ["install", "--target", "copilot"])
    assert install.exit_code == 0, install.output
    assert (project / ".mcp.json").is_file()
    hooks = [path for path in _claims(project)["hooked"] if "/hooks/" in path]
    attempts = _fail_second_unlink(monkeypatch, {(project / path).resolve() for path in hooks})

    uninstall = CliRunner().invoke(cli, ["uninstall", "../pkg"])

    monkeypatch.undo()
    assert len(attempts) >= 2, uninstall.output
    assert uninstall.exit_code == 1, uninstall.output
    assert not (project / ".mcp.json").exists(), uninstall.output
    lock = yaml.safe_load((project / "apm.lock.yaml").read_text(encoding="utf-8"))
    assert not lock.get("mcp_servers"), lock
    assert all((project / path).is_file() for path in hooks)
    assert set(hooks) <= set(_claims(project).get("hooked", [])), _claims(project)


def test_a_backslash_claim_through_a_symlinked_parent_is_not_proven_absent(
    tmp_path: Path,
) -> None:
    from apm_cli.commands.uninstall.hook_absence import absence_proven, root_identity

    moved = tmp_path / ".github" / "hooks-moved"
    moved.mkdir(parents=True)
    (moved / "h.json").write_text("{}", encoding="ascii")
    empty = tmp_path / "empty"
    empty.mkdir()
    (tmp_path / ".github" / "hooks").symlink_to(empty, target_is_directory=True)

    assert not absence_proven(tmp_path, ".github\\hooks\\h.json", pinned=root_identity(tmp_path))
    assert not absence_proven(tmp_path, ".github/hooks/h.json", pinned=root_identity(tmp_path))
    assert (moved / "h.json").is_file()


@pytest.mark.skipif(
    not no_follow_handles(),
    reason="no-follow directory handles are unavailable on this platform",
)
def test_a_parent_swapped_while_it_is_inspected_is_not_proven_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hooks directory becomes a symlink to an empty one right after its check."""
    from apm_cli.commands.uninstall.hook_absence import absence_proven, root_identity

    hooks = tmp_path / ".github" / "hooks"
    hooks.mkdir(parents=True)
    (hooks / "h.json").write_text("{}", encoding="ascii")
    empty = tmp_path / "empty"
    empty.mkdir()
    swapped: list[bool] = []

    def swap_after(real):
        def inspect(path, *args, **kwargs):
            result = real(path, *args, **kwargs)
            if not swapped and str(path).endswith("hooks"):
                swapped.append(True)
                hooks.rename(hooks.with_name("hooks-moved"))
                hooks.symlink_to(empty, target_is_directory=True)
            return result

        return inspect

    wrapped_open = swap_after(os.open)
    monkeypatch.setattr(os, "lstat", swap_after(os.lstat))
    monkeypatch.setattr(os, "supports_dir_fd", {*os.supports_dir_fd, wrapped_open})
    monkeypatch.setattr(os, "open", wrapped_open)
    proven = absence_proven(tmp_path, ".github/hooks/h.json", pinned=root_identity(tmp_path))
    monkeypatch.undo()

    assert swapped
    assert not proven
    assert (tmp_path / ".github" / "hooks-moved" / "h.json").is_file()


def test_without_no_follow_handles_absence_is_never_proven(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fail closed where a junction lstats as a directory: the claim stays (#4851)."""
    from apm_cli.commands.uninstall.hook_absence import absence_proven, root_identity

    hooks = tmp_path / ".github" / "hooks"
    hooks.mkdir(parents=True)
    monkeypatch.setattr(os, "supports_dir_fd", set())

    proven = absence_proven(tmp_path, ".github/hooks/h.json", pinned=root_identity(tmp_path))

    monkeypatch.undo()
    assert not proven
    assert hooks.is_dir() and not any(hooks.iterdir())


@pytest.mark.parametrize("relative", ["../outside/h.json", ".github/../outside/h.json"])
def test_a_dot_dot_part_is_never_proven_absent(tmp_path: Path, relative: str) -> None:
    from apm_cli.commands.uninstall.hook_absence import absence_proven, root_identity

    root = tmp_path / "root"
    (root / ".github").mkdir(parents=True)
    (tmp_path / "outside").mkdir()
    (root / "outside").mkdir()

    assert not absence_proven(root, relative, pinned=root_identity(root))
    assert not (tmp_path / "outside" / "h.json").exists()
    assert not (root / "outside" / "h.json").exists()


@pytest.mark.parametrize("relative", ["\\\\server\\share\\h.json", "//server/share/h.json"])
def test_a_unc_style_claim_is_never_proven_absent(tmp_path: Path, relative: str) -> None:
    """'//' is an absolute POSIX root: the walk must not leave the deploy root (#4851)."""
    from apm_cli.commands.uninstall.hook_absence import absence_proven, root_identity

    (tmp_path / "server" / "share").mkdir(parents=True)

    assert not absence_proven(tmp_path, relative, pinned=root_identity(tmp_path))
    assert not (tmp_path / "server" / "share" / "h.json").exists()


def test_a_root_replaced_by_a_link_to_an_empty_directory_is_not_proven_absent(
    tmp_path: Path,
) -> None:
    """The deploy root itself became a link to an empty directory: nothing is proven."""
    from apm_cli.commands.uninstall.hook_absence import absence_proven, root_identity

    root = tmp_path / "root"
    (root / ".github" / "hooks").mkdir(parents=True)
    (root / ".github" / "hooks" / "h.json").write_text("{}", encoding="ascii")
    pinned = root_identity(root)
    moved = tmp_path / "root-moved"
    root.rename(moved)
    empty = tmp_path / "empty"
    empty.mkdir()
    root.symlink_to(empty, target_is_directory=True)

    assert not absence_proven(root, ".github/hooks/h.json", pinned=pinned)
    assert (moved / ".github" / "hooks" / "h.json").is_file()


def test_a_root_reached_through_a_swapped_ancestor_is_not_proven_absent(tmp_path: Path) -> None:
    """An ancestor of the deploy root now links to a lookalike tree: nothing is proven."""
    from apm_cli.commands.uninstall.hook_absence import absence_proven, root_identity

    app = tmp_path / "workspace" / "app"
    (app / ".github" / "hooks").mkdir(parents=True)
    (app / ".github" / "hooks" / "h.json").write_text("{}", encoding="ascii")
    pinned = root_identity(app)
    (tmp_path / "workspace").rename(tmp_path / "workspace-moved")
    (tmp_path / "lookalike" / "app" / ".github" / "hooks").mkdir(parents=True)
    (tmp_path / "workspace").symlink_to(tmp_path / "lookalike", target_is_directory=True)

    assert not absence_proven(app, ".github/hooks/h.json", pinned=pinned)
    assert (tmp_path / "workspace-moved" / "app" / ".github" / "hooks" / "h.json").is_file()


def test_a_hook_gone_from_the_pinned_root_is_proven_absent(tmp_path: Path) -> None:
    from apm_cli.commands.uninstall.hook_absence import (
        absence_proven,
        no_follow_handles,
        root_identity,
    )

    hooks = tmp_path / ".github" / "hooks"
    hooks.mkdir(parents=True)

    proven = absence_proven(tmp_path, ".github/hooks/h.json", pinned=root_identity(tmp_path))

    assert proven is no_follow_handles()
    assert not (hooks / "h.json").exists()


@pytest.fixture
def _path_operation_deletes(monkeypatch):
    """These cells patch Path.unlink/rmdir, as on Windows: no dir_fd, so no pinned deletes."""
    monkeypatch.setattr("os.supports_dir_fd", set())
