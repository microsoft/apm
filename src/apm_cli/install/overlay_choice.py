"""This project's saved personal harnesses (#6608, #6867).

The choice is saved once per clone; a project whose team adopted one of its
harnesses (``apm targets add``) hides it for that project only, so a sibling
project in the same clone keeps it personal. An overlay state without the
per-project list reads exactly as before.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from apm_cli.install.overlay_state_file import _read_state, _write_state

_HELD = "team_held"  # {"files": {project offset: [harnesses its team adopted]}}


def read_saved_choice(project_root: Path) -> tuple[str, ...] | None:
    """This project's saved personal harnesses, ``()`` for a saved "none", or ``None``
    when unset: the clone's choice less what this project's team adopted."""
    state = _read_state(project_root)
    harnesses = state.get("choice")
    if not isinstance(harnesses, list) or not all(isinstance(h, str) for h in harnesses):
        return None
    held = _team_held(state).get(_project_key(project_root), ())
    return tuple(h for h in dict.fromkeys(harnesses) if h not in held)


def write_choice(
    project_root: Path, harnesses: Iterable[str], promoted: Iterable[str] = ()
) -> Path:
    """Save *harnesses* as this project's choice. A harness its team adopted (*promoted*)
    leaves this project only: the clone keeps it for sibling projects and this project's
    entry hides it, until ``--local`` names it here again. Only this project's entry is
    written; cost: none beyond the state file the command already reads."""
    state = _read_state(project_root)
    raw = state.get("choice") if isinstance(state.get("choice"), list) else []
    wanted, key, held = set(harnesses), _project_key(project_root), _team_held(state)
    mine = ({*held.get(key, ()), *promoted} & {*raw, *wanted}) - wanted
    held = {k: v for k, v in held.items() if k != key} | ({key: sorted(mine)} if mine else {})
    path = _write_state(project_root, "choice", sorted(wanted | mine))
    if path is None:
        raise ValueError(
            "Personal harnesses are saved per git checkout; this project is not in one."
        )
    if held or _HELD in state:
        _write_state(project_root, _HELD, {"files": held})
    return path


def release_team_held(project_root: Path, harnesses: Iterable[str]) -> None:
    """The team dropped *harnesses*: this project stops hiding them from the clone's
    choice, so the developer's own harness is personal here again (D8 family, #6976).
    Writes only when this project's entry changes."""
    state = _read_state(project_root)
    held, key = _team_held(state), _project_key(project_root)
    names = set(harnesses)
    kept = [name for name in held.get(key, ()) if name not in names]
    if kept == held.get(key, []):
        return
    held = {k: v for k, v in held.items() if k != key} | ({key: kept} if kept else {})
    _write_state(project_root, _HELD, {"files": held})


def _team_held(state: dict) -> dict[str, list[str]]:
    section = state.get(_HELD)
    files = section.get("files") if isinstance(section, dict) else None
    if not isinstance(files, dict):
        return {}
    return {
        key: [name for name in names if isinstance(name, str)]
        for key, names in files.items()
        if isinstance(key, str) and isinstance(names, list)
    }


def _project_key(project_root: Path) -> str:
    """The project's folder relative to its working tree (``.`` at the root)."""
    from apm_cli.utils.paths import nearest_git_entry

    project = project_root.resolve()
    try:
        return project.relative_to(nearest_git_entry(project) or project).as_posix()
    except ValueError:
        return "."


def detects_personal() -> bool:
    """Whether this run may find a developer's own harness: never in CI. The one gate the
    personal target selection and the empty team's lock-only decision share (J35)."""
    from apm_cli.lens.ci_scope import is_ci

    return not is_ci()
