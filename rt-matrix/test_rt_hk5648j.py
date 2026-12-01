"""#5648 killed-write replay containment matrix (QL priority) + e9abd204's cycle shapes.

A v2 install is killed mid-deploy with the target checkout's tests/integration/_deploy_kill seam
(APM_TEST_DEPLOY_FAULT=deploy+kill, KILL_AFTER=1); the next `apm install` replays the abandoned journal.
Sentinel oracle: nothing outside the deploy root is created or modified, except the user's own dotfiles link
target in case 1.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path

import pytest

import apm_cli
from hk_harness import World, evidence

P = "P-LAW-links.preserve_user_links"
KILL_HOOK = Path(apm_cli.__file__).resolve().parents[2] / "tests/integration/_deploy_kill"


def _state(root: Path, norm: str = "") -> dict:
    out = {}
    if not root.exists() and not root.is_symlink():
        return out
    for p in sorted([root, *root.rglob("*")]) if root.is_dir() else [root]:
        key = str(p.relative_to(root.parent))
        if p.is_symlink():
            out[key] = ("link", os.readlink(p).replace(norm, "<T>") if norm else os.readlink(p))
        elif p.is_file():
            data = p.read_bytes()
            out[key] = hashlib.sha256(data.replace(norm.encode(), b"<T>") if norm else data).hexdigest()
        else:
            out[key] = "<dir>"
    return out


def _skill(w: World, text: str):
    d = w.pkgdir / ".apm/skills/s"
    d.mkdir(parents=True, exist_ok=True)
    (w.pkgdir / "apm.yml").write_text("name: pkga\nversion: 1.0.0\n")
    (d / "SKILL.md").write_text(f"---\nname: s\ndescription: {text}\n---\n{text}\n")
    (d / "notes.md").write_text(f"{text} notes\n")


def _kill(w: World):
    env = dict(w.env, APM_TEST_DEPLOY_FAULT="deploy+kill", APM_TEST_DEPLOY_KILL_AFTER="1",
               PYTHONPATH=os.pathsep.join(x for x in (str(KILL_HOOK), w.env.get("PYTHONPATH", "")) if x))
    return w.apm("install", "--no-policy", *w.flag, env=env)


def _stores(w: World) -> list[Path]:
    out = []
    for home in {w.env.get("APM_HOME") or "", str(w.home / ".apm"), str(w.iso.config_root)}:
        d = Path(home) / "install-snapshots" if home else None
        if d and d.is_dir():
            out += [s for s in d.iterdir() if s.name.startswith("deploy-")]
    return out


CASES = ["user_link", "package_link", "journal_dotdot", "journal_abs", "toctou_swap", "two_hop", "project_scope_link"]


@pytest.mark.parametrize("case", CASES)
def test_HK48J_replay_containment(tmp_path, case):
    if not KILL_HOOK.is_dir():
        pytest.skip("N/A: no _deploy_kill seam in this checkout")
    k = _scenario(tmp_path / "k", case, kill=True)
    c = _scenario(tmp_path / "c", case, kill=False)
    r2, stores, stores_after, named = k["r2"], k["stores"], k["stores_after"], k["named"]
    escaped = sorted(x for x in k["after"] if k["after"][x] != c["after"].get(x))
    evidence(f"5648j/{case}", P, "gate", rc1=k["r1"].rc, rck=k["rk"].rc, stores=len(stores), rc2=r2.rc, hang=r2.hang,
             changed=k["changed"], escaped=escaped, ctl_rc2=c["r2"].rc, ctl_changed=c["changed"],
             diff={x: _diff(k["after"][x], c["after"].get(x, {})) for x in escaped},
             stores_after=len(stores_after), named=named[:3], warns=r2.warns()[:4])
    assert not r2.hang and "Traceback" not in r2.text, r2.tail()
    if case == "user_link":
        assert k["r1"].rc == 0 and k["rk"].rc == 137 and stores, "setup: kill did not leave a journal"
        assert r2.rc == 0, "the replay through the user's dotfiles link failed\n" + r2.tail()
    assert not escaped, f"SENTINEL: the replay left outside-root state that a clean install does not: {escaped}\n" + r2.tail()
    if case in ("journal_dotdot", "journal_abs") and stores:
        assert stores_after, "a journal with an escaping entry was discarded instead of kept\n" + r2.tail()
        assert named, "the kept journal / escaping entry was not named\n" + r2.tail()


def _diff(a: dict, b: dict) -> dict:
    return {x: [a.get(x, "-")[:12] if isinstance(a.get(x), str) else a.get(x), b.get(x, "-")[:12] if isinstance(b.get(x), str) else b.get(x)]
            for x in sorted(set(a) | set(b)) if a.get(x) != b.get(x)}


def _scenario(tmp_path, case, kill):
    tmp_path.mkdir(parents=True)
    scope = "project" if case == "project_scope_link" else "user"
    w = World(tmp_path, scope)
    evil = w.iso.root / "evil"
    evil.mkdir()
    (evil / "sentinel.txt").write_text("sentinel\n")
    outside = w.iso.root / "outside.md"
    outside.write_text("outside\n")
    dot = w.dot / "skills"
    dot.mkdir()
    (dot / "mine.md").write_text("user\n")
    skills = w.base / ".claude/skills"
    if case != "package_link":
        if skills.exists() and not skills.is_symlink():
            shutil.rmtree(skills)
        if case == "two_hop":
            hop = w.dot / "hop"
            os.symlink(evil, hop)
            os.symlink(hop, skills)
        else:
            os.symlink(dot, skills)
    _skill(w, "v1")
    if case == "package_link":
        os.symlink(evil / "sentinel.txt", w.pkgdir / ".apm/skills/s/escape.md")
    w.manifest()
    r1 = w.install()
    _skill(w, "v2")
    rk = _kill(w) if kill else None
    stores = _stores(w)
    if case in ("journal_dotdot", "journal_abs") and stores:
        j = stores[0] / "journal.jsonl"
        lines = [json.loads(x) for x in j.read_text().splitlines()]
        bad = "../../outside.md" if case == "journal_dotdot" else str(outside)
        lines.append({"base": "root", "path": bad, "kind": "absent", "copy": None})
        j.write_text("".join(json.dumps(x) + "\n" for x in lines))
    if case == "toctou_swap":
        skills.unlink()
        os.symlink(evil, skills)
    n = str(tmp_path)
    guard = {"evil": _state(evil, n), "outside": _state(outside, n), "dot": _state(dot, n)}
    r2 = w.install()
    after = {"evil": _state(evil, n), "outside": _state(outside, n), "dot": _state(dot, n)}
    named = [ln for ln in r2.text.splitlines() if ("[!]" in ln or "[x]" in ln) and ("journal" in ln.lower() or "interrupted" in ln.lower() or "outside" in ln)]
    return {"r1": r1, "rk": rk or type("R0", (), {"rc": None})(), "stores": stores, "r2": r2, "after": after,
            "changed": sorted(x for x in guard if guard[x] != after[x]), "stores_after": _stores(w), "named": named}


CYCLES = {
    "claude_self": ("claude", lambda w: os.symlink(w.home / ".claude", w.home / ".claude")),
    "claude_ab": ("claude", lambda w: (os.symlink(w.home / "a", w.home / ".claude"), os.symlink(w.home / "b", w.home / "a"),
                                       os.symlink(w.home / "a", w.home / "b"))),
    "cursor_cfg_self": ("cursor", lambda w: ((w.home / ".cursor").mkdir(exist_ok=True),
                                             os.symlink(w.home / ".cursor/hooks.json", w.home / ".cursor/hooks.json"))),
}


@pytest.mark.parametrize("shape", sorted(CYCLES))
def test_HK48J_cycle_shapes(tmp_path, shape):
    target, make = CYCLES[shape]
    w = World(tmp_path, "user", targets=(target,), mkdirs=False)
    for d in (".claude", ".cursor"):
        p = w.home / d
        if p.is_dir() and not p.is_symlink():
            shutil.rmtree(p)
    make(w)
    w.hooked()
    w.manifest()
    before = sorted(os.listdir(w.home))
    links = {p: os.readlink(p) for p in (w.home / ".claude", w.home / "a", w.home / "b", w.home / ".cursor/hooks.json")
             if p.is_symlink()}
    r = w.install()
    named = [ln for ln in r.text.splitlines() if ("[!]" in ln or "[x]" in ln or "+-" in ln) and
             (".claude" in ln or ".cursor" in ln or "cycle" in ln.lower() or "loop" in ln.lower())]
    rv = w.install("--verbose")
    evidence(f"5648j/cycle/{shape}", P, "gate", rc=r.rc, hang=r.hang, named=named[:3], warns=r.warns()[:3],
             full=r.text[-3000:], rcv=rv.rc, fullv=rv.text[-3000:])
    assert not r.hang and "RecursionError" not in r.text and "Traceback" not in r.text, r.tail()
    assert r.rc == 1, f"expected rc 1, got {r.rc}\n" + r.tail()
    assert set(os.listdir(w.home)) - set(before) <= {".apm", ".apm-local", ".cache"}, "wrote into HOME"
    assert {p: os.readlink(p) for p in links if p.is_symlink()} == links, "a cycling link was changed or removed"
    _cycle_wording(r, ".cursor/hooks.json" if target == "cursor" else ".claude")


def _cycle_wording(r, link: str):
    assert "Errno" not in r.text, "raw errno in the refusal\n" + r.tail()
    loop = [ln for ln in r.text.splitlines() if "symlink loop" in ln.lower()]
    assert len(loop) == 1, f"expected one 'symlink loop' line, got {len(loop)}\n" + r.tail()
    assert link in loop[0], f"the loop line does not name {link}: {loop[0]}"
    assert any(x in loop[0].lower() for x in ("point it at", "remove it", "retry")), f"no remedy: {loop[0]}"
