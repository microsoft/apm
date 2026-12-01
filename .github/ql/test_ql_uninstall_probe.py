"""Probe only (QL delta R198): count `apm uninstall` of a 50-skill package, project, -g, linked -g."""

from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml
from tests.fixtures.perf import serve_offline
from tests.fixtures.perf.count_budgets import flatten
from tests.fixtures.perf.counters import run_counted
from tests.integration.test_perf_count_budgets import _skills_package

_ENV = {"APM_GITHUB_AUTH_FIRST": "0"}


def _journey(work: Path, apm: list[str], kind: str) -> dict:
    with serve_offline((), work / f"world-{kind}") as world:
        iso = world.isolated
        package = _skills_package(iso.package_root / "skills50")
        manifest = {
            "name": "skills50-user",
            "version": "1.0.0",
            "targets": ["claude"],
            "dependencies": {"apm": [str(package)]},
        }
        if kind == "project":
            cwd = root = iso.work_root / "project"
            (cwd / ".claude").mkdir(parents=True)
            skills = cwd / ".claude" / "skills"
            scope: tuple[str, ...] = ()
        else:
            cwd, root = iso.home, iso.config_root
            if kind == "linked":
                dot = iso.home / "dotfiles" / "claude"
                dot.mkdir(parents=True)
                (iso.home / ".claude").symlink_to(dot, target_is_directory=True)
                skills = dot / "skills"
            else:
                (iso.home / ".claude").mkdir(parents=True, exist_ok=True)
                skills = iso.home / ".claude" / "skills"
            scope = ("-g",)
        root.mkdir(parents=True, exist_ok=True)
        dump_yaml(manifest, root / "apm.yml")
        env = {**world.env, **_ENV}
        inst, _ = run_counted([*apm, "install", *scope], cwd=cwd, env=env, log=work / f"i-{kind}.jsonl")
        assert inst.returncode == 0, inst.stdout[-2000:] + inst.stderr[-2000:]
        assert len(list(skills.glob("*/SKILL.md"))) == 50
        world.reset_traffic()
        res, counts = run_counted(
            [*apm, "uninstall", *scope, str(package)], cwd=cwd, env=env, log=work / f"u-{kind}.jsonl"
        )
        out = res.stdout[-3000:] + res.stderr[-3000:]
        left = len(list(skills.glob("*/SKILL.md"))) if skills.exists() else 0
        return {"rc": res.returncode, "left": left, "out": out, "obs": flatten(counts, world.traffic().as_dict())}


@pytest.mark.parametrize("kind", ["project", "global", "linked"])
def test_ql_uninstall_probe(kind: str, apm_engine_command) -> None:
    work = Path(tempfile.mkdtemp(prefix="apm-perf-", dir="/tmp"))
    try:
        r = _journey(work, list(apm_engine_command), kind)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    name = {"project": "uninstall-50-skills", "global": "uninstall-g-50-skills", "linked": "uninstall-g-50-skills-linked"}[kind]
    assert r["rc"] == 0, r["out"]
    assert r["left"] == 0, f"{r['left']} skills left:\n{r['out']}"
    pytest.fail("MEASURED " + json.dumps({name: r["obs"]}, sort_keys=True))
