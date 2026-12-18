"""Pin consented skills in place in apm.lock.yaml, deploying nothing (#6550).

``apm init --discover --apply`` declares each offered skill folder as a local
path dependency. This records the same entry in the lockfile through the
existing ``local_path`` field, so the skill is managed where it already lives.
The row carries no ``deployed_files``: nothing was written for it, and the next
``apm install`` deploys its copies as usual. No new lockfile field is used.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from apm_cli.deps.lockfile import get_lockfile_path, resolve_lockfile_path_for_read
from apm_cli.deps.lockfile_pins import is_pinnable_skill_folder, pin_local_skills
from apm_cli.models.dependency import DependencyReference

from .manifest_edit import local_directory
from .safety import checked_file, checked_path


def pin_in_place(
    consumer: Path, root: Path, additions: list[dict[str, Any]], manifest: Any
) -> bool:
    """Pin each added skill folder in the lockfile; return whether the lockfile changed.

    The caller pins before it writes apm.yml, and pin_local_skills flushes the commit: a kill
    between the two leaves an orphan pin that a rerun re-offers and converges, and
    that a plain install drops with nothing to delete. The lock records the targets
    *manifest* (the apm.yml written next) declares, so the pair agrees.
    """
    path = get_lockfile_path(consumer)
    # A project still on the legacy apm.lock keeps its rows (read, not migrated).
    source = resolve_lockfile_path_for_read(consumer, read_only=True)
    for candidate in {path, source}:
        checked_path(candidate, root)
        if candidate.exists():
            checked_file(candidate, root)
    references = [
        reference
        for reference in map(DependencyReference.parse_from_dict, additions)
        if reference.is_local and is_pinnable_skill_folder(local_directory(reference, consumer))
    ]
    # Onboarding decides which folders to pin; the lockfile owner writes them.
    return pin_local_skills(path, references, manifest, source=source)
