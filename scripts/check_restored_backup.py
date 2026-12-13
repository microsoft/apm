"""Reject source files that are byte copies of another file (incident S89).

Agent sessions on one host backed files up under fixed ``/tmp`` names and
restored each other's backups, committing one file's content over another.
Two checks catch that shape:

* CI (default): no tracked file under ``src/`` or ``tests/`` may have the
  same blob as another tracked file. Empty files, fixture trees
  (a ``fixtures`` directory under ``tests/``) and the generated mirror
  directories are exempt; at the time of writing no other duplicate exists.
* Local pre-commit (``--staged --tmp-backups``): a staged ``src/`` or
  ``tests/`` change is also refused when its content equals a fixed-name
  backup in ``/tmp`` (``*.bak``, ``*.orig``, ``*.o``), which also catches a
  stale copy of the same file. Back files up with ``mktemp`` or a
  session-owned directory instead.
* Local pre-commit (``--no-stash``, incident S90): the hook also refuses while
  ``refs/stash`` holds an entry, because every worktree of a clone shares that
  one stash and another session can pop it.

An intended copy is listed in ``_ALLOWED_COPIES``; nothing else exempts one.

Run from the repository root (stdlib only)::

    python scripts/check_restored_backup.py [--root PATH] [--staged]
        [--tmp-backups] [--backup-dir DIR] [--no-stash]

Exit status: 0 when no copy is found, 1 when one is, 2 when Git cannot list
the index.
"""

from __future__ import annotations

import argparse
import hashlib
import subprocess
import sys
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path

_EMPTY_BLOB = "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"
_CHECKED_ROOTS = ("src/", "tests/")
# Generated copies of .apm/ primitives; their duplicates are by design.
_MIRROR_ROOTS = (".apm/", ".agents/", ".claude/", ".github/", ".opencode/", ".cursor/")
_BACKUP_PATTERNS = ("*.bak", "*.orig", "*.o")
_MAX_BACKUP_BYTES = 8 * 1024 * 1024
_REGULAR_MODES = ("100644", "100755")
# Intended byte copies under src/ or tests/, each listed with every path it
# copies. None exist today; add a pair here, never bypass the step.
_ALLOWED_COPIES: frozenset[frozenset[str]] = frozenset()


def _git(root: Path, *args: str) -> bytes:
    return subprocess.run(  # noqa: S603 - fixed git argv, no shell
        ["git", "-C", str(root), *args],  # noqa: S607 - git from PATH, as CI runs it
        capture_output=True,
        check=True,
    ).stdout


def index_blobs(root: Path) -> dict[str, str]:
    """Return ``{path: blob sha}`` for every regular file in the index (stage 0)."""
    blobs = {}
    for record in _git(root, "ls-files", "-s", "-z").split(b"\0"):
        if not record:
            continue
        meta, _tab, path = record.partition(b"\t")
        mode, sha, stage = meta.decode("ascii").split(" ")
        if mode in _REGULAR_MODES and stage == "0":
            blobs[path.decode("utf-8", "surrogateescape")] = sha
    return blobs


def staged_paths(root: Path) -> list[str]:
    """Paths added, modified or type-changed in the index relative to ``HEAD``.

    Rename detection is off, so a rename's destination counts as added.
    """
    out = _git(root, "diff", "--cached", "--name-only", "--no-renames", "--diff-filter=AMT", "-z")
    return [p.decode("utf-8", "surrogateescape") for p in out.split(b"\0") if p]


def stash_present(root: Path) -> bool:
    """Whether the clone's shared ``refs/stash`` holds an entry."""
    return (
        subprocess.run(  # noqa: S603 - fixed git argv, no shell
            ["git", "-C", str(root), "rev-parse", "-q", "--verify", "refs/stash"],  # noqa: S607
            capture_output=True,
            check=False,
        ).returncode
        == 0
    )


def is_checked(path: str) -> bool:
    """Whether *path* must not be a byte copy of another file."""
    if not path.startswith(_CHECKED_ROOTS):
        return False
    return not (path.startswith("tests/") and "fixtures" in path.split("/")[1:-1])


def _comparable(path: str) -> bool:
    return not path.startswith(_MIRROR_ROOTS)


def blob_sha(data: bytes) -> str:
    """The Git blob id of *data*."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()


def backup_files(backup_dir: Path) -> list[Path]:
    """Fixed-name backups in *backup_dir* small enough to hash."""
    found = []
    for pattern in _BACKUP_PATTERNS:
        for candidate in sorted(backup_dir.glob(pattern)):
            try:
                if candidate.is_file() and candidate.stat().st_size <= _MAX_BACKUP_BYTES:
                    found.append(candidate)
            except OSError:
                continue
    return found


def backup_blobs(root: Path, backups: list[Path]) -> Callable[[str], dict[str, list[Path]]]:
    """Map a staged path to ``{blob sha: [backups]}`` hashed both raw and as that path.

    The index holds blobs after Git's clean conversion (``core.autocrlf``,
    ``.gitattributes``), so each backup is also hashed as if it were the staged
    path; the raw hash covers a backup staged with conversion turned off.
    """
    raw: dict[str, list[Path]] = defaultdict(list)
    for backup in backups:
        try:
            raw[blob_sha(backup.read_bytes())].append(backup)
        except OSError:
            continue

    def for_path(path: str) -> dict[str, list[Path]]:
        found = {sha: list(paths) for sha, paths in raw.items()}
        if not backups:
            return found
        shas = _git(root, "hash-object", f"--path={path}", "--", *map(str, backups)).split()
        for backup, sha in zip(backups, shas, strict=True):
            hits = found.setdefault(sha.decode("ascii"), [])
            if backup not in hits:
                hits.append(backup)
        return found

    return for_path


def _shown(text: str) -> str:
    return text.encode("ascii", "backslashreplace").decode("ascii")


def find_copies(
    blobs: dict[str, str],
    candidates: list[str],
    backups: Callable[[str], dict[str, list[Path]]] | None = None,
    allowed: frozenset[frozenset[str]] = _ALLOWED_COPIES,
) -> list[str]:
    """One ``[x]`` line per candidate whose blob equals another file's."""
    by_sha: dict[str, list[str]] = defaultdict(list)
    for path, sha in blobs.items():
        if _comparable(path):
            by_sha[sha].append(path)
    lines = []
    for path in candidates:
        sha = blobs.get(path)
        if sha is None or sha == _EMPTY_BLOB or not is_checked(path):
            continue
        twins = [
            other
            for other in by_sha.get(sha, [])
            if other != path and frozenset({path, other}) not in allowed
        ]
        if twins:
            shown = ", ".join(_shown(twin) for twin in sorted(twins))
            lines.append(f"[x] {_shown(path)} is byte-identical to tracked {shown}")
        for backup in backups(path).get(sha, []) if backups else []:
            lines.append(f"[x] {_shown(path)} is byte-identical to backup {_shown(str(backup))}")
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--staged", action="store_true", help="check only staged changes")
    parser.add_argument("--tmp-backups", action="store_true", help="also match /tmp backups")
    # Reads only: the shared /tmp is where the fixed-name backups were written.
    parser.add_argument("--backup-dir", type=Path, default=Path("/tmp"))  # noqa: S108
    parser.add_argument("--no-stash", action="store_true", help="refuse a non-empty refs/stash")
    args = parser.parse_args(argv)
    if args.no_stash and stash_present(args.root):
        print(
            "[x] refs/stash is shared across worktrees; use git checkout <sha> -- paths "
            "(drop the entry with 'git stash list' and 'git stash drop' once it is safe)"
        )
        return 1
    try:
        blobs = index_blobs(args.root)
        candidates = staged_paths(args.root) if args.staged else sorted(blobs)
    except (subprocess.CalledProcessError, OSError, ValueError) as error:
        print(f"[x] could not list the index: {_shown(str(error))}", file=sys.stderr)
        return 2
    backups = backup_blobs(args.root, backup_files(args.backup_dir)) if args.tmp_backups else None
    try:
        offenders = find_copies(blobs, candidates, backups)
    except (subprocess.CalledProcessError, OSError, ValueError) as error:
        print(f"[x] could not hash the backups: {_shown(str(error))}", file=sys.stderr)
        return 2
    if offenders:
        print(f"[x] {len(offenders)} src/ or tests/ file(s) copy another file (S89):")
        print("\n".join(offenders))
        print(
            "[i] A restored backup may have overwritten a file: recover it with "
            "'git checkout <good commit> -- <path>', and back files up with mktemp, "
            "never a fixed /tmp name. If the copy is intended, add the pair of paths "
            "to _ALLOWED_COPIES in scripts/check_restored_backup.py."
        )
        return 1
    print("[+] no src/ or tests/ file is a byte copy of another file")
    return 0


if __name__ == "__main__":
    sys.exit(main())
