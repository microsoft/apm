"""Cloud F cross-version legs for #7352 / PR #7389 (exec replay), by run.

Real binaries: XVER_OLD (v1.0.0 release) and XVER_NEW (the RC). The world is the PR's own
fixture (tree-10 + one 0o755 skill script), project scope, org policy ON (block), CI=1,
APM_INSTALL_FAST_PATH=trace. Every run: rc/stdout/stderr apart, a bytes+mode snapshot of the
project before/after, record counts by version, the I6/I8/I9 output oracle, and every
printed "Run '...'" hint executed verbatim. Log: XVER_LOG (jsonl).
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from tests.fixtures.perf import serve_offline
from tests.integration.test_install_exec_replay import _POLICY, _world
from tests.integration.test_install_umask_replay import _deployed
from tests.utils.lifecycle_evidence import output_violations

OLD = os.environ.get("XVER_OLD", "")
NEW = os.environ.get("XVER_NEW", "")
LOG = os.environ.get("XVER_LOG", "")
_FAST = "[i] install fast path: "
_HINT = re.compile(r"[Rr]un '(apm .+?)'(?= again| to |, then|[.,;)]|\s*$)", re.M)
# "Approve for everyone: apm approve X  |  This run only: --flag": the command ends at "  |".
_HINT2 = re.compile(r"^\s*Approve for everyone: (apm .+?)(?=\s{2,}\||\s*$)", re.M)
HINTS: list[tuple[str, str]] = []

pytestmark = [pytest.mark.skipif(os.name == "nt", reason="POSIX modes")]


class _R:
    def __init__(self, cmd, cp, cwd):
        self.command, self.returncode, self.stdout, self.stderr, self.cwd = (
            tuple(cmd), cp.returncode, cp.stdout, cp.stderr, cwd)


def _snap(project: Path) -> dict[str, tuple[str, int]]:
    import hashlib
    out = {}
    for p in sorted(project.rglob("*")):
        if p.is_file() and not p.is_symlink():
            out[p.relative_to(project).as_posix()] = (
                hashlib.sha256(p.read_bytes()).hexdigest(), stat.S_IMODE(p.stat().st_mode))
    return out


def _records(cache: Path) -> dict[str, int]:
    counts: dict[str, int] = {}
    for path in (cache / "deploy_v1" / "records").rglob("*.json"):
        v = str(json.loads(path.read_text(encoding="utf-8")).get("v"))
        counts[v] = counts.get(v, 0) + 1
    return counts


def _run(leg, label, apm, args, project, env, umask, cache, ci=True):
    before = _snap(project)
    cmd = [apm, *args]
    cp = subprocess.run(["sh", "-c", f'umask {umask}; exec "$0" "$@"', *cmd], cwd=project,
                        env={**{k: v for k, v in env.items() if k != "CI"}, "APM_INSTALL_FAST_PATH": "trace",
                             **({"CI": "1"} if ci else {})},
                        capture_output=True, text=True, timeout=600)
    res = _R(cmd, cp, project)
    after = _snap(project)
    decisions = [l[len(_FAST):] for l in cp.stderr.splitlines() if l.lower().startswith(_FAST)]
    viol = [f"{v.law}: {v.message}" for v in output_violations(tuple(args), res, env)]
    changed = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
    rec = {"leg": leg, "step": label, "bin": "old" if apm == OLD else "new", "argv": args,
           "rc": cp.returncode, "stdout": cp.stdout, "stderr": cp.stderr, "decision": decisions,
           "violations": viol, "changed": changed, "records": _records(cache)}
    if LOG:
        with open(LOG, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, sort_keys=True) + "\n")
    assert not viol, f"{leg}/{label}: output oracle {viol}"
    text = cp.stdout + "\n" + cp.stderr
    for printed in [*_HINT.findall(text), *_HINT2.findall(text)]:
        if (apm, printed) not in HINTS:
            HINTS.append((apm, printed))
    return rec, after


def _hints(leg, project, env, umask, cache):
    """After the leg's own assertions: each printed hint VERBATIM with the binary that printed
    it, then the `apm install` the approve output prints, which must no longer park what the
    hint approved. Run as a developer would (no CI=1: under CI the install is --frozen)."""
    for apm, printed in list(HINTS):
        argv = shlex.split(printed)
        assert argv[0] == "apm", printed
        rec, _ = _run(leg, f"hint {printed}", apm, argv[1:], project, env, umask, cache, ci=False)
        assert rec["rc"] == 0, (printed, rec["stderr"][-800:])
        again, _ = _run(leg, "hint-rerun install", apm, ["install"], project, env, umask, cache, ci=False)
        assert again["rc"] == 0
        m = re.match(r"apm approve (\S+)$", printed)
        if m:
            assert f"from transitive package {m.group(1)}" not in again["stdout"], again["stdout"][-800:]
    HINTS.clear()


def _setup(tmp_path: Path):
    tree = _world(tmp_path)
    world_cm = serve_offline(tree, tmp_path / "world")
    world = world_cm.__enter__()
    policy = tmp_path / "org-policy.yml"
    policy.write_text(_POLICY, encoding="ascii")
    world.env = {**world.env, "APM_POLICY_SOURCE": str(policy)}
    project = tmp_path / "project"
    shutil.copytree(tree.project, project)
    return world_cm, world, project


def _script(project: Path) -> str:
    deployed = _deployed(project)
    (rel,) = [r for rels in deployed.values() for r in rels if r.endswith("/scripts/run.sh")]
    return rel


@pytest.mark.parametrize("umask", ["0022", "0002"])
def test_x1_old_writes_rc_reads(tmp_path: Path, umask: str) -> None:
    cm, world, project = _setup(tmp_path)
    try:
        c = world.cache_dir
        r0, full = _run("X1", "old-full", OLD, ["install"], project, world.env, umask, c)
        assert r0["rc"] == 0
        script = _script(project)
        want = 0o755 & ~int(umask, 8)
        assert full[script][1] == want, oct(full[script][1])
        r1, s1 = _run("X1", "rc-1", NEW, ["install"], project, world.env, umask, c)
        assert r1["rc"] == 0 and r1["decision"] and r1["decision"][0].startswith("full run"), r1["decision"]
        assert s1 == full, r1["changed"]
        r2, s2 = _run("X1", "rc-2", NEW, ["install"], project, world.env, umask, c)
        assert r2["rc"] == 0
        assert r2["decision"] == ["no-op (desired state already deployed)"], r2["decision"]
        assert s2 == full, r2["changed"]
        _hints("X1", project, world.env, umask, c)
    finally:
        cm.__exit__(None, None, None)


@pytest.mark.parametrize("umask", ["0022", "0002"])
def test_x2_rc_writes_old_reads_then_x3(tmp_path: Path, umask: str) -> None:
    cm, world, project = _setup(tmp_path)
    try:
        c = world.cache_dir
        r0, full = _run("X2", "rc-full", NEW, ["install"], project, world.env, umask, c)
        assert r0["rc"] == 0
        script = _script(project)
        want = 0o755 & ~int(umask, 8)
        assert full[script][1] == want
        r1, s1 = _run("X2", "old-1", OLD, ["install"], project, world.env, umask, c)
        assert r1["rc"] == 0 and s1 == full, r1["changed"]
        r2, s2 = _run("X2", "old-2", OLD, ["install"], project, world.env, umask, c)
        assert r2["rc"] == 0 and s2 == full, r2["changed"]
        # X3: delete the exec package's files; v1.0.0 installs on the RC cache.
        owner = next(rels for rels in _deployed(project).values() if script in rels)
        for rel in owner:
            (project / rel).unlink()
        r3, s3 = _run("X3", "old-restore", OLD, ["install"], project, world.env, umask, c)
        assert r3["rc"] == 0 and s3 == full, (r3["changed"], r3["decision"])
        r4, s4 = _run("X3", "rc-after", NEW, ["install"], project, world.env, umask, c)
        assert r4["rc"] == 0 and s4 == full, r4["changed"]
        _hints("X2X3", project, world.env, umask, c)
    finally:
        cm.__exit__(None, None, None)
