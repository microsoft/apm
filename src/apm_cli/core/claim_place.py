"""Where a deployment claim lands: one place per physical root and root-relative path.

The single rule ``verify_deployed_file_hashes`` (#7480) and the install's
re-spelled-claim drop (#7537) share: two claims name one place only when
their locator roots are the same physical folder and their root-relative
paths are equal. Two distinct paths that reach one file (a hard link, a
redirected folder) stay two places.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Sequence
from pathlib import Path, PurePosixPath, PureWindowsPath


def claim_place(value: str, root: Path, roots: dict[Path, object]) -> object:
    """Where a claim lands: (physical identity of its locator root, root-relative path).

    *root* is the configured root the lock locator names: the deployment root
    for a project-relative claim, the target's managed root for a
    target-relative one; never a root inferred from the resolved file. Each
    root is stat'ed once per verification (*roots* caches it).
    """
    # Native separators: a backslash is a separator only on Windows; on POSIX it is
    # part of a file name, so `a\\b.md` and `a/b.md` stay two places.
    parts = PureWindowsPath(value).parts if os.name == "nt" else PurePosixPath(value).parts
    if root not in roots:
        try:
            found = root.stat()
            roots[root] = (found.st_dev, found.st_ino) if found.st_ino else root.as_posix()
        except OSError:
            roots[root] = root.as_posix()
    return (roots[root], "/".join(parts))


def respelling_map(
    old: Iterable[str],
    current: Iterable[str],
    targets: Sequence,
    project_root: Path,
    user_scope: bool,
) -> dict[str, str]:
    """Each *old* value mapped to the *current* value naming the same place (#7537)."""
    from apm_cli.integration.targets import KNOWN_TARGETS

    roots: dict[Path, object] = {}
    spellings = []
    for target in targets:
        known = KNOWN_TARGETS.get(target.name)
        names = {target.root_dir, known.effective_root(user_scope) if known else target.root_dir}
        spellings += [(target.name, name.rstrip("/")) for name in sorted(n for n in names if n)]

    def spelled(value: str) -> list[tuple[str, str, str]]:
        """(target, root spelling, root-relative path) for each root *value* is under; no I/O."""
        return [
            (name, spelling, value[len(spelling) + 1 :])
            for name, spelling in spellings
            if value.startswith(spelling + "/")
        ]

    old = [value for value in old if value]
    if not old:
        return {}
    # Only an old and a current value with the same target and root-relative path
    # under different root spellings can name one place; nothing else is stat'ed.
    by_relative: dict[tuple[str, str], list[tuple[str, str]]] = {}
    for value in current:
        for name, spelling, relative in spelled(value):
            by_relative.setdefault((name, relative), []).append((spelling, value))
    mapping = {}
    for value in old:
        for name, spelling, relative in spelled(value):
            others = [
                (other_spelling, other)
                for other_spelling, other in by_relative.get((name, relative), ())
                if other_spelling != spelling
            ]
            if not others:
                continue
            here = claim_place(relative, project_root / spelling, roots)
            match = next(
                (
                    other
                    for other_spelling, other in others
                    if claim_place(relative, project_root / other_spelling, roots) == here
                ),
                None,
            )
            if match is not None:
                mapping[value] = match
                break
    return mapping
