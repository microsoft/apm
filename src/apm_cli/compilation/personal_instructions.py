"""The one writer of a personal harness's local instruction file (#6672).

When the team does not declare your harness, ``apm compile`` puts the team's
instructions where that harness reads personal, uncommitted, project-local
instructions: the file its catalog entry names
(``TargetProfile.personal_instruction_file``; for 1.0 only Claude Code's
``CLAUDE.local.md``). APM owns only the section between its markers; every
other line is yours. The exact path joins APM's per-clone git exclude block
(install/overlay_state.py) and this clone's overlay state records the section, so removing the harness takes
out only that section. A harness with no such file gets one ``[i]`` line. CI,
a dry run, user scope and a project outside git write nothing.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Iterable, Mapping
from pathlib import Path

from apm_cli.install.overlay_lock_claims import LockUnreadableError, lock_claimed
from apm_cli.install.overlay_state import (
    RetireResult,
    _read_state,
    _write_state,
    contained_file,
    git_run,
    in_git_checkout,
    load_receipt,
    sync_exclude,
)

MARK_START = "<!-- >>> APM-managed team instructions; each compile replaces edits here -->"
MARK_END = "<!-- <<< APM-managed team instructions -->"
DOCS = "https://microsoft.github.io/apm/reference/cli/targets/#personal-instructions"
# The overlay state section this module alone writes; the exclude render reads it.
PERSONAL_INSTRUCTIONS_KEY = "instructions"
_STATE_KEY = PERSONAL_INSTRUCTIONS_KEY
# Claude Code stops reading AGENTS.md once a CLAUDE.local.md exists unless the
# repository tracks a CLAUDE.md (its claude-md-and-agents-md setting aside).
_SILENCES_AGENTS_MD = "CLAUDE.local.md"


def instruction_paths(project_root: Path) -> list[str]:
    """Every personal instruction file this clone's overlay state records."""
    return sorted(_rows(project_root))


def personal_compile_applies(project_root: Path) -> bool:
    """Whether compile has personal harnesses here: a git checkout, outside CI.

    Elsewhere every ``--target`` is a team target, as before the team model.
    """
    from apm_cli.lens.ci_scope import is_ci

    return not is_ci() and in_git_checkout(project_root)


def compile_personal_instructions(
    project_root: Path,
    explicit_target,
    *,
    dry_run: bool,
    info,
    warn,
    redirected: bool = False,
    local_only: bool = False,
    exclude: Iterable[str] = (),
    resolve_links: bool = True,
    with_constitution: bool = True,
    harnesses: tuple[str, ...] | None = None,
    notices=None,
) -> list[str]:
    """Write the team's instructions for each personal harness; returns the paths written.

    *harnesses* are the personal harnesses to write for, less those org policy refuses
    (named by the caller's check, #7468); None takes the project's own.
    *notices* (``UnreadNotices``, shared with the team compile of this run) names each
    dependency with instructions discovery does not read (#7574), on a dry run too.

    *redirected* (``apm compile --root``) writes nothing: the personal file belongs
    to this clone, not to the output folder. *local_only*, *exclude* and
    *resolve_links* (``--no-links``) select and render the instructions as the team
    compile does.
    """
    if not personal_compile_applies(project_root):
        return []
    if dry_run:
        if notices is not None and harnesses and not (redirected or local_only):
            notices.name_all(project_root)
        return []
    from apm_cli.install.overlay_state_file import name_unreadable, unreadable_state

    if (unreadable := unreadable_state(project_root)) is not None:
        name_unreadable(unreadable, warn)  # nothing personal is written until it reads
        return []
    if harnesses is None:  # else the split the compile froze before its scripts (#7520)
        harnesses = _personal_harnesses(project_root, explicit_target)
    personal = tuple(harnesses)
    if not personal:
        return []
    from apm_cli.integration.targets import KNOWN_TARGETS

    if redirected:
        for harness in personal:
            name = KNOWN_TARGETS[harness].personal_instruction_file
            if name is not None:
                info(f"Not writing {name} for your {harness}: --root sends outputs elsewhere")
        return []
    section = _render(
        project_root,
        local_only=local_only,
        exclude=tuple(exclude),
        resolve_links=resolve_links,
        with_constitution=with_constitution,
        warn=warn,
        notices=notices,
    )
    if not section:
        # No instruction left to render: an old section must not stay active.
        _name_kept(
            retire_personal_instructions(project_root, personal),
            "the team has no instructions left for it",
            warn,
        )
        return []

    written: list[str] = []
    for harness in personal:
        name = KNOWN_TARGETS[harness].personal_instruction_file
        if name is None:
            info(
                f"{harness} has no personal instruction file, so the team's instructions "
                f"are not compiled for it. See {DOCS}"
            )
            continue
        reason = _withheld(project_root, name)
        if reason is not None:
            info(f"Not writing {name} for your {harness}: {reason}")
            continue
        if _write(project_root, harness, name, section, warn):
            written.append(name)
            info(f"Wrote the team's instructions for your {harness} to {name} (kept out of git)")
    return written


def retire_personal_instructions(project_root: Path, harnesses: Iterable[str]) -> RetireResult:
    """Take out APM's section for *harnesses*; an edited section is kept and named."""
    rows = _rows(project_root)
    removed, kept = [], []
    mine = sorted(
        name
        for name, row in rows.items()
        if isinstance(row, dict) and row.get("harness") in set(harnesses)
    )
    if not mine:  # nothing to retire writes nothing: no record, no exclude rewrite
        return RetireResult((), ())
    try:
        tracked = _tracked(project_root, mine)
    except _TrackingUnknown:
        return RetireResult((), tuple(mine))  # tracking unknown: keep every file and record
    try:  # an unreadable lock is unknown team ownership, never "no claims"
        claimed = lock_claimed(project_root, mine, strict=True)
    except LockUnreadableError as unknown:
        return RetireResult((), (), tuple(mine), str(unknown), lock=True)
    for name in mine:
        row = rows[name]
        path = project_root / name
        if name in tracked or name in claimed:
            del rows[name]  # the team's file now: never edited by a personal retirement
            continue
        text = _read(path) if contained_file(project_root, name) else None
        if text is None:
            if os.path.lexists(path):
                kept.append(name)  # unreadable: kept, recorded and excluded, never edited
            else:
                del rows[name]
            continue
        parts = _split(text)
        if parts is None or _digest(parts[1]) != row.get("section_sha256"):
            kept.append(name)
            continue
        rest = parts[0] + parts[2]
        if row.get("created") and not rest.strip():
            path.unlink()
            del rows[name]
        else:
            _write_file(project_root, path, rest)
            # Your notes stay, so the file stays out of git; APM owns no section now.
            rows[name] = {"exclude_only": True}
        removed.append(name)
    _store(project_root, rows)
    sync_exclude(project_root, list(load_receipt(project_root)))
    return RetireResult(tuple(removed), tuple(kept))


def promote_personal_instructions(project_root: Path, harnesses: Iterable[str]) -> None:
    """A harness the team now declares compiles its shared file: take out its personal
    section (an unchanged one goes, an edited one is kept and named)."""
    from apm_cli.utils.console import _rich_warning

    _name_kept(
        retire_personal_instructions(project_root, harnesses),
        "that harness is now the team's",
        lambda message: _rich_warning(message, symbol="warning"),
    )


def _name_kept(retired: RetireResult, why: str, warn) -> None:
    """Name each personal file a retirement kept (an edited section, an unreadable
    file, tracking git could not report, or an unreadable apm.lock.yaml)."""
    from apm_cli.core.remediation import kept_note

    for name in retired.kept_edited:
        warn(
            kept_note(
                f"your {name}",
                f"APM could not take its section out safely, and {why}",
                "Remove the section yourself if you no longer want it.",
            )
        )
    for line in retired.unknown_lines():
        warn(line)


def compile_team_split(project_root: Path, explicit_target):
    """This compile's team split, through the one split owner install uses
    (install/team_split.manifest_split): without apm.yml ``targets:`` the team is
    inferred as install infers it, so personal routing and the lockfile agree.
    ``None`` without a manifest."""
    from apm_cli.core.scope import manifest_file
    from apm_cli.install.team_split import manifest_split
    from apm_cli.models.apm_package import APMPackage

    manifest = manifest_file(project_root)
    if not manifest.exists():
        return None
    return manifest_split(project_root, APMPackage.from_apm_yml(manifest), explicit_target)


def policy_withheld_note(harness: str, why: str) -> str:
    """The one line naming the personal instruction file org policy withholds (#7468)."""
    from apm_cli.integration.targets import KNOWN_TARGETS

    name = KNOWN_TARGETS[harness].personal_instruction_file or "its instruction file"
    return f"Not writing {name} for your personal harness {harness}: {why}"


def personal_harnesses(
    project_root: Path, explicit_target, single_agents: bool = False
) -> tuple[str, ...]:
    """The personal harnesses this compile writes an instruction file for (before policy)."""
    return _personal_harnesses(project_root, explicit_target, single_agents)


def _personal_harnesses(
    project_root: Path, explicit_target, single_agents: bool = False
) -> tuple[str, ...]:
    from apm_cli.install.harness_overlay import personal_choice, personal_targets
    from apm_cli.integration.targets import KNOWN_TARGETS

    split = compile_team_split(project_root, explicit_target)
    if split is None or split.mode == "legacy":
        return ()
    harnesses = personal_targets(split, personal_choice(project_root)).harnesses
    if (
        single_agents
        and explicit_target is None
        and split.mode == "inferred"
        and not split.declared
    ):
        return tuple(
            name
            for name in harnesses
            if KNOWN_TARGETS[name].personal_instruction_file != _SILENCES_AGENTS_MD
        )
    return harnesses


def _render(
    project_root: Path,
    *,
    local_only: bool,
    exclude: tuple[str, ...],
    resolve_links: bool,
    with_constitution: bool,
    warn,
    notices,
) -> str:
    """The team's instructions as compile renders them for a root context file: each
    instruction's links resolve from its own file, unless ``--no-links``, and the
    project constitution leads them unless ``--no-constitution``."""
    from apm_cli.compilation.constitution import read_constitution
    from apm_cli.compilation.constitution_block import render_block
    from apm_cli.compilation.link_resolver import instruction_link_inliner
    from apm_cli.compilation.template_builder import build_conditional_sections
    from apm_cli.primitives.discovery import (
        discover_primitives,
        discover_primitives_with_dependencies,
    )

    root, patterns = str(project_root), list(exclude) or None
    if local_only:
        primitives = discover_primitives(root, exclude_patterns=patterns)
    else:
        primitives = discover_primitives_with_dependencies(
            root, exclude_patterns=patterns, notices=notices
        )
    constitution = read_constitution(project_root) if with_constitution else None
    lead = render_block(constitution).rstrip() + "\n\n" if constitution else ""
    if not primitives.instructions:
        return f"# Team instructions\n\n{lead}" if lead else ""
    warnings: list[str] = []
    inline = (
        instruction_link_inliner(project_root, primitives, warnings, project_root)
        if resolve_links
        else None
    )
    body = build_conditional_sections(
        primitives.instructions, source_dir=project_root, resolve_links=inline
    )
    for warning in warnings:
        warn(warning)
    return f"# Team instructions\n\n{lead}{body.strip()}\n"


class _TrackingUnknown(Exception):
    """Git could not report which files it tracks: never read as "nothing tracked"."""


def _tracked(project_root: Path, names: Iterable[str]) -> frozenset[str]:
    """The *names* git tracks; raise :class:`_TrackingUnknown` when git cannot say."""
    from apm_cli.install.checkout_listing import ListingUnknownError, shared_tracked
    from apm_cli.install.overlay_state import git_run, tracked_among

    wanted = sorted(set(names))
    try:  # the compile's one checkout listing, when it shares one (#7446)
        if (shared := shared_tracked(project_root)) is not None:
            return tracked_among(wanted, shared)
    except ListingUnknownError as unknown:
        raise _TrackingUnknown(str(unknown)) from unknown
    done = git_run(project_root, "ls-files", "-z", "--", *wanted)
    if done is None:
        raise _TrackingUnknown("git could not run")
    if done.returncode != 0:
        raise _TrackingUnknown(f"git ls-files exited {done.returncode}")
    listed = {path for path in done.stdout.decode("utf-8").split("\0") if path}
    return frozenset(name for name in wanted if name in listed)


def _unknown_tracking(reason: str) -> str:
    return (
        f"git could not report which files it tracks ({reason}), so a personal harness "
        "leaves existing files alone"
    )


def _withheld(project_root: Path, name: str) -> str | None:
    try:
        tracked = _tracked(project_root, [name, "CLAUDE.md"])
    except _TrackingUnknown as unknown:
        return _unknown_tracking(str(unknown))
    if name in tracked or lock_claimed(project_root, [name]):  # any spelling of a claim
        return "it is the team's file (git tracks it), so it is left as it is"
    if not contained_file(project_root, name) and (project_root / name).exists():
        return "it is not a regular file inside this project"
    if name == _SILENCES_AGENTS_MD and (project_root / "AGENTS.md").is_file():
        if "CLAUDE.md" not in tracked:
            return (
                "Claude Code stops reading AGENTS.md once CLAUDE.local.md exists, and this "
                "repository tracks no CLAUDE.md (Claude setting claude-md-and-agents-md)"
            )
    return None


def stageable_reason(project_root: Path, relative: str) -> str | None:
    """Why git would still stage *relative* after APM's exclude line, or None when
    git ignores it (``git check-ignore``).

    A repository ``.gitignore`` rule that un-ignores the path (``!<name>``) beats
    APM's exclude line, which overlay_state owns; APM never edits the team's
    ``.gitignore``, so the caller does not write the file.
    """
    done = git_run(project_root, "check-ignore", "-q", "--", relative)
    if done is not None and done.returncode == 0:
        return None
    if done is not None and done.returncode == 1:
        return "a .gitignore rule in this repository un-ignores it, so it would not stay out of git"
    return "git could not confirm it is ignored, so it would not stay out of git"


def _write(project_root: Path, harness: str, name: str, section: str, warn) -> bool:
    path = project_root / name
    rows = _rows(project_root)
    seen = _token(path)  # the file as read: publication is refused if it changes
    existing = _read(path)
    from apm_cli.compilation.build_id import stabilize_build_id

    # Only APM's section is stabilized, and hashed as published; your text is yours.
    block = stabilize_build_id(f"{MARK_START}\n{section}{MARK_END}\n")
    if existing is None and os.path.lexists(path):
        from apm_cli.core.remediation import kept_note

        warn(
            kept_note(
                f"your {name}",
                "it is not readable UTF-8 text, so the team's instructions were not written there",
                "Fix or remove it; the next compile writes the team's instructions there.",
            )
        )
        return False
    if existing is None:
        content, created = block, True
    else:
        parts = _split(existing)
        if parts is None:
            from apm_cli.core.remediation import kept_note

            warn(
                kept_note(
                    f"your {name}",
                    "it has no single APM section, so the team's instructions were not "
                    "written there",
                    f"Remove it, or add the lines '{MARK_START}' and '{MARK_END}' where "
                    "APM may write.",
                )
            )
            return False
        content = parts[0] + block + parts[2]
        created = bool((rows.get(name) or {}).get("created"))
    previous = dict(rows)
    rows[name] = {
        "harness": harness,
        "section_sha256": _digest(block),
        "created": created,
    }
    try:  # git excludes the file before it exists, so git add -A never stages it
        _save(project_root, rows)
    except (OSError, UnicodeError, ValueError) as exc:  # ValueError: a linked exclude
        _store(project_root, previous)
        warn(
            f"Not writing {name} for your {harness}: git's exclude file could not be "
            f"updated to keep it out of git ({type(exc).__name__})"
        )
        return False
    stored = _rows(project_root).get(name) or {}
    if stored.get("section_sha256") != rows[name]["section_sha256"]:
        warn(
            f"Not writing {name} for your {harness}: another project's record holds this "
            "path, so APM could not retire what it wrote"
        )
        return False
    stageable = stageable_reason(project_root, name)
    if stageable is not None:
        _save(project_root, previous)
        warn(f"Not writing {name} for your {harness}: {stageable}")
        return False
    if content == existing:
        return True
    try:  # published only over the file as read, checked once the output is staged
        published = _write_file(project_root, path, content, unchanged_since=seen)
    except BaseException:
        _store(project_root, previous)
        raise
    if not published:
        from apm_cli.core.remediation import kept_note

        _save(project_root, previous)
        warn(
            kept_note(
                f"your {name}",
                "it changed while compile ran, so the team's instructions were not written there",
                "Your edit is kept; the next compile writes the team's instructions there.",
            )
        )
    return published


def _split(text: str) -> tuple[str, str, str] | None:
    """``(before, APM block with its markers, after)``, or None unless one block."""
    lines = text.splitlines(keepends=True)
    starts = [i for i, line in enumerate(lines) if line.rstrip("\r\n") == MARK_START]
    ends = [i for i, line in enumerate(lines) if line.rstrip("\r\n") == MARK_END]
    if len(starts) != 1 or len(ends) != 1 or ends[0] < starts[0]:
        return None
    first, last = starts[0], ends[0] + 1
    return "".join(lines[:first]), "".join(lines[first:last]), "".join(lines[last:])


def _read(path: Path) -> str | None:
    from apm_cli.utils.path_security import read_regular_file

    try:
        return read_regular_file(path).decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None


_ANY = object()


def _write_file(project_root: Path, path: Path, content: str, *, unchanged_since=_ANY) -> bool:
    """Write *content* (its APM section already stabilized; the rest is the user's);
    with *unchanged_since*, only over the file whose stat token that is."""
    from apm_cli.compilation.output_writer import CompiledOutputWriter

    declined: list[bool] = []

    def unchanged() -> bool:
        if _token(path) == unchanged_since:
            return True
        declined.append(True)
        return False

    CompiledOutputWriter(project_root).write(
        path,
        content,
        preserve_line_endings=True,
        stabilize=False,
        before_publish=None if unchanged_since is _ANY else unchanged,
    )
    return not declined


def _token(path: Path) -> tuple[int, ...] | None:
    """The stat token of *path* as it is now, or None when nothing is there."""
    from apm_cli.utils.stat_token import stamp_of

    try:
        return stamp_of(os.lstat(path))
    except FileNotFoundError:
        return None


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _all_rows(project_root: Path, state: Mapping | None = None) -> dict:
    """Every project's rows in this worktree, keyed by worktree-relative path."""
    section = (_read_state(project_root) if state is None else state).get(_STATE_KEY)
    files = section.get("files") if isinstance(section, dict) else None
    return dict(files) if isinstance(files, dict) else {}


def _prefix(project_root: Path) -> str:
    return _where(project_root)[0]


def _where(project_root: Path) -> tuple[str, list | None]:
    """``(worktree prefix, folder identity or None)`` of *project_root*, resolved once per
    command: the folder cannot move while one command runs, and each resolve walks the
    path (realpath). cost: one root resolve and one identity stat per command."""
    from apm_cli.core.invocation_memo import invocation_memo
    from apm_cli.install.overlay_state import _offset, _root_identity

    memo = invocation_memo(_WHERE_MEMO)
    key = os.path.abspath(project_root)
    if memo is not None and key in memo:
        return memo[key]
    offset = _offset(project_root)
    try:
        identity = _root_identity(project_root)
    except OSError:
        identity = None
    where = ("" if offset == "." else offset + "/", identity)
    if memo is not None:
        memo[key] = where
    return where


_WHERE_MEMO = "personal-instructions-root"


def _rows(project_root: Path) -> dict:
    """This project's recorded personal instruction files: project path -> its row.

    A row belongs to the project whose identity (folder, git dir) recorded it, the
    same rule as the personal receipt (:func:`overlay_state._root_identity`), so a
    moved project keeps its rows and two projects in one worktree keep their own.
    A row with no identity (recorded before this rule) matches by worktree path.
    """
    return {name: row for name, (_key, row) in _owned_rows(project_root).items()}


def _owned_rows(project_root: Path, state: Mapping | None = None) -> dict:
    """``{project path: (worktree key, row)}`` of the rows this project owns."""
    prefix, identity = _where(project_root)
    owned: dict = {}
    for key, row in _all_rows(project_root, state).items():
        if not isinstance(row, dict):
            continue
        root = row.get("root")
        if root is not None:
            if identity is None or list(root) != identity:
                continue
            owned[key.rsplit("/", 1)[-1]] = (key, row)
        elif key.startswith(prefix) and "/" not in key[len(prefix) :]:
            owned[key[len(prefix) :]] = (key, row)
    return owned


def _rehomed_keys(project_root: Path, state: Mapping | None = None) -> dict[str, str]:
    """``{recorded worktree key: key at this project's current folder}`` for every row
    this project owns: its record follows it by identity, as its receipt rows do."""
    if not _all_rows(project_root, state):
        return {}  # no record: nothing to rehome, and no root resolve (the -g journey)
    prefix = _prefix(project_root)
    return {key: prefix + name for name, (key, _row) in _owned_rows(project_root, state).items()}


def excluded_paths(project_root: Path, state: Mapping | None = None) -> set[str]:
    """Worktree paths of every recorded personal instruction file, for git's exclude
    block: this project's at its current folder, every other project's as recorded."""
    moved = _rehomed_keys(project_root, state)
    return {moved.get(key, key) for key in _all_rows(project_root, state)}


def rehome_record(project_root: Path) -> None:
    """Re-key this project's rows at its current folder after it moved, so a stale
    path never stays recorded. cost: one state read; one write only after a move."""
    if any(old != new for old, new in _rehomed_keys(project_root).items()):
        _store(project_root, _rows(project_root))


def _store(project_root: Path, rows: dict) -> None:
    """Record this project's *rows* at its current path, keeping every other
    project's; a moved project's old keys go, so its old exclude line goes too.
    Another project's row at a path this project moved to takes the path this one
    left only when that project now lives there (two projects swapped folders);
    otherwise both rows stay where they are and the collision is named. A path this
    project leaves, a deleted row's too, goes to the row of the project now living there
    (#6761 review)."""
    from apm_cli.install.overlay_state import _root_identity

    prefix, identity = _where(project_root)
    owned = _owned_rows(project_root)
    mine = {key for key, _row in owned.values()}
    if identity is None:
        identity = _root_identity(project_root)  # unexaminable: raise as before
    merged = {key: row for key, row in _all_rows(project_root).items() if key not in mine}
    written: set[str] = set()
    for name, row in rows.items():
        key, left = prefix + name, owned.get(name, (None,))[0]
        other = merged.get(key)
        if other is not None and (
            left is None or left in merged or not _lives_at(project_root, left, other)
        ):
            # Not verifiably a swap: the other project's row stays, and so does ours.
            _name_unmatched(key, left)
            if left is not None:
                merged.setdefault(left, {**row, "root": identity})
                written.add(left)
            continue
        if other is not None:
            merged[left] = merged.pop(key)  # the project now in the folder this one left
        merged[key] = {**row, "root": identity}
        written.add(key)
    # Every path this project left, a deleted row's too, goes to the project now living
    # there, wherever its row was left, so its personal file stays out of git. The path
    # that row leaves is handed on in turn (a rotation of three or more projects); a row
    # moves only onto the folder it lives in, so each moves at most once.
    vacated = sorted(mine - set(merged))
    while vacated:
        left = vacated.pop(0)
        follows = next(
            (k for k, r in merged.items() if k not in written and _lives_at(project_root, left, r)),
            None,
        )
        if left not in merged and follows is not None:
            merged[left] = merged.pop(follows)
            written.add(left)
            vacated.append(follows)
    # Under "files": overlay state never stores a section that holds no files.
    _write_state(project_root, _STATE_KEY, {"files": merged})


def _lives_at(project_root: Path, key: str, row: dict) -> bool:
    """Whether the project folder holding worktree path *key* is the one *row* names."""
    from apm_cli.install.overlay_state import _root_identity

    worktree = project_root.resolve()
    for _part in Path(_prefix(project_root)).parts:
        worktree = worktree.parent
    folder = worktree / Path(key).parent
    try:
        return folder.is_dir() and _root_identity(folder) == list(row.get("root") or ())
    except OSError:
        return False


def _name_unmatched(key: str, left: str | None) -> None:
    from apm_cli.utils.console import _rich_warning

    where = f"this project's record stays at {left}" if left else "this project's is not recorded"
    _rich_warning(
        f"Another project's personal instruction record for {key} was kept: it is not the "
        f"project in that folder now, so {where}.",
        symbol="warning",
    )


def _save(project_root: Path, rows: dict) -> None:
    """Record *rows* and set git's exclude block; raise OSError when git cannot name
    the exclude file, so nothing is published as "kept out of git" without it."""
    _store(project_root, rows)
    if sync_exclude(project_root, list(load_receipt(project_root))) is None:
        raise OSError("git could not name this checkout's exclude file")
