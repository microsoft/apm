"""What is at a journaled path: the state seals and replay compare (#4863).

Pure functions of a path, shared by the deploy journal and its replay
(``install/deploy_snapshot.py``): content hashes of a journaled tree, and the
byte-exact state (content, modes, entries) a seal records.
"""

from __future__ import annotations

import os
import posixpath
import stat
from collections.abc import Collection, Mapping
from pathlib import Path
from typing import Any

from apm_cli.utils.content_hash import compute_exact_file_hash, compute_file_hash

ABSENT: dict[str, Any] = {"absent": True}
OTHER: dict[str, Any] = {"other": True}


def tree_hashes(directory: Path) -> dict[str, str]:
    """POSIX path -> content hash of every entry below *directory* (a link maps to ``""``)."""
    hashes: dict[str, str] = {}
    for path in sorted(directory.rglob("*")):
        rel = path.relative_to(directory).as_posix()
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            hashes[rel] = ""
        elif path.is_file():
            hashes[rel] = compute_file_hash(path)
    return hashes


def path_state(path: Path) -> dict[str, Any]:
    """What is at *path* now: content, modes and entries, as seals record it.

    Broader than the ledger's content hashes: an empty directory or a mode a
    user added after a kill changes it, so replay keeps that path.
    """
    if path.is_dir() and not path.is_symlink():
        entries = {
            entry.relative_to(path).as_posix(): entry_state(entry)
            for entry in sorted(path.rglob("*"))
        }
        return {"dir": entries, "mode": file_mode(path)}
    if path.is_symlink():
        return {"link": os.readlink(path)}
    if path.is_file():
        # Byte-exact, unlike the ledger: a line-ending-only edit is a user's edit.
        return {"file": compute_exact_file_hash(path), "mode": file_mode(path)}
    return dict(OTHER) if os.path.lexists(path) else dict(ABSENT)


def entry_state(path: Path) -> str:
    """One entry below a journaled directory, as a seal and a fingerprint record it."""
    if path.is_symlink():
        return f"link:{os.readlink(path)}"
    if path.is_file():
        return f"{compute_exact_file_hash(path)}:{file_mode(path)}"
    if path.is_dir():
        return f"dir:{file_mode(path)}"
    return "absent" if not os.path.lexists(path) else "other"


def file_mode(path: Path) -> int:
    return stat.S_IMODE(path.lstat().st_mode)


def valid_state(state: Any, *, entry: bool) -> bool:
    """Whether *state* has the shape :func:`path_state` (or :func:`entry_state`) records."""
    if entry:
        return isinstance(state, str)
    if not isinstance(state, dict):
        return False
    if state in (ABSENT, OTHER):
        return True
    if set(state) == {"link"}:
        return isinstance(state["link"], str)
    if set(state) == {"file", "mode"}:
        return isinstance(state["file"], str) and type(state["mode"]) is int
    if set(state) == {"dir", "mode"}:
        entries = state["dir"]
        return (
            isinstance(entries, dict)
            and all(isinstance(k, str) and isinstance(v, str) for k, v in entries.items())
            and type(state["mode"]) is int
        )
    return False


def ensure_listable(path: Path) -> None:
    """Raise ``OSError`` when a directory below *path* cannot be listed.

    ``Path.rglob`` skips such a subtree silently, so its fingerprint would
    omit entries a user may have changed.
    """
    if not path.is_dir() or path.is_symlink():
        return

    def fail(exc: OSError) -> None:
        raise exc

    for _ in os.walk(path, onerror=fail):
        pass


def entry_matches_expected(fingerprint: str, expected: str | None) -> bool:
    """Whether an entry below a journaled directory holds a pending write's expected bytes."""
    if expected is None:
        return True
    if expected == "dir":
        return fingerprint.startswith("dir:")
    return fingerprint.rsplit(":", 1)[0] == expected


def interrupted_staging(
    events: Mapping[str, Any],
    entries: Mapping[str, str],
    known: Collection[str],
    base: Path | None = None,
) -> set[str]:
    """Staging files an atomic write left when killed before its rename (#5395).

    A regular file with the exact name an atomic write stages under is APM's in-flight state
    only when nothing recorded it (*known*: the prior state, the unit's seal
    and every write event) and a content write APM began in the same
    directory, below the unit, never sealed. A directory creation or removal
    is no such write. Anything else is judged as before, so a recorded file
    a user edited is still kept.

    A complete staging file (at least the size a pending write recorded) is forgiven only
    when it holds that write's expected bytes (#5411). A shorter one is a write killed
    partway, and a write that recorded no size is judged by the name alone.
    """
    from apm_cli.utils.atomic_io import STAGING_NAME

    pending: dict[str, list[tuple[str, int | None]]] = {}
    for rel, event in events.items():
        if rel and isinstance(event, tuple) and str(event[1]).startswith("sha256:"):
            size = event[3] if len(event) > 3 else None
            pending.setdefault(posixpath.dirname(rel), []).append((event[1], size))
    return {
        rel
        for rel, fingerprint in entries.items()
        if rel not in known
        and STAGING_NAME.fullmatch(posixpath.basename(rel))
        and posixpath.dirname(rel) in pending
        # A regular file: "<hash>:<mode>", never a directory, link or other entry.
        and ":" in fingerprint
        and not fingerprint.startswith(("dir:", "link:"))
        and _holds_pending_bytes(base, rel, fingerprint, pending[posixpath.dirname(rel)])
    }


def _holds_pending_bytes(
    base: Path | None, rel: str, fingerprint: str, writes: list[tuple[str, int | None]]
) -> bool:
    """Whether the staging file is a partial write or holds a pending write's bytes."""
    if any(fingerprint.rsplit(":", 1)[0] == expected for expected, _ in writes):
        return True
    sizes = [size for _, size in writes if size is not None]
    if base is None or not sizes:
        return True
    try:
        staged = os.lstat(base / rel).st_size
    except OSError:
        return False
    return all(staged < size for size in sizes)


def _absent_ancestors(path: Path) -> tuple[Path, ...]:
    """Return the missing parents of *path*, deepest first."""
    missing = []
    parent = path.parent
    while parent != parent.parent and not os.path.lexists(parent):
        missing.append(parent)
        parent = parent.parent
    return tuple(missing)


def snapshot_kind(path: Path) -> str:
    """What the deployment snapshot keeps of *path*: ``absent``, ``symlink``, ``dir`` or ``file``.

    One ``lstat``, which never opens *path*. A FIFO, socket or device is refused here,
    before any writer copies or opens it, so no write blocks on it or fails with the
    copy's raw error (#7338). A path ``lstat`` cannot reach reads as absent, as before.
    """
    try:
        mode = os.lstat(path).st_mode
    except (OSError, ValueError):
        return "absent"
    for test, kind in ((stat.S_ISLNK, "symlink"), (stat.S_ISDIR, "dir"), (stat.S_ISREG, "file")):
        if test(mode):
            return kind
    _refuse(path, mode)


def refuse_unopenable(path: Path) -> None:
    """Refuse *path* before a writer opens it to merge (an MCP config, #7338) unless one
    ``lstat`` shows it missing, a regular file, a folder or a link. Fails closed: when the
    ``lstat`` itself fails, *path* is refused, never read (a read could block)."""
    try:
        mode = os.lstat(path).st_mode
    except FileNotFoundError:
        return
    except (OSError, ValueError):
        _refuse(path, None)
    if not (stat.S_ISREG(mode) or stat.S_ISDIR(mode) or stat.S_ISLNK(mode)):
        _refuse(path, mode)


def _refuse(path: Path, mode: int | None) -> None:
    """Raise the one special-file refusal: the path, its kind and the catalog's remedy."""
    from apm_cli.compilation.output_writer import CompiledOutputSpecialFileError as Refusal
    from apm_cli.compilation.output_writer import special_file_refusal
    from apm_cli.core.remediation import DEPLOYED_PATH_NOT_REGULAR
    from apm_cli.utils.diagnostics import printable_ascii_text

    if mode is None:
        kind = "a path APM could not check"
    elif stat.S_ISFIFO(mode):
        kind = "a named pipe (FIFO)"
    else:
        kind = "a socket" if stat.S_ISSOCK(mode) else "a device"
    shown = printable_ascii_text(_shown(Path(os.path.abspath(path))))
    refusal = special_file_refusal(shown, "install", kind)
    raise Refusal(f"{refusal} {DEPLOYED_PATH_NOT_REGULAR.sentence()}")


def _shown(path: Path) -> str:
    """*path* as the refusal names it: below the working folder, else ``~/`` below HOME."""
    cwd, home = Path(os.path.abspath(Path.cwd())), Path(os.path.abspath(Path.home()))
    if path.is_relative_to(cwd) and cwd != home:
        return path.relative_to(cwd).as_posix()
    if path.is_relative_to(home):
        return "~/" + path.relative_to(home).as_posix()
    return path.as_posix()
