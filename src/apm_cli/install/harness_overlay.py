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
* which personal records leave the team lock for the per-clone receipt; the
  receipt, the managed git exclude block and retirement are kept by
  :mod:`apm_cli.install.overlay_state`.

Tracked repository folders are the team's signal, never a personal one.
``apm install`` never prompts.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from apm_cli.install.overlay_state import (  # noqa: F401  (the overlay's public surface)
    BLOCK_END,
    BLOCK_START,
    EXCLUDE_DISPLAY,
    WITHHELD_EDITED,
    ReceiptEntry,
    RetireResult,
    _checkout,
    _lock_roots,
    _read_state,
    _receipt_roots,
    _with_consumer,
    _without_consumers,
    _write_state,
    committed_live_owners,
    exclude_pattern,
    exclude_target,
    file_digest,
    git_dir,
    git_run,
    in_git_checkout,
    load_receipt,
    lock_claims,
    personal_claims,
    personal_entries,
    render_exclude,
    retire_personal,
    save_receipt,
    stamped_digest,
    state_path,
    sync_exclude,
    tracked_paths,
)
from apm_cli.install.overlay_withhold import (  # noqa: F401  (the overlay's public surface)
    _name_import_withholds,
    _record_hint,
    _record_withheld,
    _withhold_imported_hooks,
    local_remedy,
    merged_config_files,
    name_kept_personal,
    note_withheld_hooks,
    retire_unstated,
    share_remedy,
    unstated_personal,
    withheld_kinds,
)

if TYPE_CHECKING:
    from apm_cli.core.target_detection import TargetSplit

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


def read_saved_choice(project_root: Path) -> tuple[str, ...] | None:
    """The saved personal harnesses, ``()`` for a saved "none", or ``None`` when unset."""
    harnesses = _read_state(project_root).get("choice")
    if not isinstance(harnesses, list) or not all(isinstance(h, str) for h in harnesses):
        return None
    return tuple(dict.fromkeys(harnesses))


def save_choice(project_root: Path, harnesses: Iterable[str]) -> Path:
    """Persist this clone's personal harnesses; returns the file written."""
    path = _write_state(project_root, "choice", sorted(dict.fromkeys(harnesses)))
    if path is None:
        raise ValueError(
            "Personal harnesses are saved per git checkout; this project is not in one."
        )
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

    A tracked project folder is the team's signal and never counts. Without
    *probe_untracked* (a dry run spawns no git) project folders are not read.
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
    if not probe_untracked:
        return PersonalChoice((), NOT_CHECKED_IN_DRY_RUN if present else SOURCE_UNTRACKED)
    tracked = tracked_paths(project_root, present.values())
    # A folder APM itself deployed (the lock records it, or this installation's
    # receipts prove its unchanged bytes) is no developer's signal: a harness the team
    # dropped never turns personal through its own outputs, a lost lock included.
    recorded = _lock_roots(project_root) | _receipt_roots(project_root)
    left = set(_read_state(project_root).get("left_team") or ())
    untracked = tuple(
        name
        for name, folder in present.items()
        if folder not in tracked | recorded and name not in left
    )
    return PersonalChoice(untracked, SOURCE_UNTRACKED)


def _remember_left_team(project_root: Path, team: Iterable[str]) -> None:
    """Remember harnesses whose outputs the lock holds but the team no longer
    declares: what APM leaves in their folder is never a personal signal."""
    recorded = _lock_roots(project_root)
    team_set = set(team)
    gone = {
        name
        for name in _known_harnesses()
        if name not in team_set and _project_dir(name) in recorded
    }
    known = set(_read_state(project_root).get("left_team") or ())
    if gone - known:
        _write_state(project_root, "left_team", sorted(known | gone))


def _read_hinted(project_root: Path) -> set[str]:
    names = _read_state(project_root).get("hinted")
    return set(names) if isinstance(names, list) else set()


def _write_hinted(project_root: Path, names: set[str]) -> None:
    _write_state(project_root, "hinted", sorted(names))


def new_harness_hints(
    project_root: Path, saved: Iterable[str], team: Iterable[str], detected: PersonalChoice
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


def personal_targets(split: TargetSplit, choice: PersonalChoice) -> PersonalChoice:
    """The personal harnesses of one run: ``--target`` beyond the team set wins, minus team.

    The overlay exists when the team set is declared (apm.yml ``targets:``,
    ``[]`` included) or inferred; in legacy mode nothing is personal.
    """
    if split.mode == "legacy":
        return PersonalChoice((), choice.source)
    # The whole declared team, not this run's narrowed selection: a team harness
    # that --target skipped never turns personal (#6608 thread 8).
    team_set = {*split.team, *(split.declared or ())}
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


# --- What the developer is told ---------------------------------------------

_WITHHELD_FIX = {
    WITHHELD_TRACKED: "git tracks it; {share}",
    WITHHELD_TEAM: "the team's output is kept there",
    WITHHELD_SHARED_ROOT: "a team harness reads that folder; {share}",
    WITHHELD_IGNORED: "{harness} does not load git-ignored files; {share}",
}


def withheld_lines(plan: PersonalPlan) -> list[str]:
    """One line per (harness, reason): what was not written and how to get it."""
    grouped: dict[tuple[str, str], list[str]] = {}
    for item in plan.withheld:
        grouped.setdefault((item.output.harness, item.reason), []).append(item.output.destination)
    lines = []
    for (harness, reason), paths in sorted(grouped.items()):
        names = ", ".join(sorted(dict.fromkeys(paths)))
        fix = _WITHHELD_FIX[reason].format(
            harness=harness, share=share_remedy(harness, lead="to share it")
        )
        lines.append(f"Not written for your {harness}: {names} ({fix})")
    return lines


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
    # A harness the developer removed is never suggested again on this clone.
    _write_hinted(project_root, _read_hinted(project_root) | set(removed))
    # A shared file (e.g. .agents/skills) stays while another harness still uses it.
    receipt = {
        path: _without_consumers(entry, set(removed))
        for path, entry in load_receipt(project_root).items()
    }
    keep = [path for path, entry in receipt.items() if entry is not None]
    retired = retire_personal(project_root, keep)
    left = load_receipt(project_root)
    save_receipt(project_root, {path: receipt[path] or left[path] for path in left})
    return updated, unchanged, retired


def _with_readers(produced: dict, personal: set[str]) -> dict:
    """*produced* with every personal harness that reads a file's root recorded as
    one of its users (e.g. .agents/skills), whichever harness the record names."""
    readers = {name: team_read_roots([name]) for name in sorted(personal)}
    out = {}
    for path, entry in produced.items():
        for name, roots in readers.items():
            if any(_under(path, folder) for folder in roots):
                entry = _with_consumer(entry, name, entry.sha256, entry.owner)
        out[path] = entry
    return out


# --- Install wiring ----------------------------------------------------------


def _run_split(ctx) -> TargetSplit | None:
    from apm_cli.core.scope import InstallScope
    from apm_cli.core.target_detection import split_declared_targets
    from apm_cli.models.apm_package import package_target_selection

    package = getattr(ctx, "apm_package", None)
    if package is None:
        return None
    return split_declared_targets(
        package_target_selection(package),
        getattr(ctx, "target_override", None),
        user_scope=getattr(ctx, "scope", None) is InstallScope.USER,
    )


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
                _record_withheld(ctx, name, path, kind)
    ctx.personal_withheld = withheld
    return harnesses


def _hook_file(name: str, registry) -> str:
    config = registry.get(name)
    return "/" + config.config_filename if config else "\0"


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
    from apm_cli.integration.write_seam import is_previewing
    from apm_cli.lens.ci_scope import is_ci

    split = _run_split(ctx)
    if user_scope or split is None or split.mode == "legacy":
        return ()
    # Outside git the overlay is off: no personal state and no APM_HOME write (I5).
    if _checkout(ctx.project_root) is None:
        return ()
    from apm_cli.install.service import InstallService

    if is_ci() or InstallService.frozen_disposition(ctx).replay:
        return _stated_override(ctx, split)
    if is_previewing():
        return _preview_personal(ctx, split)
    # A promoted harness's files stay for this install to adopt as the team's (R6).
    from apm_cli.install.overlay_state import promoted_claims

    ctx.promoted_claims = {
        **promoted_claims(ctx.project_root, split.team),
        **personal_claims(ctx.project_root, split.team),
    }
    promote_personal(ctx.project_root, split.team)
    _remember_left_team(ctx.project_root, split.team)
    saved = read_saved_choice(ctx.project_root)
    personal = personal_targets(split, personal_choice(ctx.project_root))
    if saved is not None and ctx.logger:
        hints = new_harness_hints(
            ctx.project_root, saved, split.team, detected_choice(ctx.project_root)
        )
        for hint in hints:
            _record_hint(ctx, hint)
    if not personal.harnesses:
        return ()
    if saved is None and personal.source != SOURCE_FLAG:
        save_choice(ctx.project_root, personal.harnesses)
    harnesses = _withhold_tracked_merges(ctx, personal.harnesses)
    if not harnesses:
        return ()
    _withhold_imported_hooks(ctx, split.team, harnesses)
    personal = PersonalChoice(harnesses, personal.source)
    ctx.personal_targets = personal.harnesses
    ctx.personal_source = personal.source
    return personal.harnesses


def _stated_override(ctx, split: TargetSplit) -> tuple[str, ...]:
    """CI and --frozen detect nothing (T7) and keep the lock the team's (T1): only a
    harness the command names with --target outside the team set deploys, receipted
    like any personal harness (a later run without it retires it), named once (T6)."""
    personal = personal_targets(split, PersonalChoice((), ""))
    if personal.source != SOURCE_FLAG or not personal.harnesses:
        return ()
    from apm_cli.integration.write_seam import is_previewing

    harnesses = personal.harnesses
    if not is_previewing():
        harnesses = _withhold_tracked_merges(ctx, harnesses)
        if harnesses:
            _withhold_imported_hooks(ctx, split.team, harnesses)
    if harnesses and ctx.logger:
        _record_hint(
            ctx,
            f"--target {', '.join(harnesses)} is outside this project's team "
            "targets: deployed for you only; apm.yml and apm.lock.yaml are unchanged.",
        )
    ctx.personal_targets = harnesses
    ctx.personal_source = SOURCE_FLAG if harnesses else ""
    return harnesses


def _preview_personal(ctx, split: TargetSplit) -> tuple[str, ...]:
    """What the install would deploy as personal, read-only: a dry run spawns no
    process and writes nothing (no save, hint, promotion or tracked-file probe)."""
    choice = personal_choice(ctx.project_root, probe_untracked=False)
    if choice.source == NOT_CHECKED_IN_DRY_RUN and ctx.logger:
        _record_hint(ctx, NOT_CHECKED_IN_DRY_RUN)
    personal = personal_targets(split, choice)
    ctx.personal_targets = personal.harnesses
    ctx.personal_source = personal.source if personal.harnesses else ""
    return personal.harnesses


def promote_personal(project_root: Path, names: Iterable[str], *, stash: bool = False) -> list[str]:
    """Hand personal harnesses *names* to the team (R6): retire only their personal state.

    Their files stay where they are for the team's install to adopt: the saved
    choice drops them, their receipt entries go, and so do their exclude
    lines, so the team can stage the promoted files. Returns the harnesses
    promoted (those that were personal). With *stash* (``apm targets add``, which
    promotes before any install runs) their claims are kept for the next install,
    so it still tells an edited file from APM's copy (#6608 F4).
    """
    promoted = set(names)
    saved = read_saved_choice(project_root)
    receipt = load_receipt(project_root)
    held = {name for entry in receipt.values() for name in entry.consumers}
    moved = sorted(promoted & ({*(saved or ())} | held))
    if not moved:
        return []
    if stash:
        from apm_cli.install.overlay_state import personal_claims, stash_promoted

        harness_of = {
            path: sorted(entry.consumers & promoted)[0]
            for path, entry in receipt.items()
            if entry.consumers & promoted
        }
        claims = personal_claims(project_root, moved)
        stash_promoted(
            project_root, {p: c for p, c in claims.items() if p in harness_of}, harness_of
        )
    if saved is not None:
        save_choice(project_root, [name for name in saved if name not in promoted])
    save_receipt(
        project_root,
        {path: entry for path, entry in receipt.items() if not entry.consumers & promoted},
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
                f"exists and APM did not write it, so it is kept. {share_remedy(name)}"
            )
    return True


def keep_edited_promoted(ctx, conflicts) -> list:
    """Keep, and name once, a promoted harness's personal file the developer edited (#6608 F4).

    A harness the team takes over hands its personal files to the team's install to
    adopt; one whose bytes no longer match its receipt is the developer's edit. That
    conflict never refuses the install: the file keeps its bytes, the skill is not
    written over it, and the deploy names the path once. Under ``unmanaged_files:
    deny`` the conflict stands and the install refuses, never writing over the edit.
    """
    promoted = getattr(ctx, "promoted_claims", None) or {}
    policy = getattr(getattr(ctx, "policy_fetch", None), "policy", None)
    denied = policy is not None and policy.unmanaged_files.effective_action == "deny"
    if not promoted or denied:
        return list(conflicts)
    remaining, kept = [], []
    for conflict in conflicts:
        claim = promoted.get(conflict.path)
        current = file_digest(ctx.project_root / conflict.path) if claim else None
        if (
            conflict.untrusted
            or claim is None
            or current is None
            or claim[1] == f"sha256:{current}"
        ):
            remaining.append(conflict)
        elif conflict.path not in kept:
            kept.append(conflict.path)
    # The deploy keeps each one with its own single "Kept ... edited" line.
    ctx.promoted_kept = (*getattr(ctx, "promoted_kept", ()), *kept)
    return remaining


def _team_root_owners(ctx) -> dict[str, str]:
    """Each project folder a current team harness deploys to, and that harness."""
    split = _run_split(ctx)
    owners: dict[str, str] = {}
    for name in sorted(split.team if split is not None else ()):
        for folder in team_read_roots([name]):
            owners.setdefault(folder, name)
    return owners


def _team_owner(path: str, owners: Mapping[str, str]) -> str | None:
    return next((name for root, name in sorted(owners.items()) if _under(path, root)), None)


def _retarget(record, harness: str):
    from dataclasses import replace

    return replace(record, locator=replace(record.locator, target=harness))


def route_personal_records(ctx, records: dict, prior_ledger) -> dict:
    """Move this run's personal-harness records out of the team lock into the receipt.

    A harness that left the team set takes its rows out of apm.lock.yaml: its
    outputs move to the receipt while it is personal (T1). Personal files no
    longer produced for a still-personal harness are retired; edited ones are kept.
    """
    _name_import_withholds(ctx)
    personal = set(getattr(ctx, "personal_targets", ()) or ())
    split = _run_split(ctx)
    team_set = () if split is None else {*split.team, *(split.declared or ())}
    gone = unstated_personal(ctx.project_root, personal, team_set) if split else set()
    if not personal:
        if gone:  # a --target override no longer stated: its files go (#6608 :634)
            _after_commit(ctx, lambda: retire_unstated(ctx, gone))
        return records
    from apm_cli.core.target_detection import canonical_target_token

    team: dict = {}
    produced: dict[str, ReceiptEntry] = {}
    owners = _team_root_owners(ctx)
    team_names = set(owners.values())
    for key, record in records.items():
        target = canonical_target_token(record.locator.target)
        owner = None if target in team_names else _team_owner(record.locator.value, owners)
        if owner is None and target not in personal:
            team[key] = record
            continue
        if owner is not None:
            # P3: a path a current team harness claims (a shared root such as
            # .agents/skills) is the team's, recorded for that team harness.
            claimed = _retarget(record, owner)
            team.setdefault(claimed.locator.key, claimed)
            continue
        digest, stamp, at = stamped_digest(ctx.project_root / record.locator.value)
        if digest is not None:
            produced[record.locator.value] = _with_consumer(
                produced.get(record.locator.value), target, digest, record.active_owner, (stamp, at)
            )
    produced = _with_readers(produced, personal)
    root = ctx.project_root
    local = set(getattr(ctx, "local_deployed_files", ()) or ())
    _note_exclude(ctx, produced)

    reconciled = {record.active_owner for record in records.values()}

    def publish() -> None:
        previous = load_receipt(root)
        alive = committed_live_owners(root)
        # Only outputs of packages this run reconciled, or of removed packages, can be
        # stale: a named install never retires another package's personal files.
        keep = {
            path
            for path, entry in previous.items()
            if not entry.consumers <= personal | gone
            # The project's own .apm/ outputs are reconciled every run (kept via
            # `local` while produced), so a removed local source is retired.
            or (entry.owner not in reconciled | {"."} and (not entry.owner or entry.owner in alive))
        }
        # Local .apm/ outputs of this run are routed next (route_personal_local).
        retired = retire_personal(root, keep | local | set(produced))
        name_kept_personal(ctx, retired.kept_edited)
        current = load_receipt(root)
        current.update(personal_entries(root, produced))
        save_receipt(root, current)

    _after_commit(ctx, publish)
    return team


def _note_exclude(ctx, produced: Mapping[str, ReceiptEntry]) -> None:
    """Tell the transcript once when new personal files join this clone's exclude block."""
    ctx.personal_outputs = frozenset((*(getattr(ctx, "personal_outputs", ()) or ()), *produced))
    new = set(personal_entries(ctx.project_root, produced)) - set(load_receipt(ctx.project_root))
    notice = getattr(ctx.logger, "record_exclude_notice", None) if ctx.logger else None
    if new and notice is not None:
        notice(EXCLUDE_DISPLAY)


def _after_commit(ctx, action) -> None:
    """Queue a personal retire/publish step for :func:`publish_personal`."""
    ctx.personal_publish = [*(getattr(ctx, "personal_publish", None) or ()), action]


def publish_personal(ctx) -> None:
    """Retire and publish personal state only once the install's lockfile commits:
    a failed run leaves the personal files and receipt as they were (#6608 :975).
    Called once the run's lockfile is staged."""
    from apm_cli.deps.lockfile_write_authority import after_lockfile_commit

    for action in getattr(ctx, "personal_publish", None) or ():
        after_lockfile_commit(action)
    ctx.personal_publish = []


def route_personal_local(ctx, files: list, hashes: dict, ledger, prior_ledger):
    """The project's own .apm/ outputs as the team lock sees them (T1).

    A path only personal harnesses received this run goes to the per-clone
    receipt (and the exclude block), never into apm.lock.yaml; a path a team
    harness also writes stays the team's.
    Returns ``(files, hashes, ledger)`` without the personal paths.
    """
    personal = set(getattr(ctx, "personal_targets", ()) or ())
    if not personal or ledger is None:
        return files, hashes, ledger
    from dataclasses import replace

    from apm_cli.core.target_detection import canonical_target_token

    owners: dict[str, set] = {}
    for record in ledger.records.values():
        target = canonical_target_token(record.locator.target)
        owners.setdefault(record.locator.value, set()).add(target)
    team_roots = _team_root_owners(ctx)
    # A path the lock already held stays the team's record (a narrowed team keeps
    # what it locked); only a new personal output leaves the lock (#6608).
    locked = {r.locator.value for r in prior_ledger.records.values()} if prior_ledger else set()
    mine = {
        path
        for path, targets in owners.items()
        if targets <= personal and _team_owner(path, team_roots) is None and path not in locked
    }
    if not mine:
        return files, hashes, ledger
    produced = {
        path: ReceiptEntry(
            sorted(owners[path])[0], digest, ".", tuple(sorted(owners[path])[1:]), *token
        )
        for path in sorted(mine)
        if (stamped := stamped_digest(ctx.project_root / path))[0] is not None
        for digest, token in ((stamped[0], stamped[1:]),)
    }
    # Every personal harness that reads a shared local output is one of its users.
    produced = _with_readers(produced, personal)
    root = ctx.project_root
    _note_exclude(ctx, produced)

    def publish() -> None:
        receipt = load_receipt(root)
        receipt.update(personal_entries(root, produced))
        save_receipt(root, receipt)

    _after_commit(ctx, publish)
    records = {k: r for k, r in ledger.records.items() if r.locator.value not in mine}
    kept = [path for path in files if path not in mine]
    return (
        kept,
        {k: v for k, v in hashes.items() if k not in mine},
        replace(ledger, records=records),
    )


def team_service_decision(ctx, decision, package):
    """The MCP/LSP target decision without harnesses outside the team set.

    A personal harness never gets a server in a shared MCP or LSP file, so a
    tracked one is never edited for one developer; its own per-user MCP scope
    comes with native local files (X5). A decision naming only harnesses
    outside the team falls back to the team set. Read from the manifest, as
    the service run may not carry the targets phase's context.
    """
    root = getattr(ctx, "project_root", None) or Path.cwd()
    # Outside git there is no overlay: the services keep legacy semantics.
    if decision is None or package is None or not in_git_checkout(root):
        return decision
    from apm_cli.core.scope import InstallScope
    from apm_cli.core.target_detection import EffectiveTargetDecision, split_declared_targets
    from apm_cli.models.apm_package import package_target_selection

    value = decision.value
    names = [] if value is None else ([value] if isinstance(value, str) else list(value))
    if "all" in names:
        # Compare expanded harness names, not the sentinel (--target all).
        names = [*(decision.canonical_targets or ()), *(n for n in names if n != "all")]
    split = split_declared_targets(
        package_target_selection(package),
        names or None,
        user_scope=getattr(ctx, "scope", None) is InstallScope.USER,
    )
    outside = {*split.outside, *(getattr(ctx, "personal_targets", ()) or ())}
    if split.mode == "legacy" or not outside & set(names):
        return decision
    kept = [name for name in names if name not in outside]
    if kept:
        return EffectiveTargetDecision(kept, decision.source)
    from apm_cli.core.target_detection import resolve_package_target_decision

    return resolve_package_target_decision(
        root,
        package=package,
        explicit_target=None,
        user_scope=getattr(ctx, "scope", None) is InstallScope.USER,
    )


def policy_decision(ctx, decision):
    """The target decision policy judges: the team's plus this run's personal harnesses."""
    personal = tuple(getattr(ctx, "personal_targets", ()) or ())
    if not personal:
        return decision
    from apm_cli.core.target_detection import EffectiveTargetDecision

    value = decision.value if decision is not None else None
    team = [] if value is None else ([value] if isinstance(value, str) else list(value))
    names = [*team, *(name for name in personal if name not in team)]
    return EffectiveTargetDecision(names, decision.source if decision else "personal")


def is_personal_target(ctx, name: str) -> bool:
    """Whether *name* is a personal (non-team) target of this install run."""
    return name in (getattr(ctx, "personal_targets", ()) or ())
