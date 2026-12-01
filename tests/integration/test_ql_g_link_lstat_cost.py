"""QL measurement (#5598 cost): lstat count of `apm install -g` deploying N skills in N dirs,
with ~/.claude a plain directory vs a user-owned link. Prints a MEASURE line; asserts only
that both installs succeed (the numbers are evidence, not a budget)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml
from tests.fixtures.perf.counters import counted_env, read_spawn_log
from tests.integration._install_audit_replay_kit import ReplayWorld, write

pytestmark = [pytest.mark.integration, pytest.mark.requires_apm_binary,
              pytest.mark.skipif(sys.platform == "win32", reason="posix links")]


def _skills_package(root: Path, n: int) -> None:
    write(root / "apm.yml", "name: p\nversion: 1.0.0\n")
    for i in range(n):
        write(root / ".apm" / "skills" / f"s{i:02d}" / "SKILL.md",
              f"---\nname: s{i:02d}\ndescription: skill {i}\n---\nbody {i}\n")


@pytest.mark.parametrize("n", [1, 50])
@pytest.mark.parametrize("linked", [False, True], ids=["plain", "linked-claude"])
def test_measure_g_install_lstat(tmp_path: Path, apm_binary_path: Path, linked: bool, n: int):
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home = world.isolated.home
    package = world.isolated.package_root / "p"
    _skills_package(package, n)
    dump_yaml({"name": "user", "version": "1.0.0", "targets": ["claude"],
               "dependencies": {"apm": [str(package)]}}, world.isolated.config_root / "apm.yml")
    if linked:
        real = home / "dotfiles" / "claude"
        real.mkdir(parents=True)
        os.symlink(real, home / ".claude", target_is_directory=True)
    else:
        (home / ".claude").mkdir(parents=True, exist_ok=True)
    log = tmp_path / "spawn.log"
    result = subprocess.run([str(apm_binary_path), "install", "-g"], cwd=home,
                            env=counted_env(world.env, log), capture_output=True, text=True)
    counts = read_spawn_log(log)
    skills = sorted(p for p in (home / ".claude" / "skills").rglob("SKILL.md")) if (home / ".claude" / "skills").exists() else []
    print("MEASURE " + json.dumps({"linked": linked, "n": n, "exit": result.returncode,
                                   "deployed_skill_files": len(skills), "fs": counts["fs"]}))
    assert result.returncode == 0, result.stdout + result.stderr
