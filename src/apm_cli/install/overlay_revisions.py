"""The revision each package's personal files were rendered at (#6616).

A package record binds only the team's files, so the replay's personal proof
(``install/diff_apply_personal``) needs to know that this clone's committed run
rendered the personal files at the locked revision. ``overlay_withhold`` writes
the note when a run with personal targets commits; the proof reads it. The note
lives in the clone's overlay state, through its one owner (``overlay_state_file``).
"""

from __future__ import annotations

import os
from pathlib import Path

_RENDERED = "rendered"  # overlay state: the revision each package's personal files hold


def package_revision(dep, personal=()) -> str:
    """The locked revision a package's personal outputs are rendered from: commit and
    content, the package's own selection (its skill and target subsets and their
    pairings), the personal harnesses they were rendered for and the APM version that
    rendered them (#6616), so a note left by another selection of either kind, or by
    another renderer, never proves this one's files."""
    from apm_cli.version import get_version

    commit = getattr(dep, "resolved_commit", None) or ""
    harnesses = ",".join(sorted({str(name) for name in personal}))
    content = getattr(dep, "content_hash", None) or ""
    return f"{commit}:{content}|{harnesses}|{_selected(dep)}|apm={get_version()}"


def _selected(dep) -> str:
    """A digest of *dep*'s canonical selection; empty when it selects everything."""
    import hashlib
    import json

    chosen = {
        "skills": sorted(getattr(dep, "skill_subset", None) or ()),
        "targets": sorted(getattr(dep, "target_subset", None) or ()),
        "pairings": getattr(dep, "subset_pairings", None) or [],
    }
    if not any(chosen.values()):
        return ""
    canonical = json.dumps(chosen, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def note_rendered(project_root: Path, dependencies, personal=()) -> None:
    """Record every one of *dependencies* as rendered at its locked revision for *personal*."""
    _save(
        project_root,
        {str(key): package_revision(dep, personal) for key, dep in dependencies.items()},
    )


def note_committed_revisions(project_root: Path, *, deployed: frozenset[str], personal=()) -> None:
    """Advance the note for the packages this committed run *deployed* (#6616): an
    untouched package keeps the revision and selection its personal files still hold (a
    named install never renders another package), and a package gone from the lock loses
    its note. An unreadable lock notes nothing, so a later replay still declines.
    cost: one lock read and, when the note changes, one state write, on committed runs
    with personal targets only."""
    from apm_cli.deps.lockfile import LockFile

    try:
        lock = LockFile.read(project_root / "apm.lock.yaml")
    except (OSError, ValueError):
        return
    if lock is None:
        return
    held = _rendered(project_root)
    table = {
        str(key): package_revision(dep, personal) if key in deployed else held.get(str(key))
        for key, dep in lock.dependencies.items()
    }
    _save(project_root, {key: rev for key, rev in table.items() if rev is not None})


def drop_dead_notes(project_root: Path, alive: set[str]) -> None:
    """Forget the note of every package the lock no longer installs (G9): prune and
    uninstall drop it with the package, so the next install has nothing to clean."""
    held = _rendered(project_root)
    if held and held.keys() - alive:
        _save(project_root, {key: rev for key, rev in held.items() if key in alive})


def rendered_revision(project_root: Path, key: str) -> str | None:
    """The revision this clone's personal files for package *key* were rendered at."""
    return _rendered(project_root).get(key)


_MEMO = "overlay-rendered-revisions"


def _rendered(project_root: Path) -> dict[str, str]:
    """This project's note as a map, read once per command (the replay asks once per
    package). cost: one state read per command; O(1) per lookup."""
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo(_MEMO)
    key = os.fspath(project_root)
    if memo is not None and key in memo:
        return memo[key]
    own = _project(project_root)
    # own is (path, folder identity): a project that swapped folders reads nothing.
    table = {name: rev for project, name, rev in _rows(project_root) if project == own}
    if memo is not None:
        memo[key] = table
    return table


def _project(project_root: Path) -> str | None:
    """The project's key in the clone's shared state: its path in the checkout AND the
    receipt's folder identity (#6616), so neither a sibling project nor one that moved
    into this folder reads its note; ``None`` when it has none."""
    import json

    from apm_cli.install.overlay_state import _offset, _root_identity

    try:
        root = Path(project_root)
        return json.dumps([_offset(root), _root_identity(root)], separators=(",", ":"))
    except (OSError, ValueError, RuntimeError):
        return None


def _rows(project_root: Path) -> list[tuple[str, str, str]]:
    """Every project's ``(project, package, revision)`` row; a row written before notes
    carried the folder identity is a path alone, which never equals a project key here,
    so it proves nothing."""
    from apm_cli.install.overlay_state_file import _read_state

    rows = _read_state(project_root).get(_RENDERED)
    triples = [row for row in rows if isinstance(row, list) and len(row) == 3] if rows else []
    return [(str(project), str(name), str(rev)) for project, name, rev in triples]


def _save(project_root: Path, table: dict[str, str]) -> None:
    """Replace this project's rows (sibling projects keep theirs) through the state
    owner, written only when it changes, and drop the command's memo of this note."""
    from apm_cli.core.invocation_memo import invocation_memo
    from apm_cli.install.overlay_state_file import _write_state

    own = _project(project_root)
    if own is None:
        return
    # Sibling projects keep their rows; a path-only row (before identity) is dropped.
    kept = [list(row) for row in _rows(project_root) if row[0] != own and row[0][:1] == "["]
    mine = [[own, name, rev] for name, rev in table.items()]
    _write_state(project_root, _RENDERED, sorted(kept + mine))
    memo = invocation_memo(_MEMO)
    if memo is not None:
        memo.pop(os.fspath(project_root), None)
