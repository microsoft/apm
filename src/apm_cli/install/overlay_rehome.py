"""A sibling project's receipt rows displaced by this project's save (#6853 review).

When two monorepo projects swap folders, this project's offset key and root path
are the ones its sibling recorded. Before the save writes there, the sibling's
root and rows move to where it lives now: this project's old folder, when that
folder holds the sibling's identity. Otherwise they keep a distinct key, so a save
never overwrites another project's identity or rows.
"""

from __future__ import annotations

from pathlib import Path


def rehome_displaced(
    project_root: Path, roots: dict, rows: dict, identity: list, offset: str
) -> tuple[dict, dict]:
    """``(roots, rows)`` with any other identity at this project's root key or offset
    moved off them. *rows* must already exclude this project's own rows."""
    from apm_cli.install.overlay_state import _root_identity, _root_offset

    here = project_root.resolve().as_posix()
    other = roots.get(here)
    if other is None or other == identity:
        return roots, rows
    roots = {key: ident for key, ident in roots.items() if key != here}
    old = next((key for key, ident in roots.items() if ident == identity), None)
    target = None
    if old is not None:
        try:
            if _root_identity(Path(old)) == other:
                target = _root_offset(project_root, old)
        except OSError:
            target = None
    count = 1
    while target is None and f"{offset}#{count}" in {r.get("project") for r in rows.values()}:
        count += 1
    new_offset = target if target is not None else f"{offset}#{count}"
    roots[old if target is not None else f"{here}#{count}"] = other
    moved: dict = {}
    for key, row in rows.items():
        project = row.get("project", ".")
        if row.get("root") != other or project != offset:
            moved[key] = row
            continue
        name = key[len(project) + 1 :] if project != "." else key
        prefix = "" if new_offset == "." else new_offset + "/"
        moved[prefix + name] = {**row, "project": new_offset}
    return roots, moved
