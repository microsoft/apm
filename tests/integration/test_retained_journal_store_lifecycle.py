"""Installed-CLI proof: a retained install journal is named, never replayed or changed (#6470).

A recovery that cannot put every path back keeps the journal store as
``retained-*`` (or leaves the ``RETAINED`` marker in a ``deploy-*`` store when
the rename failed). Every command that reads the journal handles it the same
way on every run: it never replays, moves or deletes it, prints one named
diagnostic with its path and the next step, and otherwise behaves exactly as
without it.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-outcome.diagnostics_once", "P-LAW-outcome.status_matches_state"),
]

_NAME = "Retained install journal"
_SKILL = "---\nname: helper\ndescription: Retained-journal fixture.\n---\nHelp.\n"
_COMMANDS = (("install", "--no-policy"), ("deps", "list"))


def _tree(root: Path) -> dict[str, bytes | None]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes() if path.is_file() else None
        for path in sorted(root.rglob("*"))
    }


class _World:
    def __init__(self, tmp_path: Path, apm_binary_path: Path) -> None:
        self.isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
        factory = LocalPackageFactory(self.isolated.work_root)
        package = factory.create("helper", targets=("copilot",))
        factory.add_skill(package, "helper", _SKILL)
        self.project = factory.create("consumer", targets=("copilot",))
        factory.add_relative_dependency(self.project, package)
        self.env = {**self.isolated.subprocess_env(), "COLUMNS": "400"}
        self.runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)
        self.snapshots = self.isolated.config_root / "install-snapshots"

    def apm(self, *args: str) -> CommandResult:
        return self.runner.run(args, cwd=self.project.root, env=self.env)

    def retain(self, name: str) -> Path:
        """A store an earlier recovery kept: its marker, manifest and one copy."""
        store = self.snapshots / name
        (store / "copies").mkdir(parents=True, mode=0o700)
        os.chmod(self.snapshots, 0o700)
        os.chmod(store, 0o700)
        (store / "RETAINED").write_text("Deploy journal kept.\n", encoding="ascii")
        (store / "journal.jsonl").write_text('{"format": "apm-deploy-journal"}\n', "ascii")
        (store / "copies" / "0").write_bytes(b"the only copy of a file recovery kept\n")
        return store


@pytest.mark.parametrize("name", ["retained-0123abcd", "deploy-0123abcd"])
def test_install_names_a_retained_store_once_and_leaves_it_alone_on_every_run(
    tmp_path: Path, apm_binary_path: Path, name: str
) -> None:
    """install twice: exit 0 each time, the store byte-identical, named once per command."""
    world = _World(tmp_path, apm_binary_path)
    assert world.apm("install", "--no-policy").returncode == 0
    store = world.retain(name)
    kept = _tree(store)
    for _ in range(2):
        result = world.apm("install", "--no-policy")
        out = result.stdout + result.stderr
        assert result.returncode == 0, out
        assert out.count(_NAME) == 1, out
        assert str(store) in out, out
        assert "delete the directory" in out.split(_NAME, 1)[1], out
        assert "An interrupted" not in out, out
        assert _tree(store) == kept, "install changed the retained store"


@pytest.mark.parametrize("name", ["retained-0123abcd", "deploy-0123abcd"])
def test_a_reader_names_it_only_where_its_gate_reads_the_journal(
    tmp_path: Path, apm_binary_path: Path, name: str
) -> None:
    """deps list: silent on an unmarked project, named once where an install left its marker;
    the reader's journal scan skips a kept ``deploy-*`` store as replay does."""
    world = _World(tmp_path, apm_binary_path)
    assert world.apm("install", "--no-policy").returncode == 0
    store = world.retain(name)
    kept = _tree(store)
    quiet = world.apm("deps", "list")
    assert quiet.returncode == 0, quiet.stdout + quiet.stderr
    assert _NAME not in quiet.stdout + quiet.stderr
    (world.project.root / "apm_modules" / ".apm-install-unfinished").write_bytes(b"")
    for _ in range(2):
        result = world.apm("deps", "list")
        out = result.stdout + result.stderr
        assert result.returncode == 0, out
        assert out.count(_NAME) == 1, out
        assert str(store) in out, out
        assert _tree(store) == kept, "deps list changed the retained store"


def test_deps_update_names_it_once_through_the_same_replay(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """deps update reaches the replay install runs: the same one line, the store untouched."""
    world = _World(tmp_path, apm_binary_path)
    assert world.apm("install", "--no-policy").returncode == 0
    store = world.retain("retained-0123abcd")
    kept = _tree(store)
    result = world.apm("deps", "update")
    out = result.stdout + result.stderr
    assert result.returncode == 0, out
    assert out.count(_NAME) == 1 and str(store) in out, out
    assert _tree(store) == kept, "deps update changed the retained store"


def test_no_retained_store_prints_nothing_new(tmp_path: Path, apm_binary_path: Path) -> None:
    """Control: a normal journal-free run names nothing."""
    world = _World(tmp_path, apm_binary_path)
    for args in _COMMANDS:
        result = world.apm(*args)
        assert result.returncode == 0, result.stdout + result.stderr
        assert _NAME not in result.stdout + result.stderr
