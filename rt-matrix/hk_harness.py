"""Shared fixtures for the 0.39.3 hook-cluster acceptance cells (test_rt_hk*.py).

Hermetic: local-path packages, isolated HOME, real CLI in a subprocess with a 60 s cap.
Every cell prints one EVIDENCE json line (pytest -rA shows it for passes and failures alike).
Run: RT_REPO=<apm checkout> <venv>/bin/python -m pytest test_rt_hk*.py -p no:xdist -rA
"""

from __future__ import annotations

import json
import os
import signal
import socket
import stat
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

REPO = Path(os.environ["RT_REPO"]).resolve()
sys.path.insert(0, str(REPO))
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment  # noqa: E402

TIMEOUT = int(os.environ.get("HK_TIMEOUT", "60"))
CFG = {
    "claude": ".claude/settings.json",
    "cursor": ".cursor/hooks.json",
    "codex": ".codex/hooks.json",
    "gemini": ".gemini/settings.json",
    "antigravity": ".agents/hooks.json",
    "windsurf": ".windsurf/hooks.json",
}
ROOT = {t: c.split("/")[0] for t, c in CFG.items()} | {"copilot": ".github"}
SCOPES = ("project", "user", "home_root")
GUARD = "print('ok')\n"


def hooks_doc(commands: list[str], matcher: str = "Bash") -> dict:
    return {"hooks": {"PreToolUse": [{"matcher": matcher, "hooks": [{"type": "command", "command": c}]}
                                     for c in commands]}}


@dataclass
class R:
    rc: int | None
    text: str
    hang: bool

    def warns(self) -> list[str]:
        return [ln.strip() for ln in self.text.splitlines()
                if ("[!]" in ln or "[x]" in ln) and "Policy enforcement disabled" not in ln]

    def names(self, name: str) -> bool:
        """The output names the path (any line: refusals print the reason under the [x] header)."""
        return name in self.text

    def not_deployed_at_user_scope(self, target: str) -> bool:
        """The CLI states this target deploys no hooks at user scope: the cell is N/A, not a pass."""
        return any("User scope does not deploy these primitives" in ln and target in ln
                   for ln in self.text.splitlines())

    def tail(self) -> str:
        return f"rc={self.rc} hang={self.hang}\n{self.text[-1500:]}"


def lstate(p: Path) -> dict:
    """Identity of the path object itself (never follows a link)."""
    try:
        st = os.lstat(p)
    except FileNotFoundError:
        return {"kind": "absent"}
    except OSError as e:
        return {"kind": f"err{e.errno}"}
    kind = ("link" if stat.S_ISLNK(st.st_mode) else "file" if stat.S_ISREG(st.st_mode) else
            "dir" if stat.S_ISDIR(st.st_mode) else "fifo" if stat.S_ISFIFO(st.st_mode) else
            "sock" if stat.S_ISSOCK(st.st_mode) else "other")
    out = {"kind": kind, "ino": st.st_ino}
    if kind == "link":
        out["to"] = os.readlink(p)
    return out


def read_bytes(p: Path) -> bytes | None:
    """Bytes of a regular file reached through links; None for anything else (never blocks)."""
    try:
        if stat.S_ISREG(os.stat(p).st_mode):
            return p.read_bytes()
    except OSError:
        pass
    return None


class World:
    """One isolated user + one consumer root for a scope (project | user (-g) | home_root)."""

    def __init__(self, tmp: Path, scope: str = "project", targets=("claude",), mkdirs=True):
        self.iso = IsolatedApmEnvironment.create(tmp / "w", base_env=dict(os.environ))
        self.env = self.iso.subprocess_env(overrides={"NO_COLOR": "1", "COLUMNS": "400"})
        for v in ("CI", "GITHUB_ACTIONS", "TF_BUILD", "BUILDKITE", "GITLAB_CI"):
            self.env.pop(v, None)  # a CI runner would switch install to implicit --frozen
        self.env["PYTHONFAULTHANDLER"] = "1"
        self.scope, self.targets = scope, tuple(targets)
        self.home = self.iso.home
        self.dot = self.iso.root / "dotfiles"
        self.dot.mkdir()
        if scope == "user":
            self.mroot, self.cwd, self.flag, self.base = self.iso.config_root, self.home, ["-g"], self.home
        elif scope == "project":
            self.mroot = self.cwd = self.base = self.iso.work_root / "proj"
            self.cwd.mkdir()
            self.flag = []
        elif scope == "home_root":
            self.mroot = self.cwd = self.base = self.home
            self.flag = []
        else:
            raise ValueError(scope)
        if mkdirs:
            for t in self.targets:
                (self.base / ROOT[t]).mkdir(parents=True, exist_ok=True)
        self.pkgdir = self.iso.package_root / "pkga"

    # ---------------------------------------------------------------- packages
    def pkg(self, commands: list[str] | None = None, *, version="1.0.0", scripts=("hooks/scripts/pkga.py",),
            raw: dict | None = None) -> Path:
        """(Re)write pkga. commands=None and raw=None ships no hooks."""
        import shutil

        d = self.pkgdir
        if (d / "hooks").exists():
            shutil.rmtree(d / "hooks")
        (d / ".apm/skills/s").mkdir(parents=True, exist_ok=True)
        (d / "apm.yml").write_text(f"name: pkga\nversion: {version}\n")
        (d / ".apm/skills/s/SKILL.md").write_text("---\nname: s\ndescription: a\n---\nb\n")
        if commands is None and raw is None:
            return d
        (d / "hooks").mkdir()
        for s in scripts:
            (d / s).parent.mkdir(parents=True, exist_ok=True)
            (d / s).write_text(GUARD)
        doc = raw if raw is not None else hooks_doc(commands)
        (d / "hooks/hooks.json").write_text(json.dumps(doc, indent=2))
        return d

    def hooked(self, version="1.0.0") -> Path:
        return self.pkg(["python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/pkga.py"], version=version)

    def manifest(self, deps=None, root: Path | None = None):
        deps = [str(self.pkgdir)] if deps is None else deps
        root = root or self.mroot
        root.mkdir(parents=True, exist_ok=True)
        lines = ["name: p", "version: 1.0.0", "targets: [" + ", ".join(self.targets) + "]", "dependencies:"]
        lines += (["  apm:"] + [f"    - {json.dumps(d)}" for d in deps]) if deps else ["  apm: []"]
        (root / "apm.yml").write_text("\n".join(lines) + "\n")

    # ---------------------------------------------------------------- CLI
    def apm(self, *args, cwd: Path | None = None, stdin_open=False, env=None) -> R:
        with tempfile.TemporaryFile("w+") as o:
            p = subprocess.Popen([sys.executable, "-m", "apm_cli.cli", *args], cwd=cwd or self.cwd,
                                 env=env or self.env, stdout=o, stderr=subprocess.STDOUT, text=True,
                                 stdin=subprocess.PIPE if stdin_open else subprocess.DEVNULL)
            hang = False
            try:
                rc = p.wait(timeout=TIMEOUT)
            except subprocess.TimeoutExpired:
                hang, rc = True, None
                p.send_signal(signal.SIGABRT)  # faulthandler prints the blocked frames
                try:
                    p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait()
            if p.stdin:
                p.stdin.close()
            o.seek(0)
            return R(rc, o.read(), hang)

    def install(self, *extra, **kw) -> R:
        return self.apm("install", "--no-policy", *self.flag, *extra, **kw)

    def uninstall(self, **kw) -> R:
        return self.apm("uninstall", str(self.pkgdir), *self.flag, **kw)

    # ---------------------------------------------------------------- paths
    def cfg(self, target="claude") -> Path:
        return self.base / CFG[target]

    def sidecar(self, target="claude") -> Path:
        return self.base / ROOT[target] / "apm-hooks.json"

    def lock(self) -> Path:
        return self.mroot / "apm.lock.yaml"

    def text_of_hook_targets(self) -> str:
        """Bytes of every regular file under the consumer's harness roots, links followed (for oracles)."""
        out = []
        for root in {ROOT[t] for t in ROOT}:
            for dp, _dn, fn in os.walk(self.base / root, followlinks=True):
                for f in fn:
                    b = read_bytes(Path(dp) / f)
                    if b is not None:
                        out.append(b.decode("utf-8", "replace"))
        return "\n".join(out)

    def tree_has(self, target: str, needle: str) -> list[str]:
        """Files under the target root (links followed for regular files) whose bytes hold needle."""
        hits = []
        root = self.base / ROOT[target]
        if not root.exists():
            return hits
        for dp, _dn, fn in os.walk(root, followlinks=False):
            for f in fn:
                b = read_bytes(Path(dp) / f)
                if b is not None and needle.encode() in b:
                    hits.append(str((Path(dp) / f).relative_to(self.base)))
        return hits


# -------------------------------------------------------------------- special files
NON_REGULAR = ("fifo", "link_fifo", "stdin", "devnull", "socket", "dir", "loop", "dangling")


def make_kind(path: Path, kind: str, dot: Path) -> None:
    """Replace path with a special object of the given kind (parents must exist)."""
    if path.is_symlink() or path.is_file():
        path.unlink()
    path.parent.mkdir(parents=True, exist_ok=True)
    if kind == "fifo":
        os.mkfifo(path)
    elif kind == "link_fifo":
        os.mkfifo(dot / "cfg.fifo")
        os.symlink(dot / "cfg.fifo", path)
    elif kind == "stdin":
        os.symlink("/dev/stdin", path)
    elif kind == "devnull":
        os.symlink("/dev/null", path)
    elif kind == "socket":
        cwd = os.getcwd()
        os.chdir(path.parent)  # AF_UNIX path length cap: bind relative
        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.bind(path.name)
            _SOCKETS.append(s)
        finally:
            os.chdir(cwd)
    elif kind == "dir":
        path.mkdir()
    elif kind == "loop":
        os.symlink(dot / "loop_b", path)
        os.symlink(path, dot / "loop_b")
    elif kind == "dangling":
        os.symlink(dot / "missing.json", path)
    else:
        raise ValueError(kind)


_SOCKETS: list = []
STDIN_KINDS = {"stdin"}


def evidence(cell: str, promise: str, cls: str, **kw) -> None:
    """One machine-readable line per cell; cls is gate | guard | info."""
    print("EVIDENCE " + json.dumps({"cell": cell, "promise": promise, "class": cls, **kw}, default=str))


def tree_bytes_home(w: "World") -> dict[str, bytes]:
    """Every regular file and link under the consumer root (links as their target text), caches out."""
    out: dict[str, bytes] = {}
    skip = (".cache", ".apm/cache", ".apm/logs", "Library/Caches")
    for dp, dn, fn in os.walk(w.base):
        rel_dir = os.path.relpath(dp, w.base)
        dn[:] = [d for d in dn if not any(os.path.normpath(os.path.join(rel_dir, d)).startswith(s) for s in skip)
                 and not os.path.islink(os.path.join(dp, d))]
        for f in fn + [d for d in os.listdir(dp) if os.path.islink(os.path.join(dp, d)) and d not in fn]:
            p = os.path.join(dp, f)
            rel = os.path.normpath(os.path.join(rel_dir, f))
            if os.path.islink(p):
                out[rel] = b"link:" + os.readlink(p).encode()
            elif os.path.isfile(p) and stat.S_ISREG(os.lstat(p).st_mode):
                out[rel] = open(p, "rb").read()
    return out


def make_bundle(w: "World", targets: str = "claude"):
    """Build a real APM bundle of pkga by packing the package itself (pack refuses LOCAL dependencies).

    Bundles are target-agnostic, so the packed manifest always declares claude. Whatever pack writes
    (an archive or a bundle dir, under --output or ./build) is found by diffing the world before/after.
    Returns (bundle or None, [step results]).
    """
    m = w.pkgdir / "apm.yml"
    text = "\n".join(ln for ln in m.read_text().splitlines() if not ln.startswith("targets:")) + "\n"
    if "license:" not in text:
        text += "license: MIT\n"
    m.write_text(text + "targets: [claude]\n")
    steps = []

    def snapshot():
        return {p for p in w.iso.root.rglob("*") if "bundle" in p.name or p.suffix in (".zip", ".gz", ".tgz")
                or p.parent.name == "build"}

    for n, args in enumerate((["--format", "apm", "--archive"], ["--archive"], [])):
        out = w.iso.work_root / f"bundle-out-{n}"
        before = snapshot()
        steps.append(w.apm("pack", *args, "--output", str(out), cwd=w.pkgdir))
        new = sorted(snapshot() - before)
        archives = [p for p in new if p.is_file() and p.suffix in (".zip", ".gz", ".tgz")]
        dirs = [p for p in new if p.is_dir() and (p.parent == out or p.parent.name == "build")]
        if steps[-1].rc == 0 and (archives or dirs):
            return (archives or dirs)[0], steps
    return None, steps
