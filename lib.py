"""Black-box harness for apm 1.0.1 verification cells. ASCII only."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import tempfile
import time
from pathlib import Path

import yaml

BINS = {
    "v100": "/opt/ver/v100/apm-linux-x86_64/apm",
    "v042": "/opt/ver/v042/apm-linux-x86_64/apm",
}


def bin_for(label: str) -> str:
    if label in BINS:
        return BINS[label]
    return f"/opt/ver/venv-{label[:8]}/bin/apm"


class Result:
    def __init__(self, rc, out, secs, timed_out=False, signalled=False):
        self.rc, self.out, self.secs, self.timed_out = rc, out, secs, timed_out
        self.signalled = signalled  # SIGINT was sent while the process was still running

    def __repr__(self):
        return f"rc={self.rc} {self.secs:.1f}s"


class World:
    def __init__(self, tag="w"):
        import safe_rm
        self.root = Path(safe_rm.new(safe_rm.OWNER_ID, True, prefix=f"ver-{tag}-"))
        os.chmod(self.root, 0o755)
        led = os.environ.get("VER_LEDGER")
        if led:
            with open(led, "a") as fh:
                fh.write(f"created {self.root}\n")
        w = self.root
        for d in ("home/.apm", "home/.config", "cache", "tmp", "xdg-data", "xdg-cache", "proj"):
            (w / d).mkdir(parents=True, exist_ok=True)
        (w / "gitconfig").write_text(
            '[protocol "file"]\n\tallow = always\n[maintenance]\n\tauto = false\n[gc]\n\tauto = 0\n'
        )
        keep = {"PATH", "LANG", "LC_ALL", "TERM", "USER", "LOGNAME", "SHELL"}
        env = {k: v for k, v in os.environ.items() if k in keep}
        env.update(USER="vscode", LOGNAME="vscode")
        env.update(
            HOME=str(w / "home"),
            XDG_CONFIG_HOME=str(w / "home/.config"),
            XDG_DATA_HOME=str(w / "xdg-data"),
            XDG_CACHE_HOME=str(w / "xdg-cache"),
            APM_HOME=str(w / "home/.apm"),
            APM_CACHE_DIR=str(w / "cache"),
            APM_TEMP_DIR=str(w / "tmp"),
            TMPDIR=str(w / "tmp"),
            GIT_CONFIG_GLOBAL=str(w / "gitconfig"),
            GIT_CONFIG_NOSYSTEM="1",
            GIT_TERMINAL_PROMPT="0",
            GH_TELEMETRY="0",
            DO_NOT_TRACK="1",
            COLUMNS="400",
            PYTHONUNBUFFERED="1",
        )
        self.env = env
        self.proj = w / "proj"

    def close(self):
        import safe_rm
        root = str(self.root)
        subprocess.run(chattr_cmd("-R", "-i", root), capture_output=True)
        safe_rm.rm(safe_rm.OWNER_ID, root)
        led = os.environ.get("VER_LEDGER")
        if led:
            with open(led, "a") as fh:
                fh.write(f"{'removed' if not self.root.exists() else 'LEFT'} {self.root}\n")

    def __enter__(self):
        return self

    def __exit__(self, *a):
        if not os.environ.get("VER_KEEP"):
            self.close()

    def rm_in(self, path):
        """Delete a path strictly inside this marked world (safe_rm.rm_within)."""
        import safe_rm
        safe_rm.rm_within(safe_rm.OWNER_ID, str(self.root), str(path))

    def own(self):
        """chown the world to vscode (apm runs as vscode); returns Popen user kwargs."""
        if os.geteuid() != 0:
            return {}
        subprocess.run(
            ["find", str(self.root), "(", "!", "-user", "vscode", "-o", "!", "-group", "vscode", ")",
             "-exec", "chown", "-h", "vscode:vscode", "{}", "+"],
            capture_output=True,
        )
        return {"user": "vscode", "group": "vscode", "extra_groups": []}

    def write(self, rel, text, base=None):
        p = (base or self.proj) / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        return p

    def run(self, binary, *args, cwd=None, timeout=180, sigint_at=None, env=None):
        r = self._run(binary, *args, cwd=cwd, timeout=timeout, sigint_at=sigint_at, env=env)
        if sigint_at is not None and r.signalled:
            d = SIG_STATS.setdefault(os.environ.get("VER_CELL", "?"), {"sent": 0, "landed": 0})
            d["sent"] += 1
            d["landed"] += int(r.rc != 0 or "Aborted!" in r.out)
        log = os.environ.get("VER_HINTLOG")
        if log:
            hints = printed_commands(r.out)
            if hints:
                with open(log, "a") as fh:
                    fh.write(json.dumps({"cell": os.environ.get("VER_CELL", "?"), "argv": [os.path.basename(str(binary)), *map(str, args)],
                                         "rc": r.rc, "signalled": r.signalled, "hints": hints,
                                         "lines": [ln.strip() for ln in r.out.splitlines() if any(h in ln for h in hints)]}) + "\n")
        return r

    def _run(self, binary, *args, cwd=None, timeout=180, sigint_at=None, env=None):
        e = dict(self.env)
        if env:
            e.update(env)
        t0 = time.time()
        extra = self.own()
        if False:
            subprocess.run(
                ["find", str(self.root), "(", "!", "-user", "vscode", "-o", "!", "-group", "vscode", ")",
                 "-exec", "chown", "-h", "vscode:vscode", "{}", "+"],
                capture_output=True,
            )
            extra = {"user": "vscode", "group": "vscode", "extra_groups": []}
        p = subprocess.Popen(
            [binary, *args],
            **extra,
            cwd=str(cwd or self.proj),
            env=e,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
        if sigint_at is not None:
            try:
                out, _ = p.communicate(timeout=sigint_at)
                return Result(p.returncode, out.decode("utf-8", "replace"), time.time() - t0)
            except subprocess.TimeoutExpired:
                try:
                    with open(f"/proc/{p.pid}/stat") as fh:
                        state = fh.read().rsplit(")", 1)[1].split()[0]
                except OSError:
                    state = "Z"
                if state == "Z":  # already exited (zombie, not reaped): a signal now reaches nothing
                    sig = False
                else:
                    try:
                        os.killpg(p.pid, signal.SIGINT)
                        sig = True
                        self._t_sig = time.time() - t0
                    except ProcessLookupError:
                        sig = False
        else:
            sig = False
        try:
            out, _ = p.communicate(timeout=timeout)
            res = Result(p.returncode, out.decode("utf-8", "replace"), time.time() - t0, signalled=sig if sigint_at is not None else False)
            res.t_sig = getattr(self, "_t_sig", None) if res.signalled else None
            self._t_sig = None
            return res
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
            out, _ = p.communicate()
            return Result(-9, out.decode("utf-8", "replace"), time.time() - t0, True)


# Harness validity (VER, B2 disclosure): a driver launched from a non-interactive shell can inherit SIGINT as
# IGNORED; every child apm would then ignore Ctrl-C and timed-SIGINT cells pass vacuously. Restore SIG_DFL before
# any apm is spawned and prove a child sees SIGINT not ignored (SigIgn bit for signal 2 = mask 0x2).
signal.signal(signal.SIGINT, signal.SIG_DFL)
# S138 parity: worlds are built with the root driver's umask (022). The test user's login umask (002) makes
# APM_HOME group-writable, which APM rightly treats as unsafe for journal replay; that is an environment change,
# not the product under test.
os.umask(0o022)


def _sigint_ignored_in_child() -> bool:
    out = subprocess.run(["grep", "SigIgn", "/proc/self/status"], capture_output=True, text=True).stdout
    return bool(int(out.split()[1], 16) & (1 << (signal.SIGINT - 1)))


if _sigint_ignored_in_child():
    raise SystemExit("harness invalid: children inherit SIGINT as ignored after SIG_DFL restore")
SIGINT_CHILD_CHECK = "SigIgn SIGINT bit clear in child"

# Per-cell timed-SIGINT accounting: sent = SIGINT delivered while apm still ran; landed = it took effect
# (rc != 0 or 'Aborted!'). A cell with sent > 0 and landed == 0 is INVALID, never PASS.
SIG_STATS: dict = {}


def sig_stats(cell: str) -> tuple:
    d = SIG_STATS.get(cell, {})
    return d.get("sent", 0), d.get("landed", 0)



def as_test_user() -> dict:
    """Popen kwargs that run a child as the test user: a user switch only when the driver is root (S138: the
    driver itself is the non-root test user, and a non-root process cannot setgroups)."""
    return {"user": "vscode", "group": "vscode", "extra_groups": []} if os.geteuid() == 0 else {}


def chattr_cmd(*args):
    """S138: the ONE root step of this harness (immutable-file fault injection / lifting it inside an owner-marked
    world). As root: chattr directly; as the non-root test user: a single `sudo -n chattr ...`."""
    return (["chattr"] if os.geteuid() == 0 else ["sudo", "-n", "chattr"]) + [str(a) for a in args]


_PRINTED = re.compile(r"""['`"](apm(?: [^'`"\n]*)?)['`"]""")


def printed_commands(out: str) -> list:
    """Every apm command the output prints in quotes ('apm ...', `apm ...`, "apm ..."), verbatim, in order."""
    return [m.group(1) for m in _PRINTED.finditer(out)]


def hint_argv(cmd: str) -> list:
    """S-rule (#7324): the argv of a printed command, shell quoting removed and nothing added."""
    import shlex
    argv = shlex.split(cmd)
    assert argv and argv[0] == "apm", cmd
    return argv[1:]


def snapshot(root: Path, skip=()) -> dict:
    snap = {}
    root = Path(root)
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames.sort()
        rel_dir = os.path.relpath(dirpath, root)
        if any(rel_dir == s or rel_dir.startswith(s + "/") for s in skip):
            dirnames[:] = []
            continue
        for name in dirnames + filenames:
            p = Path(dirpath) / name
            rel = os.path.relpath(p, root)
            if rel in skip:
                continue
            st = os.lstat(p)
            if stat.S_ISLNK(st.st_mode):
                snap[rel] = "L:" + os.readlink(p)
            elif stat.S_ISFIFO(st.st_mode):
                snap[rel] = "FIFO"
            elif stat.S_ISDIR(st.st_mode):
                snap[rel] = "D"
            elif stat.S_ISREG(st.st_mode):
                snap[rel] = "F:" + hashlib.sha256(p.read_bytes()).hexdigest()[:16]
            else:
                snap[rel] = "?"
    return snap


def diff(a: dict, b: dict) -> list[str]:
    out = []
    for k in sorted(set(a) | set(b)):
        if a.get(k) != b.get(k):
            out.append(f"{k}:{a.get(k, '-')[:6]}->{b.get(k, '-')[:6]}")
    return out


def non_ascii(text: str) -> bool:
    return any(ord(c) > 126 or (ord(c) < 32 and c not in "\n\r\t\x1b") for c in text)


def has_tb(text: str) -> bool:
    return "Traceback (most recent call last)" in text


def lock(proj: Path) -> dict:
    p = Path(proj) / "apm.lock.yaml"
    return yaml.safe_load(p.read_text()) if p.exists() else {}


def lock_deps(proj: Path) -> list:
    d = lock(proj).get("dependencies") or []
    return d if isinstance(d, list) else list(d.values())


def lock_matches_tree(proj: Path) -> list[str]:
    """Every deployed file the lock records exists on disk."""
    missing = []
    for dep in lock_deps(proj):
        for f in dep.get("deployed_files") or []:
            if not (Path(proj) / f).exists():
                missing.append(f)
    return missing


def invariants(w: World, binary: str, cmd: tuple, *, frozen=True) -> list[str]:
    """Apply release invariants after a mutating command. Returns problems."""
    probs = []
    miss = lock_matches_tree(w.proj)
    if miss:
        probs.append(f"lock-missing:{miss[:3]}")
    if frozen:
        a = w.run(binary, "audit", "--ci")
        cp = w.root / "frozen-copy"
        if cp.exists():
            w.rm_in(cp)
        shutil.copytree(w.proj, cp, symlinks=True)
        f = w.run(binary, "install", "--frozen", cwd=cp)
        w.rm_in(cp)
        if (a.rc == 0) != (f.rc == 0):
            probs.append(f"frozen({f.rc})!=audit({a.rc})")
        for x in (a, f):
            if non_ascii(x.out):
                probs.append("non-ascii")
    if cmd:
        before = snapshot(w.proj)
        r = w.run(binary, *cmd)
        d = diff(before, snapshot(w.proj))
        if d:
            probs.append(f"repeat-not-noop:{d[:4]}")
        if non_ascii(r.out):
            probs.append("non-ascii")
    return probs


def xlines(text: str) -> list[str]:
    return [ln for ln in text.splitlines() if ln.lstrip().startswith("[x]")]


def short(text: str, n=160) -> str:
    return re.sub(r"\s+", " ", text).strip()[:n]


def jload(p: Path):
    try:
        return json.loads(Path(p).read_text())
    except Exception:
        return None
