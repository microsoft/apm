"""What the personal harness overlay withholds, and how each withhold is named.

A personal harness never edits a shared or merged settings file and never
double-runs a team harness's hooks; :mod:`apm_cli.install.harness_overlay`
decides the run, this module records those withholds and names each once
(as a transcript fact when the logger renders facts).
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from pathlib import Path


def share_remedy(name: str, lead: str = "To share {name} with the team") -> str:
    """The one way to give the team a harness: the remedy every withhold names."""
    return f"{lead.format(name=name)}, run: apm targets add {name}"


def name_conflict_withholds(logger, kept: dict, collided: dict) -> None:
    """Name each personal harness withheld for a preflight conflict, once.

    *kept* maps a harness to files APM did not write; *collided* to team-owned
    files its personal copy would replace. Both are warnings: the team install
    still succeeds.
    """
    if not logger:
        return
    for name, paths in sorted(kept.items()):
        logger.warning(
            f"Not deploying your {name}: {', '.join(sorted(set(paths)))} already "
            f"exists and APM did not write it, so it is kept. {share_remedy(name)}"
        )
    for name, paths in sorted(collided.items()):
        logger.warning(
            f"Not deploying your {name}: a team file owns {', '.join(sorted(set(paths)))}, "
            f"so your personal copy was not deployed. {share_remedy(name)}"
        )


def local_remedy(name: str) -> str:
    """The one way to add a harness for yourself (this clone only)."""
    return f"to deploy to it too, run: apm targets add {name} --local"


def merged_config_files(project_root: Path, harness: str) -> list[str]:
    """Project files *harness* merges entries into (its hook settings and MCP config)."""
    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS
    from apm_cli.integration.targets import KNOWN_TARGETS

    files: list[str] = []
    config = _MERGE_HOOK_TARGETS.get(harness)
    target = KNOWN_TARGETS.get(harness)
    if config is not None and target is not None and target.root_dir:
        files.append(f"{target.root_dir}/{config.config_filename}")
    try:
        from apm_cli.factory import ClientFactory

        mcp = Path(
            ClientFactory.create_client(harness, project_root=project_root).get_config_path()
        )
        files.append(mcp.resolve().relative_to(project_root.resolve()).as_posix())
    except Exception:
        pass
    return files


# Harness pairs where one imports the other's hooks (Cursor reads Claude hook
# files: integration/hook_cursor_preflight.py), so a hook in both runs twice.
_HOOK_IMPORT_PAIRS: tuple[frozenset[str], ...] = (frozenset({"cursor", "claude"}),)


def _withhold_imported_hooks(ctx, team: Iterable[str], harnesses: tuple[str, ...]) -> None:
    """Withhold a personal harness's hooks when a team harness imports them (the
    team wins; the team install never fails) or when they live in a merged
    settings file, which APM never edits for one developer (QL P2)."""
    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS

    team_set = set(team)
    for name in harnesses:
        withheld = getattr(ctx, "personal_withheld", {}) or {}
        if name in _MERGE_HOOK_TARGETS and "hooks" not in withheld.get(name, frozenset()):
            ctx.personal_withheld = {**withheld, name: withheld.get(name, frozenset()) | {"hooks"}}
            ctx.personal_hook_clash = {
                **(getattr(ctx, "personal_hook_clash", None) or {}),
                name: "",
            }
        clash = sorted(
            other
            for pair in _HOOK_IMPORT_PAIRS
            if name in pair
            for other in pair - {name}
            if other in team_set
        )
        if not clash:
            continue
        withheld = getattr(ctx, "personal_withheld", {}) or {}
        ctx.personal_withheld = {**withheld, name: withheld.get(name, frozenset()) | {"hooks"}}
        ctx.personal_hook_clash = {
            **(getattr(ctx, "personal_hook_clash", None) or {}),
            name: clash[0],
        }


def name_personal_mcp(ctx, harnesses) -> None:
    """Say once that the run's MCP servers are not configured for its personal harnesses
    (#6608 R9): MCP config is written for the team's targets only, never silently."""
    package = getattr(ctx, "apm_package", None)
    servers = package.get_mcp_dependencies() if package is not None else ()
    if not harnesses or not servers or not getattr(ctx, "logger", None):
        return
    if not getattr(ctx, "install_mcp", True):
        return
    names = ", ".join(harnesses)
    _record_hint(
        ctx,
        f"MCP servers are not configured for {names}: a personal target gets the "
        "package's files, and APM writes MCP config only for the team's targets.",
    )


def _primitive_roots(harnesses) -> set[str]:
    """Every project-relative primitive folder the *harnesses* deploy into."""
    import posixpath

    from apm_cli.integration.targets import KNOWN_TARGETS

    roots: set[str] = set()
    for name in harnesses:
        target = KNOWN_TARGETS.get(getattr(name, "name", name))
        if target is None or not target.root_dir:
            continue
        for mapping in target.primitives.values():
            root = getattr(mapping, "deploy_root", None) or target.root_dir
            if not posixpath.isabs(root) and not root.startswith("~"):
                roots.add(posixpath.join(root, mapping.subdir) if mapping.subdir else root)
    return roots


def personal_writes(ctx, entries, targets=None) -> list[str]:
    """The personal files a package wrote this run, from its deployed *entries* (#6608
    R5): the receipt's own rule (not recorded, or recorded with other bytes), on the
    folders only a personal harness writes, so the tree names what the summary counts.
    *targets* is the package's own plan: a shared root (.agents/skills) is personal for
    a dependency no team harness of that plan reads (C3e, J v2 point 9)."""
    personal = tuple(getattr(ctx, "personal_targets", ()) or ())
    if not personal or not entries:
        return []
    import os

    from apm_cli.core.deployment_personal import tracked_mark
    from apm_cli.install.overlay_state import file_digest, load_receipt
    from apm_cli.integration.write_seam import is_previewing

    if is_previewing():
        return []
    planned = getattr(ctx, "targets", ()) if targets is None else targets
    team = [t for t in planned or () if getattr(t, "name", t) not in personal]
    roots = _primitive_roots(personal) - _primitive_roots(team)
    receipt, root, written = load_receipt(ctx.project_root), ctx.project_root, set()
    gone = getattr(ctx, "personal_missing", None) or frozenset()  # restored: a write
    for entry in {str(e).replace("\\", "/") for e in entries}:
        if not any(entry == r or entry.startswith(f"{r}/") for r in roots):
            continue
        base = root / entry
        files = (
            [base] if base.is_file() else [Path(d) / f for d, _, fs in os.walk(base) for f in fs]
        )
        for path in files:
            rel = path.relative_to(root).as_posix()
            digest = file_digest(path)  # a link or non-regular file is never APM's write
            prior = receipt.get(rel)
            if tracked_mark(rel):  # git tracks it: the team's file, never a personal write
                continue
            if digest is not None and (prior is None or prior.sha256 != digest or rel in gone):
                written.add(rel)
    return sorted(written)


def personal_target(ctx, target) -> bool:
    """Whether *target* is one of this run's personal harnesses: its writes are named on
    the package's personal line only, never counted in a team "integrated" line (R5)."""
    return getattr(target, "name", target) in (getattr(ctx, "personal_targets", ()) or ())


def planned_harness(ctx, owners, personal):
    """``(record, target) -> harness`` whose plan holds the record's output (#6608 C3d).

    A path on a team harness's root (a shared root such as .agents/skills) is that
    team harness's only when the record's package deploys to it; a dependency that
    apm.yml ``targets:`` restricts to personal harnesses stays theirs, whichever
    sharer the write was tagged for. *owners* maps team roots to team harnesses.
    """
    from apm_cli.core.target_detection import canonical_target_token
    from apm_cli.install.harness_overlay import _team_owner, _under, team_read_roots
    from apm_cli.install.package_resolution import effective_dependency_selection

    package = getattr(ctx, "apm_package", None)
    deps = {d.get_unique_key(): d for d in (package.get_all_apm_dependencies() if package else ())}
    team = set(owners.values())

    def harness_of(record, target: str) -> str:
        subset = effective_dependency_selection(deps.get(record.active_owner)).target_subset
        allowed = None if subset is None else {canonical_target_token(n) for n in subset}
        allowed = _package_plan(ctx, record.active_owner, allowed)
        path = record.locator.value
        if target not in team:
            owner = _team_owner(path, owners)
            return owner if owner and (allowed is None or owner in allowed) else target
        if allowed is None or target in allowed:
            return target
        sharers = sorted(allowed & (team | set(personal)))
        return next(
            (n for n in sharers if any(_under(path, r) for r in team_read_roots([n]))), target
        )

    return harness_of


def _package_plan(ctx, key, allowed):
    """*allowed* narrowed by the package's own apm.yml ``targets:`` (#4850, #6608 C3d)."""
    from apm_cli.core.target_detection import canonical_target_token
    from apm_cli.install.target_filter import recorded_targets_exclude

    recorded = (getattr(ctx, "package_targets", None) or {}).get(key)
    if not recorded:
        lock = getattr(ctx, "existing_lockfile", None)
        locked = (getattr(lock, "dependencies", None) or {}).get(key)
        recorded = getattr(locked, "package_targets", None)
    if not recorded:
        return allowed
    names = {canonical_target_token(n) for n in recorded} | {
        canonical_target_token(t.name)
        for t in getattr(ctx, "targets", None) or ()
        if not recorded_targets_exclude(t, recorded)
    }
    return names if allowed is None else allowed & names


def team_paths(ctx, paths, project_root: Path) -> list:
    """*paths* without those on folders only a personal harness writes (R5): the team's
    "Skill integrated -> ..." line never names a personal copy twice."""
    personal = tuple(getattr(ctx, "personal_targets", ()) or ())
    if not personal:
        return list(paths)
    team = [t for t in getattr(ctx, "targets", ()) or () if getattr(t, "name", t) not in personal]
    roots = _primitive_roots(personal) - _primitive_roots(team)

    def own(path) -> bool:
        try:
            rel = Path(path).relative_to(project_root).as_posix()
        except ValueError:
            rel = Path(path).as_posix()
        return any(rel == r or rel.startswith(f"{r}/") for r in roots)

    return [path for path in paths if not own(path)]


def log_package_tail(ctx, deployed, changed, log_integration, targets=None) -> None:
    """Name the personal files this package wrote (as the receipt and the summary count
    them, #6608 R5); say "(files unchanged)" only when it wrote nothing at all."""
    personal = personal_writes(ctx, deployed, targets) if ctx is not None else []
    if personal:
        noun = "file" if len(personal) == 1 else "files"
        log_integration(f"  |-- {len(personal)} personal {noun} -> {', '.join(personal)}")
    elif not changed:
        log_integration("  |-- (files unchanged)")


def linked_exclude(exclude: Path) -> str | None:
    """Why git's exclude file cannot be read or rewritten safely, else ``None`` (#6608
    FN7M0): a linked ``info`` folder or exclude file would let the read and the atomic
    replace reach a file outside the common git dir."""
    from apm_cli.install.overlay_state import EXCLUDE_DISPLAY as shown_file
    from apm_cli.utils.path_security import is_link_stat

    shown_folder = shown_file.rsplit("/", 1)[0]
    for path, shown in ((exclude.parent, shown_folder), (exclude, shown_file)):
        try:
            if is_link_stat(os.lstat(path)):
                return (
                    f"{shown} is a link, and APM never reads or rewrites git's exclude "
                    "file through one; replace it with a real folder or file, then retry"
                )
        except (FileNotFoundError, NotADirectoryError):
            continue
    return None


def exclude_bytes(exclude: Path) -> bytes:
    """git's exclude file, read only when :func:`linked_exclude` finds no link, and only
    as a regular file opened non-blocking: a FIFO there never hangs a run (#6608 C3i)."""
    from apm_cli.utils.path_security import read_regular_file

    if (linked := linked_exclude(exclude)) is not None:
        raise ValueError(linked)
    return read_regular_file(exclude)


def protect_tracked_outputs(ctx, harnesses) -> tuple[str, ...]:
    """A personal harness never writes over a file git tracks where it deploys (#6608
    F-E): every primitive folder of each harness, --force or not. The collision check
    keeps each such file and names it once. The exclude block is established before
    any personal write: when it cannot be (a linked exclude file or folder, FN7M0, or
    a failed write, FPpIu) every personal destination is withheld, named once, and the
    harnesses stay personal, so the team targets run as usual.
    cost: one git rev-parse pair, one exclude read and one staged probe per personal run;
    none when policy withheld every personal harness (#6880): nothing personal is prepared."""
    from apm_cli.core.deployment_personal import protect_tracked_personal
    from apm_cli.install.overlay_state import TrackingUnknownError, tracked_under

    if not harnesses:
        return ()
    roots = _primitive_roots(harnesses)
    if (refused := establish_exclude(ctx.project_root)) is not None:
        if getattr(ctx, "logger", None):
            ctx.logger.warning(f"Not writing your personal files: {refused}.")
        ctx.personal_exclude_refused = refused
        try:  # git itself may be what cannot answer: an existing file is named by why
            protect_tracked_personal(tracked_under(ctx.project_root, roots), harnesses)
        except TrackingUnknownError as unknown:
            protect_tracked_personal((), harnesses, unknown=str(unknown))
        protect_tracked_personal((), harnesses, refused=refused)
        ctx.personal_missing = frozenset()
        return tuple(harnesses)
    try:
        protect_tracked_personal(tracked_under(ctx.project_root, roots), harnesses)
    except TrackingUnknownError as unknown:  # fail closed: keep every existing file
        protect_tracked_personal((), harnesses, unknown=str(unknown))
    from apm_cli.install.overlay_pull_risk import missing_personal

    ctx.personal_missing = missing_personal(ctx.project_root)
    return tuple(harnesses)


def withhold_unreadable_state(ctx, harnesses: tuple[str, ...] = ()) -> bool:
    """Whether this clone's overlay record cannot be read (#6608): then it is named once
    and kept byte for byte, and every personal write is withheld as an exclude block
    APM cannot establish withholds them (FN7M0), so the team targets run as usual.
    *harnesses* (a stated --target outside the team) stay personal, every write refused."""
    from apm_cli.core.deployment_personal import protect_tracked_personal
    from apm_cli.install.overlay_state_file import (
        name_unreadable,
        unreadable_line,
        unreadable_state,
    )

    if (error := unreadable_state(ctx.project_root)) is None:
        return False
    if (logger := getattr(ctx, "logger", None)) is not None:  # a silent preview holds, never shows
        name_unreadable(error, logger.warning, shown=getattr(logger, "discards", False) is not True)
    else:
        name_unreadable(error)
    ctx.personal_exclude_refused = unreadable_line(error)
    protect_tracked_personal((), harnesses, refused=ctx.personal_exclude_refused)
    ctx.personal_missing = frozenset()
    return True


def establish_exclude(root: Path, *, remember: bool = True) -> str | None:
    """Prove this clone's exclude block can be written before any personal write (#6608
    FPpIu) and hand it to :func:`cover_personal`, which adds each personal file's exact
    line before its bytes are written. A missing file is only probed for (a refused run
    writes nothing, Law C): the first cover creates it; an existing one is never
    replaced (FSN0B). Why it cannot be established, else ``None``."""
    from apm_cli.install.overlay_state import (
        EXCLUDE_DISPLAY,
        exclude_target,
        recognized_checkout,
    )

    located = exclude_target(root)
    if located is None:
        if recognized_checkout(root):  # git could not locate it: withheld
            return (
                f"git could not locate {EXCLUDE_DISPLAY} in this checkout, so git could "
                "stage them; make git runnable here (on PATH, the checkout readable), then retry"
            )
        return None  # outside git there is nothing to exclude
    exclude = located[0]
    try:  # an unsearchable info folder is a refusal too, never an aborted run (C3i)
        if (linked := linked_exclude(exclude)) is not None:
            return linked
        try:
            text = exclude_bytes(exclude).decode("utf-8", errors="surrogateescape")
        except FileNotFoundError:  # created by the first cover, after the policy gate (Law C)
            text = ""
            _probe_writable(next(p for p in exclude.parents if p.is_dir()))
        else:  # unchanged bytes are never replaced (FSN0B): probe the folder instead
            _probe_writable(exclude.parent)
    except (OSError, ValueError) as error:
        return exclude_failure(error)
    if remember:
        _remember_cover(Path(root), located, text)
    return None


def exclude_failure(error: Exception) -> str:
    from apm_cli.install.overlay_state import EXCLUDE_DISPLAY

    reason = getattr(error, "strerror", None) or str(error)
    return (
        f"APM could not update {EXCLUDE_DISPLAY} ({reason}), so git could stage "
        "them; make it writable, then retry"
    )


_COVER = "personal-exclude-cover"


def _remember_cover(root: Path, located, text: str) -> None:
    """The block :func:`cover_personal` grows: the receipt and the lines it holds now
    (a killed run's over-exclusion stays until the publish settles it). Every line the
    block holds stays while the cover grows, another project's too: after a folder swap
    the receipt still names its old folder until the publish re-homes it (#6841 review),
    so the rows that publish will re-home are covered at their new folder too (#6858).
    After a checkout move the block the receipt was saved under is replaced by this
    one, so its lines (an interrupted run's covered file too) are kept as well (#6858)."""
    import re

    from apm_cli.core.invocation_memo import invocation_memo
    from apm_cli.install.overlay_exclude import block_patterns, exclude_pattern
    from apm_cli.install.overlay_rehome import rehomed_paths
    from apm_cli.install.overlay_state import _moved_worktrees, _root_identity, load_receipt

    memo = invocation_memo(_COVER)
    if memo is None:
        return
    try:
        offset = root.resolve().relative_to(located[1]).as_posix()
    except ValueError:
        return
    prefix = "" if offset == "." else offset + "/"
    lines = (re.sub(r"\\(.)", r"\1", p[1:]) for p in block_patterns(text, located[1]))
    paths = {*load_receipt(root), *(p[len(prefix) :] for p in lines if p.startswith(prefix))}
    moved = _moved_worktrees(root, _root_identity(root), located[1])
    kept = {
        *block_patterns(text, located[1]),
        *(pattern for old in moved for pattern in block_patterns(text, old)),
        *map(exclude_pattern, rehomed_paths(root)),
    }
    # Lines the block lacks yet (a re-home, a moved block, or this project's own files at
    # the folder it now sits in after a swap): the first cover writes them.
    own = {exclude_pattern(prefix + path) for path in paths}
    pending = not kept | own <= block_patterns(text, located[1])
    state = {"located": located, "paths": paths, "kept": sorted(kept), "pending": pending}
    memo[os.fspath(root)] = memo[os.fspath(root.resolve())] = state


def cover_personal(root: Path, keys: Iterable[str]) -> str | None:
    """Add *keys* (exact files relative to *root*) to this run's exclude block before
    they are written (#6608 FPpIu): a run killed before its post-commit publish leaves
    only over-exclusion, which that publish settles to the receipted lines. Never a
    folder line: it would outrank a ``.gitignore`` negation (C3d). Returns why the block
    cannot take them, else ``None``. cost: one exclude read and write per batch (a
    skill folder, or one other file) holding a path the block lacks, or once while lines
    the cover keeps are not yet in the block (#6858 review); none otherwise."""
    from apm_cli.core.invocation_memo import invocation_memo
    from apm_cli.install.overlay_state import sync_exclude

    memo = invocation_memo(_COVER) or {}
    state = memo.get(os.fspath(root)) or memo.get(os.fspath(root.resolve()))
    if state is None:
        return None
    if not (new := set(keys) - state["paths"]) and not state.get("pending"):
        return None
    state["paths"] |= new
    # A file already on disk is not this command's to cover: a refusal puts it back as it
    # was and the undo drops its line (Law C, Law A: a team file never stays excluded).
    state.setdefault("present", set()).update(k for k in new if os.path.lexists(root / k))
    try:
        if "undone" not in state:  # a failed command drops only its own lines (S-H2-3)
            from apm_cli.install.overlay_exclude import arm_cover_undo

            state["undone"] = arm_cover_undo(root, state)
        sync_exclude(root, state["paths"], state["located"], keep=state.get("kept", ()))
    except (OSError, ValueError) as error:
        return exclude_failure(error)
    state["pending"] = False
    return None


def personal_writes_withheld(ctx) -> bool:
    """Whether this command withheld every personal write: its exclude block was refused
    up front, or by a later personal write (one predicate for publish and team cleanup)."""
    from apm_cli.core.deployment_personal import exclude_refused

    return bool(getattr(ctx, "personal_exclude_refused", None) or exclude_refused())


def _probe_writable(folder: Path) -> None:
    """Raise ``OSError`` unless the publish's staged write can land in *folder*. The
    probe is created exclusively under a random name (never a user file) and is always
    removed, so a run that stops after it leaves no state behind (Law C)."""
    import tempfile

    from apm_cli.utils.atomic_io import STAGING_PREFIX

    handle, staged = tempfile.mkstemp(prefix=STAGING_PREFIX, dir=folder)
    try:
        os.close(handle)
    finally:
        os.unlink(staged)


def publish_established(ctx) -> None:
    """Publish this run's personal state once its lockfile commits, unless its exclude
    block was never established: then no personal file was written and the receipt,
    saved choice and exclude file stay as they were (#6608 FN7M0, FPpIu)."""
    if personal_writes_withheld(ctx):
        ctx.personal_publish = []
        return
    from apm_cli.compilation.personal_instructions import rehome_record
    from apm_cli.install.harness_overlay import _after_commit, publish_personal

    # A moved project's personal instruction record follows it once this run commits.
    _after_commit(ctx, lambda: rehome_record(ctx.project_root))
    if served := tuple(getattr(ctx, "personal_targets", None) or ()):
        _after_commit(ctx, lambda: note_served(ctx.project_root, served))
        from apm_cli.install.overlay_revisions import note_committed_revisions

        def note_revisions() -> None:  # only the packages this run deployed (#6616)
            deployed = frozenset(getattr(ctx, "package_deployed_files", None) or {})
            note_committed_revisions(ctx.project_root, deployed=deployed, personal=served)

        _after_commit(ctx, note_revisions)
    if getattr(ctx, "overlay_state_seen", False) and not getattr(ctx, "personal_routed", False):
        from apm_cli.install.overlay_retire import retire_dead

        ctx.overlay_state_seen = False  # once per run: post_deps_local may publish twice
        _after_commit(ctx, lambda: retire_dead(ctx))
    publish_personal(ctx)


def finish_settled_run(ctx) -> None:
    """After this run's LAST personal publish: a settled run (#7007) is finished once
    every personal action queued before it ran, so its marker clear is queued last,
    through the same frozen-aware path (a frozen verdict, else the lockfile commit)."""
    from apm_cli.install.deploy_replay_state import clear_settled_commit, settled_commit_pending

    if not settled_commit_pending(ctx.apm_dir) or personal_writes_withheld(ctx):
        return
    from apm_cli.install.harness_overlay import _after_commit, publish_personal

    apm_dir = ctx.apm_dir
    _after_commit(ctx, lambda: clear_settled_commit(apm_dir))
    publish_personal(ctx)


_SERVED = "served"  # overlay state: the personal harnesses the last committed run deployed


def note_served(project_root: Path, harnesses: Iterable[str]) -> None:
    """Record the personal harnesses a committed run deployed, files or none, so a replay
    never reads a saved harness the package gives nothing as not yet deployed (#6616)."""
    from apm_cli.install.overlay_state_file import _write_state

    _write_state(project_root, _SERVED, sorted(set(harnesses)))


def _noted_served(project_root: Path, state: dict | None = None) -> set[str]:
    from apm_cli.install.overlay_state_file import _read_state

    noted = (_read_state(project_root) if state is None else state).get(_SERVED)
    return {name for name in noted if isinstance(name, str)} if isinstance(noted, list) else set()


def _record_withheld(ctx, name: str, path: str, kind: str) -> None:
    """Hand a withheld merge to the install transcript as a fact (its renderer
    words it); a logger without that API prints the one [!] line itself."""
    record = getattr(ctx.logger, "record_withheld", None)
    if record is not None:
        package = getattr(ctx, "apm_package", None)
        servers = package.get_mcp_dependencies() if package is not None else ()
        record(name, path, kind, len(servers))
        return
    noun = "hooks" if kind == "hooks" else "MCP servers"
    ctx.logger.warning(
        f"Not writing your {name} {noun}: git tracks {path}, and APM never "
        f"writes your entries into a shared file. {share_remedy(name)}"
    )


def _record_hint(ctx, text: str) -> None:  # the transcript keeps it through compaction
    getattr(ctx.logger, "record_hint", ctx.logger.info)(text)


def withheld_kinds(ctx, harness: str) -> frozenset[str]:
    """The primitive kinds withheld from personal *harness* this run."""
    return (getattr(ctx, "personal_withheld", None) or {}).get(harness, frozenset())


def note_withheld_hooks(ctx, harness: str, package: str, count: int) -> None:
    """Count, once per package, the hooks personal *harness* does not receive."""
    seen = getattr(ctx, "personal_withheld_seen", None) or set()
    if (harness, package) in seen:
        return
    ctx.personal_withheld_seen = seen | {(harness, package)}
    counts = getattr(ctx, "personal_withheld_hooks", None) or {}
    ctx.personal_withheld_hooks = {**counts, harness: counts.get(harness, 0) + count}


def _name_import_withholds(ctx) -> None:
    """Name each withheld imported hook once, only when the run integrated hooks."""
    clashes = getattr(ctx, "personal_hook_clash", None) or {}
    counts = getattr(ctx, "personal_withheld_hooks", None) or {}
    ctx.personal_hook_clash = {}
    if not clashes or not ctx.logger:
        return
    record = getattr(ctx.logger, "record_withheld", None)
    for name, team in sorted(clashes.items()):
        count = counts.get(name, 0)
        if count <= 0:
            continue
        files = merged_config_files(ctx.project_root, team or name)
        path = files[0] if files else (team or name)
        if record is not None:
            record(name, path, "hooks-import" if team else "hooks-merged", count)
            continue
        if not team:
            ctx.logger.warning(
                f"Not writing your {name} hooks: {path} is a shared settings file APM never "
                f"edits for one developer. {share_remedy(name)}"
            )
            continue
        ctx.logger.warning(
            f"Not writing your {name} hooks: the team's {team} hooks ({path}) also run "
            f"in {name}, so they would run twice. {share_remedy(name)}"
        )


def unserved_personal(project_root: Path, manifest, state: dict | None = None) -> list[str]:
    """Saved personal harnesses this clone's receipt holds no file for (#6608).

    A harness the developer saved since the last full install (``apm targets
    add NAME --local``) has no personal file yet, so a replay must not stand in
    for the run that deploys it. A team harness, or any harness when no team
    set exists (legacy mode), is never personal.
    """
    from apm_cli.install.harness_overlay import read_saved_choice

    saved = read_saved_choice(project_root)
    if not saved:
        return []
    from apm_cli.install.overlay_state import load_receipt
    from apm_cli.install.team_split import manifest_split

    split = manifest_split(project_root, manifest)
    if split.mode == "legacy":
        return []
    team = {*split.team, *(split.declared or ())}
    # A shared destination serves every harness that reads it (#6608 FERkR).
    served = {name for entry in load_receipt(project_root).values() for name in entry.consumers}
    served |= _noted_served(project_root, state)  # deployed by a committed run, even w/o file
    return [name for name in saved if name not in team and name not in served]


def unstated_personal(project_root: Path, personal: Iterable[str], team: Iterable[str]) -> set[str]:
    """Receipted harnesses this run does not deploy, the clone never saved and the
    team does not own: a --target override (#6608 :634), retired once not stated."""
    from apm_cli.install.harness_overlay import read_saved_choice
    from apm_cli.install.overlay_state import TrackingUnknownError, load_receipt, tracked_paths

    stated = {*personal, *(read_saved_choice(project_root) or ()), *team}
    pending = {
        path: entry
        for path, entry in load_receipt(project_root).items()
        if not entry.consumers <= stated
    }
    if not pending:
        return set()
    try:
        # A file force-added to git is the team's now: its claim only vetoes cleanup
        # and is no personal work to retire (8eXZ, J29), so replay is never refused.
        adopted = tracked_paths(project_root, pending)
    except TrackingUnknownError:
        adopted = frozenset()  # git cannot say: the full run decides
    names = {
        name for path, entry in pending.items() if path not in adopted for name in entry.consumers
    }
    return names - stated


def retire_unstated(ctx, gone: set[str]) -> None:
    """Retire the personal files only *gone* harnesses use; edited ones are kept and named."""
    from apm_cli.install.overlay_state import load_receipt, retire_personal

    root = ctx.project_root
    keep = {path for path, entry in load_receipt(root).items() if not entry.consumers <= gone}
    local = set(getattr(ctx, "local_deployed_files", ()) or ())
    retired = retire_personal(root, keep | local)
    note_personal_changes(ctx, {}, {}, retired.deleted)
    if retired.deleted and getattr(ctx, "logger", None):
        _record_hint(
            ctx,
            f"Removed {len(retired.deleted)} personal file(s) of {', '.join(sorted(gone))}: "
            "no --target names it now and it is not saved for this clone.",
        )
    from apm_cli.install.overlay_retire import name_kept_personal

    name_kept_personal(ctx, retired)


def receipt_claims(project_root: Path) -> set[str]:
    """The physical paths this clone's per-clone receipt claims (S4): a replay's orphan
    check never calls a personal harness file an orphan."""
    from apm_cli.install.overlay_state import load_receipt

    return {(project_root / rel).resolve().as_posix() for rel in load_receipt(project_root)}


def policy_replay_refusal(project_root: Path, manifest, policy) -> str | None:
    """:func:`personal_replay_refusal` for the diff-apply replay, judging *policy*."""
    constrains = policy_constrains_targets(policy)
    return personal_replay_refusal(project_root, manifest, policy_constrains=constrains)


def policy_constrains_targets(policy) -> bool:
    """Whether an org policy restricts compilation targets (enforce or allow), read
    through the policy target owner, so ``allow: [all]`` is no restriction."""
    from apm_cli.core.target_detection import (
        canonical_policy_target_name,
        canonical_policy_target_names,
    )

    target = getattr(getattr(policy, "compilation", None), "target", None)
    if target is None:
        return False
    allow = canonical_policy_target_names(target.allow)
    return bool(canonical_policy_target_name(target.enforce) or allow is not None)


def home_harness_roots() -> list[str]:
    """The home root of every harness detection reads (#6608 C3d): a verdict record
    keys their kind, so a harness installed after it misses the record and the full
    run detects it; the hit itself then never imports the detection owners."""
    from apm_cli.install.harness_overlay import _harness_home_dir, _known_harnesses
    from apm_cli.integration.targets import PathTraversalError, resolve_user_root

    roots = set()
    for name in _known_harnesses():
        if _harness_home_dir(name) is None:
            continue
        try:
            roots.add(str(resolve_user_root(name)))
        except PathTraversalError:
            continue
    return sorted(roots)


def personal_replay_refusal(
    project_root: Path, manifest, *, policy_constrains: bool, probe_home: bool = True
) -> str | None:
    """Why a replay cannot stand in for this run's personal deploy, else ``None``
    (#6608 FK1rW, FK1tR): the one check before both replay branches. *manifest* may be
    ``None``: it is read only once something personal exists.

    cost: the cached ``.git`` walk; three state-file reads; one lstat per personal receipt
    row (its aged stat token proves the bytes; a hash only while it is unaged); one exclude
    read when a receipt exists, judged on the state already read (t4b (B): three reads saved);
    with no saved choice, the config read, one stat per known
    harness home and, when a harness folder no lock or receipt records is present, one
    batched git ls-files; nothing more.
    """
    from apm_cli.install.overlay_state_file import unreadable_state

    if unreadable_state(project_root) is not None:
        return "personal harness record unreadable"  # the full run names it once
    if _team_notice_due(project_root, manifest):
        return "team notice pending"  # the full run prints the clone's one team line
    return _readable_replay_refusal(
        project_root, manifest, policy_constrains=policy_constrains, probe_home=probe_home
    )


def _team_notice_due(project_root: Path, manifest) -> bool:
    """An inferred run whose clone has not printed its team-set line yet (#6616): one
    full run per clone, once; a claimed notice costs one state-file read. CI never
    claims it (a fresh clone each run), so a notice CI cannot show never blocks a
    replay there (S111)."""
    from apm_cli.core.team_inputs import team_notice_pending
    from apm_cli.integration.write_seam import is_previewing
    from apm_cli.lens.ci_scope import is_ci

    if is_previewing() or is_ci() or not team_notice_pending(project_root):
        return False
    if manifest is None:
        from apm_cli.core.scope import manifest_file
        from apm_cli.models.apm_package import APMPackage

        manifest = APMPackage.from_apm_yml(manifest_file(project_root))
    from apm_cli.install.team_split import manifest_split

    return manifest_split(project_root, manifest).mode == "inferred"


def _readable_replay_refusal(
    project_root: Path, manifest, *, policy_constrains: bool, probe_home: bool
) -> str | None:
    from apm_cli.install.overlay_choice import read_saved_choice
    from apm_cli.install.overlay_state_file import _read_state

    state = _read_state(project_root)
    saved = read_saved_choice(project_root)
    if not isinstance(state.get("receipt"), dict) and saved is None and not probe_home:
        # Nothing personal recorded and no harness probe: no receipt row, no saved
        # choice, no harness found, so the replay stands. The overlay owners (and the
        # policy schema they import) load only past this point (#7116).
        return None
    return _recorded_replay_refusal(
        project_root,
        manifest,
        state,
        saved,
        policy_constrains=policy_constrains,
        probe_home=probe_home,
    )


def _recorded_replay_refusal(
    project_root: Path, manifest, state: dict, saved, *, policy_constrains: bool, probe_home: bool
) -> str | None:
    """:func:`_readable_replay_refusal` once something personal is recorded or probed."""
    from apm_cli.install.harness_overlay import personal_choice
    from apm_cli.install.overlay_pull_risk import _receipt_refusal, retirement_owed, warned_pending
    from apm_cli.install.overlay_state import in_git_checkout, load_receipt

    receipt = load_receipt(project_root, state=state)  # outside git: none, no saved choice
    # A verdict record keys the home roots, the config and the harness folders; outside
    # git the full run selects no personal harness either (legacy semantics).
    probe = probe_home and saved is None and in_git_checkout(project_root)
    found = personal_choice(project_root).harnesses if probe else ()  # config, home, untracked
    if not (receipt or saved or found):
        return None
    if manifest is None:
        from apm_cli.core.scope import manifest_file
        from apm_cli.models.apm_package import APMPackage

        manifest = APMPackage.from_apm_yml(manifest_file(project_root))
    gone = unstated_receipt(project_root, manifest)
    if gone and saved is None:  # the harnesses the full run would choose are stated (#6616)
        gone -= set(found if probe else personal_choice(project_root).harnesses)
    changed = unserved_personal(project_root, manifest, state) or gone
    if why := (  # a set change, else a denied cleanup's retry (#6913)
        "personal harness set changed"
        if changed
        else retirement_owed(project_root, manifest, receipt)
    ):
        return why
    from apm_cli.install.team_split import manifest_split

    split = manifest_split(project_root, manifest)
    if split.mode == "legacy":
        return None
    team = {*split.team, *(split.declared or ())}
    served = {name for entry in receipt.values() for name in entry.consumers}
    if unexplained := set(found) - team - served:
        served |= _noted_served(project_root, state)  # served by a committed run, even w/o file
        if unexplained - served:
            return "personal harness detected"
    if not (served or set(saved or ()) - team):
        return None
    if policy_constrains:
        return "policy judges a personal harness"
    if warned_pending(project_root, receipt, state):
        return "personal edit warned"  # the full run names it replaced or clears it
    return _receipt_refusal(project_root, receipt, state)


def unstated_receipt(project_root: Path, manifest) -> set[str]:
    """For a replay (no --target): receipted harnesses a full run would retire."""
    from apm_cli.install.team_split import manifest_split

    split = manifest_split(project_root, manifest)
    if split.mode == "legacy":
        return set()
    return unstated_personal(project_root, (), {*split.team, *(split.declared or ())})


def name_native_withheld(ctx) -> None:
    """Name once each native plugin a personal harness does not receive (QL P2).

    A native plugin is turned on in its harness's shared settings file, which a
    personal harness never edits, so the package reaches only the team's
    harnesses; saying so keeps the omission from passing as a deploy.
    """
    personal = set(getattr(ctx, "personal_targets", ()) or ())
    plugins = getattr(ctx, "claude_native_plugins", None) or {}
    if not personal or not plugins or not getattr(ctx, "logger", None):
        return
    for key, plugin in sorted(plugins.items()):
        name = getattr(plugin, "name", None) or key
        for harness in sorted(personal & set(getattr(plugin, "harnesses", ()) or ())):
            _record_hint(
                ctx,
                f"Not deploying {name} to your {harness}: it is a native plugin, "
                f"turned on in {harness}'s shared settings file, which APM never edits "
                f"for one developer. Add {harness} to targets: in apm.yml to deploy it "
                f"for the team.",
            )


def name_stated_override(ctx, harnesses) -> None:
    """Name once a harness --target deploys outside the team set (T6): for this
    developer only, the flag never written to apm.yml or apm.lock.yaml (#6608 :634,
    QL F3). The clause is about the flag: a package argument still adds the package
    to both files (QL F-D)."""
    if harnesses and getattr(ctx, "logger", None):
        flag = f"--target {', '.join(harnesses)}"
        _record_hint(
            ctx,
            f"{flag} is outside this project's team targets: deployed for you only; "
            f"{flag} is not written to apm.yml or apm.lock.yaml.",
        )


def note_personal_changes(ctx, previous, current, deleted) -> None:
    """Count the personal files this run wrote (new or changed receipt bytes) or
    retired, so the install summary never calls such a run unchanged (QL F2)."""
    gone = getattr(ctx, "personal_missing", None) or frozenset()  # restored (C3d 2(b))
    written = sum(
        1
        for path, entry in current.items()
        if path not in previous or previous[path].sha256 != entry.sha256 or path in gone
    )
    record = getattr(getattr(ctx, "logger", None), "record_personal_changes", None)
    if record is not None and written + len(deleted):
        record(written + len(deleted))
    added = set(current) - set(previous)  # named by name_stageable_personal, once published
    ctx.personal_added = {*(getattr(ctx, "personal_added", ()) or ()), *added}


def name_stageable_personal(ctx) -> None:
    """Once this run's personal files are published, name each one git would still
    stage (#6608 C3d): a ``.gitignore`` negation outranks the exclude block, so such a
    path is never called ignored. One batched check-ignore; none without personal targets."""
    if not getattr(ctx, "personal_targets", ()) or not getattr(ctx, "logger", None):
        return
    from apm_cli.deps.lockfile_write_authority import after_lockfile_commit
    from apm_cli.install.frozen_withdrawal import after_frozen_verdict

    def check() -> None:
        from apm_cli.install.overlay_ignore import (
            ignore_rules,
            published_negations,
            stageable_rule,
        )
        from apm_cli.install.overlay_state import (
            contained_file,
            load_receipt,
            name_shared_exclusion,
        )

        root = ctx.project_root
        personal = sorted(path for path in load_receipt(root) if contained_file(root, path))
        rules = published_negations(root, personal)  # one probe per run (#6608 C3d)
        if rules is not None:
            exposed = [p for p in personal if rules.get(p)]
        else:
            rules = ignore_rules(root, personal)
            exposed = [p for p in personal if rules is not None and stageable_rule(rules.get(p))]
        for path in exposed:
            source, line, pattern = (rules or {}).get(path) or ("", "", "")
            why = (
                f"{source}:{line}:{pattern} re-includes it"
                if pattern
                else "no ignore rule matches it or git tracks it"
            )
            ctx.logger.warning(f"{path} is not kept out of git: {why}, so git can stage it.")
        added = set(getattr(ctx, "personal_added", ()) or ()) - set(exposed)
        name_shared_exclusion(ctx, sorted(added))

    if not after_frozen_verdict(check):
        after_lockfile_commit(check)


def kept_render(ctx, conflict) -> str:
    """Record what this run renders at a promoted harness's kept edit, and return its
    path: the lock records the package as it is now, never the receipt's older render,
    so a teammate's --frozen replays it (#6608 8eW4)."""
    if conflict.planned is not None:
        from apm_cli.utils.content_hash import canonical_digest

        try:
            digest = canonical_digest(conflict.planned())  # the ledger's own digest
            ctx.promoted_render[conflict.path] = f"sha256:{digest}"
        except OSError:
            pass  # the receipt's digest stays; a teammate's --frozen names the mismatch
    return conflict.path


def unteamed_local(ctx, files: list, hashes: dict, ledger, prior_ledger, *, split=None):
    """The project's own .apm/ outputs under a declared-empty team (#6608 FRj1u).

    ``targets: []`` declares no team harness (req-mf-030): with no personal overlay to
    route them (a source archive outside git), a NEW root-local output deploys as
    declared but never enters apm.lock.yaml; a record the lock already held stays.
    Returns ``(files, hashes, ledger)``.
    """
    if getattr(ctx, "personal_targets", ()) or ledger is None:
        return files, hashes, ledger
    if split is None:  # *split* is the run's target split, read from the manifest here
        from apm_cli.install.harness_overlay import _run_split

        split = _run_split(ctx)
    if split is None or split.mode != "declared" or split.declared != ():
        return files, hashes, ledger
    locked = {r.locator.value for r in prior_ledger.records.values()} if prior_ledger else set()
    new = {r.locator.value for r in ledger.records.values()} - locked
    if not new:
        return files, hashes, ledger
    from dataclasses import replace

    records = {k: r for k, r in ledger.records.items() if r.locator.value not in new}
    return (
        [path for path in files if path not in new],
        {k: v for k, v in hashes.items() if k not in new},
        replace(ledger, records=records),
    )
