"""#5838 slice 3: per-run work an install repeats is done once, with the same result."""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path
from types import CodeType, SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from apm_cli.compilation.inventory import CompileInventory
from apm_cli.deps.registry import config_loader
from apm_cli.primitives.discovery import clear_discovery_cache, discover_primitives
from apm_cli.utils import yaml_io

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-PERF-install-run-memos")]


def _count_calls(code: CodeType, action: Callable[[], object]) -> int:
    """Count calls of *code* while *action* runs, observing without patching."""
    calls = 0

    def profiler(frame, event, _arg):
        nonlocal calls
        if event == "call" and frame.f_code is code:
            calls += 1

    previous = sys.getprofile()
    sys.setprofile(profiler)
    try:
        action()
    finally:
        sys.setprofile(previous)
    return calls


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_discovery_walks_a_package_once_for_every_primitive_type(tmp_path: Path) -> None:
    _write(tmp_path / ".apm/agents/a.agent.md", "---\ndescription: A\n---\nagent\n")
    _write(tmp_path / ".apm/instructions/i.instructions.md", "---\napplyTo: '**'\n---\nrule\n")
    _write(tmp_path / ".apm/context/c.context.md", "context\n")
    clear_discovery_cache()
    found = []

    walks = _count_calls(
        CompileInventory.collect.__func__.__code__,
        lambda: found.append(discover_primitives(str(tmp_path))),
    )

    assert walks == 1
    names = sorted(p.file_path.name for p in found[0].all_primitives())
    assert names == ["a.agent.md", "c.context.md", "i.instructions.md"]


def test_registry_yaml_is_parsed_once_per_file_version(tmp_path: Path) -> None:
    workspace = tmp_path / "apm.yml"
    _write(workspace, "registries:\n  corp:\n    url: https://corp.example.com\n")
    results = []

    parses = _count_calls(
        yaml_io._bounded_load.__code__,
        lambda: results.extend(config_loader._load_yaml_registries(workspace) for _ in range(3)),
    )

    assert parses == 1
    assert results == [{"corp": "https://corp.example.com"}] * 3
    results[0]["corp"] = "https://changed.example.com"
    assert config_loader._load_yaml_registries(workspace) == {"corp": "https://corp.example.com"}

    _write(workspace, "registries:\n  other:\n    url: https://other.example.com/v2\n")
    assert config_loader._load_yaml_registries(workspace) == {
        "other": "https://other.example.com/v2"
    }


def test_global_hint_skips_the_apm_modules_walk_without_a_root_context_target() -> None:
    from apm_cli.core.scope import InstallScope
    from apm_cli.install.phases.finalize import _hint_global_root_context

    native = SimpleNamespace(name="GitHub Copilot", compile_family="vscode")
    native.include_scoped_in_user_root_context = False
    native.for_scope = MagicMock(return_value=native)
    ctx = MagicMock(scope=InstallScope.USER, dry_run=False, targets=[native])

    with patch(
        "apm_cli.compilation.user_root_context.discover_global_instructions",
        return_value=[SimpleNamespace(apply_to=None)],
    ) as walk:
        _hint_global_root_context(ctx)

    walk.assert_not_called()
    ctx.logger.info.assert_not_called()


def _lock(*repos: str):
    from apm_cli.deps.lockfile import LockedDependency, LockFile

    lock = LockFile()
    for repo in repos:
        lock.add_dependency(LockedDependency(repo_url=repo, resolved_commit="a" * 40))
    return lock


def _builds(action: Callable[[], object]) -> int:
    from apm_cli.deps.lockfile import LockFile

    return _count_calls(LockFile._from_validated_data.__func__.__code__, action)


def _repos(lock) -> list[str]:
    return sorted(dep.repo_url for dep in lock.dependencies.values())


def test_a_lockfile_version_is_built_once_and_each_read_is_independent(tmp_path: Path) -> None:
    from apm_cli.deps.lockfile import LockFile

    path = tmp_path / "apm.lock.yaml"
    path.write_text(_lock("owner/a", "owner/b").to_yaml(), encoding="utf-8")
    reads = []

    assert _builds(lambda: reads.extend(LockFile.read(path) for _ in range(5))) == 1
    assert [_repos(lock) for lock in reads] == [["owner/a", "owner/b"]] * 5
    reads[0].dependencies.clear()  # the object the build returned
    reads[1].dependencies.clear()  # a recalled copy
    assert reads[1] is not reads[2]
    assert _repos(reads[2]) == ["owner/a", "owner/b"]
    assert _repos(LockFile.read(path)) == ["owner/a", "owner/b"]

    from apm_cli.install.run_memos import reset_run_memos

    reset_run_memos()
    assert _builds(lambda: LockFile.read(path)) == 1


def test_a_read_after_an_apm_write_or_stage_sees_the_new_rows(tmp_path: Path) -> None:
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.deps.lockfile_write_authority import LockfileWriter, lockfile_write_scope

    path = tmp_path / "apm.lock.yaml"
    _lock("owner/a").write(path)
    assert _repos(LockFile.read(path)) == ["owner/a"]

    _lock("owner/a", "owner/b").write(path)
    assert _repos(LockFile.read(path)) == ["owner/a", "owner/b"]

    with lockfile_write_scope(LockfileWriter.INSTALL):
        _lock("owner/c").write(path)
        assert _repos(LockFile.read(path)) == ["owner/c"]
        _lock("owner/c", "owner/d").write(path)
        assert _repos(LockFile.read(path)) == ["owner/c", "owner/d"]
    assert _repos(LockFile.read(path)) == ["owner/c", "owner/d"]


def test_an_external_same_size_rewrite_is_read_again(tmp_path: Path) -> None:
    import os

    from apm_cli.deps.lockfile import LockFile

    path = tmp_path / "apm.lock.yaml"
    path.write_text(_lock("owner/aa").to_yaml(), encoding="utf-8")
    assert _repos(LockFile.read(path)) == ["owner/aa"]
    before = os.stat(path)

    with path.open("r+", encoding="utf-8") as handle:  # in place: same inode and size
        text = handle.read().replace("owner/aa", "owner/bb")
        handle.seek(0)
        handle.write(text)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 1))

    assert os.stat(path).st_ino == before.st_ino
    assert os.stat(path).st_size == before.st_size
    assert _repos(LockFile.read(path)) == ["owner/bb"]


def _rewrite_in_place_keeping_mtime(path: Path, old: str, new: str) -> None:
    import os

    before = os.stat(path)
    with path.open("r+", encoding="utf-8") as handle:  # same inode, same size
        text = handle.read().replace(old, new)
        handle.seek(0)
        handle.write(text)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))  # a coarse-mtime rewrite
    after = os.stat(path)
    assert (after.st_mtime_ns, after.st_size, after.st_ino) == (
        before.st_mtime_ns,
        before.st_size,
        before.st_ino,
    )


def test_a_same_size_rewrite_that_restores_the_mtime_is_read_again(tmp_path: Path) -> None:
    from apm_cli.deps.lockfile import LockFile

    lock_path = tmp_path / "apm.lock.yaml"
    lock_path.write_text(_lock("owner/aa").to_yaml(), encoding="utf-8")
    assert _repos(LockFile.read(lock_path)) == ["owner/aa"]
    _rewrite_in_place_keeping_mtime(lock_path, "owner/aa", "owner/bb")
    assert _repos(LockFile.read(lock_path)) == ["owner/bb"]

    workspace = tmp_path / "apm.yml"
    _write(workspace, "registries:\n  aa:\n    url: https://aa.example.com\n")
    assert config_loader._load_yaml_registries(workspace) == {"aa": "https://aa.example.com"}
    _rewrite_in_place_keeping_mtime(workspace, "aa", "bb")
    assert config_loader._load_yaml_registries(workspace) == {"bb": "https://bb.example.com"}


def test_an_apm_commit_forgets_the_read_it_replaces(tmp_path: Path) -> None:
    from apm_cli.deps import lockfile_read_memo
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.deps.lockfile_write_authority import LockfileWriter, lockfile_write_scope

    path = tmp_path / "apm.lock.yaml"
    with lockfile_write_scope(LockfileWriter.INSTALL):
        _lock("owner/a1").write(path)
    first = path.read_text(encoding="utf-8")
    assert _repos(LockFile.read(path)) == ["owner/a1"]

    with lockfile_write_scope(LockfileWriter.INSTALL):
        _lock("owner/b1").write(path)

    assert lockfile_read_memo.recall(path, "disk", first) is None
    assert _repos(LockFile.read(path)) == ["owner/b1"]


def test_a_home_change_between_reads_of_the_same_bytes_adopts_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apm_cli.deps.lockfile import LockFile

    path = tmp_path / "apm.lock.yaml"
    path.write_text(_lock("owner/a").to_yaml(), encoding="utf-8")
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path / "home-one"))
    assert _builds(lambda: LockFile.read(path)) == 1
    assert _builds(lambda: LockFile.read(path)) == 0

    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path / "home-two"))

    assert _builds(lambda: LockFile.read(path)) == 1


@pytest.mark.parametrize("replacement", ["directory", "link-to-directory"])
def test_a_lockfile_turned_non_regular_is_refused_on_the_next_read(
    tmp_path: Path, replacement: str
) -> None:
    import os

    from apm_cli.deps.lockfile import LockFile
    from apm_cli.deps.lockfile_regular import LockfileNotRegularError

    path = tmp_path / "apm.lock.yaml"
    path.write_text(_lock("owner/a").to_yaml(), encoding="utf-8")
    assert _repos(LockFile.read(path)) == ["owner/a"]

    path.unlink()
    if replacement == "directory":
        path.mkdir()
    else:
        if os.name == "nt":
            pytest.skip("needs POSIX symlinks")
        (tmp_path / "target").mkdir()
        path.symlink_to(tmp_path / "target", target_is_directory=True)

    with pytest.raises(LockfileNotRegularError):
        LockFile.read(path)
