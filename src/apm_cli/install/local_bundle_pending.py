"""Installed local-bundle executables, for ``apm approve`` (#4221, #4437).

A local bundle is not a dependency under ``apm_modules/``, so the approval
commands cannot scan it. ``apm install <bundle>`` records, in the scope's
``apm_modules/``, the slug, the exact-content approval key the install printed,
the executable types (hooks, MCP, LSP) the bundle ships, and the dependency
policy identities from its metadata. ``--pending`` re-checks every entry
against current trust, so an approved key never shows as pending;
``apm approve <key>`` grants only a key the last install recorded.

A bundle installed with no approval key records nothing there: a clean install
leaves no ``apm_modules/`` (#7294). Its source, which uninstall needs to tell
it from a bundle that later took its name (#7243), goes to the deployment
root's local state instead (``.apm-local/``, never committed).
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

_RECORD = Path("apm_modules") / ".local-bundle-pending.json"
_SOURCES_NAME = "local-bundle-sources.json"

if TYPE_CHECKING:
    from ..policy.models import LocalBundleSubjects


@dataclass(frozen=True)
class BundlePolicySubject:
    """The policy identity captured from a bundle's authoritative metadata."""

    canonical_ref: str
    host: str | None
    case_insensitive_identity_prefix_segments: int
    unique_key: str
    deny_case_insensitive_identity_prefix_segments: int
    # The in-repository path of a package at a virtual path, so a deny naming its
    # repository matches it (req-pl-018 (a)).
    virtual_path: str | None = None

    @property
    def is_virtual(self) -> bool:
        """Whether the captured package sits at a virtual path inside its repository."""
        return self.virtual_path is not None

    def get_canonical_dependency_string(self) -> str:
        """Return the canonical identity used by dependency-policy matching."""
        return self.canonical_ref

    @property
    def policy_host(self) -> str | None:
        """Return the effective host used by host-qualified policy patterns."""
        return self.host

    def get_unique_key(self) -> str:
        """Return the identity captured with this policy subject."""
        return self.unique_key


@dataclass(frozen=True)
class StoredBundlePolicySubjects:
    """Bundle-name and embedded-package identities captured at install time."""

    names: tuple[BundlePolicySubject, ...]
    packages: tuple[BundlePolicySubject, ...]


@dataclass(frozen=True)
class PendingBundle:
    """One installed local bundle whose executables are parked."""

    slug: str
    approval_key: str
    exec_types: tuple[str, ...]
    policy_subjects: StoredBundlePolicySubjects | None = None
    # The resolved path the bundle was installed from, so a deny can name it after
    # the bytes there changed or were removed.
    source: str | None = None


@dataclass(frozen=True)
class BundleSource:
    """Where an install read a local bundle (#7243): the path as the user typed it,
    shown back verbatim, and that path resolved, which uninstall and deny compare.

    On disk ``source`` is the resolved path (its meaning since 1.0.1, matched by
    deny) and ``source_typed`` the path as typed, for display only.
    """

    typed: str
    resolved: str

    @classmethod
    def of(cls, typed: str) -> BundleSource:
        from .local_bundle_handler import bundle_source

        return cls(typed, bundle_source(typed))


def _record_path(scope_dir: Path) -> Path:
    return Path(scope_dir) / _RECORD


def pending_record_blocker(scope_dir: Path) -> str | None:
    """Return why the scope's pending record cannot be safely written, else ``None``."""
    from ..utils.path_security import has_symlink_component

    path = _record_path(scope_dir)
    if has_symlink_component(Path(scope_dir), path):
        return f"{_RECORD.as_posix()} (linked path)"
    if path.exists() and not path.is_file():
        return f"{_RECORD.as_posix()} (not a regular file)"
    return None


def _read_record(path: Path) -> Any:
    """The record's parsed JSON; a file that is not regular (a FIFO) raises ``OSError``,
    never waited on."""
    from ..utils.path_security import read_regular_file

    raw = read_regular_file(path)  # sealed-source-exempt: APM state
    return json.loads(raw.decode("utf-8"))


def _read(scope_dir: Path) -> dict[str, dict]:
    path = _record_path(scope_dir)
    try:
        data = _read_record(path)
    except (OSError, ValueError):
        return {}
    bundles = data.get("bundles") if isinstance(data, dict) else None
    return bundles if isinstance(bundles, dict) else {}


def record_bundle_executables(
    scope_dir: Path,
    slug: str,
    approval_key: str | None,
    exec_types: Iterable[str],
    *,
    policy_subjects: LocalBundleSubjects | None = None,
    source: BundleSource | None = None,
    state_root: Path | None = None,
) -> bool:
    """Record (or, with no *exec_types*, clear) one installed bundle's key, types and
    *source*: where a bundle that ships executables was read (#7243). With no key the
    source goes to *state_root*'s local state, never to ``apm_modules/`` (#7294).

    cost: two more string fields on this existing write; a keyless install adds one
    small local-state write.
    """
    bundles = _read(scope_dir)
    types = sorted(set(exec_types))
    entry: dict[str, Any] = {}
    if types and approval_key:
        entry = {"approval_key": approval_key, "exec_types": types}
        if policy_subjects is not None:
            entry["policy_subjects"] = _serialize_policy_subjects(policy_subjects)
        if source is not None:
            entry.update(source=source.resolved, source_typed=source.typed)
    kept = state_root is None or keep_bundle_source(
        state_root, scope_dir, slug, None if entry else source
    )
    if entry:
        bundles[slug] = entry
    elif slug in bundles:
        del bundles[slug]
    else:
        return kept
    _write(scope_dir, bundles)
    return kept


def _sources_path(state_root: Path) -> Path:
    from ..core.deployment_ledger import LOCAL_STATE_DIR

    return Path(state_root) / LOCAL_STATE_DIR / _SOURCES_NAME


def is_kept_sources_file(rel: str, kind: str) -> bool:
    """Whether a deploy journal unit at *rel* (POSIX, under the deploy root) is the kept-source
    file: APM state no ledger claims, which an install forgets before its first deploy write
    (#7277), so crash replay restores it on the journal's own integrity, as it does receipts."""
    from ..core.deployment_ledger import LOCAL_STATE_DIR

    return kind == "file" and rel == f"{LOCAL_STATE_DIR}/{_SOURCES_NAME}"


def _workspace_key(state_root: Path, workspace: Path) -> str:
    """The namespace of *workspace* (a scope's metadata folder, where its lock lives)
    in *state_root*'s kept sources: a project at HOME and ``-g``, or two APM_HOME
    stores, share one root but never one namespace (#7277)."""
    real = os.path.realpath(workspace)
    try:
        return Path(os.path.relpath(real, os.path.realpath(state_root))).as_posix()
    except ValueError:  # another drive
        return Path(real).as_posix()


def _read_all_sources(state_root: Path) -> dict[str, dict]:
    """Every workspace's keyless sources under *state_root*; empty when missing,
    unreadable or not in a plain folder of this root, so a path uninstall refuses
    rather than guesses (fails closed). A file that is not regular (a FIFO) reads as
    empty, never waited on."""
    from ..utils.path_security import has_symlink_component, read_regular_file

    path = _sources_path(state_root)
    if has_symlink_component(Path(state_root), path):
        return {}
    try:
        raw = read_regular_file(path)  # sealed-source-exempt: APM state
        data = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError):
        return {}
    spaces = data.get("workspaces") if isinstance(data, dict) else None
    if not isinstance(spaces, dict):
        return {}
    return {key: value for key, value in spaces.items() if isinstance(value, dict)}


def _sources_unreadable(state_root: Path) -> str | None:
    """Why *state_root*'s kept-source file exists yet cannot be read, else ``None``:
    read as empty, it would hide a source an install must forget first (#7860, #8050)."""
    from ..utils.path_security import has_symlink_component, read_regular_file

    path = _sources_path(state_root)
    try:
        if has_symlink_component(Path(state_root), path, raise_on_error=True):
            return "linked path"
        os.lstat(path)  # a folder that cannot be searched is not an absent file
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError as exc:
        return exc.strerror or str(exc)
    try:
        read_regular_file(path)  # sealed-source-exempt: APM state
    except OSError as exc:
        return exc.strerror or str(exc)
    return None


def _read_sources(state_root: Path, workspace: Path) -> dict[str, dict]:
    """*workspace*'s keyless sources under *state_root*: another scope's or another
    root's state never selects a slot here."""
    return dict(_read_all_sources(state_root).get(_workspace_key(state_root, workspace), {}))


def recorded_sources(scope_dir: Path, state_root: Path) -> dict[str, str]:
    """Each slot's recorded source (the resolved path), keyed or keyless."""
    entries = {**_read_sources(state_root, scope_dir), **_read(scope_dir)}
    return {
        slug: entry["source"]
        for slug, entry in entries.items()
        if isinstance(entry, dict) and isinstance(entry.get("source"), str)
    }


def keep_bundle_source(
    state_root: Path, workspace: Path, slug: str, source: BundleSource | None
) -> bool:
    """Keep *slug*'s keyless *source* in *state_root*'s local state, under
    *workspace*'s namespace, or forget it, for an install.

    The folder and its ignore-everything rules belong to the deployment ledger,
    which creates them when an install keeps a source. This is best-effort: when
    that folder cannot be used, or holds other rules, nothing changes and a path
    uninstall prints the by-name step (a kept source a keyed entry replaced is
    harmless: the keyed entry's source wins). Returns False only when a *source*
    to keep was not kept, so the install names the by-name step.
    """
    bundles = _read_sources(state_root, workspace)
    if source is None and slug not in bundles:
        return True
    if source is None:
        del bundles[slug]
    else:
        entry = {"source": source.resolved, "source_typed": source.typed}
        if bundles.get(slug) == entry:
            return True  # already kept as is: a reinstall from the same source writes nothing
        bundles[slug] = entry
    try:
        written = _write_sources(state_root, workspace, bundles)
    except (OSError, ValueError):
        written = False
    return written or source is None


def unkept_source_warning(slug: str, *, user_scope: bool) -> str:
    """The install's line when *slug*'s source could not be kept: a path uninstall
    cannot select this install (the source is recorded only at install). It prints
    the name step only where uninstall's one bare-name rule selects *slug*, just
    installed; with a bundle-shaped ./<slug> here, it says to move that first."""
    from ..core.deployment_ledger import LOCAL_STATE_DIR
    from ..core.remediation import LOCAL_BUNDLE_UNINSTALL_BY_NAME as by_name
    from ..core.remediation import LOCAL_BUNDLE_UNINSTALL_SLOT_MOVE as move
    from .local_bundle_selection import name_selects, name_step, selects_once_moved

    shown = f"~/{LOCAL_STATE_DIR}" if user_scope else LOCAL_STATE_DIR
    said = f"Could not record where local bundle '{slug}' came from in {shown}, so "
    if name_selects(slug, {slug}):
        step = by_name.with_command(name_step([slug], user_scope=user_scope))
        return (
            f"{said}uninstalling it by its path will not work; uninstall it by name. "
            f"{step.sentence()}"
        )
    if selects_once_moved(slug, {slug}):  # a bundle-shaped ./<slug> is here
        step = move.for_scope(user_scope=user_scope).bind(name=slug)
        step = step.with_command(name_step([slug], user_scope=user_scope))
        return f"{said}uninstalling it by its path will not work. {step.sentence()}"
    return f"{said}uninstalling it by its path or by its name will not work."


def forget_bundle_source(state_root: Path, workspace: Path, slug: str) -> dict | None:
    """Forget *slug*'s kept source in *workspace*'s namespace for an uninstall and return
    it; raises when it cannot, the folder's ignore rules included, so the uninstall
    stops before removing anything."""
    bundles = _read_sources(state_root, workspace)
    entry = bundles.pop(slug, None)
    if entry is not None and not _write_sources(state_root, workspace, bundles):
        raise ValueError(f"{_sources_path(state_root).parent.name}/.gitignore holds other rules")
    return entry


def restore_bundle_sources(state_root: Path, workspace: Path, entries: dict[str, dict]) -> bool:
    """Keep again, in *workspace*'s namespace, the sources an uninstall forgot before a
    later step failed (#7277), so the same command by path still finds those bundles.
    Never raises; False when they could not be kept, so the caller prints a name step."""
    if not entries:
        return True
    bundles = _read_sources(state_root, workspace)
    try:
        return _write_sources(state_root, workspace, {**bundles, **entries})
    except (OSError, ValueError):
        return False


def _write_sources(state_root: Path, workspace: Path, bundles: dict[str, dict]) -> bool:
    """Write *bundles* as *workspace*'s kept sources under *state_root*, every other
    namespace as it was (the file goes once all are empty); False when the folder
    holds other rules, so nothing is written."""
    from ..integration import write_seam
    from ..utils.path_security import PathTraversalError, has_symlink_component

    path = _sources_path(state_root)
    if has_symlink_component(Path(state_root), path):
        raise PathTraversalError(f"Refusing to write {_SOURCES_NAME} through a linked path")
    spaces = _read_all_sources(state_root)
    key = _workspace_key(state_root, workspace)
    if bundles:
        spaces[key] = bundles
    else:
        spaces.pop(key, None)
    ignore = path.parent / ".gitignore"
    if ignore.exists():
        # Checked before the last entry goes too, as _sources_blocker does.
        rules = ignore.read_bytes() if ignore.is_file() else b""  # sealed-source-exempt: APM state
        if rules != b"*\n":
            return False
    if not spaces:
        write_seam.unlink(path, missing_ok=True)
        return True
    if not ignore.exists():
        from ..core.local_state import ensure_local_state

        ensure_local_state(path.parent)
    kept = ignore.read_bytes() if ignore.is_file() else b""  # sealed-source-exempt: APM state
    if kept != b"*\n":
        return False
    text = json.dumps({"workspaces": spaces}, indent=2, sort_keys=True) + "\n"
    write_seam.atomic_write_text(path, text, new_file_mode=0o600)
    return True


def _sources_blocker(state_root: Path) -> str | None:
    """Why *state_root*'s kept sources cannot be updated, else ``None``; reads only."""
    from ..utils.path_security import has_symlink_component

    path = _sources_path(state_root)
    if has_symlink_component(Path(state_root), path):
        return "linked path"
    folder = path.parent
    if folder.exists() and not folder.is_dir():
        return "not a folder"
    ignore = folder / ".gitignore"
    if ignore.exists():
        rules = ignore.read_bytes() if ignore.is_file() else b""  # sealed-source-exempt: APM state
        if rules != b"*\n":
            return f"{folder.name}/.gitignore holds other rules"
    if path.exists() and not path.is_file():
        return "not a regular file"
    if not os.access(folder if folder.is_dir() else Path(state_root), os.W_OK):
        return "not writable"
    return None


def _serialize_policy_subjects(subjects: LocalBundleSubjects) -> dict[str, list[dict[str, Any]]]:
    """Persist the exact identity semantics emitted by bundle_policy_subjects."""

    def serialize(reference: Any) -> dict[str, Any]:
        virtual = {"virtual_path": reference.virtual_path} if reference.is_virtual else {}
        return virtual | {
            "canonical_ref": reference.get_canonical_dependency_string(),
            "host": reference.policy_host,
            "case_insensitive_identity_prefix_segments": (
                reference.case_insensitive_identity_prefix_segments
            ),
            "unique_key": reference.get_unique_key(),
            "deny_case_insensitive_identity_prefix_segments": (
                reference.deny_case_insensitive_identity_prefix_segments
            ),
        }

    return {
        "names": [serialize(reference) for reference in subjects.names],
        "packages": [serialize(reference) for reference in subjects.packages],
    }


def _is_prefix(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _derived_virtual_path(canonical_ref: str, deny_prefix: int) -> str | None:
    """The virtual path of a record written before it was stored: the segments after
    its repository prefix, read from the record alone on every host."""
    segments = canonical_ref.split("/")
    if canonical_ref.startswith("_local/") or not 0 < deny_prefix < len(segments):
        return None
    return "/".join(segments[deny_prefix:])


def _derived_deny_prefix(canonical_ref: str, host: str | None, prefix_segments: int) -> int | None:
    """Derive the deny prefix for a record written before it was stored (#5965).

    The subject is rebuilt as :func:`bundle_policy_subjects` builds it and the
    owner computes the prefix. It counts only when the rebuilt subject shows
    the recorded identity; otherwise the record needs a reinstall.
    """
    from ..models.dependency.reference import DependencyReference

    try:
        if canonical_ref.startswith("_local/") and host is None:
            reference = DependencyReference(repo_url=canonical_ref, is_local=True, source="local")
        elif host is not None:
            reference = DependencyReference.parse(f"{host}/{canonical_ref}")
        else:
            return None
    except (ValueError, TypeError):
        return None
    if (
        reference.get_canonical_dependency_string() != canonical_ref
        or reference.policy_host != host
        or reference.case_insensitive_identity_prefix_segments != prefix_segments
    ):
        return None
    return reference.deny_case_insensitive_identity_prefix_segments


def _deserialize_policy_subjects(value: Any) -> StoredBundlePolicySubjects | None:
    if not isinstance(value, dict):
        return None

    def deserialize(items: Any) -> tuple[BundlePolicySubject, ...] | None:
        if not isinstance(items, list):
            return None
        references = []
        for item in items:
            if not isinstance(item, dict):
                return None
            canonical_ref = item.get("canonical_ref")
            host = item.get("host")
            prefix_segments = item.get("case_insensitive_identity_prefix_segments")
            unique_key = item.get("unique_key")
            if (
                not isinstance(canonical_ref, str)
                or not canonical_ref
                or (host is not None and not isinstance(host, str))
                or not _is_prefix(prefix_segments)
                or not isinstance(unique_key, str)
                or not unique_key
            ):
                return None
            deny_key = "deny_case_insensitive_identity_prefix_segments"
            deny_prefix = (
                item[deny_key]
                if deny_key in item
                else _derived_deny_prefix(canonical_ref, host, prefix_segments)
            )
            if not _is_prefix(deny_prefix):
                return None
            virtual = (
                item["virtual_path"]
                if "virtual_path" in item
                else _derived_virtual_path(canonical_ref, deny_prefix)
            )
            if virtual is not None and (not isinstance(virtual, str) or not virtual):
                return None
            references.append(
                BundlePolicySubject(
                    canonical_ref, host, prefix_segments, unique_key, deny_prefix, virtual
                )
            )
        return tuple(references)

    names = deserialize(value.get("names"))
    packages = deserialize(value.get("packages"))
    if not names or packages is None:
        return None
    return StoredBundlePolicySubjects(names, packages)


def _write(scope_dir: Path, bundles: dict[str, dict]) -> None:
    path = _record_path(scope_dir)
    if blocker := pending_record_blocker(scope_dir):
        from ..utils.path_security import PathTraversalError

        raise PathTraversalError(f"Refusing to write the local bundle record through {blocker}")
    from ..integration import write_seam

    if not bundles:
        write_seam.unlink(path, missing_ok=True)  # journaled like its write (#5130)
        return
    write_seam.mkdir(path.parent, parents=True, exist_ok=True)
    # Atomic: a failed update leaves the previous record (and its notes) intact.
    write_seam.atomic_write_text(
        path, json.dumps({"bundles": bundles}, indent=2, sort_keys=True) + "\n"
    )


@dataclass
class BundleRecordStage:
    """One install's bundle executables entry, persisted only on commit (#4492).

    A failed install never calls :meth:`commit`, so it leaves the record as it was.
    """

    scope_dir: Path
    slug: str
    approval_key: str | None
    exec_types: tuple[str, ...]
    policy_subjects: LocalBundleSubjects | None = None
    source: BundleSource | None = None
    state_root: Path | None = None
    committed: bool = False
    source_kept: bool = True

    def _replaces_kept_source(self) -> bool:
        """Keeping no keyed source, this install replaces another bundle's kept source
        in this slot; a keyed entry's source wins, so it leaves nothing to forget."""
        if self.state_root is None or (self.exec_types and self.approval_key):
            return False
        if _sources_unreadable(self.state_root):
            return True  # it may hold the replaced bundle's source
        kept = _read_sources(self.state_root, self.scope_dir).get(self.slug)
        return isinstance(kept, dict) and (
            self.source is None or kept.get("source") != self.source.resolved
        )

    def replaced_source_blocker(self, *, user_scope: bool, failed: str | None = None) -> str | None:
        """Why this install must not start: keeping no keyed source, it would leave the
        kept source of the bundle it replaces in this slot, and that record cannot be
        updated (*failed* says why the update just failed), so a path uninstall of the
        old bundle would select this one (#7277). ``None`` when the install may go on."""
        if not self._replaces_kept_source():
            return None
        from ..core.deployment_ledger import LOCAL_STATE_DIR

        shown = f"{LOCAL_STATE_DIR}/{_SOURCES_NAME}"
        shown = "~/" + shown if user_scope else shown
        if unread := _sources_unreadable(self.state_root):
            return (
                f"Local bundle '{self.slug}' was not installed: {shown} cannot be read "
                f"({unread}), so it may still record where the bundle this install "
                "replaces came from; no changes were made. Fix that file, then run the "
                "same command again."
            )
        why = failed or _sources_blocker(self.state_root)
        if why is None:
            return None
        return (
            f"Local bundle '{self.slug}' was not installed: {shown} cannot be updated "
            f"({why}), and it still records where the bundle this install replaces came "
            "from; no changes were made. Fix that file, then run the same command again."
        )

    def refuse_replaced_source(
        self, logger: Any, *, user_scope: bool, failed: str | None = None
    ) -> None:
        """Stop the install before anything is written when :meth:`replaced_source_blocker`
        names a reason (#7277): log it once and raise the already-rendered failure."""
        if why := self.replaced_source_blocker(user_scope=user_scope, failed=failed):
            from .errors import InstallFailureAlreadyRendered

            logger.error(why)
            raise InstallFailureAlreadyRendered("local bundle source record not updatable")

    def forget_replaced_source(self, logger: Any, *, user_scope: bool) -> None:
        """Write ahead (#7277, #7860): forget the kept source of the bundle this install
        replaces before the first deploy write, so a path uninstall of that bundle never
        selects this one; refuse with nothing changed when it cannot be forgotten. The
        forget is a journaled write: a deploy put back puts it back too."""
        if not self._replaces_kept_source():
            return
        if _sources_unreadable(self.state_root):  # read as empty, it would forget nothing
            self.refuse_replaced_source(logger, user_scope=user_scope)
        try:
            forget_bundle_source(self.state_root, self.scope_dir, self.slug)
        except (OSError, ValueError) as exc:
            failed = getattr(exc, "strerror", None) or str(exc)
            self.refuse_replaced_source(logger, user_scope=user_scope, failed=failed)

    def commit(self) -> None:
        """Persist the staged entry once; later calls are no-ops."""
        if self.committed:
            return
        self.committed = True
        self.source_kept = record_bundle_executables(
            self.scope_dir,
            self.slug,
            self.approval_key,
            self.exec_types,
            policy_subjects=self.policy_subjects,
            source=self.source,
            state_root=self.state_root,
        )


def write_ahead(
    record: BundleRecordStage | None,
    before_deploy: Callable[[], None],
    logger: Any,
    *,
    user_scope: bool,
) -> Callable[[], None]:
    """*before_deploy*, preceded by :meth:`BundleRecordStage.forget_replaced_source`
    (#7277, #7860): the replaced bundle's kept source goes before any deploy write."""
    if record is None:
        return before_deploy

    def forget_then_check() -> None:
        record.forget_replaced_source(logger, user_scope=user_scope)
        before_deploy()

    return forget_then_check


def _recorded(scope_dir: Path) -> list[PendingBundle]:
    found: list[PendingBundle] = []
    for slug, entry in sorted(_read(scope_dir).items()):
        if not isinstance(entry, dict):
            continue
        key = entry.get("approval_key")
        types = entry.get("exec_types")
        if not isinstance(key, str) or not isinstance(types, list):
            continue
        source = entry.get("source")
        found.append(
            PendingBundle(
                str(slug),
                key,
                tuple(str(t) for t in types),
                _deserialize_policy_subjects(entry.get("policy_subjects")),
                source if isinstance(source, str) else None,
            )
        )
    return found


def recorded_bundles(scope_dir: Path) -> list[PendingBundle]:
    """Every installed bundle an install recorded in the scope, approved or not."""
    return _recorded(scope_dir)


@dataclass(frozen=True)
class SlotRecord:
    """What the record holds for one installed slot (#7243, #7261)."""

    approval_key: str | None
    exec_types: tuple[str, ...]
    source: BundleSource | None


def slot_record(scope_dir: Path, slug: str, state_root: Path | None = None) -> SlotRecord | None:
    """The record's entry for *slug*, or ``None``. A 1.0.0 entry has no source; a
    1.0.1 entry has only the resolved ``source``, shown as typed; a keyless install
    keeps only its source, in *state_root*'s local state."""
    entry = _read(scope_dir).get(slug)
    if not isinstance(entry, dict):
        entry = _read_sources(state_root, scope_dir).get(slug) if state_root is not None else None
        if not isinstance(entry, dict):
            return None
    key = entry.get("approval_key")
    types = entry.get("exec_types")
    resolved, typed = entry.get("source"), entry.get("source_typed")
    return SlotRecord(
        key if isinstance(key, str) else None,
        tuple(str(t) for t in types) if isinstance(types, list) else (),
        BundleSource(typed if isinstance(typed, str) else resolved, resolved)
        if isinstance(resolved, str)
        else None,
    )


def recorded_bundle_slugs(scope_dir: Path) -> list[str]:
    """Return the slugs of the installed bundles that ship executables."""
    return [bundle.slug for bundle in _recorded(scope_dir)]


def _read_strict(scope_dir: Path) -> dict[str, dict]:
    """The record's bundles for an uninstall update; raise when it exists but cannot be read."""
    path = _record_path(scope_dir)
    if not path.exists():
        return {}
    try:
        data = _read_record(path)
    except (OSError, ValueError) as exc:
        raise ValueError(f"{_RECORD.as_posix()} cannot be read: {exc}") from exc
    bundles = data.get("bundles") if isinstance(data, dict) else None
    if not isinstance(bundles, dict):
        raise ValueError(f"{_RECORD.as_posix()} cannot be read: no 'bundles' mapping")
    return bundles


def _retiring(entry: Any) -> list[str]:
    types = entry.get("retiring") if isinstance(entry, dict) else None
    return [str(t) for t in types] if isinstance(types, list) else []


def mark_bundle_retiring(scope_dir: Path, slug: str, exec_type: str) -> None:
    """:func:`mark_bundles_retiring` for one bundle."""
    mark_bundles_retiring(scope_dir, [slug], exec_type)


def mark_bundles_retiring(scope_dir: Path, slugs: Iterable[str], exec_type: str) -> None:
    """Note, before uninstall removes anything, that it is retiring *exec_type* of each
    of *slugs* (#4987), in one atomic write: a failure notes none of them.

    A retry after a failed :func:`drop_bundle_exec_type` finds the note and
    finishes; a bundle whose *exec_type* is only parked carries none. Raises
    ``ValueError`` when the record exists but cannot be read.
    """
    bundles = _read_strict(scope_dir)
    changed = False
    for slug in slugs:
        entry = bundles.get(slug)
        types = entry.get("exec_types") if isinstance(entry, dict) else None
        if not isinstance(types, list) or exec_type not in types:
            continue
        if exec_type in _retiring(entry):
            continue
        bundles[slug] = {**entry, "retiring": sorted({*_retiring(entry), exec_type})}
        changed = True
    if changed:
        _write(scope_dir, bundles)


def retiring_bundle_slugs(scope_dir: Path, exec_type: str) -> set[str]:
    """Slugs whose uninstall began retiring *exec_type* and did not finish its record update."""
    return set(retiring_bundle_keys(scope_dir, exec_type))


def retiring_bundle_keys(scope_dir: Path, exec_type: str) -> dict[str, str | None]:
    """Each retiring slug with the approval key its install recorded (#5003)."""
    return {
        slug: entry.get("approval_key") if isinstance(entry.get("approval_key"), str) else None
        for slug, entry in _read(scope_dir).items()
        if exec_type in _retiring(entry)
    }


def drop_bundle_exec_type(scope_dir: Path, slug: str, exec_type: str) -> None:
    """Forget *exec_type* for one installed bundle once its uninstall removed it (#3700).

    Raises ``ValueError`` when the record exists but cannot be read.
    """
    bundles = _read_strict(scope_dir)
    entry = bundles.get(slug)
    types = entry.get("exec_types") if isinstance(entry, dict) else None
    if not isinstance(types, list) or exec_type not in types:
        return
    remaining = [t for t in types if t != exec_type]
    retiring = [t for t in _retiring(entry) if t != exec_type]
    if not remaining:
        del bundles[slug]
    else:
        bundles[slug] = {k: v for k, v in entry.items() if k != "retiring"}
        bundles[slug]["exec_types"] = remaining
        if retiring:
            bundles[slug]["retiring"] = retiring
    _write(scope_dir, bundles)


def pending_bundles(
    scope_dir: Path, is_approved: Callable[[str, str], bool]
) -> list[PendingBundle]:
    """Return recorded bundles with a parked type *is_approved(key, type)* still refuses."""
    found: list[PendingBundle] = []
    for bundle in _recorded(scope_dir):
        still = tuple(t for t in bundle.exec_types if not is_approved(bundle.approval_key, t))
        if still:
            found.append(
                PendingBundle(bundle.slug, bundle.approval_key, still, bundle.policy_subjects)
            )
    return found


def recorded_bundle_keys(scope_dir: Path, owner: str) -> tuple[str, ...]:
    """Return the approval keys the last installs recorded for bundle *owner* (RA-025).

    *owner* is the bundle's package id (its MCP provenance token); a key
    names it before ``#`` (``<package>#<version>@sha256:<digest>``).
    """
    return tuple(
        bundle.approval_key
        for bundle in _recorded(scope_dir)
        if bundle.slug == owner or bundle.approval_key.split("#", 1)[0] == owner
    )


def bundle_grant_withdrawn(scope_dir: Path, owner: str, context: Any, exec_type: str) -> bool:
    """Whether a deny or revoke withdrew *exec_type* from bundle *owner* (RA-025, RA-041).

    The one baseline rule for a local bundle's services: a bundle is not in
    apm.yml, so its MCP and LSP servers stay on the lock's baseline until the
    exact bundle key its install recorded no longer grants the type. A bundle
    without a record keeps its baseline.
    """
    from apm_cli.security.trust import package_grants_type

    keys = recorded_bundle_keys(scope_dir, owner)
    return bool(keys) and not package_grants_type(context, keys, exec_type)


def recorded_bundle(scope_dir: Path, approval_key: str) -> PendingBundle | None:
    """Return the installed bundle whose last install printed exactly *approval_key* (#4437).

    The key binds the bundle's content digest, so a key with a wrong digest,
    or one a later install of changed bundle bytes replaced, matches nothing.
    """
    for bundle in _recorded(scope_dir):
        if bundle.approval_key == approval_key:
            return bundle
    return None
