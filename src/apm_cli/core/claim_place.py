"""Where a deployment claim lands: one place per physical root and root-relative path.

The single rule ``verify_deployed_file_hashes`` (#7480) and the install's
re-spelled-claim drop (#7537) share: two claims name one place only when
their locator roots are the same physical folder and their root-relative
paths are equal. Two distinct paths that reach one file (a hard link, a
redirected folder) stay two places.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from pathlib import Path


def claim_place(
    file_path: Path, value: str, root: Path | None, roots: dict[Path, object]
) -> object:
    """Where a claim lands: (physical identity of its locator root, root-relative path).

    *root* is the deployment root for a project-relative claim; a
    target-relative claim's root is the target folder its *value* is relative
    to. Each root is stat'ed once per verification (*roots* caches it).
    """
    parts = tuple(part for part in value.replace("\\", "/").split("/") if part)
    if root is None:
        if not parts or tuple(file_path.parts[-len(parts) :]) != parts:
            return ("path", file_path.as_posix())
        root = file_path.parents[len(parts) - 1]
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
    from apm_cli.core.claim_place import claim_place
    from apm_cli.integration.targets import KNOWN_TARGETS

    roots: dict[Path, object] = {}
    spellings = []
    for target in targets:
        known = KNOWN_TARGETS.get(target.name)
        names = {target.root_dir, known.effective_root(user_scope) if known else target.root_dir}
        spellings += [(target.name, name.rstrip("/")) for name in sorted(names) if name]

    def places(value: str) -> set[tuple]:
        found = set()
        for name, spelling in spellings:
            if value.startswith(spelling + "/"):
                relative = value[len(spelling) + 1 :]
                place = claim_place(project_root / value, relative, project_root / spelling, roots)
                found.add((name, place))
        return found

    old = [value for value in old if value]
    if not old:
        return {}
    live = {place: value for value in current for place in places(value)}
    mapping = {}
    for value in old:
        match = next(
            (live[place] for place in sorted(places(value), key=str) if place in live), None
        )
        if match is not None:
            mapping[value] = match
    return mapping
