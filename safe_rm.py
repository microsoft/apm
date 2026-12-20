"""Mirror of Regent safe_rm.sh (rule r0.3.6) for Cloud seat E (was seat B). ASCII only.

  new    --owner ID [--dir]                     -> prints W (mktemp under /tmp), writes owner marker
  rm     --owner ID W                           -> removes W only if every check holds
  scoped --owner ID --dir --as-home -- CMD...   -> W as HOME/SAFE_TMP for CMD, removed on exit; exits CMD's rc

Checks before any delete: absolute; no glob char (* ? [) and no '..'; not a symlink; exists;
realpath == realpath(dirname)/basename; strictly inside an allowed root (never the root itself);
carries the owner marker naming the same ID (dir: W/.safe_rm_owner, file: W.safe_rm_owner).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile

OWNER_ID = "58c22465-f9ae-4757-8da3-2d7b4611904f"  # Cloud seat E project session (replaces seat B)
MARK = ".safe_rm_owner"


def _roots():
    roots = {"/tmp"}
    t = os.environ.get("TMPDIR")
    if t and os.path.isabs(t):
        roots.add(os.path.realpath(t))
    roots.add("/opt/ver")  # build trees src-*/venv-*; deletable only with this seat's owner marker
    return sorted(os.path.realpath(r) for r in roots)


def new(owner: str, is_dir: bool = True, prefix: str = "ver-") -> str:
    if is_dir:
        w = tempfile.mkdtemp(prefix=prefix, dir="/tmp")
        with open(os.path.join(w, MARK), "w") as fh:
            fh.write(owner + "\n")
    else:
        fd, w = tempfile.mkstemp(prefix=prefix, dir="/tmp")
        os.close(fd)
        with open(w + MARK, "w") as fh:
            fh.write(owner + "\n")
    return w


def check(owner: str, w: str) -> str | None:
    """None when *w* may be removed by *owner*, else the refusal reason."""
    if not os.path.isabs(w):
        return "not absolute"
    if any(c in w for c in "*?[") or ".." in w.split("/"):
        return "glob char or '..'"
    if os.path.islink(w):
        return "is a symlink"
    if not os.path.lexists(w):
        return "does not exist"
    parent, base = os.path.split(w.rstrip("/"))
    if os.path.realpath(w) != os.path.join(os.path.realpath(parent), base):
        return "realpath mismatch"
    real = os.path.realpath(w)
    if not any(real.startswith(r + "/") and real != r for r in _roots()):
        return "outside allowed roots"
    marker = os.path.join(w, MARK) if os.path.isdir(w) else w + MARK
    try:
        with open(marker) as fh:
            if fh.read().strip() != owner:
                return "owner marker names another owner"
    except OSError:
        return "no owner marker"
    return None


def rm(owner: str, w: str) -> None:
    why = check(owner, w)
    if why:
        raise RuntimeError(f"safe_rm refused {w}: {why}")
    subprocess.run(((["chattr"] if os.geteuid() == 0 else ["sudo", "-n", "chattr"]) + ["-R", "-i", w]), capture_output=True)  # S138: one reviewed root step
    if os.path.isdir(w):
        shutil.rmtree(w)
    else:
        os.unlink(w)
        os.unlink(w + MARK)


def rm_within(owner: str, world: str, path: str) -> None:
    """Move *path* (strictly inside a marked world) into <world>/.graveyard; never deletes.
    The world, marker included, is removed once by rm() (VER ruling on r0.3.6)."""
    why = check(owner, world)
    if why:
        raise RuntimeError(f"safe_rm refused world {world}: {why}")
    if not os.path.isabs(path) or any(c in path for c in "*?[") or ".." in path.split("/"):
        raise RuntimeError(f"safe_rm refused {path}: bad path")
    parent = os.path.realpath(os.path.dirname(path))
    wreal = os.path.realpath(world)
    if not (parent == wreal or parent.startswith(wreal + "/")) or os.path.realpath(path) == wreal:
        raise RuntimeError(f"safe_rm refused {path}: not strictly inside {world}")
    if not os.path.lexists(path):
        return
    grave = os.path.join(world, ".graveyard")
    os.makedirs(grave, exist_ok=True)
    dest = tempfile.mkdtemp(prefix="g-", dir=grave)
    os.rename(path, os.path.join(dest, os.path.basename(path)))


def main(argv):
    cmd = argv[0]
    owner = argv[argv.index("--owner") + 1]
    if cmd == "new":
        print(new(owner, "--dir" in argv))
    elif cmd == "rm":
        rm(owner, argv[-1])
    elif cmd == "scoped":
        rest = argv[argv.index("--") + 1:]
        w = new(owner, True, prefix="ver-home-")
        env = dict(os.environ, SAFE_TMP=w)
        if "--as-home" in argv:
            env["HOME"] = w
        try:
            rc = subprocess.run(rest, env=env).returncode
        finally:
            rm(owner, w)
        sys.exit(rc)


if __name__ == "__main__":
    main(sys.argv[1:])
