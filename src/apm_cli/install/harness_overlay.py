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
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from apm_cli.core.target_detection import TargetSplit

# Where a personal harness choice came from, in the order they are consulted.
SOURCE_FLAG = "--target"
SOURCE_SAVED = "saved for this clone"
SOURCE_CONFIG = "your apm config default"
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
# This run's personal harnesses, read by the hook owner's config accessor. A
# process-level value, not a ContextVar: integration runs in worker threads,
# and one CLI process runs one install; select_personal_targets resets it.
_RUN_PERSONAL: list[frozenset[str]] = [frozenset()]
# A harness's own per-user settings file, kept out of version control by the
# harness itself: personal hook entries go there, never into the shared file.
# Claude Code: .claude/settings.local.json (https://code.claude.com/docs/en/settings).
_NATIVE_LOCAL_HOOK_FILES: Mapping[str, str] = {"claude": "settings.local.json"}
# Harness pairs where one imports the other's hooks (Cursor reads Claude hook
# files: integration/hook_cursor_preflight.py), so a hook in both runs twice.
_HOOK_IMPORT_PAIRS: tuple[frozenset[str], ...] = (frozenset({"cursor", "claude"}),)
# Harnesses whose MCP servers have a per-user scope outside the project (Claude
# Code: ~/.claude.json projects.<path>.mcpServers), so a personal one gets MCP.
_NATIVE_LOCAL_MCP = frozenset({"claude"})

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


def git_run(project_root: Path, *args: str) -> subprocess.CompletedProcess[bytes] | None:
    """Run git in *project_root* with inert arguments; ``None`` when git cannot run."""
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
    done = git_run(project_root, "rev-parse", "--absolute-git-dir")
    if done is None or done.returncode != 0:
        return None
    return Path(done.stdout.decode("utf-8").strip())


def tracked_paths(project_root: Path, paths: Iterable[str]) -> frozenset[str]:
    """The subset of project-relative *paths* git tracks (one batched call)."""
    wanted = sorted(set(paths))
    if not wanted:
        return frozenset()
    # Paths relative to the project, not the repository root: a project in a
    # monorepo subfolder compares like for like.
    done = git_run(project_root, "ls-files", "-z", "--", *wanted)
    if done is None or done.returncode != 0:
        return frozenset()
    listed = {path for path in done.stdout.decode("utf-8").split("\0") if path}
    return frozenset(
        path
        for path in wanted
        if path in listed or any(item.startswith(path.rstrip("/") + "/") for item in listed)
    )


def clone_state_dir(project_root: Path) -> Path:
    """This clone's personal state: in its own git dir (it moves with the clone),
    else under APM_HOME keyed by the project's real path."""
    own = git_dir(project_root)
    if own is not None:
        return own / "apm"
    from apm_cli.core.scope import get_apm_home

    key = hashlib.sha256(project_root.resolve().as_posix().encode()).hexdigest()
    return get_apm_home() / "projects" / key


def choice_path(project_root: Path) -> Path:
    """Where this clone's personal choice is saved: per worktree, never in the project."""
    return clone_state_dir(project_root) / _CHOICE_FILE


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
    return detected_choice(project_root, env=env, home=home)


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
) -> PersonalChoice:
    """Harnesses found on this machine: the session the command runs in, harness
    folders in the home folder, then untracked harness folders in the project.

    A tracked project folder is the team's signal and never counts.
    """
    env = os.environ if env is None else env
    names = _known_harnesses()
    in_home = tuple(name for name in names if _installed_in_home(name, home))
    # A session marker counts only for a harness installed here: a stray
    # environment variable alone never adds a personal target.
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
    tracked = tracked_paths(project_root, present.values())
    untracked = tuple(name for name, folder in present.items() if folder not in tracked)
    return PersonalChoice(untracked, SOURCE_UNTRACKED)


_HINTED_FILE = "personal-hinted.json"


def new_harness_hints(
    project_root: Path, saved: Iterable[str], team: Iterable[str], detected: PersonalChoice
) -> list[str]:
    """One line per harness found here that is neither saved for this clone nor the team's.

    Each harness is named once per clone (recorded in the clone's state dir);
    it is never deployed until the developer adds it.
    """
    from apm_cli.utils.atomic_io import atomic_write_text

    path = clone_state_dir(project_root) / _HINTED_FILE
    try:
        hinted = set(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        hinted = set()
    known = {*saved, *team, *hinted}
    new = [name for name in detected.harnesses if name not in known]
    if new:
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(path, json.dumps(sorted(hinted | set(new))) + "\n")
    return [
        f"Found {name} ({detected.source}); to deploy to it too, run: "
        f"apm targets add {name} --local"
        for name in new
    ]


def _mode(split: TargetSplit) -> str:
    """``declared``, ``inferred`` or ``legacy``; the overlay is off only in legacy mode."""
    return split.mode


def personal_targets(split: TargetSplit, choice: PersonalChoice) -> PersonalChoice:
    """The personal harnesses of one run: ``--target`` beyond the team set wins, minus team.

    The overlay exists when the team set is declared (apm.yml ``targets:``,
    ``[]`` included) or inferred; in legacy mode nothing is personal.
    """
    if _mode(split) == "legacy":
        return PersonalChoice((), choice.source)
    team_set = set(split.team)
    requested = tuple(name for name in split.outside if name not in team_set)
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


# --- .git/info/exclude: one APM-managed block per worktree (T5) -------------

BLOCK_START = "# >>> apm personal harness: "
BLOCK_END = "# <<< apm personal harness: "
_PATTERN_SPECIALS = frozenset("*?[\\")


def _rev_parse(project_root: Path, *flags: str) -> Path | None:
    done = git_run(project_root, "rev-parse", *flags)
    if done is None or done.returncode != 0:
        return None
    text = done.stdout.decode("utf-8").strip()
    return (project_root / text).resolve() if text else None


def exclude_target(project_root: Path) -> tuple[Path, Path] | None:
    """``(info/exclude path, worktree root)``, or ``None`` outside git.

    The exclude file lives in the COMMON git dir, so every worktree of a
    repository shares it; each worktree keeps its own block.
    """
    common = _rev_parse(project_root, "--git-common-dir")
    top = _rev_parse(project_root, "--show-toplevel")
    if common is None or top is None:
        return None
    return common / "info" / "exclude", top


def exclude_pattern(relative: str) -> str:
    """An exact, anchored gitignore pattern for one repository-relative file."""
    escaped = "".join(f"\\{char}" if char in _PATTERN_SPECIALS else char for char in relative)
    if escaped.endswith(" "):
        escaped = escaped[:-1] + "\\ "
    return "/" + escaped


def _block_key(worktree: Path) -> str:
    text = worktree.as_posix()
    return "".join(char if " " <= char <= "~" else "?" for char in text)


def render_exclude(existing: str, worktree: Path, files: Iterable[str]) -> str:
    """*existing* with this worktree's block set to *files*; every other byte kept.

    An empty *files* removes the block. Sibling worktrees' blocks and lines
    APM did not write are never rewritten.
    """
    key = _block_key(worktree)
    start, end = BLOCK_START + key, BLOCK_END + key
    lines = existing.splitlines(keepends=True)
    stripped = [line.rstrip("\r\n") for line in lines]
    first = next((i for i, line in enumerate(stripped) if line == start), None)
    last = (
        next((i for i in range(first, len(stripped)) if stripped[i] == end), None)
        if first is not None
        else None
    )
    patterns = sorted({exclude_pattern(path) for path in files})
    block = [f"{start}\n", *(f"{p}\n" for p in patterns), f"{end}\n"] if patterns else []
    if first is not None and last is not None:
        return "".join(lines[:first] + block + lines[last + 1 :])
    if not block:
        return existing
    prefix = existing if not existing or existing.endswith("\n") else existing + "\n"
    return prefix + "".join(block)


def sync_exclude(project_root: Path, files: Iterable[str]) -> Path | None:
    """Set this worktree's managed block to exactly *files*; ``None`` outside git.

    *files* are paths relative to *project_root*; they are written relative to
    the worktree root. The file is rewritten only when its bytes change.
    """
    located = exclude_target(project_root)
    if located is None:
        return None
    exclude, worktree = located
    offset = project_root.resolve().relative_to(worktree).as_posix()
    rooted = [path if offset == "." else f"{offset}/{path}" for path in files]
    try:
        existing = exclude.read_text(encoding="utf-8")
    except FileNotFoundError:
        existing = ""
    updated = render_exclude(existing, worktree, rooted)
    if updated != existing:
        from apm_cli.utils.atomic_io import atomic_write_text

        exclude.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(exclude, updated)
    return exclude


# --- What the developer is told ---------------------------------------------

_WITHHELD_FIX = {
    WITHHELD_TRACKED: "git tracks it; to share it, run: apm targets add {harness}",
    WITHHELD_TEAM: "the team's output is kept there",
    WITHHELD_SHARED_ROOT: "a team harness reads that folder; to share it, "
    "run: apm targets add {harness}",
    WITHHELD_IGNORED: "{harness} does not load git-ignored files; to share it, "
    "run: apm targets add {harness}",
}


def withheld_lines(plan: PersonalPlan) -> list[str]:
    """One line per (harness, reason): what was not written and how to get it."""
    grouped: dict[tuple[str, str], list[str]] = {}
    for item in plan.withheld:
        grouped.setdefault((item.output.harness, item.reason), []).append(item.output.destination)
    lines = []
    for (harness, reason), paths in sorted(grouped.items()):
        names = ", ".join(sorted(dict.fromkeys(paths)))
        fix = _WITHHELD_FIX[reason].format(harness=harness)
        lines.append(f"Not written for your {harness}: {names} ({fix})")
    return lines


# --- Personal receipts: what APM wrote for your harness, and nothing else (T9) --

_RECEIPT_FILE = "personal-receipt.json"
WITHHELD_EDITED = "the file there is not one APM wrote for you"


@dataclass(frozen=True)
class ReceiptEntry:
    harness: str
    sha256: str
    # A file APM merges entries into (it may hold the user's own): never deleted
    # whole; its entries are removed by the owning integrator.
    merged: bool = False


@dataclass(frozen=True)
class RetireResult:
    deleted: tuple[str, ...] = ()
    kept_edited: tuple[str, ...] = ()


def receipt_path(project_root: Path) -> Path:
    return clone_state_dir(project_root) / _RECEIPT_FILE


def _root_identity(project_root: Path) -> list[int]:
    stat = project_root.resolve().stat()
    return [stat.st_dev, stat.st_ino]


def file_digest(path: Path) -> str | None:
    """sha256 of a regular file, or ``None`` when it is absent or not a regular file."""
    if path.is_symlink() or not path.is_file():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_receipt(project_root: Path) -> dict[str, ReceiptEntry]:
    """The personal files APM wrote in this project, by project-relative path.

    A receipt recorded for another directory (a new project at a moved
    clone's old path) is ignored, so it can never delete that project's files.
    """
    try:
        data = json.loads(receipt_path(project_root).read_text(encoding="utf-8"))
        if data.get("root_identity") != _root_identity(project_root):
            return {}
        files = data["files"]
        return {
            path: ReceiptEntry(
                str(entry["harness"]), str(entry["sha256"]), bool(entry.get("merged", False))
            )
            for path, entry in files.items()
        }
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def save_receipt(project_root: Path, files: Mapping[str, ReceiptEntry]) -> Path:
    """Record the personal files and keep the exclude block in step with them."""
    from apm_cli.utils.atomic_io import atomic_write_text

    path = receipt_path(project_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": 1,
        "root": project_root.resolve().as_posix(),
        "root_identity": _root_identity(project_root),
        "files": {
            name: {"harness": entry.harness, "sha256": entry.sha256}
            | ({"merged": True} if entry.merged else {})
            for name, entry in sorted(files.items())
        },
    }
    atomic_write_text(path, json.dumps(payload, indent=2) + "\n")
    sync_exclude(project_root, files)
    return path


def reconcile_writes(
    project_root: Path, planned: Sequence[PlannedOutput], receipt: Mapping[str, ReceiptEntry]
) -> tuple[tuple[PlannedOutput, ...], tuple[PlannedOutput, ...], tuple[Withheld, ...]]:
    """Split planned personal files into ``(write, adopt, withheld)`` against the disk.

    A receipt is evidence of an earlier write, never of the file today. Absent:
    write. Bytes equal to the planned output: adopt, no write. Bytes APM
    recorded writing: overwrite. Anything else is the user's: kept and named.
    """
    write: list[PlannedOutput] = []
    adopt: list[PlannedOutput] = []
    withheld: list[Withheld] = []
    for output in planned:
        current = file_digest(project_root / output.destination)
        recorded = receipt.get(output.destination)
        if current is None and not (project_root / output.destination).exists():
            write.append(output)
        elif current == output.digest:
            adopt.append(output)
        elif recorded is not None and current == recorded.sha256:
            write.append(output)
        else:
            withheld.append(Withheld(output, WITHHELD_EDITED))
    return tuple(write), tuple(adopt), tuple(withheld)


def retire_personal(project_root: Path, keep: Iterable[str]) -> RetireResult:
    """Remove personal files no longer wanted: only bytes APM recorded writing.

    A missing file just leaves the receipt. An edited file is kept, named once
    and stays excluded from git. Folders emptied by a removal are pruned up to
    the project root. Team files are never in this receipt, so never touched.
    """
    receipt = load_receipt(project_root)
    wanted = set(keep)
    remaining: dict[str, ReceiptEntry] = {}
    deleted: list[str] = []
    edited: list[str] = []
    for name, entry in sorted(receipt.items()):
        if name in wanted or entry.merged:
            remaining[name] = entry
            continue
        path = project_root / name
        current = file_digest(path)
        if current is None:
            continue
        if current != entry.sha256:
            edited.append(name)
            remaining[name] = entry
            continue
        path.unlink()
        deleted.append(name)
        _prune_empty_parents(project_root, path.parent)
    save_receipt(project_root, remaining)
    return RetireResult(tuple(deleted), tuple(edited))


def _prune_empty_parents(project_root: Path, folder: Path) -> None:
    root = project_root.resolve()
    current = folder
    while current.resolve() != root and root in current.resolve().parents:
        try:
            current.rmdir()
        except OSError:
            return
        current = current.parent


# --- apm targets add/remove <h> --local --------------------------------------


def _personal_names(names: Iterable[str]) -> list[str]:
    from apm_cli.core.target_detection import _validate_canonical_v2, canonical_target_token

    tokens = list(dict.fromkeys(canonical_target_token(str(n).strip().lower()) for n in names))
    _validate_canonical_v2(tokens)
    return tokens


def _current_personal(project_root: Path) -> list[str]:
    saved = read_saved_choice(project_root)
    return list(saved if saved is not None else personal_choice(project_root).harnesses)


def add_personal_target(project_root: Path, names: Iterable[str]) -> tuple[list[str], list[str]]:
    """Save *names* as this clone's harnesses; return the set and names already in it."""
    added = _personal_names(names)
    current = _current_personal(project_root)
    unchanged = [name for name in added if name in current]
    updated = sorted({*current, *added})
    save_choice(project_root, updated)
    return updated, unchanged


def remove_personal_target(
    project_root: Path, names: Iterable[str]
) -> tuple[list[str], list[str], RetireResult]:
    """Drop *names* from this clone's harnesses and retire only their files."""
    removed = _personal_names(names)
    current = _current_personal(project_root)
    unchanged = [name for name in removed if name not in current]
    updated = sorted(name for name in current if name not in removed)
    save_choice(project_root, updated)
    receipt = load_receipt(project_root)
    kept_merged, edited = _remove_merged_entries(project_root, receipt, set(removed))
    keep = [
        path
        for path, entry in receipt.items()
        if entry.harness not in removed or path in kept_merged
    ]
    retired = retire_personal(project_root, keep)
    return updated, unchanged, RetireResult(retired.deleted, (*retired.kept_edited, *edited))


def _edited_hook_entries(file: Path, sidecar: Path, container: str) -> list[str]:
    """Events whose APM entries in *file* no longer match what APM wrote (user-edited)."""
    import copy

    from apm_cli.integration.hook_event_validation import reinject_apm_source_from_sidecar
    from apm_cli.integration.hook_ownership import read_merge_sidecar

    try:
        hooks = json.loads(file.read_text(encoding="utf-8")).get(container) or {}
        recorded = read_merge_sidecar(sidecar)
    except (OSError, ValueError, AttributeError):
        return []
    marked = copy.deepcopy(hooks) if isinstance(hooks, dict) else {}
    reinject_apm_source_from_sidecar(marked, recorded)
    edited = []
    for event, entries in recorded.items():
        wrote = sum(1 for e in entries or () if isinstance(e, dict) and "_apm_source" in e)
        found = sum(
            1 for e in marked.get(event) or () if isinstance(e, dict) and "_apm_source" in e
        )
        if found < wrote:
            edited.append(event)
    return sorted(edited)


def _remove_merged_entries(
    project_root: Path, receipt: Mapping[str, ReceiptEntry], removed: set[str]
) -> tuple[set[str], list[str]]:
    """Remove APM's entries from the merged files of *removed* harnesses.

    The hook owner removes exactly the entries its ownership sidecar marks as
    APM's; the user's own entries stay. A file left empty is deleted; any
    other is kept (and stays excluded). Returns the merged paths kept.
    """
    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS, HookIntegrator

    kept: set[str] = set()
    edited: list[str] = []
    for path, entry in receipt.items():
        if not entry.merged or entry.harness not in removed:
            continue
        file = project_root / path
        config = _MERGE_HOOK_TARGETS.get(entry.harness)
        local = _NATIVE_LOCAL_HOOK_FILES.get(entry.harness)
        if config is not None and local is not None and file.name == local and file.is_file():
            # An entry the user changed no longer matches APM's record, so the
            # owner's cleaner keeps it; name it so it is never lost silently.
            events = _edited_hook_entries(
                file, file.parent / "apm-hooks.json", config.event_container_key
            )
            if events:
                edited.append(f"{path} ({', '.join(events)} hook entries)")
            HookIntegrator._clean_apm_entries_from_json(
                file,
                {"files_removed": 0, "errors": 0},
                container=config.event_container_key,
                sidecar_path=file.parent / "apm-hooks.json",
                root=project_root,
            )
        try:
            empty = json.loads(file.read_text(encoding="utf-8")) in ({}, None)
        except (OSError, ValueError):
            empty = False
        if empty:
            file.unlink()
        elif file.exists():
            kept.add(path)
    return kept, edited


# --- Install wiring ----------------------------------------------------------


def _run_split(ctx) -> TargetSplit | None:
    from apm_cli.core.target_detection import split_declared_targets
    from apm_cli.models.apm_package import package_target_selection

    package = getattr(ctx, "apm_package", None)
    if package is None:
        return None
    return split_declared_targets(package_target_selection(package), ctx.target_override)


def is_personal(harness: str) -> bool:
    """Whether *harness* is this developer's personal harness in the current run."""
    return harness in _RUN_PERSONAL[0]


def personal_mcp_decision(ctx, decision):
    """*decision* plus this run's personal harnesses that have a local MCP scope."""
    personal = [t for t in getattr(ctx, "personal_targets", ()) if t in _NATIVE_LOCAL_MCP]
    if decision is None or not personal:
        return decision
    value = decision.value
    team = [] if value is None else ([value] if isinstance(value, str) else list(value))
    from apm_cli.core.target_detection import EffectiveTargetDecision

    return EffectiveTargetDecision(
        [*team, *(t for t in personal if t not in team)], decision.source
    )


def local_hook_config(target_name: str, config):
    """*config* for *target_name*, pointed at the harness's own local settings file
    when the harness is personal this run and has one (X5); else unchanged."""
    local = _NATIVE_LOCAL_HOOK_FILES.get(target_name)
    if config is None or local is None or target_name not in _RUN_PERSONAL[0]:
        return config
    from dataclasses import replace

    return replace(config, config_filename=local)


def merged_config_files(project_root: Path, harness: str) -> list[str]:
    """Project files *harness* merges entries into (its hook settings and MCP config)."""
    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS
    from apm_cli.integration.targets import KNOWN_TARGETS

    files: list[str] = []
    config = _MERGE_HOOK_TARGETS.get(harness)
    target = KNOWN_TARGETS.get(harness)
    if config is not None and target is not None and target.root_dir:
        filename = _NATIVE_LOCAL_HOOK_FILES.get(harness, config.config_filename)
        files.append(f"{target.root_dir}/{filename}")
    try:
        from apm_cli.factory import ClientFactory

        mcp = Path(
            ClientFactory.create_client(harness, project_root=project_root).get_config_path()
        )
        files.append(mcp.resolve().relative_to(project_root.resolve()).as_posix())
    except Exception:
        pass
    return files


def _withhold_tracked_merges(ctx, harnesses: tuple[str, ...]) -> tuple[str, ...]:
    """Withhold only the outputs a personal harness would merge into a tracked file.

    The team's shared hook settings or MCP file is never written for one
    developer: a tracked hook file withholds that harness's hooks
    (``ctx.personal_withheld``), a tracked MCP file its MCP servers; its skills,
    rules and other files still deploy. One [!] line names each file.
    """
    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS

    files = {name: merged_config_files(ctx.project_root, name) for name in harnesses}
    tracked = tracked_paths(ctx.project_root, [f for names in files.values() for f in names])
    withheld: dict[str, frozenset[str]] = {}
    for name in harnesses:
        for path in sorted(f for f in files[name] if f in tracked):
            kind = "hooks" if path.endswith(_hook_file(name, _MERGE_HOOK_TARGETS)) else "mcp"
            withheld[name] = withheld.get(name, frozenset()) | {kind}
            if ctx.logger:
                noun = "hooks" if kind == "hooks" else "MCP servers"
                ctx.logger.warning(
                    f"Not writing your {name} {noun}: git tracks {path}, and APM never "
                    f"writes your entries into a shared file. To share {name} with the "
                    f"team, run: apm targets add {name}"
                )
    ctx.personal_withheld = withheld
    return harnesses


def _withhold_imported_hooks(ctx, team: Iterable[str], harnesses: tuple[str, ...]) -> None:
    """Withhold a personal harness's hooks when a team harness imports them (R2: team wins)."""
    team_set = set(team)
    for name in harnesses:
        importers = sorted(
            other for pair in _HOOK_IMPORT_PAIRS if name in pair for other in pair - {name}
        )
        clash = [other for other in importers if other in team_set]
        if not clash:
            continue
        ctx.personal_withheld = {
            **ctx.personal_withheld,
            name: ctx.personal_withheld.get(name, frozenset()) | {"hooks"},
        }
        if ctx.logger:
            ctx.logger.warning(
                f"Not writing your {name} hooks: the team's {', '.join(clash)} also runs "
                f"{name} hooks, so they would run twice. To share {name} with the team, "
                f"run: apm targets add {name}"
            )


def _hook_file(name: str, registry) -> str:
    config = registry.get(name)
    return "/" + _NATIVE_LOCAL_HOOK_FILES.get(name, config.config_filename) if config else "\0"


def personal_profiles(ctx, profiles: list) -> list:
    """*profiles* with each personal harness's withheld primitives removed."""
    from dataclasses import replace

    withheld = getattr(ctx, "personal_withheld", {}) or {}
    return [
        replace(p, primitives={k: v for k, v in p.primitives.items() if k not in withheld[p.name]})
        if p.name in withheld
        else p
        for p in profiles
    ]


def selection_line(resolved, ctx) -> str:
    """The run's ONE selection line: team targets and this developer's, with sources.

    Same ``Targets: <names>  (source: ...)`` shape as the team-only line.
    """
    from apm_cli.core.target_detection import format_provenance, provenance_line

    personal = [t for t in getattr(ctx, "personal_targets", ()) if t not in resolved.targets]
    if not personal:
        return format_provenance(resolved)
    team = ", ".join(resolved.targets) or "none"
    source = (
        f"{team} from {resolved.source}; {', '.join(personal)} yours, "
        f"{ctx.personal_source}, not in apm.lock.yaml"
    )
    return provenance_line([*resolved.targets, *personal], source)


def select_personal_targets(ctx, *, user_scope: bool) -> tuple[str, ...]:
    """Choose this developer's harnesses for the run and record them on ``ctx``.

    The targets phase deploys them next to the team set; the lockfile seam
    routes their records to the personal receipt. A first-run detected choice
    is saved for this clone, and the run names where the choice came from.
    Project scope only.
    """
    ctx.personal_targets = ()
    ctx.personal_source = ""
    _RUN_PERSONAL[0] = frozenset()
    split = _run_split(ctx)
    if user_scope or split is None or _mode(split) == "legacy":
        return ()
    if _mode(split) == "inferred" and git_dir(ctx.project_root) is None:
        return ()
    promote_personal(ctx.project_root, split.team)
    saved = read_saved_choice(ctx.project_root)
    personal = personal_targets(split, personal_choice(ctx.project_root))
    if saved is not None and ctx.logger:
        hints = new_harness_hints(
            ctx.project_root, saved, split.team, detected_choice(ctx.project_root)
        )
        for hint in hints:
            ctx.logger.info(hint)
    if not personal.harnesses:
        return ()
    if saved is None and personal.source != SOURCE_FLAG:
        save_choice(ctx.project_root, personal.harnesses)
    harnesses = _withhold_tracked_merges(ctx, personal.harnesses)
    _withhold_imported_hooks(ctx, split.team, harnesses)
    if not harnesses:
        return ()
    personal = PersonalChoice(harnesses, personal.source)
    ctx.personal_targets = personal.harnesses
    ctx.personal_source = personal.source
    _RUN_PERSONAL[0] = frozenset(personal.harnesses)
    return personal.harnesses


def promote_personal(project_root: Path, names: Iterable[str]) -> list[str]:
    """Hand personal harnesses *names* to the team (R6): retire only their personal state.

    Their files stay where they are for the team's install to adopt: the saved
    choice drops them, their receipt entries go, and so do their exclude
    lines, so the team can stage the promoted files. Returns the harnesses
    promoted (those that were personal).
    """
    promoted = set(names)
    saved = read_saved_choice(project_root)
    receipt = load_receipt(project_root)
    held = {entry.harness for entry in receipt.values()}
    moved = sorted(promoted & ({*(saved or ())} | held))
    if not moved:
        return []
    if saved is not None:
        save_choice(project_root, [name for name in saved if name not in promoted])
    save_receipt(
        project_root,
        {path: entry for path, entry in receipt.items() if entry.harness not in promoted},
    )
    return moved


def withhold_conflicting_personal(ctx, conflicts) -> bool:
    """Withhold personal harnesses whose outputs would replace a file APM did not write.

    Only a conflict every affected target of which is personal is withheld: the
    team install never fails for a personal harness, and a file the team
    commits (or the user wrote) is never overwritten. Returns whether any
    harness was withheld, so the caller re-plans without it.
    """
    personal = set(getattr(ctx, "personal_targets", ()) or ())
    dropped: dict[str, list[str]] = {}
    for conflict in conflicts:
        # A conflict lists every skill target of the plan; only those whose
        # folders hold the path write it.
        writers = {
            name
            for name in conflict.targets
            if any(_under(conflict.path, root) for root in team_read_roots([name]))
        }
        if not conflict.untrusted and writers and writers <= personal:
            for name in writers:
                dropped.setdefault(name, []).append(conflict.path)
    if not dropped:
        return False
    ctx.targets = [t for t in ctx.targets if t.name not in dropped]
    ctx.personal_targets = tuple(t for t in ctx.personal_targets if t not in dropped)
    if ctx.logger:
        for name, paths in sorted(dropped.items()):
            ctx.logger.warning(
                f"Not deploying your {name}: {', '.join(sorted(set(paths)))} already "
                f"exists and APM did not write it, so it is kept. To share {name} with "
                f"the team, run: apm targets add {name}"
            )
    return True


def route_personal_records(ctx, records: dict, prior_ledger) -> dict:
    """Move this run's personal-harness records out of the team lock into the receipt.

    A record the prior lockfile already held stays with the team (S3 keeps it
    until the explicit migration). Personal files no longer produced for a
    still-personal harness are retired; edited ones are kept.
    """
    personal = set(getattr(ctx, "personal_targets", ()) or ())
    if not personal:
        return records
    from apm_cli.core.target_detection import canonical_target_token
    from apm_cli.integration.targets import KNOWN_TARGETS

    held = set(prior_ledger.records) if prior_ledger is not None else set()
    team: dict = {}
    produced: dict[str, ReceiptEntry] = {}
    for key, record in records.items():
        target = canonical_target_token(record.locator.target)
        if target not in personal or key in held:
            team[key] = record
            continue
        digest = file_digest(ctx.project_root / record.locator.value)
        if digest is not None:
            produced[record.locator.value] = ReceiptEntry(target, digest)
    for harness in personal:
        target = KNOWN_TARGETS.get(harness)
        sidecar = [f"{target.root_dir}/apm-hooks.json"] if target and target.root_dir else []
        for name in [*merged_config_files(ctx.project_root, harness), *sidecar]:
            digest = file_digest(ctx.project_root / name)
            if digest is not None and name not in produced:
                produced[name] = ReceiptEntry(harness, digest, merged=True)
    previous = load_receipt(ctx.project_root)
    keep = {path for path, entry in previous.items() if entry.harness not in personal}
    retire_personal(ctx.project_root, keep | set(produced))
    current = load_receipt(ctx.project_root)
    current.update(produced)
    save_receipt(ctx.project_root, current)
    return team
