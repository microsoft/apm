"""The personal layer of ``apm list``: copies a personal profile put in THIS checkout.

Items come only from this checkout's record (``<git-dir>/apm/personal-skills.json``),
never from saved selections: a saved but unapplied profile lists nothing, and a
record copied from another checkout is ignored. Reading is offline: one small
JSON file and a hash of each recorded file.
"""

from __future__ import annotations

import os
from pathlib import Path

from . import verdict
from .apm_layers import ApmLayer
from .model import Content, Evidence, Item, Location, Source

PROFILE_PREFIX = "personal:"


def _folder_content(project: Path, rel_dir: str, applied) -> tuple[Content, bool]:
    """The content of one applied skill folder; a link anywhere on it is unverifiable."""
    from ..personal.store import file_digest, presence
    from ..utils.path_security import has_symlink_component

    folder = project / rel_dir
    state = presence(folder)
    if state == "absent":
        return "missing", False
    if state == "unknown":
        return "unverifiable", True  # it cannot be examined, so it is not proven gone
    if has_symlink_component(project, folder) or not folder.is_dir():
        return "unverifiable", True
    members = {rel for rel in applied.paths() if rel.startswith(rel_dir + "/")}
    results: list[Content] = []
    for rel in sorted(members):
        path = project / rel
        if has_symlink_component(project, path) or presence(path) == "unknown":
            results.append("unverifiable")
        elif not path.is_file():
            results.append("missing")
        else:
            try:
                digest = file_digest(path)
            except OSError:
                results.append("unverifiable")
                continue
            results.append("matches" if applied.unchanged(rel, digest) else "modified")
    extra = False
    walk_errors: list[OSError] = []
    for dirpath, dirs, names in os.walk(folder, onerror=walk_errors.append, followlinks=False):
        if any(has_symlink_component(project, Path(dirpath) / d) for d in dirs):
            results.append("unverifiable")
        for name in names:
            rel = (Path(dirpath) / name).relative_to(project).as_posix()
            if rel not in members:
                extra = True
    # A partial walk proves nothing about extra files, as in lens/apm_layers.py.
    extra_files = True if extra else (None if walk_errors else False)
    return verdict.folder_content(results, folder_present=True, extra_files=extra_files), True


def read_personal_layer(cwd: str) -> tuple[ApmLayer | None, list[str]]:
    """The personal items of the project at *cwd* and the profiles applied to it."""
    from ..personal.store import ProfileError, display_source, find_checkout, read_record

    project = Path(os.path.abspath(cwd))
    try:
        checkout = find_checkout(project)
    except ProfileError:
        return None, []  # an untrusted checkout marker attributes nothing
    if checkout is None:
        return None, []
    record = read_record(checkout)
    if not record.profiles:
        return None, []
    real = checkout.project
    source_path = checkout.record_path.as_posix()
    items: list[Item] = []
    for name, applied in sorted(record.profiles.items()):
        for skill, entry in sorted(applied.skills.items()):
            locations = []
            for rel_dir, targets in sorted(entry.dirs.items()):
                content, present = _folder_content(real, rel_dir, applied)
                evidence = Evidence(
                    declared="yes",
                    present="yes" if present else "no",
                    content=content,
                    content_check="hash",
                    evidence_source=source_path,
                )
                locations.append(
                    Location(
                        path=str(project / rel_dir),
                        entry=None,
                        harnesses=(),
                        targets=tuple(sorted(targets)),
                        evidence=evidence,
                    )
                )
            items.append(
                Item(
                    kind="skill",
                    name=skill,
                    scope="project",
                    source=Source(
                        layer="apm-profile",
                        owner="you",
                        tier="knows",
                        package=display_source(entry.source),
                        profile=PROFILE_PREFIX + name,
                    ),
                    state=verdict.item_state(verdict.state(loc.evidence) for loc in locations),
                    locations=tuple(locations),
                )
            )
    layer = ApmLayer(scope="project", items=tuple(items), lock="absent")
    return layer, [PROFILE_PREFIX + name for name in sorted(record.profiles)]


__all__ = ["read_personal_layer"]
