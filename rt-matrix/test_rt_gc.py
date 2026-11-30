"""R63 G-C: a Claude+Antigravity hook package with Glob, mcp__.* and run_.* matchers.

Antigravity skips ONLY each unmappable entry with an exact [!] warning, keeps the mappable entries, exits 0.
Claude and every other target are byte-identical (exit code + deployed tree) to v0.39.2.
Needs RT_REF_REPO (a v0.39.2 checkout with its own .venv). Run:
RT_REPO=<train> RT_REF_REPO=<v0.39.2> <venv>/bin/python -m pytest test_rt_gc.py -p no:xdist -rA
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(os.environ["RT_REPO"]).resolve()
REF = Path(os.environ.get("RT_REF_REPO", "")).resolve() if os.environ.get("RT_REF_REPO") else None
sys.path.insert(0, str(REPO))
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment  # noqa: E402

MATCHERS = {"Bash": "ok_bash", "Glob": "bad_glob", "mcp__.*": "bad_mcp", "run_.*": "bad_run"}
ROOTS = {"claude": ".claude", "antigravity": ".agents", "cursor": ".cursor", "codex": ".codex",
         "gemini": ".gemini", "windsurf": ".windsurf", "copilot": ".github"}


def _world(tmp: Path, targets: tuple[str, ...], python: str):
    iso = IsolatedApmEnvironment.create(tmp, base_env=dict(os.environ))
    env = iso.subprocess_env(overrides={"NO_COLOR": "1", "COLUMNS": "200"})
    for v in ("CI", "GITHUB_ACTIONS"):
        env.pop(v, None)
    pk = iso.package_root / "gcpkg"
    (pk / ".apm/skills/s").mkdir(parents=True)
    (pk / "apm.yml").write_text("name: gcpkg\nversion: 1.0.0\n")
    (pk / ".apm/skills/s/SKILL.md").write_text("---\nname: s\ndescription: s\n---\nb\n")
    (pk / "hooks/scripts").mkdir(parents=True)
    entries = []
    for m, name in MATCHERS.items():
        (pk / f"hooks/scripts/{name}.py").write_text("print('ok')\n")
        entries.append({"matcher": m, "hooks": [{"type": "command",
                        "command": f"python3 ${{CLAUDE_PLUGIN_ROOT}}/hooks/scripts/{name}.py"}]})
    (pk / "hooks/hooks.json").write_text(json.dumps({"hooks": {"PreToolUse": entries}}, indent=2))
    proj = iso.work_root / "proj"
    proj.mkdir()
    for t in targets:
        (proj / ROOTS[t]).mkdir(exist_ok=True)
    (proj / "apm.yml").write_text(f"name: p\nversion: 1.0.0\ntargets: [{', '.join(targets)}]\n"
                                  f"dependencies:\n  apm:\n    - {json.dumps(str(pk))}\n")
    cp = subprocess.run([python, "-m", "apm_cli.cli", "install", "--no-policy"], cwd=proj, env=env,
                        capture_output=True, text=True, timeout=180)
    return proj, cp


def _tree(proj: Path, targets) -> dict[str, bytes]:
    out = {}
    for t in targets:
        root = proj / ROOTS[t]
        for f in sorted(root.rglob("*")):
            if f.is_file():
                out[str(f.relative_to(proj))] = f.read_bytes()
    return out


def _both(tmp: Path, targets):
    if REF is None:
        pytest.skip("LIMITATION: RT_REF_REPO (v0.39.2) not provided")
    head = _world(tmp / "head", targets, sys.executable)
    ref = _world(tmp / "ref", targets, str(REF / ".venv/bin/python"))
    return head, ref


@pytest.mark.parametrize("target", ["claude", "cursor", "codex", "gemini", "windsurf", "copilot"])
def test_GC_target_byte_identical_to_v0392(tmp_path, target):
    (hp, hc), (rp, rc) = _both(tmp_path, (target,))
    ht, rt = _tree(hp, (target,)), _tree(rp, (target,))
    diff = sorted(k for k in set(ht) | set(rt) if ht.get(k) != rt.get(k))
    print("EVIDENCE " + json.dumps({"cell": f"GC-{target}", "exit_head": hc.returncode, "exit_ref": rc.returncode,
                                    "diff_files": diff[:8]}))
    assert hc.returncode == rc.returncode, f"exit {hc.returncode} != v0.39.2 {rc.returncode}\n" + (hc.stdout + hc.stderr)[-800:]
    assert not diff, f"deployed bytes differ from v0.39.2: {diff}"


def _antigravity_checks(proj: Path, cp) -> list[str]:
    msgs = []
    out = cp.stdout + cp.stderr
    if cp.returncode != 0:
        msgs.append(f"exit {cp.returncode}, expected 0")
    hooks = (proj / ".agents/hooks.json").read_text() if (proj / ".agents/hooks.json").exists() else ""
    if "ok_bash" not in hooks or "run_command" not in hooks:
        msgs.append("mappable Bash entry not kept as run_command")
    for m, name in MATCHERS.items():
        if m == "Bash":
            continue
        if name in hooks:
            msgs.append(f"unmappable entry {m} deployed")
        lines = [ln for ln in out.splitlines() if "[!]" in ln and m in ln]
        block = " ".join(lines)
        if not lines:
            msgs.append(f"no [!] warning naming matcher {m}")
            continue
        if "gcpkg" not in block:
            msgs.append(f"warning for {m} does not name the package")
        if "not supported by antigravity" not in block.lower():
            msgs.append(f"warning for {m} lacks 'not supported by Antigravity'")
        if "targets-matrix" not in block:
            msgs.append(f"warning for {m} lacks the targets-matrix link")
        if re.search(r"\bremov", block, re.I):
            msgs.append(f"warning for {m} tells the user to remove it")
    return msgs


def test_GC_antigravity_skips_only_unmappable(tmp_path):
    proj, cp = _world(tmp_path / "head", ("antigravity",), sys.executable)
    msgs = _antigravity_checks(proj, cp)
    print("EVIDENCE " + json.dumps({"cell": "GC-antigravity", "exit": cp.returncode,
          "warn": [ln.strip()[:220] for ln in (cp.stdout + cp.stderr).splitlines() if "[!]" in ln or "[x]" in ln][:6]}))
    assert not msgs, "; ".join(msgs) + "\n" + (cp.stdout + cp.stderr)[-1500:]


def test_GC_claude_plus_antigravity_one_install(tmp_path):
    (hp, hc), (rp, rc) = _both(tmp_path, ("claude", "antigravity"))
    msgs = _antigravity_checks(hp, hc)
    ht, rt = _tree(hp, ("claude",)), _tree(rp, ("claude",))
    diff = sorted(k for k in set(ht) | set(rt) if ht.get(k) != rt.get(k))
    if diff:
        msgs.append(f"claude bytes differ from v0.39.2: {diff}")
    print("EVIDENCE " + json.dumps({"cell": "GC-claude+antigravity", "exit_head": hc.returncode,
                                    "exit_ref": rc.returncode, "claude_diff": diff[:6]}))
    assert not msgs, "; ".join(msgs) + "\n" + (hc.stdout + hc.stderr)[-1500:]
