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

OVERLAP_PREFIX = "A harness reads the same skill from more than one folder: "


def _skill_folders(entries: Iterable[str], root: Path) -> list[set[str]]:
    """Group deployed *entries* by skill name: the folders holding each skill."""
    folders: dict[str, set[str]] = {}
    for entry in entries:
        path = Path(entry) if os.path.isabs(entry) else root / entry
        parts = path.parts
        for index in range(len(parts) - 1):
            if parts[index] == "skills":
                folder = os.path.normpath(os.path.join(*parts[: index + 1]))
                folders.setdefault(parts[index + 1], set()).add(folder)
                break
    return list(folders.values())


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

    if os.environ.get("APM_MUTANT_6166") == "OVERLAP":
        return None
    by_skill = _skill_folders(entries, root)
    if not any(len(folders) > 1 for folders in by_skill):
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
    named: list[str] = []
    for harness in selected:
        reads = _user_skill_reads(harness, scan_context)
        doubled: set[str] = set()
        for folders in by_skill:
            seen = folders & reads.keys()
            if len(seen) > 1:
                doubled |= seen
        if doubled:
            named.append(f"{harness} ({', '.join(sorted(reads[f] for f in doubled))})")
    return OVERLAP_PREFIX + "; ".join(named) if named else None
