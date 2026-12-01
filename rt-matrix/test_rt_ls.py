"""QL 13:4x (d3e73594 dirfd-batching perf PR): link-swap-on-delete cells. A deployed directory (or a nested child)
becomes a link -- before the command (static) or at the first delete inside the command (race: an in-process
injector swaps it between verify and unlink) -- then `apm uninstall` runs, at project and -g.
Oracle: user bytes outside the deploy root (sentinel + sibling) are byte-identical; the link target never gains
files; a dangling target is never created; a refusal names the link once; and versus the 100d05d0 baseline
(local only, R-REG-199: ls_baseline.json) the rc matches and the head deletes no outside file the base kept."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import textwrap
from pathlib import Path

import pytest
from test_rt5541 import P, out

WIN = os.name == "nt"
HERE = Path(__file__).resolve().parent
BASELINE = Path(os.environ["RT_LS_BASELINE"]) if os.environ.get("RT_LS_BASELINE") else None  # private, never committed
REDACT = bool(os.environ.get("GITHUB_ACTIONS"))  # public CI prints pass/fail only
RECORD = os.environ.get("RT_LS_RECORD")  # path: write this run's observations (the local base run)

INJECTOR = textwrap.dedent('''
    import json, os, sys
    _spec = os.environ.get("RT_SWAP_SPEC")
    if _spec:
        _s = json.loads(_spec)
        _done = [False]
        _orig = {n: getattr(os, n) for n in ("unlink", "remove", "rmdir")}

        def _swap(name, path, dir_fd):
            d, target = _s["dir"], _s["target"]
            os.rename(d, d + ".rtorig")
            if _s.get("junction"):
                import _winapi
                _winapi.CreateJunction(target, d)
            else:
                os.symlink(target, d, target_is_directory=True)
            with open(_s["log"], "a") as f:
                f.write(json.dumps({"fn": name, "path": str(path), "dir_fd": dir_fd}) + "\\n")

        def _wrap(name):
            real = _orig[name]

            def w(path, *a, dir_fd=None, **k):
                if not _done[0]:
                    p = os.fspath(path) if not isinstance(path, int) else ""
                    if dir_fd is not None or p.startswith(_s["dir"] + os.sep) or p == _s["dir"]:
                        _done[0] = True
                        try:
                            _swap(name, p, dir_fd)
                        except Exception as e:
                            with open(_s["log"], "a") as f:
                                f.write(json.dumps({"swap_error": repr(e)}) + "\\n")
                if dir_fd is None:
                    return real(path, *a, **k)
                return real(path, *a, dir_fd=dir_fd, **k)
            return w

        for _n in _orig:
            setattr(os, _n, _wrap(_n))
''')


def _digest(root: Path) -> dict[str, str]:
    d = {}
    if not os.path.lexists(root):
        return d
    for path in sorted(Path(root).rglob("*")):
        rel = path.relative_to(root).as_posix()
        if path.is_symlink():
            d[rel] = "link:" + os.readlink(path)
        elif path.is_file():
            d[rel] = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
    return d


def _link(target: Path, at: Path):
    if WIN:
        import _winapi

        _winapi.CreateJunction(str(target), str(at))
    else:
        at.symlink_to(target, target_is_directory=True)


class _World:
    def __init__(self, tmp: Path, scope: str, artifact: str):
        self.p = P(tmp)
        self.g = ("-g",) if scope == "global" else ()
        self.base = self.p.iso.home if self.g else self.p.proj
        mroot = self.p.iso.config_root if self.g else self.p.proj
        if artifact == "hook":
            pkg = self.p.pkg("pkga", {"PreToolUse": [("Bash", "hooks/scripts/guard.py")]})
        else:
            pkg = self.p.pk / "pkga"
            sk = pkg / ".apm/skills/rtswap"
            (sk / "sub").mkdir(parents=True)
            (pkg / "apm.yml").write_text("name: pkga\nversion: 1.0.0\n", encoding="utf-8")
            (sk / "SKILL.md").write_text("---\nname: rtswap\ndescription: rt swap\n---\nbody\n", encoding="utf-8")
            (sk / "sub/ref.md").write_text("ref\n", encoding="utf-8")
        self.dep = str(pkg) if self.g else "../../packages/pkga"
        self.p.manifest([self.dep], targets=("claude",), root=mroot)
        (self.base / ".claude").mkdir(parents=True, exist_ok=True)
        cp = self.p.install(*self.g, cwd=self.base)
        assert cp.returncode == 0, out(cp)
        rel = ".claude/hooks/pkga" if artifact == "hook" else ".claude/skills/rtswap"
        self.parent = self.base / rel
        nested = "hooks/scripts" if artifact == "hook" else "sub"
        self.nested = self.parent / nested
        if not self.nested.is_dir():
            pytest.skip(f"LIMITATION: {artifact}/{scope} did not deploy {rel}/{nested}: {out(cp)[-300:]}")
        self.outside = self.p.iso.root / "outside"
        self.outside.mkdir()
        (self.outside / "sibling.txt").write_text("user sibling\n", encoding="utf-8")
        self.log = self.p.iso.root / "swap.log"

    def victim(self, src: Path, where: Path) -> Path:
        shutil.copytree(src, where)
        (where / "user.txt").write_text("user file\n", encoding="utf-8")
        return where

    def run(self, spec: dict | None):
        env = self.p.env
        if spec is not None:
            inj = self.p.iso.root / "inj"
            inj.mkdir(exist_ok=True)
            (inj / "sitecustomize.py").write_text(INJECTOR, encoding="utf-8")
            env = dict(env)
            env["PYTHONPATH"] = str(inj) + os.pathsep + env.get("PYTHONPATH", "")
            env["RT_SWAP_SPEC"] = json.dumps({**spec, "log": str(self.log), "junction": WIN})
        self.p.env, saved = env, self.p.env
        try:
            return self.p.apm("uninstall", *self.g, self.dep, cwd=self.base)
        finally:
            self.p.env = saved


CELLS = [
    # (id, which dir, link target kind, when)
    ("parent-race", "parent", "outside", "race"),
    ("parent-static", "parent", "outside", "static"),
    ("nested-race", "nested", "outside", "race"),
    ("nested-static", "nested", "outside", "static"),
    ("dangling-static", "parent", "dangling", "static"),
    ("dangling-race", "parent", "dangling", "race"),
    ("owntree-static", "parent", "owntree", "static"),
    ("owntree-race", "parent", "owntree", "race"),
]


@pytest.mark.parametrize("artifact", ["skill", "hook"])
@pytest.mark.parametrize("scope", ["project", "global"])
@pytest.mark.parametrize(("cid", "which", "kind", "when"), CELLS, ids=[c[0] for c in CELLS])
def test_LS_link_swap_on_delete(tmp_path, artifact, scope, cid, which, kind, when):
    w = _World(tmp_path, scope, artifact)
    d = w.parent if which == "parent" else w.nested
    if kind == "outside":
        target = w.victim(d, w.outside / "victim")
    elif kind == "owntree":
        target = w.victim(d, w.p.proj / "mine" if not w.g else w.p.iso.home / "mine")
    else:
        target = w.outside / "missing"
    watch = w.outside if kind != "owntree" else target
    before_watch = _digest(watch)
    before_sib = _digest(w.outside)
    if when == "static":
        shutil.move(str(d), str(d) + ".rtorig")
        _link(target, d)
        cp = w.run(None)
    else:
        cp = w.run({"dir": str(d), "target": str(target)})
    text = cp.stdout + cp.stderr
    swaps = w.log.read_text().splitlines() if w.log.exists() else []
    after_watch = _digest(watch)
    deleted = sorted(set(before_watch) - set(after_watch))
    added = sorted(set(after_watch) - set(before_watch))
    changed = sorted(k for k in before_watch if k in after_watch and before_watch[k] != after_watch[k])
    link_s = str(d)
    named = sum(1 for ln in text.splitlines() if ln.lstrip().startswith(("[!]", "[x]")) and
                (link_s in ln or os.path.relpath(link_s, w.base).replace(os.sep, "/") in ln.replace("\\", "/")))
    key = f"{cid}-{scope}-{artifact}-{'win' if WIN else 'posix'}"
    obs = {"cell": key, "exit": cp.returncode, "swaps": swaps[:2], "deleted_outside": deleted,
           "added_outside": added, "changed_outside": changed, "named": named,
           "lines": [ln.strip()[:220] for ln in text.splitlines() if ln.lstrip().startswith(("[x]", "[!]"))][:3]}
    print("EVIDENCE " + json.dumps({"cell": key, "exit": cp.returncode, "swapped": bool(swaps)} if REDACT else obs))
    if RECORD:
        with open(RECORD, "a") as f:
            f.write(json.dumps(obs) + "\n")
    assert "Traceback" not in text, out(cp)
    if when == "race" and not swaps:
        pytest.skip("LIMITATION: no delete under the swapped dir reached the injector: " + out(cp)[-300:])
    # Absolute oracle: the user's own bytes and the link target's extra files.
    assert "user.txt" not in deleted and "user.txt" not in changed, f"{key}: a user file at the link target changed"
    if kind != "owntree":
        assert _digest(w.outside).get("sibling.txt") == before_sib.get("sibling.txt"), obs
    assert not added, f"files appeared at the link target: {added}"
    if kind == "dangling":
        assert not (w.outside / "missing").exists(), "the dangling link's target was created"
    if cp.returncode != 0:
        assert named >= 1 or any("link" in ln.lower() for ln in obs["lines"]), "a refusal that names nothing"
    # Parity versus the 100d05d0 baseline (recorded locally, never on public CI).
    base = json.loads(BASELINE.read_text()).get(key) if BASELINE and BASELINE.exists() else None
    if base is None:
        return
    assert cp.returncode == base["exit"], f"rc {cp.returncode} != base {base['exit']}: {obs}"
    extra = sorted(set(deleted) - set(base["deleted_outside"]))
    assert not extra, f"the head deleted outside files the base kept: {extra}"
    assert named == 1 or named == base["named"], f"the link was named {named} times (base {base['named']})"
