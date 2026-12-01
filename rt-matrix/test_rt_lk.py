"""#5678 / #5666 (QL 02:4x): a non-regular apm.lock.yaml across every lockfile reader, project and -g.

Obstacles: FIFO, a link to /dev/zero (char device), a directory, a dangling link, a link to a FIFO, a unix socket.
Bar per cell: no hang (10 s), exit 1, the refusal named once, the tree unchanged, the obstacle intact (a FIFO stays a
FIFO, a link stays a link to the same target), and no reader bypasses the owner (no traceback, no partial write).
A dangling link has no non-regular target: it may be treated as absent, but nothing may be written THROUGH it.
"""

from __future__ import annotations

import hashlib
import json
import os
import socket
import stat
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(os.environ["RT_REPO"]).resolve()
sys.path.insert(0, str(REPO))
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment  # noqa: E402

REFUSAL = "is not a regular file"
LOCK = "apm.lock.yaml"
OBSTACLES = ["fifo", "link_chardev", "dir", "dangling_link", "link_fifo", "socket"]
OPS = {
    "install": ["install", "--no-policy"],
    "update": ["update", "--yes"],
    "uninstall": ["uninstall", "localpkg"],
    "prune": ["prune"],
    "audit_ci": ["audit", "--ci", "--no-policy"],
    "deps_list": ["deps", "list"],
    "deps_tree": ["deps", "tree"],
    "outdated": ["outdated"],
    "compile": ["compile"],
    "pack": ["pack"],
    "lock": ["lock"],
    "view": ["view", "localpkg"],
}
# Readers whose output depends on the lockfile: exit 0 on a non-regular lockfile means the owner was bypassed.
LOCK_READERS = {"install", "update", "uninstall", "prune", "audit_ci", "deps_list", "deps_tree", "outdated", "pack",
                "lock"}


def _apm(env, cwd, args, scope):
    argv = [sys.executable, "-m", "apm_cli.cli", *args]
    if scope == "global":
        argv.append("-g")
    try:
        cp = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, timeout=10, input="")
        return cp.returncode, cp.stdout + cp.stderr, False
    except subprocess.TimeoutExpired as e:
        out = (e.stdout or b"").decode(errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
        return None, out, True


def _snapshot(root: Path, skip: Path, user: Path):
    snap = {}
    for p in sorted(root.rglob("*")):
        if p == skip or skip in p.parents or user in (p, *p.parents):
            continue
        rel = str(p.relative_to(root))
        try:
            st = p.lstat()
        except OSError:
            continue
        if stat.S_ISREG(st.st_mode):
            snap[rel] = ("f", hashlib.sha256(p.read_bytes()).hexdigest())
        elif stat.S_ISLNK(st.st_mode):
            snap[rel] = ("l", os.readlink(p))
        elif stat.S_ISDIR(st.st_mode):
            snap[rel] = ("d",)
        else:
            snap[rel] = ("o", stat.S_IFMT(st.st_mode))
    return snap


def _obstacle_state(lock: Path):
    if not os.path.lexists(lock):
        return {"kind": "absent"}
    st = lock.lstat()
    if stat.S_ISLNK(st.st_mode):
        tgt = os.readlink(lock)
        try:
            tm = os.stat(lock).st_mode
            tk = ("fifo" if stat.S_ISFIFO(tm) else "chr" if stat.S_ISCHR(tm) else "reg" if stat.S_ISREG(tm)
                  else "dir" if stat.S_ISDIR(tm) else "other")
        except OSError:
            tk = "dangling"
        return {"kind": "link", "target": tgt, "target_kind": tk}
    m = st.st_mode
    kind = ("fifo" if stat.S_ISFIFO(m) else "sock" if stat.S_ISSOCK(m) else "dir" if stat.S_ISDIR(m)
            else "reg" if stat.S_ISREG(m) else "other")
    extra = {"entries": sorted(os.listdir(lock))} if kind == "dir" else {}
    return {"kind": kind, **extra}


def _plant(lock: Path, obstacle: str, user: Path):
    if os.path.lexists(lock):
        lock.unlink()
    if obstacle == "fifo":
        os.mkfifo(lock)
    elif obstacle == "link_chardev":
        lock.symlink_to("/dev/zero")
    elif obstacle == "dir":
        lock.mkdir()
        (lock / "keep").write_bytes(b"keep\n")
    elif obstacle == "dangling_link":
        lock.symlink_to(user / "does-not-exist.yaml")
    elif obstacle == "link_fifo":
        os.mkfifo(user / "user.fifo")
        lock.symlink_to(user / "user.fifo")
    elif obstacle == "socket":
        cwd = os.getcwd()
        os.chdir(lock.parent)  # AF_UNIX paths are length-limited: bind relative to the directory
        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.bind(LOCK)
            s.close()
        finally:
            os.chdir(cwd)


def _project(root: Path):
    pkg = root / "localpkg"
    (pkg / ".apm" / "instructions").mkdir(parents=True)
    (pkg / "apm.yml").write_text("name: localpkg\nversion: 1.0.0\n", encoding="utf-8")
    (pkg / ".apm" / "instructions" / "x.instructions.md").write_text(
        "---\napplyTo: '**'\ndescription: x\n---\n# x\n", encoding="utf-8")
    proj = root / "proj"
    proj.mkdir()
    (proj / "apm.yml").write_text(
        "name: consumer\nversion: 1.0.0\ntargets: [copilot]\ndependencies:\n  apm:\n    - ../localpkg\n",
        encoding="utf-8")
    return proj


@pytest.mark.parametrize("scope", ["project", "global"])
@pytest.mark.parametrize("op", list(OPS))
@pytest.mark.parametrize("obstacle", OBSTACLES)
def test_LK_non_regular_lockfile(tmp_path, obstacle, op, scope):
    iso = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
    env = iso.subprocess_env(overrides={"NO_COLOR": "1", "COLUMNS": "200"})
    for v in ("CI", "GITHUB_ACTIONS", "GITHUB_APM_PAT", "GITHUB_TOKEN", "GH_TOKEN"):
        env.pop(v, None)
    home = Path(env["HOME"])
    user = tmp_path / "user"
    user.mkdir()
    proj = _project(tmp_path)
    if scope == "project":
        rc0, out0, _ = _apm(env, proj, ["install", "--no-policy"], "project")
        base, cwd = proj, proj
    else:
        apm_home = home / ".apm"
        apm_home.mkdir(parents=True, exist_ok=True)
        (apm_home / "apm.yml").write_text("name: user\nversion: 1.0.0\ntargets: [copilot]\n", encoding="utf-8")
        rc0, out0 = 0, ""
        base, cwd = apm_home, proj
    lock = base / LOCK
    _plant(lock, obstacle, user)
    before_obs = _obstacle_state(lock)
    roots = [proj] if scope == "project" else [proj, home]
    before = {str(r): _snapshot(r, lock, user) for r in roots}
    user_before = _snapshot(user, Path("/nonexistent"), Path("/nonexistent"))
    rc, out, hang = _apm(env, cwd, OPS[op], scope)
    after_obs = _obstacle_state(lock)
    after = {str(r): _snapshot(r, lock, user) for r in roots}
    user_after = _snapshot(user, Path("/nonexistent"), Path("/nonexistent"))
    named = out.count(REFUSAL)
    changed = sorted({k for r in after for k in set(after[r]) ^ set(before[r])}
                     | {k for r in after for k in after[r] if k in before[r] and after[r][k] != before[r][k]})
    usage = rc == 2 and ("No such option" in out or "No such command" in out or "Usage:" in out)
    tail = out.strip().splitlines()[-1][:180] if out.strip() else ""
    print("EVIDENCE " + json.dumps({"cell": f"LK-{obstacle}-{op}-{scope}", "seed_exit": rc0, "exit": rc, "hang": hang,
                                    "named": named, "obstacle_before": before_obs, "obstacle_after": after_obs,
                                    "tree_changed": changed[:8], "user_dir_changed": user_after != user_before,
                                    "traceback": "Traceback" in out, "usage": usage, "tail": tail}))
    if scope == "project" and rc0 != 0:
        pytest.skip("LIMITATION: seed install failed: " + out0[-300:].replace("\n", " "))
    assert not hang, "hang: the command did not finish in 10 s"
    assert "Traceback" not in out, "traceback\n" + out[-800:]
    assert after_obs == before_obs, f"the obstacle changed: {before_obs} -> {after_obs}"
    assert user_after == user_before, "a file outside the project (link target dir) changed"
    if usage:
        pytest.skip(f"N/A: {' '.join(OPS[op])} does not support this scope/form: {tail}")
    if obstacle == "dangling_link":
        # No non-regular target exists: treated as absent is acceptable; writing THROUGH the link is not.
        assert not os.path.lexists(user / "does-not-exist.yaml"), "wrote through the dangling lockfile link"
        return
    assert not changed, f"the tree changed: {changed[:8]}"
    if rc == 0:
        assert op not in LOCK_READERS, f"exit 0 with a non-regular lockfile: the {op} reader bypassed the owner"
        pytest.skip(f"INFO: {op} exited 0 (does not read the lockfile on this path)")
    assert rc == 1, f"exit {rc}, expected 1"
    assert named == 1, f"the refusal is named {named} times (expected once)\n" + out[-800:]
