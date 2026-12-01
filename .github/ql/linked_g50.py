"""Probe only: install -g of 50 skills with ~/.claude plain vs a user-owned link (counts)."""
import json, os, shutil, sys, tempfile
from pathlib import Path
sys.path.insert(0, os.getcwd())
from apm_cli.utils.yaml_io import dump_yaml
from tests.fixtures.perf import serve_offline
from tests.fixtures.perf.count_budgets import flatten
from tests.fixtures.perf.counters import run_counted

for variant in ("plain", "linked"):
    work = Path(tempfile.mkdtemp(prefix="apm-perf-", dir="/tmp"))
    with serve_offline((), work / "world") as world:
        iso = world.isolated
        pkg = iso.package_root / "skills50"
        pkg.mkdir(parents=True)
        (pkg / "apm.yml").write_text("name: skills50\nversion: 1.0.0\n")
        for i in range(50):
            d = pkg / ".apm" / "skills" / f"s{i:02d}"
            d.mkdir(parents=True)
            (d / "SKILL.md").write_text(f"---\nname: s{i:02d}\ndescription: skill {i}\n---\nBody {i}.\n")
        if variant == "linked":
            real = iso.home / "dotfiles" / "claude"
            real.mkdir(parents=True)
            os.symlink(real, iso.home / ".claude", target_is_directory=True)
        else:
            (iso.home / ".claude").mkdir(parents=True, exist_ok=True)
        dump_yaml({"name": "u", "version": "1.0.0", "targets": ["claude"],
                   "dependencies": {"apm": [str(pkg)]}}, iso.config_root / "apm.yml")
        world.reset_traffic()
        result, counts = run_counted([sys.executable, "-m", "apm_cli.cli", "install", "-g"],
                                     cwd=iso.home, env={**world.env, "APM_GITHUB_AUTH_FIRST": "0"},
                                     log=work / "c.jsonl")
        deployed = len(list((iso.home / ".claude" / "skills").glob("*/SKILL.md")))
        print("VARIANT " + json.dumps({"variant": variant, "exit": result.returncode,
                                       "deployed": deployed,
                                       "counts": flatten(counts, world.traffic().as_dict())}))
        if result.returncode:
            print("STDERR " + result.stderr[-1500:].replace("\n", " | "))
    shutil.rmtree(work, ignore_errors=True)
