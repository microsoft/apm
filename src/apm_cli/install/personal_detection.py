"""Which harnesses are this developer's own (#5955): the personal choice and where it came from.

The saved choice for this clone, the ``apm config`` default, then what this
machine shows (a harness session, a harness folder in the home folder, an
untracked harness folder in the project). Moved unchanged from
``harness_overlay`` (#7130) so the replay and no-op checks can ask it without
loading the overlay's decision and transcript stack; ``harness_overlay``
re-exports every name.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from apm_cli.install.overlay_choice import read_saved_choice
from apm_cli.install.overlay_state import (
    _lock_roots,
    _read_state,
    _receipt_roots,
    in_git_checkout,
    tracked_or_all,
)

# Where a personal harness choice came from, in the order they are consulted.
SOURCE_FLAG = "--target"
SOURCE_SAVED = "saved for this clone"
SOURCE_CONFIG = "your APM config default"
SOURCE_SESSION = "running inside"
SOURCE_HOME = "installed in your home folder"
SOURCE_UNTRACKED = "untracked project folder"
NOT_CHECKED_IN_DRY_RUN = "Untracked harness folders in the project are not checked in a dry run."

# Environment markers a harness sets in the sessions it starts.
_SESSION_MARKERS: Mapping[str, tuple[str, ...]] = {
    "claude": ("CLAUDECODE",),
    "cursor": ("CURSOR_TRACE_ID",),
}
# Folders that are never one harness's own: shared skill roots and the GitHub folder.
_NOT_A_HARNESS_DIR = frozenset({".agents", ".github"})


@dataclass(frozen=True)
class PersonalChoice:
    """The developer's personal harnesses and where the choice came from."""

    harnesses: tuple[str, ...]
    source: str


def _harness_home_dir(name: str) -> str | None:
    from apm_cli.integration.targets import KNOWN_TARGETS

    target = KNOWN_TARGETS[name]
    folder = target.user_root_dir or target.root_dir
    return None if not folder or folder in _NOT_A_HARNESS_DIR else folder


def _project_dir(name: str) -> str | None:
    from apm_cli.integration.targets import KNOWN_TARGETS

    folder = KNOWN_TARGETS[name].root_dir
    return None if not folder or folder in _NOT_A_HARNESS_DIR else folder


def _known_harnesses() -> tuple[str, ...]:
    """Harnesses an automatic source may select: exactly those auto-detect selects.

    Reuses auto-detect's own allowlist, so experimental, opt-in and user-only
    targets (antigravity, copilot-app, copilot-cowork, grok-cloud, ...) are
    never picked from a home or project folder; name them explicitly instead.
    """
    from apm_cli.core.target_detection import SIGNAL_SCAN_ORDER

    return tuple(sorted(SIGNAL_SCAN_ORDER))


def configured_default() -> tuple[str, ...]:
    """The ``apm config`` install target as personal harnesses; ``()`` when unset.

    An explicit choice, so any known harness counts; an unknown or stale name
    is ignored and ``all`` never makes everything personal.
    """
    from apm_cli.config import get_install_target
    from apm_cli.core.target_detection import canonical_target_token
    from apm_cli.integration.targets import KNOWN_TARGETS

    value = get_install_target(create_config=False)
    if value is None:
        return ()
    parts = value.split(",") if isinstance(value, str) else [str(part) for part in value]
    names = (canonical_target_token(part.strip()) for part in parts if part.strip())
    return tuple(dict.fromkeys(name for name in names if name in KNOWN_TARGETS))


def personal_choice(
    project_root: Path,
    *,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
    probe_untracked: bool = True,
) -> PersonalChoice:
    """Find this developer's harnesses, first source that names any wins.

    Order: the choice saved for this clone, the ``apm config`` default, then
    what :func:`detected_choice` finds on this machine.
    """
    saved = read_saved_choice(project_root)
    if saved is not None:
        return PersonalChoice(saved, SOURCE_SAVED)
    configured = configured_default()
    if configured:
        return PersonalChoice(configured, SOURCE_CONFIG)
    return detected_choice(project_root, env=env, home=home, probe_untracked=probe_untracked)


def _installed_in_home(name: str, home: Path | None) -> bool:
    """Whether *name*'s user folder exists: through the user-root owner (it honours
    the harness's home variable, e.g. CODEX_HOME), or under an explicit *home*."""
    if home is None:
        from apm_cli.integration.targets import user_root_exists

        return _harness_home_dir(name) is not None and user_root_exists(name)
    folder = _harness_home_dir(name)
    return folder is not None and (home / folder).is_dir()


def detected_choice(
    project_root: Path,
    *,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
    probe_untracked: bool = True,
) -> PersonalChoice:
    """Harnesses found on this machine: the session the command runs in, harness
    folders in the home folder, then untracked harness folders in the project.

    A tracked folder is the team's; without *probe_untracked* (a dry run) none is read.
    """
    env = os.environ if env is None else env
    names = _known_harnesses()
    in_home = tuple(name for name in names if _installed_in_home(name, home))
    # A session marker counts only for a harness installed here, never a stray variable.
    session = tuple(
        name for name in in_home if any(env.get(var) for var in _SESSION_MARKERS.get(name, ()))
    )
    if session:
        return PersonalChoice(session, SOURCE_SESSION)
    if in_home:
        return PersonalChoice(in_home, SOURCE_HOME)
    present = {
        name: folder
        for name in names
        if (folder := _project_dir(name)) is not None and (project_root / folder).is_dir()
    }
    if not probe_untracked:
        return PersonalChoice((), NOT_CHECKED_IN_DRY_RUN if present else SOURCE_UNTRACKED)
    if not in_git_checkout(project_root):  # outside git nothing is untracked: no probe
        return PersonalChoice((), SOURCE_UNTRACKED)
    # APM's own folders are no signal: the lock's first, receipts and git only past it.
    recorded = _lock_roots(project_root)
    if unrecorded := [f for f in present.values() if f not in recorded]:
        recorded |= _receipt_roots(project_root)
    tracked = tracked_or_all(project_root, [f for f in unrecorded if f not in recorded])
    left = set(_read_state(project_root).get("left_team") or ())
    untracked = tuple(
        name
        for name, folder in present.items()
        if folder not in tracked | recorded and name not in left
    )
    return PersonalChoice(untracked, SOURCE_UNTRACKED)
