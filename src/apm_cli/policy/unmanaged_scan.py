"""Which files the ``unmanaged_files`` policy governs.

The walk over ``unmanaged_files.directories`` (or each target's registry
``governance_dirs``): the scan cap, the symlink guard, and the harness-owned local
files skipped by default (#5472). ``policy_checks._check_unmanaged_files``
judges the files this module yields against the lockfile.
"""

from __future__ import annotations

import os
import posixpath
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from types import MappingProxyType

# Per-user files a harness writes for itself inside a governance directory.
# Skipped by default at their exact, case-sensitive path; a policy that names
# one in ``unmanaged_files.directories`` governs it again.
HARNESS_LOCAL_FILES: Mapping[str, str] = MappingProxyType(
    {".claude/settings.local.json": "Claude Code's per-user local settings"}
)

MAX_UNMANAGED_SCAN_FILES = 10_000


@dataclass
class GovernedScan:
    """The governed files of one scan, as ``(posix rel path, path)`` pairs."""

    files: list[tuple[str, Path]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    refused: list[str] = field(default_factory=list)
    # refusal line -> the resolved path of the root it refuses (#7100): two layers
    # may word one refused root differently.
    refused_roots: dict[str, str] = field(default_factory=dict)
    # The governed entries walked (project-relative), and the harness local
    # files skipped by default, for judging projected writes the same way.
    roots: list[str] = field(default_factory=list)
    exempt: set[str] = field(default_factory=set)
    capped: bool = False


def _symlink_escapes_workspace(path: Path, project_root: Path) -> bool:
    """Return True if *path* is a symlink resolving outside *project_root*.

    Guards the traversal so a symlink pointing out of the workspace is never
    followed (no traversal bomb); broken or looping links also count as
    escaping and are skipped.
    """
    try:
        resolved = path.resolve()
        resolved.relative_to(project_root.resolve())
        return False
    except (OSError, RuntimeError, ValueError):
        return True


def _lexical_posix(path: str) -> str:
    """Normalize a POSIX *path* lexically: no symlink resolution, no case folding."""
    return posixpath.normpath(path)


def _walked_label(project_root: Path, file_path: Path) -> str:
    """Return the workspace-relative label of a walked file.

    The lexical form is used only when it names the same file: a ``..`` after
    a symlinked directory leads elsewhere, so the as-walked form is kept and
    can never pose as an exempt path (fail closed). Only a path holding ``.``
    or ``..`` pays for the realpath comparison.
    """
    if not file_path.is_relative_to(project_root):
        # Under a client root outside the project (#6734): the same lexical form and
        # parent-realpath guard as an in-project label, on the absolute path.
        walked = file_path.as_posix()
        lexical = _lexical_posix(walked)
        if lexical != walked and os.path.realpath(file_path.parent) == os.path.realpath(
            posixpath.dirname(lexical)
        ):
            return lexical
        return walked
    walked = file_path.relative_to(project_root).as_posix()
    lexical = _lexical_posix(walked)
    if lexical == walked:
        return walked
    lexical_parent = project_root / posixpath.dirname(lexical)
    if os.path.realpath(file_path.parent) == os.path.realpath(lexical_parent):
        return lexical
    return walked


def client_roots() -> tuple[Path, ...]:
    """The real paths of every env-configured client root (``CODEX_HOME`` and kin).

    ``unmanaged_files`` judges a file under one of them by its absolute path, even
    outside the scope root (#3703 slice 3, amendment 0.1.98).
    """
    from apm_cli.integration.targets import USER_ROOT_VARIABLES, configured_user_root
    from apm_cli.utils.path_security import PathTraversalError

    roots = []
    for name in USER_ROOT_VARIABLES:
        try:
            configured = configured_user_root(name)
        except PathTraversalError:
            continue
        if configured is not None:
            roots.append(Path(os.path.realpath(configured)))
    return tuple(roots)


def _client_root_of(target: str) -> Path | None:
    """The configured client root holding the real path *target*, if any."""
    for root in client_roots():
        if not _outside(_relpath(target, root)):
            return root
    return None


def _boundary(project_root: Path, entry: str) -> Path:
    """The root a walk of *entry* never leaves: its client root when absolute, else the project."""
    if os.path.isabs(entry):
        return _client_root_of(os.path.realpath(entry)) or project_root
    return project_root


class EntryOutsideProject(ValueError):
    """An ``unmanaged_files.directories`` entry that names a path outside the project."""


def _relpath(target: Path | str, base: Path | str) -> str:
    """``os.path.relpath`` that names another Windows drive as outside (``..``)."""
    try:
        return os.path.relpath(target, base)
    except ValueError:
        return os.pardir


def _outside(rel: str) -> bool:
    return rel == os.pardir or rel.startswith(os.pardir + os.sep)


def _workspace_entry(project_root: Path, entry: str) -> str:
    """*entry* as a project-relative POSIX path; refuse one outside the project.

    A relative entry is kept as written (the walk labels what it finds). An
    absolute entry inside the project becomes project-relative. The resolved
    path is authoritative: an entry that resolves outside the project, through
    ``..``, an absolute path or a link, is refused. Only when links cannot be
    resolved does the lexical path decide.
    """
    raw = entry.replace("\\", "/")
    target = Path(raw) if os.path.isabs(raw) else project_root / raw
    try:
        real = _relpath(os.path.realpath(target), os.path.realpath(project_root))
    except OSError:
        real = _relpath(os.path.normpath(target), os.path.normpath(project_root))
    if _outside(real) and os.path.isabs(raw) and _client_root_of(os.path.realpath(target)):
        return PurePosixPath(raw).as_posix()  # judged by its absolute path
    if _outside(real):
        raise EntryOutsideProject(
            f"unmanaged_files.directories entry '{entry}' is outside the project; "
            "use a path relative to the project root"
        )
    if not os.path.isabs(raw):
        return raw
    # Keep the entry's own components (a ``..`` after a link included), so the
    # walk's realpath-guarded label decides what it names, never normpath.
    for base in (project_root, Path(os.path.realpath(project_root))):
        try:
            return PurePosixPath(raw).relative_to(PurePosixPath(base.as_posix())).as_posix()
        except ValueError:
            continue
    return Path(real).as_posix()


def _projection_roots(project_root: Path, entry: str) -> set[str]:
    """The labels a projected write must sit under to be in *entry*'s walked subtree.

    The walk's realpath-guarded label of the entry, plus its in-project real
    path when that differs: the entry or a parent folder is a link (an install
    writes through ``.claude/commands`` -> ``tools/cmds`` to ``tools/cmds/x.md``,
    #5507), or the label keeps a ``..`` the filesystem does not honour
    (``.claude/link/..`` walks ``.claude/commands``, never ``.claude``). Only the
    link target itself is added, never its siblings; a target outside the
    project, or the project root, adds nothing.
    """
    label = _walked_label(project_root, project_root / entry)
    if os.path.isabs(entry):
        # Projected client-root writes carry canonical labels; a linked root also
        # governs its real path, within a configured client root only (#6734).
        real = Path(os.path.realpath(entry))
        if any(real == root or root in real.parents for root in client_roots()):
            return {label, real.as_posix()}
        return {label}
    try:
        real = _relpath(os.path.realpath(project_root / entry), os.path.realpath(project_root))
    except OSError:
        return {label}
    if _outside(real) or real == os.curdir:
        return {label}
    return {label, Path(real).as_posix()}


def _real_label(project_root: Path, file_path: Path) -> str:
    """The project-relative path of *file_path* with its parent's links resolved."""
    parent = os.path.relpath(os.path.realpath(file_path.parent), os.path.realpath(project_root))
    return posixpath.join(Path(parent).as_posix(), file_path.name).removeprefix("./")


def _candidate_files(project_root: Path, dirs: Sequence[str]) -> Iterator[Path]:
    """Yield every non-directory file under each governance entry.

    A directory entry is walked; an entry naming any other existing path (a
    file, a FIFO or other special file, a link) yields that path.
    """
    for gov_dir in dirs:
        entry_path = project_root / gov_dir
        boundary = _boundary(project_root, gov_dir)
        # An entry that resolves out of its root (the project, or its client root) is
        # never walked.
        if _symlink_escapes_workspace(entry_path, boundary):
            continue
        if os.path.lexists(entry_path) and not entry_path.is_dir():
            if not (entry_path.is_symlink() and _symlink_escapes_workspace(entry_path, boundary)):
                yield entry_path
            continue
        if not entry_path.is_dir():
            continue
        # os.walk(followlinks=False) never recurses INTO a directory symlink, so
        # a symlinked dir resolving outside the workspace is never traversed
        # (the house pattern from security/gate.py). File symlinks still appear
        # in the listing and are guarded individually below.
        for dirpath, _subdirs, filenames in os.walk(entry_path, followlinks=False):
            for fname in filenames:
                file_path = Path(dirpath) / fname
                # File-symlink guard: never follow a link out of the workspace.
                if file_path.is_symlink() and _symlink_escapes_workspace(file_path, boundary):
                    continue
                if file_path.is_dir():  # a FIFO or other special file is counted
                    continue
                yield file_path


def scan_governed_files(project_root: Path, directories: Sequence[str] | None) -> GovernedScan:
    """Collect the files the unmanaged-files check judges, once each.

    Stops with ``capped`` set past ``MAX_UNMANAGED_SCAN_FILES`` files. A
    harness local file the policy does not name is skipped with one note.
    An entry outside the project, or a default governance dir linked out of
    it, is refused (``refused``, naming only the entry) and never walked; the
    other entries are still scanned.
    """
    scan = GovernedScan()
    entries: list[str] = []
    for entry in directories or ():
        try:
            entries.append(_workspace_entry(project_root, entry))
        except EntryOutsideProject as exc:
            scan.refused.append(str(exc))
            scan.refused_roots[str(exc)] = root_identity(project_root, entry)
    if not directories:
        from apm_cli.integration.targets import default_governance_dirs

        for gov_dir in default_governance_dirs():
            if _symlink_escapes_workspace(project_root / gov_dir, project_root):
                line = (
                    f"governance directory '{gov_dir}' links outside the project; "
                    "replace the link with a directory inside the project"
                )
                scan.refused.append(line)
                scan.refused_roots[line] = root_identity(project_root, gov_dir)
            else:
                entries.append(gov_dir)
    named = {_walked_label(project_root, project_root / entry) for entry in entries}
    scan.roots = sorted(
        {root for entry in entries for root in _projection_roots(project_root, entry)}
    )
    scan.exempt = {rel for rel in HARNESS_LOCAL_FILES if rel not in named}
    seen: set[str] = set()
    scanned = 0
    for file_path in _candidate_files(project_root, entries):
        rel = _walked_label(project_root, file_path)
        # A label the walk kept unnormalized also claims its real path, so one
        # file reached under two labels is judged once.
        real = _real_label(project_root, file_path) if rel != _lexical_posix(rel) else rel
        # normcase: one key per entry on a case-insensitive (Windows) volume.
        keys = {os.path.normcase(rel), os.path.normcase(real)}
        if not keys.isdisjoint(seen):
            continue
        seen.update(keys)
        scanned += 1
        if scanned > MAX_UNMANAGED_SCAN_FILES:
            scan.capped = True
            break
        owner = HARNESS_LOCAL_FILES.get(rel)
        if owner is not None and rel not in named:
            scan.notes.append(
                f"Skipped {rel}: {owner} (excluded by default; "
                "name it in unmanaged_files.directories to govern it)"
            )
            continue
        scan.files.append((rel, file_path))
    return scan


def absolute_claims(
    project_root: Path, deployed: set[str], dir_prefixes: tuple[str, ...], files
) -> set[str]:
    """The absolute labels (files under a client root outside the scope root, #3703
    slice 3) that a lock entry claims, judged by the same absolute path."""
    wanted = [rel for rel, _ in files if Path(rel).is_absolute()]
    if not wanted:
        return set()
    import posixpath

    def absolute(entry: str) -> str:
        return posixpath.normpath((project_root / entry).as_posix())

    claimed = {absolute(entry) for entry in deployed}
    prefixes = tuple(absolute(prefix) + "/" for prefix in dir_prefixes)
    return {rel for rel in wanted if rel in claimed or rel.startswith(prefixes)}


_SEVERITY = {"warn": 1, "deny": 2}


@dataclass
class FloorFindings:
    """What the ancestor floors surface beyond the effective layer (#7084)."""

    files: dict[str, str] = field(default_factory=dict)  # path -> strictest floor action
    refused: list[tuple[str, str]] = field(default_factory=list)  # (refusal line, action)
    refused_roots: dict[str, str] = field(default_factory=dict)  # refusal line -> root
    # path or refusal line -> the source of the floor that sets its action (#7091)
    origins: dict[str, str | None] = field(default_factory=dict)


def floor_flags(
    project_root: Path,
    policy,
    scan: GovernedScan,
    claimed: Callable[[str, Path], bool],
    flagged: set[str],
    projected: Callable[[Sequence[str], Sequence[str], set[str]], Iterable[str]] | None = None,
) -> FloorFindings:
    """Files, planned writes and refusals an ancestor layer still flags (#7084).

    Tighten-only: a child policy's ``exclude`` or ``directories`` never suppress a
    parent's check. Each floor (an ancestor's own effective rule, recorded by the
    inheritance merge) flags a file or a planned write under its roots that none
    of its excludes match, and keeps the refusals of its own scan. Entries the
    effective layer already reports are skipped; each kept one carries the
    strictest floor action. cost: one extra scan per distinct floor directory
    set, only for a chained policy; none for a single-layer policy.
    """
    from .matcher import first_matching_pattern

    found = FloorFindings()
    floor_refusals: dict[str, str] = {}  # refusal line -> strictest floor action
    reported = set(scan.refused)  # the effective layer already reports these
    scans = {tuple(policy.directories or ()): scan}
    for floor in policy.floors:
        action = floor.effective_action
        if action not in _SEVERITY:
            continue
        key = tuple(floor.directories or ())
        if key not in scans:
            scans[key] = scan_governed_files(project_root, floor.directories)
        layer = scans[key]
        exclude = floor.exclude or ()
        candidates = [
            rel
            for rel, file_path in layer.files
            if rel not in flagged
            and not claimed(rel, file_path)
            and first_matching_pattern(rel, exclude) is None
        ]
        if projected is not None:
            candidates += projected(layer.roots, exclude, flagged)
        for rel in candidates:
            if _SEVERITY[action] > _SEVERITY.get(found.files.get(rel, ""), 0):
                found.files[rel] = action
                found.origins[rel] = floor.origin
        for line in layer.refused:
            if line in reported:
                continue
            if line in layer.refused_roots:
                found.refused_roots[line] = layer.refused_roots[line]
            if _SEVERITY[action] > _SEVERITY.get(floor_refusals.get(line, ""), 0):
                floor_refusals[line] = action  # strictest across floors, as for files
                found.origins[line] = floor.origin
    found.refused = list(floor_refusals.items())
    return found


def root_identity(project_root: Path, entry: str) -> str:
    """The resolved path a governance entry names, for comparing roots across layers."""
    raw = entry.replace("\\", "/")
    target = Path(raw) if os.path.isabs(raw) else project_root / raw
    try:
        return os.path.realpath(target)
    except OSError:
        return os.path.normpath(target)


def refuses_outside_scope(project_root: Path, scan: GovernedScan, floors: FloorFindings) -> bool:
    """Whether a floor refuses a root the effective scan neither walks nor refuses (#7100).

    Only such a root shows the child narrowed its directories; the same root worded
    differently by another layer does not. An unknown root counts as outside.
    """
    governed = {root_identity(project_root, root) for root in scan.roots}
    governed |= set(scan.refused_roots.values())

    def _inside(root: str) -> bool:
        return any(root == g or root.startswith(g.rstrip(os.sep) + os.sep) for g in governed)

    return any(
        not floors.refused_roots.get(line) or not _inside(floors.refused_roots[line])
        for line, _action in floors.refused
    )
