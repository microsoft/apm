"""#5564 (#5544) acceptance cells: read-only local packages and the removal helper.

The removal helper may change modes and delete only inside the tree it removes. Outside
entries keep their modes and contents. Every removal runs in a subprocess with a timeout.
Run: RT_REPO=<apm checkout> <venv>/bin/python -m pytest test_rt5544.py -p no:xdist -rA
"""

from __future__ import annotations

import json
import os
import socket
import stat
import subprocess
import sys
import unicodedata
from pathlib import Path

import pytest

REPO = Path(os.environ["RT_REPO"]).resolve()
sys.path.insert(0, str(REPO))
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment  # noqa: E402

RMTREE = r"""
import json, os, sys
from apm_cli.utils.file_ops import robust_rmtree
target = sys.argv[1]
swap = json.loads(sys.argv[2]) if len(sys.argv) > 2 else None
if swap:
    real_isdir = os.path.isdir
    done = []
    def isdir(p):
        if not done and os.path.abspath(p) == os.path.abspath(swap["at"]):
            done.append(1)
            os.rename(swap["at"], swap["at"] + ".moved")
            os.symlink(swap["to"], swap["at"])
        return real_isdir(p)
    os.path.isdir = isdir
try:
    robust_rmtree(target)
    print("REMOVED" if not os.path.lexists(target) else "PRESENT")
except OSError as exc:
    print("ERROR", type(exc).__name__, exc)
"""


def snap(root: Path) -> dict:
    """Modes and contents of every entry under *root* (no link following)."""
    out = {}
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        for name in [*dirnames, *filenames, "."]:
            p = Path(dirpath) / name if name != "." else Path(dirpath)
            try:
                st = os.lstat(p)
            except FileNotFoundError:
                continue
            data = None
            if stat.S_ISREG(st.st_mode):
                try:
                    data = p.read_bytes().hex()
                except PermissionError:
                    data = "unreadable"
            out[str(p.relative_to(root))] = (stat.S_IMODE(st.st_mode), stat.S_IFMT(st.st_mode), data)
    return out


def rmtree(target: Path, swap: dict | None = None, timeout=30) -> str:
    args = [sys.executable, "-c", RMTREE, str(target)] + ([json.dumps(swap)] if swap else [])
    try:
        cp = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return "HANG"
    return (cp.stdout.strip() or "") + (" STDERR:" + cp.stderr[-600:] if cp.returncode else "")


def chmod_tree(root: Path, mode_dir: int, mode_file: int):
    for dirpath, dirnames, filenames in os.walk(root, topdown=False):
        for f in filenames:
            p = Path(dirpath) / f
            if not p.is_symlink():
                os.chmod(p, mode_file)
        os.chmod(dirpath, mode_dir)


def restore(root: Path):
    """Make anything left writable so pytest can clean tmp."""
    if not root.exists():
        return
    for dirpath, dirnames, filenames in os.walk(root):
        for n in [*dirnames, *filenames]:
            p = Path(dirpath) / n
            if not p.is_symlink():
                try:
                    os.chmod(p, 0o700)
                except OSError:
                    pass
        try:
            os.chmod(dirpath, 0o700)
        except OSError:
            pass


@pytest.fixture
def area(tmp_path):
    yield tmp_path
    restore(tmp_path)


def outside_dir(area: Path, mode=0o555) -> tuple[Path, dict]:
    o = area / "outside"
    (o / "sub").mkdir(parents=True)
    (o / "keep.txt").write_text("outside data")
    (o / "sub/deep.txt").write_text("deep")
    os.chmod(o / "keep.txt", 0o444)
    os.chmod(o / "sub", 0o555)
    os.chmod(o, mode)
    return o, snap(o)


# ------------------------------------------------------------------ removal helper cells

def test_R03_readonly_dir_with_link_to_outside_dir(area):
    o, before = outside_dir(area)
    t = area / "tree"; ro = t / "ro"; ro.mkdir(parents=True)
    (ro / "f.txt").write_text("x")
    os.symlink(o, ro / "link")
    chmod_tree(t, 0o555, 0o444)
    res = rmtree(t)
    assert snap(o) == before, f"outside dir changed: {res}"
    assert "REMOVED" in res, res


def test_R04_readonly_dir_with_link_to_outside_file(area):
    o, _ = outside_dir(area, mode=0o755)
    f = o / "keep.txt"; before = (stat.S_IMODE(os.lstat(f).st_mode), f.read_text())
    t = area / "tree"; ro = t / "ro"; ro.mkdir(parents=True)
    os.symlink(f, ro / "flink")
    chmod_tree(t, 0o555, 0o444)
    res = rmtree(t)
    assert (stat.S_IMODE(os.lstat(f).st_mode), f.read_text()) == before, res
    assert "REMOVED" in res, res


def test_R05_symlink_loop(area):
    t = area / "tree"; ro = t / "ro"; ro.mkdir(parents=True)
    os.symlink("b", ro / "a"); os.symlink("a", ro / "b"); os.symlink(".", ro / "self")
    chmod_tree(t, 0o555, 0o444)
    res = rmtree(t)
    assert res != "HANG" and "REMOVED" in res, res


def test_R06_root_parent_outside_is_readonly(area):
    """Removing root needs write on its parent (outside the tree): never chmod it."""
    parent = area / "ro-parent"; t = parent / "tree"
    (t / "d").mkdir(parents=True); (t / "d/f").write_text("x")
    chmod_tree(t, 0o555, 0o444)
    os.chmod(parent, 0o555)
    pmode = stat.S_IMODE(os.lstat(parent).st_mode)
    res = rmtree(t)
    assert stat.S_IMODE(os.lstat(parent).st_mode) == pmode, f"parent outside the tree was chmodded: {res}"
    assert "REMOVED" not in res, "removed a dir from a read-only parent?" + res


def test_R07_root_is_link_to_outside_readonly_dir(area):
    o, before = outside_dir(area)
    link = area / "rootlink"; os.symlink(o, link)
    res = rmtree(link)
    assert snap(o) == before, res
    assert not os.path.lexists(link), "link root not removed: " + res


def test_R08_fifo_and_socket_entries(area):
    t = area / "tree"; ro = t / "ro"; ro.mkdir(parents=True)
    os.mkfifo(ro / "fifo")
    sock_path = ro / "s.sock"
    if len(str(sock_path)) < 100:
        s = socket.socket(socket.AF_UNIX); s.bind(str(sock_path)); s.close()
    chmod_tree(t, 0o555, 0o444)
    res = rmtree(t)
    assert res != "HANG", "removal hangs on a FIFO"
    assert "REMOVED" in res, res


def test_R09_case_and_nfd_names(area):
    t = area / "tree"; ro = t / "ro"; ro.mkdir(parents=True)
    for n in [unicodedata.normalize("NFD", "Caf\u00e9"), "cafe", "CAFE", "x y\t"]:
        try:
            (ro / n).write_text("x")
        except OSError:
            pass
    chmod_tree(t, 0o555, 0o444)
    res = rmtree(t)
    assert "REMOVED" in res, res


def test_R12_toctou_dir_swapped_for_link_before_isdir(area):
    """A dir the walk cannot list (mode 0o200) is swapped for a link to an outside dir
    just before the helper's isdir() check. Outside must keep modes and contents."""
    o, before = outside_dir(area)
    t = area / "tree"; d = t / "wo"; (d / "inner").mkdir(parents=True); (d / "inner/f").write_text("x")
    os.chmod(d / "inner", 0o200)
    res = rmtree(t, swap={"at": str(d / "inner"), "to": str(o)})
    assert snap(o) == before, f"outside changed after swap: {res}"
    assert res != "HANG", res


def test_R13_write_only_leftover_dir_removed(area):
    """d-w------- directories left by an earlier failed removal are removable."""
    t = area / "tree"; d = t / "pkg"; (d / ".apm/skills/x").mkdir(parents=True)
    (d / ".apm/skills/x/SKILL.md").write_text("x")
    os.chmod(d / ".apm/skills/x", 0o200); os.chmod(d / ".apm", 0o200); os.chmod(d, 0o200)
    res = rmtree(t)
    assert "REMOVED" in res, res


def test_R14_child_readonly_parent_is_root(area):
    """Direct child of root is read-only and root is read-only: root may be fixed (inside), above root not."""
    above = area / "above"; t = above / "tree"; (t / "c").mkdir(parents=True); (t / "c/f").write_text("x")
    chmod_tree(t, 0o555, 0o444)
    amode = stat.S_IMODE(os.lstat(above).st_mode)
    res = rmtree(Path(str(t) + "/"))
    assert stat.S_IMODE(os.lstat(above).st_mode) == amode, res
    assert "REMOVED" in res, res


# ------------------------------------------------------------------ CLI journeys

class Proj:
    def __init__(self, tmp: Path):
        self.iso = IsolatedApmEnvironment.create(tmp / "s", base_env=dict(os.environ))
        self.env = self.iso.subprocess_env(overrides={"NO_COLOR": "1", "COLUMNS": "200"})
        for ci_var in ("CI", "GITHUB_ACTIONS", "TF_BUILD", "BUILDKITE", "GITLAB_CI"):
            self.env.pop(ci_var, None)  # a CI runner would switch install to implicit --frozen
        self.proj = self.iso.work_root / "proj"; self.proj.mkdir()

    def pkg(self, d: Path):
        (d / ".apm/skills/hello").mkdir(parents=True)
        (d / "apm.yml").write_text("name: rokpkg\nversion: 1.0.0\n")
        (d / ".apm/skills/hello/SKILL.md").write_text("---\nname: hello\ndescription: hi\n---\nbody\n")
        (d / "run.sh").write_text("#!/bin/sh\necho hi\n"); os.chmod(d / "run.sh", 0o755)
        chmod_tree(d, 0o555, 0o444); os.chmod(d / "run.sh", 0o555)
        return snap(d)

    def manifest(self, dep: str):
        (self.proj / "apm.yml").write_text(f"name: p\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n    - {json.dumps(dep)}\n")

    def apm(self, *a, timeout=120):
        return subprocess.run([sys.executable, "-m", "apm_cli.cli", *a], cwd=self.proj, env=self.env,
                              capture_output=True, text=True, timeout=timeout)


def _out(cp):
    return f"rc={cp.returncode}\n{(cp.stdout + cp.stderr)[-1500:]}"


def test_R01_readonly_local_source_installs_and_reinstalls(area):
    p = Proj(area); src = p.iso.package_root / "rokpkg"; p.pkg(src)
    p.manifest(str(src))
    cp = p.apm("install", "--no-policy"); assert cp.returncode == 0, _out(cp)
    cp = p.apm("install", "--no-policy"); assert cp.returncode == 0, "reinstall over the copy failed\n" + _out(cp)
    assert "flags" not in cp.stdout + cp.stderr


def test_R02_source_modes_unchanged_copy_writable(area):
    p = Proj(area); src = p.iso.package_root / "rokpkg"; before = p.pkg(src)
    p.manifest(str(src))
    cp = p.apm("install", "--no-policy"); assert cp.returncode == 0, _out(cp)
    p.apm("install", "--no-policy")
    assert snap(src) == before, "source tree modes or contents changed"
    copies = [d for d in (p.proj / "apm_modules").rglob("rokpkg") if d.is_dir()] if (p.proj / "apm_modules").exists() else []
    assert copies, "no copy under apm_modules"
    for c in copies:
        for dirpath, dirnames, filenames in os.walk(c):
            assert os.stat(dirpath).st_mode & stat.S_IWUSR, f"copy dir not owner-writable: {dirpath}"
            for f in filenames:
                fp = Path(dirpath) / f
                assert os.lstat(fp).st_mode & stat.S_IWUSR, f"copy file not owner-writable: {fp}"
        run = next(c.rglob("run.sh"), None)
        assert run is None or os.stat(run).st_mode & stat.S_IXUSR, "execute bit lost"


def test_R10_dotdot_in_local_source_path(area):
    p = Proj(area); src = p.iso.package_root / "rokpkg"; before = p.pkg(src)
    rel = os.path.relpath(src, p.proj)
    p.manifest(f"./{os.path.dirname(rel)}/../{os.path.basename(os.path.dirname(rel))}/rokpkg")
    cp = p.apm("install", "--no-policy"); assert cp.returncode == 0, _out(cp)
    cp = p.apm("install", "--no-policy"); assert cp.returncode == 0, _out(cp)
    assert snap(src) == before


def test_R11_symlinked_local_modules_dir(area):
    p = Proj(area); src = p.iso.package_root / "rokpkg"; p.pkg(src)
    p.manifest(str(src))
    assert p.apm("install", "--no-policy").returncode == 0
    mods = p.proj / "apm_modules"
    ext = p.iso.root / "elsewhere"; ext.mkdir()
    sentinel = ext / "_local" / "keep"; sentinel.mkdir(parents=True); (sentinel / "k.txt").write_text("k")
    os.chmod(sentinel, 0o555)
    before = snap(ext)
    import shutil
    shutil.rmtree(mods / "_local") if (mods / "_local").exists() and not (mods / "_local").is_symlink() else None
    os.symlink(ext / "_local", mods / "_local")
    cp = p.apm("install", "--no-policy")
    after = snap(ext)
    lost = {k: v for k, v in before.items() if k not in after or after[k][:2] != v[:2]}
    assert not lost, f"outside entries changed through a linked _local: {lost}\n" + _out(cp)


RETRY = r"""
import json, os, sys
from apm_cli.utils import file_ops
func_name, path, root = sys.argv[1], sys.argv[2], sys.argv[3]
base = {"unlink": os.unlink, "rmdir": os.rmdir}[func_name]
def wrapped(p):  # a removal the dispatch does not know by identity
    return base(p)
try:
    exc = PermissionError(13, "Permission denied", path)
    file_ops._on_readonly_retry(wrapped, path, (type(exc), exc, None), root=root)
    print("RETURNED")
except OSError as e:
    print("ERROR", type(e).__name__, e)
"""


def retry(func_name: str, path: Path, root: Path) -> str:
    cp = subprocess.run([sys.executable, "-c", RETRY, func_name, str(path), str(root)],
                        capture_output=True, text=True, timeout=30)
    return cp.stdout.strip() + (" STDERR:" + cp.stderr[-400:] if cp.returncode else "")


@pytest.mark.parametrize("kind", ["file", "dir"])
def test_R15_wrapped_unlink_on_link_entry(area, kind):
    """A wrapped removal on a link entry removes the link only: no chmod, no delete through it."""
    o, before = outside_dir(area)
    t = area / "tree"; ro = t / "ro"; ro.mkdir(parents=True)
    link = ro / "lnk"
    os.symlink(o / "keep.txt" if kind == "file" else o, link)
    os.chmod(ro, 0o555)
    res = retry("unlink", link, t)
    assert snap(o) == before, f"outside changed through a link entry: {res}"


def test_R16_wrapped_unlink_path_through_linked_parent(area):
    """The failing path's PARENT is a link to an outside read-only dir (as after a swap).
    The retry must not chmod the outside dir or file, nor unlink the outside file."""
    o, before = outside_dir(area)
    t = area / "tree"; t.mkdir()
    os.symlink(o, t / "swapped")
    res = retry("unlink", t / "swapped" / "keep.txt", t)
    assert snap(o) == before, f"chmod or delete reached outside through a linked parent: {res}"


def test_R17_wrapped_rmdir_path_through_linked_parent(area):
    o, before = outside_dir(area)
    t = area / "tree"; t.mkdir()
    os.symlink(o, t / "swapped")
    res = retry("rmdir", t / "swapped" / "sub", t)
    assert snap(o) == before, f"chmod or rmdir reached outside through a linked parent: {res}"


def test_R18b_link_leaf_under_swapped_parent(area):
    """root/sub is a link to an outside dir whose leaf is ITSELF a link to a second outside file.
    Neither the removal walk nor the retry may delete or chmod anything outside."""
    o, before_o = outside_dir(area)
    o2 = area / "outside2"; o2.mkdir(); (o2 / "target.txt").write_text("t2"); os.chmod(o2 / "target.txt", 0o444)
    os.chmod(o, 0o755)
    os.symlink(o2 / "target.txt", o / "leaflink")
    os.chmod(o, 0o555)
    before_o = snap(o); before_o2 = snap(o2)
    t = area / "tree"; t.mkdir()
    os.symlink(o, t / "sub")
    r1 = retry("unlink", t / "sub" / "leaflink", t)
    r2 = rmtree(t)
    assert snap(o) == before_o, f"outside dir changed: {r1} | {r2}"
    assert snap(o2) == before_o2, f"second outside target changed: {r1} | {r2}"
