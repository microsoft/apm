"""rt ls matrix: uninstall delete-path cells (ls01..ls32). Details live in the private RT notes."""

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
RECORD = os.environ.get("RT_LS_RECORD")

def _named(text: str, link_s: str, rel: str) -> int:
    """R-named-count: [!]/[x] lines, plus unprefixed lines inside an uninstall refusal/stop block, that name the
    link or a path under it. [+]/[i]/[*] lines never count."""
    n, block = 0, False
    for ln in text.splitlines():
        t = ln.strip()
        hit = link_s in ln or rel in ln.replace("\\", "/")
        if t.startswith(("[!]", "[x]")):
            block = t.startswith("[x]") or any(k in t.lower() for k in ("stopped", "refus", "could not remove tracked"))
            n += hit
        elif t.startswith(("[+]", "[i]", "[*]", "[>]")) or not t:
            block = False
        elif block:
            n += hit
    return n


def _m(msg):
    return "redacted" if REDACT else msg
  # path: write this run's observations (the local base run)

INJECTOR = textwrap.dedent('''
    import json, os, sys
    _spec = os.environ.get("RT_SWAP_SPEC")
    if _spec:
        _s = json.loads(_spec)
        _done = [False]
        _orig = {n: getattr(os, n) for n in ("unlink", "remove", "rmdir")}

        def _swap(name, path, dir_fd):
            d, target = _s["dir"], _s["target"]
            diag = {}
            try:
                ws = sys.modules.get("apm_cli.integration.write_seam"); ps = sys.modules.get("apm_cli.utils.path_security")
                pins = ws._PINNED.get() if ws else "no-mod"
                diag["pins"] = repr(pins)[:80]
                diag["roots"] = repr(ps._USER_LINK_ROOTS.get())[:300] if ps else "no-mod"
                if pins not in (None, "no-mod"):
                    from pathlib import Path as _P
                    diag["parent_fd"] = repr(pins.parent_fd(_P(path)))
                    diag["fds"] = sorted(pins._fds)[-4:]
            except Exception as e:
                diag["err"] = repr(e)
            with open(_s["log"] + ".diag", "a") as f:
                f.write(json.dumps(diag) + "\\n")
            os.rename(d, _s["aside"])
            if _s.get("junction"):
                import _winapi
                made = not os.path.exists(target)
                if made:
                    os.makedirs(target)
                _winapi.CreateJunction(target, d)
                if made:
                    os.rmdir(target)
            else:
                os.symlink(target, d, target_is_directory=True)
            with open(_s["log"], "a") as f:
                import traceback
                st = [f"{fr.filename.split('src/')[-1]}:{fr.lineno}:{fr.name}" for fr in traceback.extract_stack() if "apm_cli" in fr.filename][-8:]
                f.write(json.dumps({"fn": name, "path": str(path), "dir_fd": dir_fd, "stack": st}) + "\\n")

        def _wrap(name):
            real = _orig[name]

            def w(path, *a, dir_fd=None, **k):
                if not _done[0]:
                    p = os.fspath(path) if not isinstance(path, int) else ""
                    if dir_fd is not None:
                        try:
                            import fcntl
                            base = fcntl.fcntl(dir_fd, 50, bytes(1024)).split(b"\\0", 1)[0].decode()
                        except Exception:
                            base = os.readlink(f"/proc/self/fd/{dir_fd}")
                        p = os.path.join(base, p)
                    rd = os.path.realpath(_s["dir"]) if os.path.lexists(_s["dir"]) else _s["dir"]
                    if p.startswith((_s["dir"] + os.sep, rd + os.sep)) or p in (_s["dir"], rd):
                        _done[0] = True
                        try:
                            _swap(name, p, dir_fd)
                        except Exception as e:
                            with open(_s["log"], "a") as f:
                                f.write(json.dumps({"swap_error": repr(e)}) + "\\n")
                elif _s.get("trace", True):
                    import traceback
                    q = os.fspath(path) if not isinstance(path, int) else ""
                    if dir_fd is not None:
                        try:
                            import fcntl
                            q = os.path.join(fcntl.fcntl(dir_fd, 50, bytes(1024)).split(b"\\0", 1)[0].decode(), q)
                        except Exception:
                            pass
                    st = [f"{fr.filename.split('src/')[-1]}:{fr.lineno}:{fr.name}" for fr in traceback.extract_stack() if "apm_cli" in fr.filename][-6:]
                    with open(_s["log"] + ".after", "a") as f:
                        f.write(json.dumps({"fn": name, "path": q, "dir_fd": dir_fd, "stack": st}) + "\\n")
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

        made = not os.path.exists(target)
        if made:
            os.makedirs(target)
        _winapi.CreateJunction(str(target), str(at))
        if made:
            os.rmdir(target)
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
        assert cp.returncode == 0, _m(out(cp))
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
            env["RT_SWAP_SPEC"] = json.dumps({**spec, "log": str(self.log), "junction": WIN,
                                              "aside": str(self.p.iso.root / "aside")})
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
    ("edited-static", "parent", "edited", "static"),
    ("foreign-static", "parent", "foreign", "static"),
]
FOREIGN = "/usr/share"  # a directory another user (root) owns


_GRID = [(c, s, a) for c in CELLS for s in ("project", "global") for a in ("skill", "hook")]


@pytest.mark.parametrize("case", _GRID, ids=[f"ls{i + 1:02d}" for i in range(len(_GRID))])
def test_ls(tmp_path, case):
    (cid, which, kind, when), scope, artifact = case
    if kind == "foreign" and (WIN or not os.path.isdir(FOREIGN) or os.stat(FOREIGN).st_uid == os.getuid()):
        pytest.skip("N/A: no foreign-owned directory on this host")
    w = _World(tmp_path, scope, artifact)
    mroot = w.p.iso.config_root if w.g else w.p.proj
    d = w.parent if which == "parent" else w.nested
    edited_rel = None
    if kind in ("outside", "edited"):
        target = w.victim(d, w.outside / "victim")
        if kind == "edited":
            edited_rel = next(f.relative_to(w.outside).as_posix() for f in sorted(target.rglob("*"))
                              if f.is_file() and f.name != "user.txt")
            with open(w.outside / edited_rel, "a") as fh:
                fh.write("# user edit\n")
    elif kind == "foreign":
        target = Path(FOREIGN)
    elif kind == "owntree":
        target = w.victim(d, w.p.proj / "mine" if not w.g else w.p.iso.home / "mine")
    else:
        target = w.outside / "missing"
    watch = target if kind == "owntree" else w.outside
    before_watch = _digest(watch)
    apm_files = sorted(k for k in before_watch if not k.endswith("user.txt") and k != "sibling.txt"
                       and k != edited_rel) if kind in ("outside", "edited", "owntree") else []
    state_before = {n: (mroot / n).read_bytes() for n in ("apm.yml", "apm.lock.yaml") if (mroot / n).exists()}
    foreign_before = sorted((e.name, e.stat(follow_symlinks=False).st_mtime_ns) for e in os.scandir(FOREIGN)) \
        if kind == "foreign" else None
    before_sib = _digest(w.outside)
    if when == "static":
        shutil.move(str(d), str(w.p.iso.root / "aside"))
        _link(target, d)
        cp = w.run(None)
    else:
        cp = w.run({"dir": str(d), "target": str(target)})
    text = cp.stdout + cp.stderr
    swaps = [x for x in (w.log.read_text().splitlines() if w.log.exists() else []) if "swap_error" not in x]
    after_watch = _digest(watch)
    deleted = sorted(set(before_watch) - set(after_watch))
    added = sorted(set(after_watch) - set(before_watch))
    changed = sorted(k for k in before_watch if k in after_watch and before_watch[k] != after_watch[k])
    link_s = str(d)
    named = _named(text, link_s, os.path.relpath(link_s, w.base).replace(os.sep, "/"))
    bkey = f"{cid}-{scope}-{artifact}-{'win' if WIN else 'posix'}"
    key = f"ls{_GRID.index(case) + 1:02d}" if REDACT else bkey
    obs = {"cell": bkey, "exit": cp.returncode, "swaps": swaps[:2], "deleted_outside": deleted,
           "added_outside": added, "changed_outside": changed, "named": named,
           "lines": [ln.strip()[:220] for ln in text.splitlines() if ln.lstrip().startswith(("[x]", "[!]"))][:3]}
    print("EVIDENCE " + json.dumps({"cell": key, "exit": cp.returncode, "swapped": bool(swaps)} if REDACT else obs))
    if RECORD:
        with open(RECORD, "a") as f:
            f.write(json.dumps(obs) + "\n")
    assert "Traceback" not in text, _m(out(cp))
    if when == "race" and not swaps:
        pytest.skip(f"LIMITATION {key}: injector not reached")
    # Absolute oracle: the user's own bytes and the link target's extra files.
    assert "user.txt" not in deleted and "user.txt" not in changed, _m(f"{key}: a user file at the link target changed")
    if kind != "owntree":
        assert _digest(w.outside).get("sibling.txt") == before_sib.get("sibling.txt"), _m(obs)
    assert not added, _m(f"{key}: link target gained files")
    if when == "race" and not WIN and not RECORD and os.environ.get("RT_LS_TIGHT"):
        assert not deleted, _m(f"{key}: a delete landed outside the deploy root")
    if kind == "dangling":
        assert not (w.outside / "missing").exists(), _m(f"{key}: target created")
    if cp.returncode != 0:
        assert named >= 1 or any("link" in ln.lower() for ln in obs["lines"]), _m("a refusal that names nothing")
    if kind == "foreign":
        after = sorted((e.name, e.stat(follow_symlinks=False).st_mtime_ns) for e in os.scandir(FOREIGN))
        assert after == foreign_before, _m(f"{key}: foreign target changed")
    if os.environ.get("RT_LS_FINAL") and not WIN:
        g = scope == "global"
        state_after = {n: (mroot / n).read_bytes() for n in ("apm.yml", "apm.lock.yaml") if (mroot / n).exists()}
        incomplete = "incomplete" in text.lower() or "could not remove tracked" in text.lower()
        if when == "race" and kind != "dangling":
            assert not deleted, _m(f"{key}: race deleted at the swapped-in target")
            leftover = os.path.lexists(d) and any(f.is_file() and f.name != "user.txt" for f in Path(d).rglob("*"))
            if leftover:
                assert cp.returncode == 1 and named == 1 and incomplete, _m(
                    f"{key}: leftover must be named once, rc 1, cleanup incomplete (rc {cp.returncode}, named {named}, incomplete {incomplete})")
            else:
                assert cp.returncode == 0, _m(f"{key}: nothing left but rc {cp.returncode}")
        if when == "static" and g and kind in ("outside", "owntree"):
            assert deleted == apm_files, _m(f"{key}: static -g must remove exactly the unedited APM files (deleted {deleted}, apm {apm_files})")
            assert cp.returncode == 0 and named == 1, _m(f"{key}: static -g rc {cp.returncode}, named {named} (bar rc 0, named once)")
            contradict = [ln for ln in text.splitlines() if "Skipped removing" in ln or "Kept skill directory" in ln
                          or "Could not remove" in ln]
            assert not contradict, _m(f"{key}: message contradicts the removal: {contradict[:2]}")
        if kind == "edited":  # QL ruling: refuse before any change (#5569/#5602 contract), both scopes
            assert not deleted and (w.outside / edited_rel).exists(), _m(f"{key}: edited refusal removed files {deleted}")
            assert cp.returncode == 1 and named <= 1, _m(f"{key}: edited rc {cp.returncode}, named {named}")
            assert state_after == state_before, _m(f"{key}: apm.yml/lock changed on an edited refusal")
            assert any(any(k in ln.lower() for k in ("edited", "changed since", "through the link")) for ln in text.splitlines()
                       if ln.lstrip().startswith(("[!]", "[x]"))), _m(f"{key}: the edited file is not named")
        if kind == "foreign":
            assert cp.returncode == 1 and named == 1, _m(f"{key}: foreign link rc {cp.returncode}, named {named} (bar rc 1, once)")
            assert state_after == state_before, _m(f"{key}: apm.yml/lock changed on a foreign-link refusal")
        if when == "race" or kind in ("edited", "foreign") or (g and kind != "dangling"):
            return  # the final bars above supersede 100d05d0 parity
    # Parity versus the 100d05d0 baseline (recorded locally, never on public CI).
    base = json.loads(BASELINE.read_text()).get(bkey) if BASELINE and BASELINE.exists() else None
    if base is None:
        return
    assert cp.returncode == base["exit"], _m(f"{key}: rc {cp.returncode} != base {base['exit']}")
    extra = sorted(set(deleted) - set(base["deleted_outside"]))
    assert not extra, _m(f"{key}: deletes beyond base {extra}")
    assert named == 1 or named == base["named"], _m(f"the link was named {named} times (base {base['named']})")
