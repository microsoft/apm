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
    project_root: Path, saved: Iterable[str], team: Iterable[str], detected
) -> list[str]:
    """One line per harness found here that is neither saved for this clone nor the team's.

    Each harness is named once per clone (recorded in the clone's state dir);
    it is never deployed until the developer adds it.
    """

    hinted = _read_hinted(project_root)
    known = {*saved, *team, *hinted}
    new = [name for name in detected.harnesses if name not in known]
    if new:
        _write_hinted(project_root, hinted | set(new))
    return [f"Found {name} ({detected.source}); {local_remedy(name)}" for name in new]
