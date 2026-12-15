"""Name each selected harness that reads one skill from two written folders (#5831).

Install writes a skill to every folder its selected targets deploy to, and some
harnesses read more than one of those folders (Cursor and OpenCode also read
``~/.claude/skills``). The folders a harness reads come from the cited reader
records (``lens.readers.records``), never a second table; the folders compared
are the ones this run actually deployed each skill to.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

OVERLAP_PREFIX = "A harness reads the same skill from more than one folder: "


def _skill_folders(
    entries: Iterable[str], root: Path, skill_roots: Iterable[str]
) -> list[set[str]]:
    """Group deployed *entries* by skill name: the read *skill_roots* holding each skill.

    Entries are matched against the resolved skill roots, never a ``skills`` path
    component, so a HOME whose own path holds one groups correctly (#6254).
    """
    roots = sorted(set(skill_roots), key=len, reverse=True)
    folders: dict[str, set[str]] = {}
    for entry in entries:
        path = os.path.normpath(entry if os.path.isabs(entry) else root / entry)
        for skill_root in roots:
            prefix = os.path.join(skill_root, "")
            if path.startswith(prefix) and path != skill_root:
                name = path[len(prefix) :].split(os.sep, 1)[0]
                folders.setdefault(name, set()).add(skill_root)
                break
    return list(folders.values())


def _may_double(entries: Iterable[str], root: Path) -> bool:
    """Cheap superset check before the reader records load: some name follows a
    ``skills`` component under two different folders (every component counts)."""
    folders: dict[str, set[tuple[str, ...]]] = {}
    for entry in entries:
        parts = (Path(entry) if os.path.isabs(entry) else root / entry).parts
        for index in range(len(parts) - 1):
            if parts[index] == "skills":
                seen = folders.setdefault(parts[index + 1], set())
                seen.add(parts[: index + 1])
                if len(seen) > 1:
                    return True
    return False


def _user_skill_reads(harness: str, scan_context: object) -> dict[str, str]:
    """The user-scope skill folders *harness* documents reading: path -> ``~/`` display."""
    from apm_cli.lens.readers.records import READERS
    from apm_cli.lens.readers.sources import resolve

    record = READERS.get(harness)
    reads: dict[str, str] = {}
    for source in record.sources if record is not None else ():
        if source.scope != "user" or source.kind != "skills":
            continue
        for root in resolve(source, scan_context) or ():
            reads[os.path.normpath(root.path)] = root.where
    return reads


def skill_read_overlap(
    entries: Iterable[str],
    harnesses: Iterable[str],
    *,
    root: Path,
    home: Path,
    env: Mapping[str, str],
    platform: str,
) -> str | None:
    """One line naming each harness that reads a deployed skill from two folders, or None."""
    from apm_cli.lens.readers.sources import ScanContext

    entries = tuple(entries)
    if not _may_double(entries, root):
        return None
    selected = tuple(sorted(set(harnesses)))
    scan_context = ScanContext(
        cwd=None,
        home=str(home),
        scopes=("user",),
        env=env,
        platform=platform,
        harnesses=selected,
    )
    reads_by_harness = {harness: _user_skill_reads(harness, scan_context) for harness in selected}
    by_skill = _skill_folders(
        entries, root, (path for reads in reads_by_harness.values() for path in reads)
    )
    named: list[str] = []
    for harness, reads in reads_by_harness.items():
        doubled: set[str] = set()
        for folders in by_skill:
            seen = folders & reads.keys()
            if len(seen) > 1:
                doubled |= seen
        if doubled:
            named.append(f"{harness} ({', '.join(sorted(reads[f] for f in doubled))})")
    return OVERLAP_PREFIX + "; ".join(named) if named else None


def report_skill_read_overlap(
    logger: Any, entries: Iterable[str], harnesses: Iterable[str], *, root: Path
) -> None:
    """Print the overlap line for one run's deployed *entries*: the one reporter the
    install finalize phase and a local bundle install both call (#6254)."""
    from apm_cli.lens.readers.sources import platform_name

    line = skill_read_overlap(
        entries, harnesses, root=root, home=Path.home(), env=os.environ, platform=platform_name()
    )
    if line:
        logger.info(line, symbol="info")
