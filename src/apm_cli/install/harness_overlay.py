"""Personal harness overlay: the one owner of a developer's own harness (#5955).

The team decides WHAT (apm.yml and apm.lock.yaml) and may declare its harnesses
in apm.yml ``targets:``. Each developer adds WHERE ELSE: their own harness, as
a personal overlay that never edits a shared file. This module owns every
overlay decision:

* which harnesses are personal, and where that choice came from
  (:func:`personal_choice`, persisted per clone by :func:`save_choice`);
* the joint team + personal plan: a personal output is written only when no
  team output, tracked file or team-read folder claims it
  (:func:`plan_personal`);
* the managed ``.git/info/exclude`` block, personal receipts and retirement
  (later steps).

Tracked repository folders are the team's signal, never a personal one.
``apm install`` never prompts.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

# Where a personal harness choice came from, in the order they are consulted.
SOURCE_FLAG = "--target"
SOURCE_SAVED = "saved for this clone"
SOURCE_SESSION = "running inside"
SOURCE_HOME = "installed in your home folder"
SOURCE_UNTRACKED = "untracked project folder"

# Environment markers a harness sets in the sessions it starts.
_SESSION_MARKERS: Mapping[str, tuple[str, ...]] = {
    "claude": ("CLAUDECODE",),
    "cursor": ("CURSOR_TRACE_ID",),
}
# Folders that are never one harness's own: shared skill roots and the GitHub folder.
_NOT_A_HARNESS_DIR = frozenset({".agents", ".github"})
_CHOICE_FILE = "personal-harness.json"

# Why a personal output is not written.
WITHHELD_TRACKED = "tracked by git"
WITHHELD_TEAM = "the team deploys there"
WITHHELD_SHARED_ROOT = "a team harness reads that folder"
WITHHELD_IGNORED = "the harness does not load git-ignored files"


@dataclass(frozen=True)
class PersonalChoice:
    """The developer's personal harnesses and where the choice came from."""

    harnesses: tuple[str, ...]
    source: str


@dataclass(frozen=True)
class PlannedOutput:
    """One output a harness would receive.

    ``destination`` is project-relative POSIX. ``entry_key`` names a native
    config entry (a hook or MCP server) inside a merged file; ``None`` means
    the output owns the whole file. ``skill`` is the harness-visible skill name.
    """

    harness: str
    destination: str
    digest: str
    entry_key: str | None = None
    skill: str | None = None


@dataclass(frozen=True)
class Withheld:
    output: PlannedOutput
    reason: str


@dataclass(frozen=True)
class PersonalPlan:
    """The personal outputs to write, the ones the team output already covers, and the rest."""

    write: tuple[PlannedOutput, ...] = ()
    reuse: tuple[PlannedOutput, ...] = ()
    withheld: tuple[Withheld, ...] = field(default_factory=tuple)


def _git(project_root: Path, *args: str) -> subprocess.CompletedProcess[bytes] | None:
    from apm_cli.cache.cached_repo import inert_git_args
    from apm_cli.utils.git_env import get_git_executable

    try:
        return subprocess.run(
            [get_git_executable(), *inert_git_args(), "-C", str(project_root), *args],
            capture_output=True,
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def git_dir(project_root: Path) -> Path | None:
    """This worktree's own git dir, or ``None`` outside git."""
    done = _git(project_root, "rev-parse", "--absolute-git-dir")
    if done is None or done.returncode != 0:
        return None
    return Path(done.stdout.decode("utf-8").strip())


def tracked_paths(project_root: Path, paths: Iterable[str]) -> frozenset[str]:
    """The subset of project-relative *paths* git tracks (one batched call)."""
    wanted = sorted(set(paths))
    if not wanted:
        return frozenset()
    done = _git(project_root, "ls-files", "-z", "--full-name", "--", *wanted)
    if done is None or done.returncode != 0:
        return frozenset()
    listed = {path for path in done.stdout.decode("utf-8").split("\0") if path}
    return frozenset(
        path
        for path in wanted
        if path in listed or any(item.startswith(path.rstrip("/") + "/") for item in listed)
    )


def choice_path(project_root: Path) -> Path:
    """Where this clone's personal choice is saved: per worktree, never in the project."""
    own = git_dir(project_root)
    if own is not None:
        return own / "apm" / _CHOICE_FILE
    from apm_cli.core.scope import get_apm_home

    key = hashlib.sha256(project_root.resolve().as_posix().encode()).hexdigest()
    return get_apm_home() / "projects" / key / _CHOICE_FILE


def read_saved_choice(project_root: Path) -> tuple[str, ...] | None:
    """The saved personal harnesses, ``()`` for a saved "none", or ``None`` when unset."""
    path = choice_path(project_root)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    harnesses = data.get("harnesses") if isinstance(data, dict) else None
    if not isinstance(harnesses, list) or not all(isinstance(h, str) for h in harnesses):
        return None
    return tuple(dict.fromkeys(harnesses))


def save_choice(project_root: Path, harnesses: Iterable[str]) -> Path:
    """Persist this clone's personal harnesses; returns the file written."""
    from apm_cli.utils.atomic_io import atomic_write_text

    path = choice_path(project_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"harnesses": sorted(dict.fromkeys(harnesses))}
    atomic_write_text(path, json.dumps(payload, indent=2) + "\n")
    return path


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
    from apm_cli.integration.targets import KNOWN_TARGETS

    return tuple(sorted(KNOWN_TARGETS))


def personal_choice(
    project_root: Path,
    *,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> PersonalChoice:
    """Find this developer's harnesses, first source that names any wins.

    Order: the choice saved for this clone, the session the command runs in,
    harness folders in the home folder, then untracked harness folders in the
    project. A tracked project folder is the team's signal and never counts.
    """
    saved = read_saved_choice(project_root)
    if saved is not None:
        return PersonalChoice(saved, SOURCE_SAVED)
    env = os.environ if env is None else env
    names = _known_harnesses()
    session = tuple(
        name for name in names if any(env.get(var) for var in _SESSION_MARKERS.get(name, ()))
    )
    if session:
        return PersonalChoice(session, SOURCE_SESSION)
    home = Path.home() if home is None else home
    in_home = tuple(
        name
        for name in names
        if (folder := _harness_home_dir(name)) is not None and (home / folder).is_dir()
    )
    if in_home:
        return PersonalChoice(in_home, SOURCE_HOME)
    present = {
        name: folder
        for name in names
        if (folder := _project_dir(name)) is not None and (project_root / folder).is_dir()
    }
    tracked = tracked_paths(project_root, present.values())
    untracked = tuple(name for name, folder in present.items() if folder not in tracked)
    return PersonalChoice(untracked, SOURCE_UNTRACKED)


def personal_targets(
    team: Iterable[str], outside: Iterable[str], choice: PersonalChoice
) -> PersonalChoice:
    """The personal harnesses of one run: ``--target`` beyond the team set wins, minus team."""
    team_set = set(team)
    requested = tuple(name for name in outside if name not in team_set)
    if requested:
        return PersonalChoice(requested, SOURCE_FLAG)
    return PersonalChoice(
        tuple(name for name in choice.harnesses if name not in team_set), choice.source
    )


def team_read_roots(team: Iterable[str]) -> frozenset[str]:
    """Project folders any team harness reads: its own root and its skill root."""
    from apm_cli.integration.targets import KNOWN_TARGETS

    roots: set[str] = set()
    for name in team:
        target = KNOWN_TARGETS[name]
        if target.root_dir:
            roots.add(target.root_dir.rstrip("/"))
        skills = target.primitives.get("skills")
        deploy_root = getattr(skills, "deploy_root", None) if skills is not None else None
        if deploy_root:
            roots.add(deploy_root.rstrip("/"))
    return frozenset(roots)


def _under(path: str, root: str) -> bool:
    return path == root or path.startswith(root + "/")


def plan_personal(
    team: Sequence[PlannedOutput],
    personal: Sequence[PlannedOutput],
    *,
    team_harnesses: Iterable[str],
    tracked: Iterable[str] = (),
    loads_ignored: Mapping[str, bool] | None = None,
) -> PersonalPlan:
    """Plan personal outputs against the team plan before anything is written.

    The team always wins. A personal output is withheld when git tracks its
    destination, when it collides with a team output on destination, native
    entry or harness-visible skill name with different content, when it would
    add content to a folder a team harness reads, or when its harness does not
    load git-ignored files. A personal output identical to a team output at
    the same destination is reused: the team write serves both.
    """
    tracked_set = set(tracked)
    roots = team_read_roots(team_harnesses)
    by_key = {(o.destination, o.entry_key): o for o in team}
    team_files = {o.destination for o in team}
    team_skills = {o.skill: o for o in team if o.skill}
    loads = loads_ignored or {}
    write: list[PlannedOutput] = []
    reuse: list[PlannedOutput] = []
    withheld: list[Withheld] = []
    for output in personal:
        same = by_key.get((output.destination, output.entry_key))
        # A whole-file output collides with any team write to that file, and an
        # entry collides with the same entry or a team write of the whole file.
        collides = (
            same is not None
            or (output.entry_key is None and output.destination in team_files)
            or (output.destination, None) in by_key
        )
        if same is not None and same.digest == output.digest:
            reuse.append(output)
        elif output.destination in tracked_set:
            withheld.append(Withheld(output, WITHHELD_TRACKED))
        elif collides or (
            output.skill
            and output.skill in team_skills
            and _visible_to(output.harness, team_skills[output.skill])
        ):
            withheld.append(Withheld(output, WITHHELD_TEAM))
        elif any(_under(output.destination, root) for root in roots):
            withheld.append(Withheld(output, WITHHELD_SHARED_ROOT))
        elif not loads.get(output.harness, True):
            withheld.append(Withheld(output, WITHHELD_IGNORED))
        else:
            write.append(output)
    return PersonalPlan(tuple(write), tuple(reuse), tuple(withheld))


def _visible_to(harness: str, team_output: PlannedOutput) -> bool:
    """Whether *harness* reads the folder a team skill was deployed to."""
    return any(_under(team_output.destination, root) for root in team_read_roots([harness]))
