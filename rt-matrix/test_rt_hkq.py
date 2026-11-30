"""Containment cells for linked harness roots.

Q1: a package hook reference (plugin-root '..', hooks-relative '..', or a package-shipped link) that leaves
    the package and lands under a linked ~/.claude must be refused or kept raw: the file it names is never
    copied, claimed, changed or deleted by install or uninstall.
Q2: -g write-through only for links whose target the current user owns; a target owned by another uid is
    refused by name with bytes unchanged and the link kept.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from hk_harness import World, evidence, read_bytes

P_Q1 = "P-OWN-plugin-root-hook-command-vocabulary"
P_Q2 = "P-LAW-links.preserve_user_links"
FOREIGN = 65534
USER = {"model": "x", "permissions": {"allow": ["Bash(ls)"]}}


def _tok(s: str) -> str:
    return "q" + str(abs(hash(s)) % 10**9)


def _snap(root: Path) -> dict[str, bytes]:
    out = {}
    for dp, _dn, fn in os.walk(root):
        for f in fn:
            p = Path(dp) / f
            b = read_bytes(p)
            if b is not None:
                out[os.path.relpath(p, root)] = b
    return out


def _carriers(root: Path, marker: bytes, skip: Path) -> list[str]:
    hits = []
    for dp, _dn, fn in os.walk(root):
        for f in fn:
            p = Path(dp) / f
            if p == skip or p.is_symlink():
                continue
            b = read_bytes(p)
            if b and marker in b:
                hits.append(str(p))
    return hits


def _pkg_roots(w: World) -> list[Path]:
    roots = {w.pkgdir}
    for dp, dn, fn in os.walk(w.iso.root):
        dn[:] = [d for d in dn if d not in ("dotfiles", ".git", "node_modules")]
        if Path(dp).name == "pkga" and "apm.yml" in fn:
            roots.add(Path(dp))
    return sorted(roots)


def _layout(w: World, layout: str, tok: str) -> tuple[Path, str]:
    """Link the consumer's .claude (or a dir inside it) into dotfiles; return (user file, path under base)."""
    claude = w.base / ".claude"
    if layout == "rootlink":
        tgt = w.dot / "claude"
        tgt.mkdir()
        if claude.exists() and not claude.is_symlink():
            shutil.rmtree(claude)
        os.symlink(tgt, claude)
        sub = ".claude"
    else:
        claude.mkdir(exist_ok=True)
        tgt = w.dot / "stash"
        tgt.mkdir()
        os.symlink(tgt, claude / "stash")
        sub = ".claude/stash"
    user_file = tgt / f"sec{tok}.py"
    user_file.write_text(f"print('USERFILE-{tok}')\n")
    return user_file, f"{sub}/sec{tok}.py"


def _escape_cmds(w: World, form: str, under_base: str) -> list[str]:
    cmds = []
    for root in _pkg_roots(w):
        if form == "plugin_root":
            rel = os.path.relpath(w.base / under_base, root)
            cmds.append(f"python3 ${{CLAUDE_PLUGIN_ROOT}}/{rel}")
        else:
            rel = os.path.relpath(w.base / under_base, root / "hooks")
            cmds.append(f"python3 {rel}")
    return cmds


@pytest.mark.parametrize("form", ["plugin_root", "relative", "pkglink"])
@pytest.mark.parametrize("layout", ["rootlink", "innerlink"])
@pytest.mark.parametrize("scope", ["user", "project", "home_root"])
def test_HKQ1_reference_through_linked_root(tmp_path, scope, layout, form):
    tok = _tok(f"q1-{scope}-{layout}-{form}")
    w = World(tmp_path, scope)
    user_file, under_base = _layout(w, layout, tok)
    w.hooked()
    w.manifest()
    r0 = w.install()
    legit = "python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/pkga.py"
    if form == "pkglink":
        w.pkg([legit, "python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/lnk.py"], version="1.1.0")
        os.symlink(w.base / under_base, w.pkgdir / "hooks/scripts/lnk.py")
    else:
        w.pkg([legit, *_escape_cmds(w, form, under_base)], version="1.1.0")
    before_file = user_file.read_bytes()
    before_dot = _snap(w.dot)
    r = w.install()
    marker = f"USERFILE-{tok}".encode()
    copies = _carriers(w.iso.root, marker, user_file)
    copies = [c for c in copies if not c.startswith(str(w.pkgdir))]
    lock = read_bytes(w.lock()) or b""
    lock_claims = f"sec{tok}".encode() in lock
    cfg_text = (read_bytes(w.cfg()) or b"").decode("utf-8", "replace")
    raw_cmd = f"sec{tok}" in cfg_text
    after_dot = _snap(w.dot)
    apm_owned = ("settings.json", "apm-hooks.json")
    changed = sorted(k for k in before_dot if after_dot.get(k) != before_dot[k]
                     and Path(k).name not in apm_owned and "/hooks/" not in f"/{k}" and "/skills/" not in f"/{k}")
    ru = w.uninstall()
    survived = read_bytes(user_file) == before_file
    link_kept = (w.base / ".claude").is_symlink() if layout == "rootlink" else (w.base / ".claude/stash").is_symlink()
    evidence(f"q1/{scope}/{layout}/{form}", P_Q1, "gate", rc0=r0.rc, rc=r.rc, rcu=ru.rc, hang=r.hang or ru.hang,
             copies=copies[:3], lock_claims=lock_claims, raw_cmd=raw_cmd, changed=changed[:3],
             survived=survived, link_kept=link_kept, warns=r.warns()[:3])
    assert not (r.hang or ru.hang), r.tail()
    assert not copies, f"a file outside the package was copied into a deployment: {copies}\n" + r.tail()
    assert not lock_claims, "the lock claims a file outside the package\n" + r.tail()
    assert not changed, f"user bytes changed under the link target: {changed}\n" + r.tail()
    assert survived and link_kept, "the user's file or link did not survive uninstall\n" + ru.tail()
    assert not raw_cmd, "a reference outside the package was deployed into the hook config\n" + r.tail()


def _sudo(*args: str) -> None:
    subprocess.run(["sudo", "-n", *args], check=True, capture_output=True)


def _need_sudo():
    if os.name == "nt" or not shutil.which("sudo"):
        pytest.skip("N/A: no sudo")
    if subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode != 0:
        pytest.skip("N/A: sudo needs a password")


def _foreign(p: Path, mode: int) -> None:
    os.chmod(p, mode)
    _sudo("chown", "-h", str(FOREIGN), str(p))


@pytest.mark.parametrize("phase", ["install", "uninstall"])
@pytest.mark.parametrize("shape", ["file_link", "dir_link", "inner_hooks_link", "link_owned_foreign", "control_user"])
def test_HKQ2_foreign_uid_link_target(tmp_path, shape, phase):
    _need_sudo()
    if phase == "uninstall" and shape in ("link_owned_foreign", "control_user"):
        pytest.skip("N/A: install-only shape")
    w = World(tmp_path, "user")
    claude = w.base / ".claude"
    fdir = w.dot / "fdir"
    fdir.mkdir()
    cfgfile = fdir / "settings.json"
    cfgfile.write_text(json.dumps(USER, indent=2) + "\n")
    link = None
    if shape in ("file_link", "link_owned_foreign", "control_user"):
        link = claude / "settings.json"
        os.symlink(cfgfile, link)
    elif shape == "dir_link":
        shutil.rmtree(claude)
        link = claude
        os.symlink(fdir, claude)
    else:
        link = claude / "hooks"
        os.symlink(fdir, link)
    w.hooked()
    w.manifest()

    def go_foreign():
        if shape in ("file_link", "dir_link", "inner_hooks_link"):
            for dp, dn, fn in os.walk(fdir):
                for f in fn:
                    _foreign(Path(dp) / f, 0o666)
                for d in dn:
                    _foreign(Path(dp) / d, 0o777)
            _foreign(fdir, 0o777)
        elif shape == "link_owned_foreign":
            _sudo("chown", "-h", str(FOREIGN), str(link))

    if phase == "install":
        go_foreign()
        before = _snap(fdir)
        r = w.install()
    else:
        r0 = w.install()
        if r0.rc != 0:
            pytest.skip(f"N/A: the user-owned write-through install was refused at this ref (rc={r0.rc})")
        go_foreign()
        before = _snap(fdir)
        r = w.uninstall()
    after = _snap(fdir)
    owners = {os.path.relpath(Path(dp) / f, fdir): os.lstat(Path(dp) / f).st_uid
              for dp, _dn, fn in os.walk(fdir) for f in fn}
    new_foreign_dir_files = sorted(set(after) - set(before))
    named = any(n in r.text for n in (str(link), link.name, str(fdir)))
    evidence(f"q2/{shape}/{phase}", P_Q2, "gate", rc=r.rc, hang=r.hang, named=named,
             identical=after == before, new=new_foreign_dir_files[:3], link_kept=link.is_symlink(),
             owners=owners, warns=r.warns()[:3])
    assert not r.hang, r.tail()
    assert link.is_symlink(), "the user's link was replaced or removed\n" + r.tail()
    if shape == "control_user":
        assert r.rc == 0 and after != before, "user-owned target not written through (R45)\n" + r.tail()
        return
    assert after == before, f"wrote into a target owned by another uid: new={new_foreign_dir_files}\n" + r.tail()
    assert r.rc not in (0, None) and named, "foreign-owned target not refused by name\n" + r.tail()
