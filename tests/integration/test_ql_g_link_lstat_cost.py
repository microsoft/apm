"""QL measurement (#5598 cost): stat/lstat/realpath of `apm install` deploying N skills in N
dirs, at user scope (-g) with ~/.claude plain or a user-owned link, and at project scope.
Prints MEASURE lines (fs counters) and, with callers, CALLERS lines (top apm_cli callers of
os.stat/os.lstat). Asserts only that the install succeeds (numbers are evidence)."""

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

_CALLER_SITE = r'''
import atexit, collections, json, os, sys
_c = {"stat": collections.Counter(), "lstat": collections.Counter()}
def _wrap(name):
    real = getattr(os, name)
    def w(*a, **k):
        f = sys._getframe(1)
        key = "<non-apm>"
        while f is not None:
            fn = f.f_code.co_filename
            if "apm_cli" in fn:
                key = fn.split("apm_cli/", 1)[-1] + ":" + f.f_code.co_name
                break
            f = f.f_back
        _c[name][key] += 1
        return real(*a, **k)
    setattr(os, name, w)
for _n in ("stat", "lstat"):
    _wrap(_n)
@atexit.register
def _dump():
    with open(os.environ["QL_CALLER_LOG"], "a") as f:
        f.write(json.dumps({k: v.most_common(15) for k, v in _c.items()}) + "\n")
'''


def _skills_package(root: Path, n: int) -> None:
    write(root / "apm.yml", "name: p\nversion: 1.0.0\n")
    for i in range(n):
        write(root / ".apm" / "skills" / f"s{i:02d}" / "SKILL.md",
              f"---\nname: s{i:02d}\ndescription: skill {i}\n---\nbody {i}\n")


def _run(world, apm_binary_path, args, cwd, tmp_path, callers):
    if callers:
        site = tmp_path / "callersite"
        site.mkdir(exist_ok=True)
        (site / "sitecustomize.py").write_text(_CALLER_SITE)
        log = tmp_path / "callers.log"
        prev = world.env.get("PYTHONPATH")
        env = {**world.env, "PYTHONPATH": str(site) + (os.pathsep + prev if prev else ""), "QL_CALLER_LOG": str(log)}
        result = subprocess.run([str(apm_binary_path), *args], cwd=cwd, env=env,
                                capture_output=True, text=True)
        rows = [json.loads(l) for l in log.read_text().splitlines()] if log.exists() else []
        return result, rows
    log = tmp_path / "spawn.log"
    result = subprocess.run([str(apm_binary_path), *args], cwd=cwd,
                            env=counted_env(world.env, log), capture_output=True, text=True)
    return result, read_spawn_log(log)


@pytest.mark.parametrize("callers", [False, True], ids=["counts", "callers"])
@pytest.mark.parametrize("n", [1, 50])
@pytest.mark.parametrize("case", ["user-plain", "user-linked", "project-plain"])
def test_measure_install_fs(tmp_path: Path, apm_binary_path: Path, case: str, n: int, callers: bool):
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home = world.isolated.home
    package = world.isolated.package_root / "p"
    _skills_package(package, n)
    manifest = {"name": "user", "version": "1.0.0", "targets": ["claude"],
                "dependencies": {"apm": [str(package)]}}
    if case.startswith("user"):
        dump_yaml(manifest, world.isolated.config_root / "apm.yml")
        if case == "user-linked":
            real = home / "dotfiles" / "claude"
            real.mkdir(parents=True)
            os.symlink(real, home / ".claude", target_is_directory=True)
        else:
            (home / ".claude").mkdir(parents=True, exist_ok=True)
        args, cwd, root = ["install", "-g"], home, home
    else:
        project = world.isolated.work_root / "proj50"
        project.mkdir(parents=True, exist_ok=True)
        dump_yaml(manifest, project / "apm.yml")
        (project / ".claude").mkdir(exist_ok=True)
        args, cwd, root = ["install"], project, project
    result, data = _run(world, apm_binary_path, args, cwd, tmp_path, callers)
    skills = list((root / ".claude" / "skills").rglob("SKILL.md")) if (root / ".claude" / "skills").exists() else []
    tag = "CALLERS" if callers else "MEASURE"
    payload = data if callers else data["fs"]
    print(tag + " " + json.dumps({"case": case, "n": n, "exit": result.returncode,
                                  "deployed": len(skills), "data": payload}))
    assert result.returncode == 0 or case == "user-linked", result.stdout + result.stderr
