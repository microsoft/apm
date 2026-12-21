"""Where a deployment claim lands: one place per physical root and root-relative path.

The single rule ``verify_deployed_file_hashes`` (#7480) and the install's
re-spelled-claim drop (#7537) share: two claims name one place only when
their locator roots are the same physical folder and their root-relative
paths are equal. Two distinct paths that reach one file (a hard link, a
redirected folder) stay two places.
"""

from __future__ import annotations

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
