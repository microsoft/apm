"""The revision each package's personal files were rendered at (#6616).

A package record binds only the team's files, so the replay's personal proof
(``install/diff_apply_personal``) needs to know that this clone's committed run
rendered the personal files at the locked revision. ``overlay_withhold`` writes
the note when a run with personal targets commits; the proof reads it. The note
lives in the clone's overlay state, through its one owner (``overlay_state_file``).
"""

from __future__ import annotations

from pathlib import Path

_RENDERED = "rendered"  # overlay state: the revision each package's personal files hold


def package_revision(dep) -> str:
    """The locked revision a package's outputs are rendered from: commit and content."""
    commit = getattr(dep, "resolved_commit", None) or ""
    return f"{commit}:{getattr(dep, 'content_hash', None) or ''}"


def note_rendered(project_root: Path, dependencies) -> None:
    """Record the revision each locked package's personal files were rendered at by a
    committed run, so a replay never serves another revision's personal bytes (#6616).
    Written only when it changes (the state owner's rule). cost: one state write, on
    committed runs with personal targets only."""
    from apm_cli.install.overlay_state_file import _write_state

    rows = sorted([str(key), package_revision(dep)] for key, dep in dependencies.items())
    _write_state(project_root, _RENDERED, rows)


def rendered_revision(project_root: Path, key: str) -> str | None:
    """The revision this clone's personal files for package *key* were rendered at."""
    from apm_cli.install.overlay_state_file import _read_state

    rows = _read_state(project_root).get(_RENDERED)
    pairs = (row for row in rows if isinstance(row, list) and len(row) == 2) if rows else ()
    return next((str(rev) for name, rev in pairs if name == key), None)


def note_committed_revisions(project_root: Path) -> None:
    """Note the committed lock's revisions; an unreadable lock notes nothing, so a
    later replay against another revision still declines."""
    from apm_cli.deps.lockfile import LockFile

    try:
        lock = LockFile.read(project_root / "apm.lock.yaml")
    except (OSError, ValueError):
        return
    if lock is not None:
        note_rendered(project_root, lock.dependencies)
