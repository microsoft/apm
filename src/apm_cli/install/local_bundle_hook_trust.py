"""Re-check local-bundle hooks (and canvas) against current executable trust (#4027).

A local bundle's hooks were admitted by one exact content-bound approval key,
recorded with their ownership marker (see
:func:`~apm_cli.integration.hook_ownership.local_bundle_hook_source_marker`):
in the merged-config sidecar for merged targets, and in the same sidecar
name at the target root for per-file targets such as Copilot. Every install,
update, prune and ``apm audit --ci`` asks this module whether that key is
still granted under the current project, user and org layers. Hooks whose
key is no longer granted, or that record no key, are not admitted: install
retires them (merged entries through the hook integrator's local-bundle
retirement owner; per-file hook files are removed with their lock rows), and
audit reports them first.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Callable, Collection, Iterator
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from apm_cli.core.remediation import BUNDLE_HOOKS_RETIRED, kept_note
from apm_cli.install.hook_script_refs import hook_commands, runs_script, script_refs
from apm_cli.install.local_bundle_hook_configs import (
    bundle_config_path,
    claims_of,
    config_key,
    set_aside_edited_scripts,
    set_aside_running_entries,
    settle_edited_configs,
)
from apm_cli.install.local_bundle_hook_cwd import commands_without_cwd, runs_through_cwd
from apm_cli.install.local_bundle_hook_entries import (
    add_record_only_bundles,
    configs_still_running,
)
from apm_cli.install.local_bundle_hook_scope import (  # re-exported: the scope seam (R-LOC)
    BundleHookTargetsUnresolved as BundleHookTargetsUnresolved,
)
from apm_cli.install.local_bundle_hook_scope import (
    bundle_hook_cleanup_targets as bundle_hook_cleanup_targets,
)
from apm_cli.install.local_bundle_hook_scope import (
    bundle_hook_recheck_targets as bundle_hook_recheck_targets,
)
from apm_cli.install.local_bundle_hook_scope import (
    scope_bundle_hook_inputs as scope_bundle_hook_inputs,
)
from apm_cli.install.local_bundle_hook_states import (
    BundleHookStates,
    _BundleHookState,
    _markers,
    _merged_hook_documents,
    _MergedHookState,
    _modified_slugs,
    _per_file_targets,
    _recorded_slugs,
    _sidecar_identities,
    read_bundle_hook_states,
)

REASON_UNRECORDED = "no approval record"
REASON_NOT_GRANTED = "approval no longer granted"


@dataclass(frozen=True)
class UnadmittedBundleHooks:
    """One deployed local bundle whose hooks the current trust does not admit."""

    slug: str
    reason: str
    hook_files: tuple[str, ...] = ()


def _record_value(path: Path, project_root: Path) -> str:
    """Return the lockfile value for *path*: project-relative, else absolute."""
    if path.is_relative_to(project_root):
        return path.relative_to(project_root).as_posix()
    return path.as_posix()


def _collect_per_file(
    project_root: Path,
    states: BundleHookStates,
    bundle_paths: Collection[str] | Callable[[], Collection[str]],
    found: dict[str, _BundleHookState],
) -> None:
    for per_file in states.per_file:
        target_root = Path(project_root) / per_file.target.root_dir
        recorded: set[str] = set()
        # Read once by read_bundle_hook_states (#5211); None names the sidecar (#5144).
        unreadable = per_file.label if per_file.records is None else None
        for slug, (key, files) in (per_file.records or {}).items():
            state = found.setdefault(slug, _BundleHookState())
            state.keys.add(key)
            state.hook_files.update(files)
            recorded.update(files)
        # A lock-recorded bundle hook file with no approval record (none yet, or gone) is unapproved.
        hooks_dir = target_root / "hooks"
        if not hooks_dir.is_dir() or not any(hooks_dir.glob("*.json")):
            continue
        if callable(bundle_paths):
            bundle_paths = bundle_paths()
        known = {config_key(project_root, value) for value in recorded}  # one key per file
        for value in bundle_paths:
            path = Path(value) if Path(value).is_absolute() else Path(project_root) / value
            if path.suffix != ".json" or path.parent != hooks_dir:
                continue
            if config_key(project_root, value) in known:
                continue
            slug = path.stem.removesuffix("-hooks")
            state = found.setdefault(slug, _BundleHookState())
            state.keys.add(None)
            state.hook_files.add(value)
            if unreadable is not None:
                state.unreadable.add(unreadable)


def deployed_bundle_hook_keys(
    project_root: Path,
    targets: Any,
    bundle_paths: Collection[str] | Callable[[], Collection[str]] = (),
    states: BundleHookStates | None = None,
) -> dict[str, _BundleHookState]:
    """Return each deployed local bundle slug with its recorded keys and hook files.

    *bundle_paths* are the lockfile's local-bundle deployed paths; they name
    per-file hook files whose approval record is missing. *states*, when the
    caller already read them, are used instead of reading every config again.
    """
    from apm_cli.integration.hook_ownership import (
        parse_local_bundle_hook_source,
        reinject_apm_source_from_sidecar,
    )

    states = states or read_bundle_hook_states(project_root, targets)
    found: dict[str, _BundleHookState] = {}
    recorded: set[str] = set()
    for data, sidecar, container in _merged_hook_documents(project_root, targets, states.merged):
        if data is None:
            continue
        hooks = data.get(container)
        if not isinstance(hooks, dict):
            continue
        if sidecar:
            recorded.update(_markers(sidecar))
            reinject_apm_source_from_sidecar(hooks, sidecar)
        for entries in hooks.values():
            for entry in entries if isinstance(entries, list) else ():
                parsed = (
                    parse_local_bundle_hook_source(entry.get("_apm_source"))
                    if isinstance(entry, dict)
                    else None
                )
                if parsed is not None:
                    found.setdefault(parsed[0], _BundleHookState()).keys.add(parsed[1])
    add_record_only_bundles(found, recorded)
    _collect_per_file(project_root, states, bundle_paths, found)
    return found


def unadmitted_bundle_hooks(
    project_root: Path,
    targets: Any,
    allow_executables: Callable[[], dict[str, dict[str, bool]]],
    bundle_paths: Collection[str] | Callable[[], Collection[str]] = (),
    states: BundleHookStates | None = None,
) -> list[UnadmittedBundleHooks]:
    """Return deployed local-bundle hooks the current trust does not admit.

    *allow_executables* returns the effective deny-wins map, and is asked
    only when a local bundle has deployed hooks. A gate-off map from the trust
    owner admits every hook, as installs do; a missing map admits none.
    """
    deployed = deployed_bundle_hook_keys(project_root, targets, bundle_paths, states)
    if not deployed:
        return []
    allow_map = allow_executables()
    from apm_cli.security.executables import (
        EXEC_TYPE_HOOKS,
        exec_map_authorizes_all,
        package_type_approved,
    )

    if exec_map_authorizes_all(allow_map):
        return []

    result: list[UnadmittedBundleHooks] = []
    for slug, state in sorted(deployed.items()):
        keys = state.keys
        files = tuple(sorted(state.hook_files))
        if state.unreadable:
            result.append(UnadmittedBundleHooks(slug, state.unreadable_reason(), files))
        elif None in keys:
            result.append(UnadmittedBundleHooks(slug, REASON_UNRECORDED, files))
        elif not all(package_type_approved(allow_map, (key,), EXEC_TYPE_HOOKS) for key in keys):
            result.append(UnadmittedBundleHooks(slug, REASON_NOT_GRANTED, files))
    return result


def _scripted_slugs(state: _MergedHookState, lock_paths: Collection[str], project_root: Path):
    """Bundles the lock records hook scripts for under *state*'s target."""
    from apm_cli.integration.hook_command_paths import hook_scripts_parent

    base = Path(hook_scripts_parent(state.target.name, state.target.root_dir)).as_posix() + "/"
    slugs: set[str] = set()
    for value in lock_paths:
        rest = _relative_value(value, project_root)
        if rest.startswith(base) and "/" in rest[len(base) :]:
            slugs.add(rest[len(base) :].split("/", 1)[0])
    return slugs


def bundle_hook_ownership(
    project_root: Path,
    targets: Any,
    bundle_paths: Collection[str] = (),
    states: BundleHookStates | None = None,
) -> list[str]:
    """Every bundle hook ownership problem, reading each config and sidecar once (#5078).

    A problem is a bundle entry edited or removed outside APM, an unreadable
    ownership record (or config, while the lock records bundle hooks there),
    or bundle hook scripts the lock records for a target whose ownership
    record names no entry for that bundle (a missing or stripped sidecar).
    Each would otherwise leave the bundle's entries silently unattributed.
    """
    states = states or read_bundle_hook_states(project_root, targets)
    # A per-file record that cannot be read (#5144) is named, never read as "no record".
    problems = [
        f"{state.label}: the bundle hook ownership record cannot be read, "
        "so bundle hooks there cannot be attributed"
        for state in states.per_file
        if state.records is None
    ]
    for state in states.merged:
        scripted = _scripted_slugs(state, bundle_paths, project_root)
        if state.sidecar_unreadable or (
            state.config_unreadable and (scripted or _recorded_slugs(state))
        ):
            named = f" (unreadable: {state.sidecar_label})" if state.sidecar_unreadable else ""
            problems.append(
                f"{state.label}: the hook config or its ownership record cannot be read"
                f"{named}, so bundle hooks there cannot be attributed"
            )
            continue
        problems += [
            f"{slug}: a deployed hook entry was changed outside APM"
            for slug in sorted(_modified_slugs(state))
        ]
        problems += [
            f"{slug}: {state.label} has no ownership record for the bundle's deployed hooks"
            for slug in sorted(scripted - _recorded_slugs(state))
        ]
    return problems


def contained_bundle_path(project_root: Path, value: str, prefixes: Collection[str]) -> Path | None:
    """Return the in-project path a bundle record or lock row names, or ``None``.

    Records and lock rows are committed files, so a value is acted on only
    when it names a path under one of *prefixes* (project-relative roots such
    as ``.github/hooks/``) with no ``.``/``..`` segment and no linked
    component, and resolves inside *project_root*.
    """
    from pathlib import PureWindowsPath

    from apm_cli.utils.path_security import (
        PathTraversalError,
        ensure_path_within,
        has_symlink_component,
    )

    root = Path(project_root)
    rel = _relative_value(value, root).replace("\\", "/")
    parts = rel.split("/")
    if (
        not prefixes
        or Path(rel).is_absolute()
        or PureWindowsPath(rel).is_absolute()
        or any(part in ("", ".", "..") for part in parts)
        or not rel.startswith(tuple(prefixes))
    ):
        return None
    path = root / rel
    if has_symlink_component(root, path):
        return None
    try:
        ensure_path_within(path, root)
    except PathTraversalError:
        return None
    return path


def _target_base(project_root: Path, target: Any) -> Path:
    root_dir = Path(target.root_dir)
    return root_dir.parent if root_dir.is_absolute() else Path(project_root)


def bundle_hook_cleanup_blockers(project_root: Path, targets: Any) -> list[str]:
    """Return the hook configs a bundle hook removal could not safely read or rewrite.

    A linked path (a symlinked target root or config) or an unreadable config
    cannot prove what a bundle registered, so its removal is refused before
    any change instead of reported as done (#3700).
    """
    from apm_cli.integration.hook_integrator import _APM_HOOKS_SIDECAR, _MERGE_HOOK_TARGETS
    from apm_cli.integration.hook_ownership import per_file_bundle_hook_keys, read_hook_object
    from apm_cli.utils.path_security import has_symlink_component

    blockers: list[str] = []
    for target in targets or ():
        if not (callable(getattr(target, "supports", None)) and target.supports("hooks")):
            continue
        root = Path(project_root) / target.root_dir
        config = _MERGE_HOOK_TARGETS.get(target.name)
        paths = [root / _APM_HOOKS_SIDECAR]
        if config is not None:
            paths.insert(0, root / config.config_filename)
        base = _target_base(Path(project_root), target)
        for path in paths:
            if not (path.is_symlink() or path.exists()):
                continue
            label = _record_value(path, Path(project_root))
            if has_symlink_component(base, path):
                blockers.append(f"{label} (linked path)")
                continue
            try:
                read_hook_object(path, regular_only=path.name == _APM_HOOKS_SIDECAR)
                if config is None:
                    # A per-file sidecar's bundle records are read again on removal.
                    per_file_bundle_hook_keys(path)
            except (OSError, ValueError, TypeError):
                blockers.append(f"{label} (unreadable)")
    return blockers


def _hooks_dir_prefix(root_dir: str, *parts: str) -> str:
    """Return ``<root_dir>/hooks/<parts>/`` normalized as lock rows are (a ``.`` root drops out)."""
    return Path(root_dir, "hooks", *parts).as_posix() + "/"


def _hooks_prefixes(targets: Any) -> tuple[str, ...]:
    return tuple(
        _hooks_dir_prefix(target.root_dir)
        for target in targets or ()
        if callable(getattr(target, "supports", None)) and target.supports("hooks")
    )


_retired_sidecars: ContextVar[list[str] | None] = ContextVar("retired_sidecars", default=None)


@contextlib.contextmanager
def collect_retired_sidecars() -> Iterator[list[str]]:
    """Collect changes from both the scope trust check and the bundle deploy."""
    paths: list[str] = []
    token = _retired_sidecars.set(paths)
    try:
        yield paths
    finally:
        _retired_sidecars.reset(token)


def _retire_per_file(
    project_root: Path, targets: Any, item: UnadmittedBundleHooks, retain: Collection[str] = ()
) -> tuple[set[str], set[str]]:
    """Remove one bundle's per-file hook files; return ``(kept, unwritten_sidecars)``.

    A file that cannot be removed (a symlink, an unsafe path) keeps its approval record, so it
    stays owned and visible instead of orphaned. A sidecar that cannot be rewritten keeps its
    record and is reported, so the deleted files' lock rows are still reconciled.
    """
    from apm_cli.integration import write_seam
    from apm_cli.integration.hook_integrator import _APM_HOOKS_SIDECAR
    from apm_cli.integration.hook_ownership import (
        per_file_bundle_hook_keys,
        write_per_file_bundle_record,
    )

    kept: set[str] = set()
    for value in item.hook_files:
        # The edit check resolved the row the same way (#7229 absolute rows included).
        hook_file = bundle_config_path(project_root, value, targets)
        if hook_file is not None and hook_file.is_file():
            # A failed removal leaves the file on disk; it is retained below.
            with contextlib.suppress(OSError):
                write_seam.unlink(hook_file)  # journaled like the deploy (#5130)
        literal = Path(value) if Path(value).is_absolute() else Path(project_root) / value
        if literal.is_symlink() or literal.exists():
            kept.add(value)
    unwritten: set[str] = set()
    for target in _per_file_targets(targets):
        sidecar = Path(project_root) / target.root_dir / _APM_HOOKS_SIDECAR
        if not sidecar.is_file():
            continue
        try:
            records = per_file_bundle_hook_keys(sidecar)
            if item.slug not in records:
                continue
            key, files = records[item.slug]
            changed = write_per_file_bundle_record(
                sidecar, item.slug, key, [v for v in files if v in kept or v in retain]
            )
            if changed and (paths := _retired_sidecars.get()) is not None:
                paths.append(f"{target.root_dir}/{_APM_HOOKS_SIDECAR}")
        except (OSError, ValueError, TypeError):
            unwritten.add(_record_value(sidecar, Path(project_root)))
    return kept, unwritten


def _unreadable_per_file_sidecars(project_root: Path, targets: Any) -> list[str]:
    """Per-file sidecars whose bundle records cannot be read, named for the user."""
    from apm_cli.integration.hook_integrator import _APM_HOOKS_SIDECAR
    from apm_cli.integration.hook_ownership import per_file_bundle_hook_keys
    from apm_cli.utils.diagnostics import printable_ascii_text

    unreadable = []
    for target in _per_file_targets(targets):
        sidecar = Path(project_root) / target.root_dir / _APM_HOOKS_SIDECAR
        if not sidecar.is_file():
            continue
        try:
            per_file_bundle_hook_keys(sidecar)
        except (OSError, ValueError, TypeError):
            label = printable_ascii_text(_record_value(sidecar, Path(project_root)))
            unreadable.append(f"{label} (unreadable)")
    return unreadable


def _drop_lock_rows(lock_dir: Path, paths: Collection[str]) -> None:
    """Drop retired local-bundle hook files from the scope's lockfile."""
    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path

    lock_path = get_lockfile_path(lock_dir)
    lockfile = LockFile.read(lock_path)
    if lockfile is None or not set(paths) & set(lockfile.local_deployed_files):
        return
    remaining = [path for path in lockfile.local_deployed_files if path not in paths]
    hashes = {
        path: digest
        for path, digest in lockfile.local_deployed_file_hashes.items()
        if path not in paths
    }
    DeploymentLedgerCodec.replace_legacy_owner(lockfile, ".", remaining, hashes)
    lockfile.write(lock_path)


def retire_unadmitted_bundle_hooks(
    project_root: Path,
    targets: Any,
    allow_executables: Callable[[], dict[str, dict[str, bool]]],
    *,
    lock_dir: Path | None = None,
    logger: Any = None,
    dry_run: bool = False,
    user_scope: bool | None = None,
) -> list[UnadmittedBundleHooks]:
    """Retire every local-bundle hook trust no longer admits."""
    # The lockfile is read only when a per-file hooks directory holds files.
    unadmitted = unadmitted_bundle_hooks(
        project_root, targets, allow_executables, lambda: local_bundle_paths(lock_dir)
    )
    if not unadmitted:
        return []
    failed: dict[str, tuple[str, ...]] = {}
    linked: dict[str, tuple[str, ...]] = {}
    for item in unadmitted:
        if not dry_run:
            retired = retire_bundle_hooks(
                project_root,
                targets,
                item.slug,
                lock_dir=lock_dir,
                reason=item.reason,
                logger=logger,
                user_scope=user_scope,
            )
            if retired.failed_paths:
                failed[item.slug] = retired.failed_paths
                linked[item.slug] = retired.linked_paths
        elif logger is not None:
            logger.warning(
                f"Would retire hooks from local bundle '{item.slug}' ({item.reason}). "
                f"To keep them, {BUNDLE_HOOKS_RETIRED.clause()}."
            )
    if failed:
        raise BundleHookRetirementIncomplete(failed, linked)
    return unadmitted


def retire_merged_bundle_entries(
    project_root: Path,
    targets: Any,
    slug: str,
    current: str | None = None,
    keep: Collection[str] = (),
) -> list[str]:
    """Drop one bundle's merged hook entries but *current*'s and refused Claude events in *keep*.

    Return the configs that could not be rewritten.
    """
    from apm_cli.integration.hook_integrator import HookIntegrator
    from apm_cli.integration.hook_native_formats import retired_hook_target

    # A retired hook target (Windsurf, #6694) still holds what an older APM wrote.
    hook_targets = [t for t in targets if t.supports("hooks") or retired_hook_target(t.name)]
    out = HookIntegrator().retire_local_bundle_hooks(
        slug, project_root, hook_targets, current, keep
    )
    return list(out["failed_paths"])


def retire_bundles_on_retired_hook_target(project_root: Path, target: Any, sidecar: Path) -> int:
    """Retire every local bundle whose entries *sidecar* proves on a retired hook target.

    A dropped target keeps local-bundle entries (#3700: a bundle may own hooks outside
    ``targets:``), but a target no harness reads keeps nothing (#6694). Only entries the
    ownership record names go; a user's entry stays. Return the configs not rewritten.
    """
    from apm_cli.integration.hook_ownership import (
        parse_local_bundle_hook_source,
        read_merge_sidecar,
    )

    slugs = {
        parsed[0]
        for entries in read_merge_sidecar(sidecar).values()
        if isinstance(entries, list)
        for entry in entries
        if isinstance(entry, dict)
        and (parsed := parse_local_bundle_hook_source(entry.get("_apm_source"))) is not None
    }
    failed: set[str] = set()
    for slug in sorted(slugs):
        failed.update(retire_merged_bundle_entries(project_root, [target], slug))
    return len(failed)


class BundleHookRetirementIncomplete(RuntimeError):
    """Hooks trust no longer admits could not all be retired; the rest stays for a retry."""

    def __init__(
        self,
        failed: dict[str, Collection[str]],
        linked: dict[str, Collection[str]] | None = None,
    ):
        self.failed = {slug: tuple(paths) for slug, paths in failed.items()}
        links = {slug: set(paths) for slug, paths in (linked or {}).items()}
        other = {
            slug: [path for path in paths if path not in links.get(slug, ())]
            for slug, paths in self.failed.items()
        }
        parts = [
            kept_note(
                f"hook script {path} of local bundle '{slug}'",
                "a user link replaced the hook script, so APM left the link and its target "
                "in place",
                "Remove the link, or reinstall the bundle to restore its script.",
            )
            for slug, paths in sorted(links.items())
            for path in sorted(paths)
        ]
        if detail := "; ".join(f"{s}: {', '.join(ps)}" for s, ps in other.items() if ps):
            parts.append(
                f"Could not retire local bundle hooks ({detail}). They were kept; "
                "fix the file permissions, then re-run the command."
            )
        super().__init__(" ".join(parts))


@dataclass(frozen=True)
class BundleHookRetirement:
    """What retiring one bundle's hooks did; truthy when the bundle had deployed hooks."""

    deployed: bool
    failed_paths: tuple[str, ...] = ()
    linked_paths: tuple[str, ...] = ()  # failed: a user link replaced the script
    # Drop path only: edited or unprovable scripts that kept the whole retirement back.
    held: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        return self.deployed


def _bundle_script_rows(lock_paths, targets: Any, slug: str, project_root: Path, known) -> set[str]:
    """Return the lock rows of hook scripts the hook integrator copied for *slug*."""
    from apm_cli.install.local_bundle_hook_configs import script_row_owner
    from apm_cli.install.local_bundle_hook_entries import bundle_script_runner as runner

    bases, key, known = script_bases(targets), os.path.normcase(slug), {*known, slug}
    runs = runner(project_root, targets, lock_paths)
    return {
        value
        for value in lock_paths
        if os.path.normcase(script_row_owner(project_root, value, bases, known, runs) or "") == key
    }


def script_bases(targets: Any) -> tuple[str, ...]:
    """Each hook target's script folder parent as the integrator lays it out (one per layout)."""
    from apm_cli.integration.hook_command_paths import hook_scripts_parent

    return tuple(
        Path(hook_scripts_parent(target.name, target.root_dir)).as_posix() + "/"
        for target in targets or ()
        if callable(getattr(target, "supports", None)) and target.supports("hooks")
    )


def bundle_hook_leftovers(
    project_root: Path, targets: Any, lock_paths: Collection[str]
) -> dict[str, set[str]]:
    """Return slugs whose hook ownership outlived their registration, with the evidence.

    A partially retired bundle can keep sidecar markers or script claims after
    its native entries are gone; uninstall must still reach them. A bundle whose
    hooks were only parked has neither, so it is not reported.
    """
    found: dict[str, set[str]] = {}
    for slug, _key in _sidecar_identities(project_root, targets):
        found.setdefault(slug, set())
    from apm_cli.install.local_bundle_hook_configs import script_row_owner
    from apm_cli.install.local_bundle_hook_entries import bundle_script_runner as runner

    bases, known, runs = script_bases(targets), {*found}, runner(project_root, targets, lock_paths)
    for value in lock_paths:
        if owner := script_row_owner(Path(project_root), value, bases, known, runs):
            found.setdefault(owner, set()).add(value)
    return found


def bundle_hook_identities(
    project_root: Path, targets: Any, lock_paths: Collection[str]
) -> dict[str, set[str | None]]:
    """Return each slug with hook ownership left and the approval keys it records.

    Covers deployed hooks and partial-retirement leftovers: a sidecar marker
    keeps its key after the native entry is gone. ``None`` (or no key at all)
    means no content identity was recorded.
    """
    found = {
        slug: set(state.keys)
        for slug, state in deployed_bundle_hook_keys(project_root, targets, lock_paths).items()
    }
    for slug, key in _sidecar_identities(project_root, targets):
        found.setdefault(slug, set()).add(key)
    for slug in bundle_hook_leftovers(project_root, targets, lock_paths):
        found.setdefault(slug, set())
    return found


def _relative_value(value: str, project_root: Path) -> str:
    path = Path(value)
    return _record_value(path, project_root) if path.is_absolute() else value


def _per_file_configs_running(
    project_root: Path, targets: Any, owned: Collection[str], scripts: Collection[str]
) -> set[str]:
    """Return per-file hook files outside *owned* whose commands run *scripts*.

    Without its approval record a per-file hook file cannot be attributed to
    a bundle (Kiro folds the package slug into a longer file stem), so a hook
    file that still runs the bundle's scripts, or cannot be read, keeps them
    and refuses retirement.
    """
    from apm_cli.integration.hook_ownership import read_hook_object

    found: set[str] = set()
    refs = script_refs(project_root, scripts)
    for target in _per_file_targets(targets):
        target_root = project_root / target.root_dir
        hooks_dir = target_root / "hooks"
        # A hook in any target may run a script by any spelling (#5106).
        if not refs[0] or not hooks_dir.is_dir():
            continue
        for path in sorted(hooks_dir.glob("*.json")):
            value = _record_value(path, project_root)
            if value in owned:
                continue
            try:
                document = read_hook_object(path)
            except (OSError, ValueError, TypeError):
                found.add(value)  # an unreadable hook file may still run the scripts
                continue
            texts = list(hook_commands(document))
            if any(
                runs_script(text, refs, (project_root, target_root), project_root)
                for text in commands_without_cwd(document, texts)
            ) or runs_through_cwd(document, project_root, scripts):
                found.add(value)
    return found


def _script_path(project_root: Path, value: str, targets: Any) -> tuple[Path, Path] | None:
    """Return ``(path, root)`` for a bundle script or hook file row, or ``None`` when refused.

    A Claude or Copilot root relocated outside the deploy root
    (``CLAUDE_CONFIG_DIR``, ``COPILOT_HOME``) records absolute rows; they resolve
    under that target's hook cleanup root, as install contained them, and
    nowhere else.
    """
    from apm_cli.integration.hook_bundle import hook_cleanup_root

    for target in targets or ():
        if not (callable(getattr(target, "supports", None)) and target.supports("hooks")):
            continue
        prefix = _hooks_dir_prefix(target.root_dir)
        if not Path(prefix).is_absolute() or not value.startswith(prefix):
            continue
        root = hook_cleanup_root(target, project_root)
        if root is None or root == project_root:
            return None
        path = contained_bundle_path(root, value, (_hooks_dir_prefix("."),))
        return (path, root) if path is not None else None
    prefixes = _hooks_prefixes(targets)
    path = contained_bundle_path(project_root, value, prefixes)
    if path is not None:
        return path, project_root
    from apm_cli.install.local_bundle_hook_configs import row_through_user_link

    return row_through_user_link(project_root, value, targets)


def _remove_unedited(
    project_root: Path,
    rows: Collection[str],
    recorded: dict[str, str],
    targets: Any,
    linked: set[str] | None = None,
) -> set[str]:
    """Remove hook scripts still matching the lock (edits kept); return rows not removed."""
    from apm_cli.integration import write_seam
    from apm_cli.integration.base_integrator import BaseIntegrator
    from apm_cli.utils.content_hash import compute_file_hash
    from apm_cli.utils.path_security import has_symlink_component

    removed: dict[Path, list[Path]] = {}
    failed: set[str] = set()
    for value in rows:
        found = _script_path(project_root, value, targets)
        if found is None:
            spelled = Path(value) if Path(value).is_absolute() else project_root / value
            if os.path.lexists(spelled):
                through_link = os.path.islink(spelled) or has_symlink_component(
                    project_root, spelled
                )
                failed.add(value)
                if through_link and linked is not None:
                    linked.add(value)
            continue
        path, root = found
        if linked is not None and os.path.islink(path):
            failed.add(value)  # a user link in a scope that admits links (-g)
            linked.add(value)
            continue
        if not path.is_file():
            if os.path.lexists(path):
                failed.add(value)  # a directory or FIFO in its place: its claim stays (#5604)
            continue
        try:
            digest = recorded.get(value)
            if digest is None or digest == compute_file_hash(path):
                write_seam.unlink(path)
                removed.setdefault(root, []).append(path)
        except OSError:
            failed.add(value)
    for root, paths in removed.items():
        BaseIntegrator.cleanup_empty_parents(paths, root)
    return failed


def _bundle_hook_inputs(project_root: Path, targets: Any, slug: str, lock_paths):
    """``(state, hook files, script rows)`` one bundle's hook retirement acts on."""
    deployed = deployed_bundle_hook_keys(project_root, targets, lock_paths)
    state = deployed.get(slug)
    hook_files = {
        _relative_value(value, project_root) for value in (state.hook_files if state else ())
    }
    return state, hook_files, _bundle_script_rows(lock_paths, targets, slug, project_root, deployed)


def _still_running(project_root: Path, targets: Any, slug: str, hook_files, scripts) -> set[str]:
    """Hook configs the bundle does not own that still run its scripts."""
    return configs_still_running(project_root, targets, slug, scripts) | (
        _per_file_configs_running(project_root, targets, hook_files, scripts)
    )


def bundle_hook_paths(project_root: Path, targets: Any, slug: str, *, lock_dir: Path | None):
    """The project-relative hook files and scripts *slug* deployed, as the lock records them."""
    _state, hook_files, scripts = _bundle_hook_inputs(
        project_root, targets, slug, local_bundle_paths(lock_dir)
    )
    return sorted(hook_files | {_relative_value(value, project_root) for value in scripts})


def bundle_hooks_in_use(
    project_root: Path, targets: Any, slug: str, *, lock_dir: Path | None
) -> tuple[str, ...]:
    """Hook configs still running *slug*'s scripts, read before any write (#5291)."""
    project_root = Path(project_root)
    _state, hook_files, scripts = _bundle_hook_inputs(
        project_root, targets, slug, local_bundle_paths(lock_dir)
    )
    return tuple(sorted(_still_running(project_root, targets, slug, hook_files, scripts)))


def retire_bundle_hooks(
    project_root: Path,
    targets: Any,
    slug: str,
    *,
    lock_dir: Path | None,
    reason: str | None,
    logger: Any = None,
    diagnostics: Any = None,
    revoked: bool | None = None,
    user_scope: bool | None = None,
) -> BundleHookRetirement:
    """Retire every hook one local bundle deployed earlier; its reinstall registers none.

    Removes merged entries, per-file hook files with their approval record, the hook scripts
    copied for *slug*, and their lockfile rows. A *reason* announces the retirement; ``None``
    retires silently (the new bundle ships no hooks). The result is truthy when anything was
    deployed and names the merged configs that could not be rewritten; then nothing else is
    removed, so the bundle's scripts, records and lock rows stay for a retry. A hook config or
    script that cannot be deleted, or a sidecar that cannot be rewritten, is named too; then the
    scripts and retained claims stay and no retirement is announced.
    """
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path
    from apm_cli.install.local_bundle_hook_scripts import (
        held_scripts,
        note_kept_script,
    )

    project_root = Path(project_root)
    lockfile = LockFile.read(get_lockfile_path(lock_dir)) if lock_dir is not None else None
    lock_paths = local_bundle_paths(lock_dir)
    state, hook_files, scripts = _bundle_hook_inputs(project_root, targets, slug, lock_paths)
    rows = scripts | claims_of(project_root, hook_files, lock_paths, lockfile)
    withdrawn = reason is not None if revoked is None else revoked
    if withdrawn and scripts:
        # Revoked: an entry not recorded as the bundle's (an edited one) that runs
        # its scripts is moved aside first, so it does not run (#5667).
        report = (diagnostics, logger, user_scope)
        set_aside_running_entries(project_root, targets, slug, scripts, lock_dir, reason, report)
    # A revocation retires the scripts whatever else names them; a drop keeps
    # them while an unowned hook may still run one (#5106).
    still_running = (
        set() if withdrawn else _still_running(project_root, targets, slug, hook_files, scripts)
    )
    if still_running:
        # Nothing is retired: the bundle keeps the ownership trust checks read.
        return BundleHookRetirement(True, tuple(sorted(still_running)))
    if unreadable := _unreadable_per_file_sidecars(project_root, targets):
        # Read before any retirement write: a corrupt record retires nothing (#5144).
        return BundleHookRetirement(True, tuple(unreadable))
    recorded = dict(lockfile.local_deployed_file_hashes) if lockfile is not None else {}
    if reason is None and (held := held_scripts(project_root, scripts, recorded, targets)):
        # A drop never half-retires: the kept script's entries, configs and claims stay
        # until the user deletes or restores it and reruns install (R94b).
        for value, why in sorted(held.items()):
            note_kept_script(_relative_value(value, project_root), slug, logger, diagnostics, why)
        return BundleHookRetirement(True, held=tuple(sorted(held)))
    failed = retire_merged_bundle_entries(project_root, targets, slug)
    if failed:
        return BundleHookRetirement(True, tuple(failed))
    if state is None and not rows:
        return BundleHookRetirement(False)
    # An edited hook config is kept, or moved aside when trust is revoked (#5667).
    recorded = dict(lockfile.local_deployed_file_hashes) if lockfile is not None else {}
    revoked = reason is not None if revoked is None else revoked
    report = (diagnostics, logger, user_scope)
    configs, retained, unmoved = settle_edited_configs(
        project_root, targets, state, lock_paths, recorded, lock_dir, slug, revoked, reason, report
    )
    item = UnadmittedBundleHooks(slug, reason or "", configs)
    kept, unwritten = _retire_per_file(project_root, targets, item, retained | unmoved)
    kept = {_relative_value(value, project_root) for value in kept | unmoved}
    retained = {_relative_value(value, project_root) for value in retained}
    undeleted: set[str] = set()
    linked: set[str] = set()
    if kept or unwritten or retained:
        # A retained hook config still points at the scripts: they and every
        # retained claim stay until the config itself can be removed.
        rows -= scripts
    else:
        if revoked:  # an edited script is still the bundle's: it moves aside (#5667)
            report = (slug, reason, diagnostics, logger, user_scope)
            unwritten |= set_aside_edited_scripts(
                project_root, scripts, recorded, targets, lock_dir, report
            )
        undeleted = _remove_unedited(project_root, scripts, recorded, targets, linked)
        rows -= undeleted
    rows -= claims_of(project_root, kept | retained, rows)
    if rows and lock_dir is not None:
        _drop_lock_rows(lock_dir, rows)
    failed_paths = tuple(sorted(kept | unwritten | undeleted))
    if reason is not None and not failed_paths:
        message = (
            f"Retired hooks from local bundle '{slug}' ({reason}). "
            f"To keep them, {BUNDLE_HOOKS_RETIRED.clause()}."
        )
        if diagnostics is not None:
            diagnostics.warn(message=message, package=slug)
        elif logger is not None:
            logger.warning(message)
    return BundleHookRetirement(True, failed_paths, tuple(sorted(linked)))


def local_bundle_paths(lock_dir: Path | None) -> frozenset[str]:
    """Return the paths the scope's lockfile records for local bundles."""
    if lock_dir is None:
        return frozenset()
    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path

    lockfile = LockFile.read(get_lockfile_path(lock_dir))
    if lockfile is None:
        return frozenset()
    return DeploymentLedgerCodec.local_bundle_values(DeploymentLedgerCodec.from_lockfile(lockfile))


def reconcile_scope_bundle_hooks(
    scope: Any,
    apm_package: Any,
    *,
    no_policy: bool = False,
    logger: Any = None,
    dry_run: bool = False,
    trust_root: Path | None = None,
) -> list[UnadmittedBundleHooks]:
    """Re-check one scope's local-bundle hooks and canvas extensions; return the unadmitted.

    Install, update and prune call this; an explicit bundle install reads its grants
    at the source root (*trust_root*), as the bundle handler does.
    """
    from apm_cli.core.scope import get_apm_dir, is_user_scope

    from .local_bundle_canvas import retire_unadmitted_bundle_canvas

    root, targets, allow_provider = scope_bundle_hook_inputs(
        scope, apm_package, no_policy=no_policy, logger=logger, trust_root=trust_root
    )
    # A bundle installed with --target may hold hooks in a target the manifest
    # does not name: every hook target of the scope is re-checked.
    targets = bundle_hook_recheck_targets(targets, root=root, user_scope=is_user_scope(scope))
    lock_dir = get_apm_dir(scope)
    from .local_bundle_markdown_hooks import preflight_bundle_markdown_records

    # Every Markdown hook record is read before the first retirement (#5254), once per
    # command: an explicit bundle install runs this re-check, never a second pass (#6469).
    preflight_bundle_markdown_records(root, targets, scope=scope, logger=logger)
    hooks = retire_unadmitted_bundle_hooks(
        root,
        targets,
        allow_provider,
        lock_dir=lock_dir,
        logger=logger,
        dry_run=dry_run,
        user_scope=is_user_scope(scope),
    )
    retire_unadmitted_bundle_canvas(
        root, targets, allow_provider, lock_dir=lock_dir, logger=logger, dry_run=dry_run
    )
    from .local_bundle_markdown_hooks import retire_unadmitted_bundle_markdown

    retire_unadmitted_bundle_markdown(
        root,
        targets,
        allow_provider,
        lock_dir=lock_dir,
        scope=scope,
        logger=logger,
        dry_run=dry_run,
    )
    return hooks


def installed_local_bundles(scope: Any, apm_package: Any) -> tuple[list[str], int]:
    """Return ``(names, file_count)`` of the local bundles a scope's lockfile records.

    Names come from the hook ownership markers and compile staging slugs a
    bundle leaves; *file_count* counts every bundle-owned path, so a bundle
    without either is still reported (#4318).
    """
    from apm_cli.core.scope import get_apm_dir
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path

    lock_dir = get_apm_dir(scope)
    paths = local_bundle_paths(lock_dir)
    lockfile = LockFile.read(get_lockfile_path(lock_dir))
    staged = set(lockfile.local_staging_slugs()) if lockfile is not None else set()
    if not paths and not staged:
        return [], 0
    try:
        root, targets, _allow = scope_bundle_hook_inputs(
            scope, apm_package, no_policy=True, logger=None
        )
        hooked = set(deployed_bundle_hook_keys(root, targets, paths))
    except BundleHookTargetsUnresolved:
        hooked = set()
    return sorted(hooked | staged), len(paths)
