#!/usr/bin/env python3
"""Cloud A2 mirror of the Regent's safe_rm.sh (rule r0.3.6, S138).

new(prefix, is_dir=True) -> mktemp under $TMPDIR (else /tmp) with an owner marker
  (dir: <W>/.safe_rm_owner ; file: <W>.safe_rm_owner) containing OWNER.
rm(path) refuses unless ALL hold: absolute; no glob char (* ? [) and no '..'; not a symlink;
  exists; realpath == realpath(dirname)/basename; strictly INSIDE $TMPDIR, /tmp or
  /opt/vercells/work (never the root itself); it carries the owner marker naming the same ID;
  and no visible process has its cwd, root, exe or an open fd inside it.
CLI: saferm.py new [--dir] [--prefix P] [--base B] | saferm.py rm <path>
"""
import os, shutil, sys, tempfile

OWNER = "1b1a384e-4c39-4a97-91d8-0b5f135ada3d"  # Cloud A2 project session id
DURABLE = "/opt/vercells/work"
MARK = ".safe_rm_owner"


class SafeRmRefused(Exception):
    pass


def _roots():
    roots = ["/tmp", DURABLE]
    t = os.environ.get("TMPDIR")
    if t:
        roots.insert(0, t)
    return [os.path.realpath(r) for r in roots]


def new(prefix="vercell-", is_dir=True, owner=OWNER, base=None):
    base = base or os.environ.get("TMPDIR") or "/tmp"
    if is_dir:
        w = tempfile.mkdtemp(prefix=prefix, dir=base)
        with open(os.path.join(w, MARK), "w") as f:
            f.write(owner + "\n")
    else:
        fd, w = tempfile.mkstemp(prefix=prefix, dir=base); os.close(fd)
        with open(w + MARK, "w") as f:
            f.write(owner + "\n")
    return w


def _inside(target, rp):
    return target == rp or target.startswith(rp + os.sep)


def _busy(rp):
    """Processes (that this user can see) with cwd/root/exe/fd inside rp."""
    hits, unseen = [], 0
    for pid in os.listdir("/proc"):
        if not pid.isdigit() or int(pid) == os.getpid():
            continue
        links = [f"/proc/{pid}/{k}" for k in ("cwd", "root", "exe")]
        try:
            links += [f"/proc/{pid}/fd/{fd}" for fd in os.listdir(f"/proc/{pid}/fd")]
        except OSError:
            unseen += 1
        for link in links:
            try:
                t = os.readlink(link)
            except OSError:
                continue
            if link.endswith("/root") and t == "/":
                continue
            if _inside(t.removesuffix(" (deleted)"), rp):
                hits.append(f"{pid}:{link.rsplit('/', 1)[-1] if '/fd/' not in link else 'fd'}->{t}")
    return hits, unseen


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
    hits, _ = _busy(rp)
    if hits:
        raise SafeRmRefused(f"in use by a process: {p}: {hits[:5]}")
    return marker


def rm(path, owner=OWNER):
    p = str(path)
    marker = _check(p, owner)
    if os.path.isdir(p):
        for root, dirs, _ in os.walk(p):
            for d in dirs:
                dp = os.path.join(root, d)
                if not os.path.islink(dp):
                    try:
                        os.chmod(dp, 0o755)
                    except OSError:
                        pass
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
        print(new(prefix=(a[a.index("--prefix") + 1] if "--prefix" in a else "vercell-"),
                  is_dir="--dir" in a, base=(a[a.index("--base") + 1] if "--base" in a else None)))
    elif len(a) == 2 and a[0] == "rm":
        try:
            rm(a[1])
        except SafeRmRefused as ex:
            print(f"safe_rm refused: {ex}", file=sys.stderr); sys.exit(3)
    else:
        print(__doc__, file=sys.stderr); sys.exit(2)
