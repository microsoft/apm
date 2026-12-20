#!/usr/bin/env python3
"""Mirror of the Regent's safe_rm.sh (rule r0.3.6) for Cloud A.

new(prefix, is_dir=True) -> mktemp under $TMPDIR (else /tmp) with an owner marker
  (dir: <W>/.safe_rm_owner ; file: <W>.safe_rm_owner) containing OWNER.
rm(path) refuses unless ALL hold: absolute; no glob char (* ? [) and no '..'; not a symlink;
  exists; realpath == realpath(dirname)/basename; strictly INSIDE $TMPDIR, /tmp or a session
  files/ dir (never the root itself); and it carries the owner marker naming the same ID.
CLI: saferm.py new [--dir] [--prefix P] | saferm.py rm <path>   (owner fixed to OWNER below)
"""
import os, shutil, sys, tempfile

OWNER = "d0207511-6043-454b-8a4c-93e1f580137d"  # Cloud A project session id
SESSION_FILES = "/root/.copilot/session-state/dfd0db7d928645c89fe5dd6ff26d6c49/files"
MARK = ".safe_rm_owner"


class SafeRmRefused(Exception):
    pass


def _roots():
    roots = ["/tmp", SESSION_FILES]
    t = os.environ.get("TMPDIR")
    if t:
        roots.insert(0, t)
    return [os.path.realpath(r) for r in roots]


def new(prefix="vercell-", is_dir=True, owner=OWNER):
    base = os.environ.get("TMPDIR") or "/tmp"
    if is_dir:
        w = tempfile.mkdtemp(prefix=prefix, dir=base)
        with open(os.path.join(w, MARK), "w") as f:
            f.write(owner + "\n")
    else:
        fd, w = tempfile.mkstemp(prefix=prefix, dir=base); os.close(fd)
        with open(w + MARK, "w") as f:
            f.write(owner + "\n")
    return w


def _check(path, owner):
    p = str(path)
    if not os.path.isabs(p):
        raise SafeRmRefused(f"not absolute: {p}")
    if any(c in p for c in "*?[") or ".." in p.split(os.sep):
        raise SafeRmRefused(f"glob char or '..': {p}")
    if os.path.islink(p):
        raise SafeRmRefused(f"is a symlink: {p}")
    if not os.path.lexists(p):
        raise SafeRmRefused(f"does not exist: {p}")
    rp = os.path.realpath(p)
    if rp != os.path.join(os.path.realpath(os.path.dirname(p)), os.path.basename(p)):
        raise SafeRmRefused(f"realpath mismatch: {p}")
    if not any(rp != r and rp.startswith(r + os.sep) for r in _roots()):
        raise SafeRmRefused(f"not strictly inside an allowed root: {p}")
    marker = os.path.join(p, MARK) if os.path.isdir(p) else p + MARK
    try:
        if open(marker).read().strip() != owner:
            raise SafeRmRefused(f"owner marker names another owner: {p}")
    except OSError:
        raise SafeRmRefused(f"no owner marker: {p}")
    return marker


def rm(path, owner=OWNER):
    p = str(path)
    marker = _check(p, owner)
    if os.path.isdir(p):
        for root, dirs, _ in os.walk(p):  # restore perms a cell may have dropped (chmod 000 legs)
            for d in dirs:
                dp = os.path.join(root, d)
                if not os.path.islink(dp):
                    try:
                        os.chmod(dp, 0o755)
                    except OSError:
                        pass
        # Remove the contents first and the owner marker last, so a failed
        # delete leaves the marker and a later rm can still finish the job.
        mname = os.path.basename(marker)
        for e in os.listdir(p):
            if e == mname:
                continue
            ep = os.path.join(p, e)
            if os.path.isdir(ep) and not os.path.islink(ep):
                shutil.rmtree(ep)
            else:
                os.unlink(ep)
        os.unlink(marker); os.rmdir(p)
    else:
        os.unlink(p); os.unlink(marker)


if __name__ == "__main__":
    a = sys.argv[1:]
    if a and a[0] == "new":
        print(new(prefix=(a[a.index("--prefix") + 1] if "--prefix" in a else "vercell-"), is_dir="--dir" in a))
    elif len(a) == 2 and a[0] == "rm":
        try:
            rm(a[1])
        except SafeRmRefused as ex:
            print(f"safe_rm refused: {ex}", file=sys.stderr); sys.exit(3)
    else:
        print(__doc__, file=sys.stderr); sys.exit(2)
