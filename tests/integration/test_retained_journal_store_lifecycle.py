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
# Every command run twice: install replays journals, deps list is gated on them.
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
def test_a_retained_store_is_named_once_and_left_alone_on_every_run(
    tmp_path: Path, apm_binary_path: Path, name: str
) -> None:
    """install and deps list, twice each: same exit, store byte-identical, named once."""
    world = _World(tmp_path, apm_binary_path)
    assert world.apm("install", "--no-policy").returncode == 0
    store = world.retain(name)
    kept = _tree(store)
    for args in _COMMANDS:
        codes = []
        for _ in range(2):
            result = world.apm(*args)
            out = result.stdout + result.stderr
            codes.append(result.returncode)
            assert out.count(_NAME) == 1, f"{args}: {out}"
            assert str(store) in out, f"{args}: {out}"
            assert "delete" in out.split(_NAME, 1)[1], f"{args}: no next step: {out}"
            assert _tree(store) == kept, f"{args} changed the retained store"
        assert codes == [0, 0], f"{args}: exit codes {codes}"


def test_no_retained_store_prints_nothing_new(tmp_path: Path, apm_binary_path: Path) -> None:
    """Control: without a retained store no command names one."""
    world = _World(tmp_path, apm_binary_path)
    for args in _COMMANDS:
        result = world.apm(*args)
        assert result.returncode == 0, result.stdout + result.stderr
        assert _NAME not in result.stdout + result.stderr
