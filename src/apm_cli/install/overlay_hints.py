"""The harnesses this clone was already told about (#6608): named once per clone.

A harness found on this machine that is neither saved for this clone nor the
team's is named with its ``--local`` remedy once; the clone's overlay state
records it, so the next install stays quiet. Nothing here deploys it.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from apm_cli.install.overlay_withhold import local_remedy


def _read_hinted(project_root: Path) -> set[str]:
    from apm_cli.install.overlay_state import _read_state

    names = _read_state(project_root).get("hinted")
    return set(names) if isinstance(names, list) else set()


def _write_hinted(project_root: Path, names: set[str]) -> None:
    from apm_cli.install.overlay_state import _write_state

    _write_state(project_root, "hinted", sorted(names))


def new_harness_hints(
    project_root: Path, saved: Iterable[str], team: Iterable[str], detected, ctx=None
) -> list[str]:
    """One line per harness found here that is neither saved for this clone nor the team's.

    Each harness is named once per clone (recorded in the clone's state dir);
    it is never deployed until the developer adds it. One the org policy refuses (with
    *ctx*) is never recommended nor recorded as hinted (#6915 review); only the new
    candidates are judged, so the team's own harness stays in the compared set.
    """
    from dataclasses import replace

    from apm_cli.install.overlay_policy import unrefused

    hinted = _read_hinted(project_root)
    known = {*saved, *team, *hinted}
    fresh = replace(detected, harnesses=tuple(n for n in detected.harnesses if n not in known))
    new = list((fresh if ctx is None else unrefused(ctx, fresh)).harnesses)
    if new and ctx is not None:  # an install records them once it commits (Law C)
        from apm_cli.install.harness_overlay import _after_commit

        _after_commit(ctx, lambda: _write_hinted(project_root, hinted | set(new)))
    elif new:
        _write_hinted(project_root, hinted | set(new))
    return [f"Found {name} ({detected.source}); {local_remedy(name)}" for name in new]
