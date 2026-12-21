"""Component coverage for the shared compile inventory."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from apm_cli.compilation.context_optimizer import ContextOptimizer
from apm_cli.compilation.inventory import CompileInventory

pytestmark = pytest.mark.component


def _touch(base: Path, relative_path: str) -> None:
    """Create one fixture file."""
    path = base / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x\n", encoding="utf-8")


@pytest.mark.windows_compat
def test_inventory_is_sorted_exclusion_aware_and_does_not_follow_symlinks(tmp_path: Path) -> None:
    """The snapshot keeps portable relative paths without following directory links."""
    _touch(tmp_path, "src/z.py")
    _touch(tmp_path, "src/a.py")
    _touch(tmp_path, "vendor/ignored.py")
    _touch(tmp_path, ".git/config")
    _touch(tmp_path, "node_modules/package/index.js")
    _touch(tmp_path, "__pycache__/inventory.pyc")
    _touch(tmp_path, ".pytest_cache/metadata")
    (tmp_path / "linked").symlink_to(tmp_path / "src", target_is_directory=True)

    inventory = CompileInventory.collect(tmp_path, exclude_patterns=["vendor"])

    assert [entry.relative_path.as_posix() for entry in inventory.directories] == [".", "src"]
    assert inventory.directories[1].file_names == ("a.py", "z.py")
    assert inventory.files_under(frozenset({"src"})) == (
        tmp_path / "src/a.py",
        tmp_path / "src/z.py",
    )
    assert inventory.files_within(tmp_path / "src") == (
        tmp_path / "src/a.py",
        tmp_path / "src/z.py",
    )
    assert not inventory.contains_directory(tmp_path / "vendor")
    assert not inventory.contains_directory(tmp_path / ".git")
    assert not inventory.contains_directory(tmp_path / "node_modules")
    assert not inventory.contains_directory(tmp_path / "__pycache__")
    assert not inventory.contains_directory(tmp_path / ".pytest_cache")
    assert not inventory.contains_directory(tmp_path / "linked")


def test_inventory_prunes_nested_git_repositories_but_exempts_its_root(tmp_path: Path) -> None:
    """Nested Git roots stay visible while their foreign contents are excluded."""
    _touch(tmp_path, "owned.py")
    _touch(tmp_path, "nested-gitdir/.git/config")
    _touch(tmp_path, "nested-gitdir/.apm/instructions/foreign.instructions.md")
    _touch(tmp_path, "nested-gitfile/.apm/instructions/foreign.instructions.md")
    (tmp_path / "nested-gitfile" / ".git").write_text(
        "gitdir: ../.git/worktrees/nested-gitfile\n",
        encoding="utf-8",
    )

    inventory = CompileInventory.collect(tmp_path)

    assert inventory.nested_repository_roots == frozenset(
        {tmp_path / "nested-gitdir", tmp_path / "nested-gitfile"}
    )
    assert inventory.files_within(tmp_path) == (tmp_path / "owned.py",)
    assert inventory.nested_repository_root_for(
        tmp_path / "nested-gitdir/.apm/instructions/foreign.instructions.md"
    ) == (tmp_path / "nested-gitdir")
    assert inventory.nested_repository_root_for(tmp_path / "owned.py") is None

    nested_inventory = CompileInventory.collect(tmp_path / "nested-gitdir")
    assert nested_inventory.nested_repository_roots == frozenset()
    assert nested_inventory.files_within(tmp_path / "nested-gitdir") == (
        tmp_path / "nested-gitdir/.apm/instructions/foreign.instructions.md",
    )


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(root), *args],
        check=True,
        capture_output=True,
    )


def _ignored_project(root: Path) -> Path:
    """A git checkout whose public/ is ignored: one force-added file, one generated."""
    _git(root, "init", "-q")
    (root / ".gitignore").write_text("public/\nout/\n*.log\n", encoding="utf-8")
    _touch(root, "src/app.py")
    _touch(root, "public/tracked.html")
    _touch(root, "public/generated.html")
    _touch(root, "out/deep/page.html")
    _touch(root, "src/debug.log")
    _git(root, "add", ".gitignore", "src/app.py")
    _git(root, "add", "-f", "public/tracked.html")
    return root


def test_git_ignored_lists_untracked_ignored_paths_and_tracked_wins(tmp_path: Path) -> None:
    """#7446: wholly ignored folders come back whole; a tracked file is never ignored."""
    inventory = CompileInventory.collect(_ignored_project(tmp_path))

    ignored = inventory.git_ignored()

    assert ignored.covers_directory(("out",))
    assert ignored.covers_directory(("out", "deep"))
    assert ignored.covers_file(("out", "deep", "page.html"))
    assert ignored.covers_file(("public", "generated.html"))
    assert ignored.covers_file(("src", "debug.log"))
    assert not ignored.covers_file(("public", "tracked.html"))
    assert not ignored.covers_directory(("public",))
    assert not ignored.covers_file(("src", "app.py"))


def test_git_ignored_is_empty_outside_git_and_for_an_ignored_root(tmp_path: Path) -> None:
    """A project that is not a git repository, or sits in an ignored folder, keeps every file."""
    plain = tmp_path / "plain"
    _touch(plain, "public/index.html")
    assert not CompileInventory.collect(plain).git_ignored()

    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / ".gitignore").write_text("generated/\n", encoding="utf-8")
    _touch(repo, "generated/project/public/index.html")
    assert not CompileInventory.collect(repo / "generated" / "project").git_ignored()


def test_placement_skips_ignored_paths_with_one_git_spawn(tmp_path, monkeypatch) -> None:
    """Placement never counts an ignored, untracked file; git runs once per snapshot."""
    root = _ignored_project(tmp_path)
    spawns: list[list[str]] = []
    real_run = subprocess.run

    def counted(argv, *args, **kwargs):
        spawns.append(list(argv))
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", counted)
    inventory = CompileInventory.collect(root)
    optimizer = ContextOptimizer(str(root), inventory=inventory)

    files = {path.relative_to(inventory.root).as_posix() for path in optimizer._get_all_files()}
    ContextOptimizer(str(root), inventory=inventory)._get_all_files()

    assert files == {"public/tracked.html", "src/app.py"}
    assert [argv for argv in spawns if "ls-files" in argv] == spawns
    assert len(spawns) == 1, spawns
