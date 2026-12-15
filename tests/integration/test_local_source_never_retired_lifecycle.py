"""Installed-CLI proof: a local dependency's own source is never retired.

A local dependency whose folder already sits where a harness reads it
(``path: ./.claude/skills/review``) deploys onto itself. Switching the
manifest targets away from that harness must release the in-place claim,
never delete the folder: it is the user's only copy of the package.
A normal deployed copy elsewhere is still cleaned on the same switch.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.requires_e2e_mode,
    pytest.mark.promise("P-LAW-ownership.preserve_unowned", "P-INV-I7"),
]

_SOURCE = ".claude/skills/review"
_COPY = ".agents/skills/review"


def _evidence(result: CommandResult) -> str:
    return f"command={result.command!r}\nstdout={result.stdout!r}\nstderr={result.stderr!r}"


def _tree(root: Path) -> dict[str, bytes | None]:
    return {
        path.relative_to(root).as_posix(): (path.read_bytes() if path.is_file() else None)
        for path in sorted(root.rglob("*"))
    }


class _World:
    def __init__(self, tmp_path: Path, apm_binary_path: Path, source_rel: str = _SOURCE) -> None:
        self.isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
        self.root = self.isolated.work_root / "project"
        self.source_rel = source_rel
        source = self.root / source_rel
        (source / "resources").mkdir(parents=True)
        (source / "SKILL.md").write_bytes(b"---\nname: review\ndescription: Review\n---\nBody\n")
        (source / "resources" / "notes.txt").write_bytes(b"keep me\n")
        self.runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)
        self.env = self.isolated.subprocess_env()

    def manifest(self, target: str) -> None:
        (self.root / "apm.yml").write_text(
            f"name: consumer\nversion: 1.0.0\ntargets: [{target}]\n"
            f"dependencies:\n  apm:\n    - path: ./{self.source_rel}\n",
            encoding="ascii",
        )

    def apm(self, *args: str) -> CommandResult:
        result = self.runner.run((*args, "--no-policy"), cwd=self.root, env=self.env)
        assert result.returncode == 0, _evidence(result)
        return result

    def source(self) -> dict[str, bytes | None]:
        return _tree(self.root / self.source_rel)


def test_switching_targets_away_keeps_an_in_place_local_source(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """targets claude -> copilot: the in-place source survives byte-identical."""
    world = _World(tmp_path, apm_binary_path)
    world.manifest("claude")
    world.apm("install")
    original = world.source()
    assert original, "the source skill must exist before the switch"

    world.manifest("copilot")
    switched = world.apm("install")

    assert world.source() == original, _evidence(switched)
    assert (world.root / _COPY / "SKILL.md").is_file(), _evidence(switched)
    # The summary never reports the kept source as cleaned.
    assert f"  - {_SOURCE}/" not in switched.stdout.splitlines(), _evidence(switched)


def test_switching_back_still_cleans_a_deployed_copy(tmp_path: Path, apm_binary_path: Path) -> None:
    """Inverse control: copilot -> claude still retires the .agents copy, keeps the source."""
    world = _World(tmp_path, apm_binary_path)
    world.manifest("copilot")
    world.apm("install")
    assert (world.root / _COPY / "SKILL.md").is_file()
    original = world.source()

    world.manifest("claude")
    switched = world.apm("install")

    assert not (world.root / _COPY).exists(), _evidence(switched)
    assert world.source() == original, _evidence(switched)


def test_lock_then_switch_keeps_an_in_place_local_source(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """`apm lock` after the switch, then install: the in-place source still survives."""
    world = _World(tmp_path, apm_binary_path)
    world.manifest("claude")
    world.apm("install")
    original = world.source()

    world.manifest("copilot")
    world.apm("lock")
    switched = world.apm("install")

    assert world.source() == original, _evidence(switched)


def test_a_source_in_the_shared_agents_folder_survives_a_switch_away(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Parity: a local dep in .agents/skills/ (copilot) survives targets copilot -> claude."""
    world = _World(tmp_path, apm_binary_path, source_rel=_COPY)
    world.manifest("copilot")
    world.apm("install")
    original = world.source()
    assert original, "the source skill must exist before the switch"

    world.manifest("claude")
    switched = world.apm("install")

    assert world.source() == original, _evidence(switched)
    assert (world.root / _SOURCE / "SKILL.md").is_file(), _evidence(switched)
    assert f"  - {_COPY}/" not in switched.stdout.splitlines(), _evidence(switched)
