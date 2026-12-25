"""Copy-on-write clone of the lifecycle template world (#4094).

A clone copies the template root (packages, project, HOME, APM_HOME, cache,
bundle) with a reflink copy where the filesystem supports it
(``cp --reflink=auto`` on Linux, ``cp -c`` clonefile on macOS), else
``shutil.copytree``. Every absolute path the world carries (env values,
package specs) moves to the clone; the shared services and their git
repositories stay with the template.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import stat
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

from tests.lifecycle.world.contract import PackageRef, World


def _reflink_command(source: Path, dest: Path) -> tuple[str, ...] | None:
    cp = shutil.which("cp")
    if cp is None:
        return None
    if sys.platform.startswith("linux"):
        return (cp, "-a", "--reflink=auto", str(source), str(dest))
    if sys.platform == "darwin":
        return (cp, "-c", "-R", "-p", str(source), str(dest))
    return None


def remove_tree(path: Path, *, missing_ok: bool = True) -> None:
    """Remove *path*; git writes read-only pack files, which Windows will not delete."""
    if not path.exists():
        if missing_ok:
            return
        raise FileNotFoundError(path)
    for root, _dirs, files in os.walk(path):
        for name in files:
            entry = os.path.join(root, name)
            # Never through a link: chmod follows one onto a file outside the tree, and
            # a link is unlinked whatever its target's mode (Linux has no lchmod).
            if not os.path.islink(entry):
                os.chmod(entry, stat.S_IWRITE | stat.S_IREAD)
    shutil.rmtree(path)


def copy_tree(source: Path, dest: Path) -> str:
    """Copy *source* to a new *dest*; return the method used (reflink or copytree)."""
    command = _reflink_command(source, dest)
    if command is not None:
        result = subprocess.run(command, capture_output=True, check=False, timeout=60)
        if result.returncode == 0:
            return "reflink"
        remove_tree(dest)
    shutil.copytree(source, dest, symlinks=True)
    return "copytree"


@contextlib.contextmanager
def restored(root: Path) -> Iterator[None]:
    """Run the body in place at *root*, then put *root* back exactly as it was.

    The body sees the world at its own paths and entries, so user-scope state APM keys
    by a hash of the resolved root, and receipts bound to a root's inode, still match;
    a clone at another path, or a swapped-in copy, would orphan them. On exit every
    entry is synced back from a snapshot in place: added entries are removed, changed
    files get their old bytes, mode and times in the same inode, deleted ones return.
    """
    snapshot = root.parent / f"{root.name}.snapshot"
    remove_tree(snapshot)
    copy_tree(root, snapshot)
    try:
        yield
    finally:
        _sync_back(snapshot, root)
        remove_tree(snapshot)


def _sync_back(snapshot: Path, root: Path) -> None:
    """Make *root* equal *snapshot* entry by entry, keeping every surviving inode."""
    for current, dirs, files in os.walk(root, topdown=False):
        for name in files + dirs:
            path = Path(current, name)
            kept = snapshot / path.relative_to(root)
            if not os.path.lexists(kept) or _kind(kept) != _kind(path):
                if path.is_dir() and not path.is_symlink():
                    remove_tree(path)
                else:
                    if not path.is_symlink():
                        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)  # git's read-only packs
                    path.unlink()
    folders = []
    for current, dirs, files in os.walk(snapshot):
        for name in dirs + files:
            kept = Path(current, name)
            path = root / kept.relative_to(snapshot)
            if kept.is_symlink():
                if not path.is_symlink() or os.readlink(path) != os.readlink(kept):
                    if os.path.lexists(path):
                        path.unlink()
                    os.symlink(os.readlink(kept), path)
            elif kept.is_dir():
                path.mkdir(exist_ok=True)
                folders.append((kept, path))
            else:
                if _kind(kept) == "fifo":  # never opened: a read would block
                    if not os.path.lexists(path):
                        os.mkfifo(path)
                    shutil.copystat(kept, path)
                    continue
                _restore_file(kept, path)
    folders.append((snapshot, root))
    for kept, path in reversed(folders):  # deepest first: a child's writes move its parent's mtime
        shutil.copystat(kept, path)


def _kind(path: Path) -> str:
    if path.is_symlink():
        return "link"
    if path.is_fifo():
        return "fifo"
    return "dir" if path.is_dir() else "file"


def _restore_file(kept: Path, path: Path) -> None:
    before, now = kept.stat(), (path.stat() if path.exists() else None)
    same = now is not None and (before.st_size, before.st_mtime_ns, before.st_mode) == (
        now.st_size,
        now.st_mtime_ns,
        now.st_mode,
    )
    if same and kept.read_bytes() == path.read_bytes():
        return
    if now is not None:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
    with open(path, "wb") as handle:  # in place: the inode survives
        handle.write(kept.read_bytes())
    shutil.copystat(kept, path)


def clone(template: World, dest: Path) -> World:
    """Copy *template* to *dest* (which must not exist), rewriting every path it carries."""
    dest = dest.parent.resolve() / dest.name
    if dest.exists():
        raise FileExistsError(dest)
    copy_tree(template.root, dest)
    # Only whole path components move: "<root>-shared" keeps pointing at the template.
    pattern = re.compile(re.escape(str(template.root)) + r"(?=$|[/\\:;])")

    def rewrite(value: str) -> str:
        return pattern.sub(lambda _match: str(dest), value)

    def moved(path: Path) -> Path:
        return Path(rewrite(str(path)))

    return replace(
        template,
        root=dest,
        project=moved(template.project),
        home=moved(template.home),
        apm_home=moved(template.apm_home),
        env={key: rewrite(value) for key, value in template.env.items()},
        packages={
            key: PackageRef(ref.name, rewrite(ref.spec), ref.kinds, ref.source)
            for key, ref in template.packages.items()
        },
        cache_root=moved(template.cache_root) if template.cache_root else None,
        user_cwd=moved(template.user_cwd) if template.user_cwd else None,
        watched={key: moved(path) for key, path in template.watched.items()},
    )
