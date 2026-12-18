"""Compare resolved marketplace catalog commits with ``apm.lock.yaml`` (#5763).

Curators publish a catalog from a reviewed lockfile. Before ``apm pack``
writes a catalog, each remote Git entry's resolved commit is compared with
the one lock row for the same host, repository and subdirectory. The check
reads only the already-resolved catalog and the lockfile on disk: it never
fetches, never rewrites the lockfile and never changes catalog output.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from ..core.remediation import PACK_LOCK_COMMIT_RELOCK, PACK_LOCK_COMMIT_UNVERIFIED
from ..utils.github_host import default_host, is_full_commit_sha

if TYPE_CHECKING:
    from ..deps.lockfile import LockedDependency
    from .builder import ResolvedPackage
    from .yml_schema import PackageEntry

logger = logging.getLogger(__name__)

VERIFIED = "verified"
MISMATCH = "mismatch"
LOCAL = "local"
ARCHIVE_ONLY = "archive_only"
NO_LOCK_ROW = "no_lock_row"
AMBIGUOUS = "ambiguous"
NO_LOCK_COMMIT = "no_lock_commit"
NO_CATALOG_COMMIT = "no_catalog_commit"
LOCK_UNREADABLE = "lock_unreadable"

# Statuses that never fail --strict-lock: there is no Git commit to compare.
_EXEMPT = frozenset({LOCAL, ARCHIVE_ONLY})
_SHORT = 12


@dataclass(frozen=True)
class LockCheckEntry:
    """The lock comparison outcome for one catalog entry."""

    package: str
    status: str
    identity: str = ""
    catalog_commit: str | None = None
    lock_commit: str | None = None
    matches: int = 0

    @property
    def verified(self) -> bool:
        """Whether the catalog commit equals the one matching lock commit."""
        return self.status == VERIFIED

    @property
    def strict_failure(self) -> bool:
        """Whether ``--strict-lock`` refuses this entry."""
        return self.status not in _EXEMPT and self.status != VERIFIED

    def to_json_dict(self) -> dict[str, Any]:
        """Serialize the outcome for ``apm pack --json``."""
        return {
            "package": self.package,
            "status": self.status,
            "source": self.identity or None,
            "catalog_commit": self.catalog_commit,
            "lock_commit": self.lock_commit,
        }


@dataclass(frozen=True)
class LockCheckReport:
    """Every catalog entry's lock comparison for one ``apm pack`` run."""

    entries: tuple[LockCheckEntry, ...] = ()
    lockfile: str = "apm.lock.yaml"
    lockfile_found: bool = False

    @property
    def mismatches(self) -> tuple[LockCheckEntry, ...]:
        """Entries whose catalog commit differs from the locked commit."""
        return tuple(entry for entry in self.entries if entry.status == MISMATCH)

    @property
    def not_verified(self) -> tuple[LockCheckEntry, ...]:
        """Entries with nothing comparable (no usable lock row or no Git commit)."""
        return tuple(entry for entry in self.entries if entry.status not in {VERIFIED, MISMATCH})

    @property
    def strict_failures(self) -> tuple[LockCheckEntry, ...]:
        """Entries ``--strict-lock`` refuses: mismatched or unverifiable remote Git."""
        return tuple(entry for entry in self.entries if entry.strict_failure)

    @property
    def warnings(self) -> tuple[str, ...]:
        """One actionable warning per mismatched entry."""
        return tuple(self.mismatch_message(entry) for entry in self.mismatches)

    def mismatch_message(self, entry: LockCheckEntry) -> str:
        """Name the entry, both commits, and how to pin or review the change."""
        lock = entry.lock_commit or ""
        catalog = entry.catalog_commit or ""
        relock = PACK_LOCK_COMMIT_RELOCK.bind(
            change=f"{lock[:_SHORT]}..{catalog[:_SHORT]}", commit=catalog[:_SHORT]
        )
        return (
            f"Package '{entry.package}' ({entry.identity}): catalog commit {catalog} "
            f"differs from {self.lockfile} commit {lock}. To keep the reviewed commit, "
            f"set 'ref: {lock}' on this marketplace entry; to ship the new one, "
            f"{relock.clause()}."
        )

    def reason(self, entry: LockCheckEntry) -> str:
        """Explain why *entry* is not verified."""
        if entry.status == LOCAL:
            return "local path, no Git commit"
        if entry.status == ARCHIVE_ONLY:
            return f"{self.lockfile} pins an archive hash, not a commit"
        if entry.status == AMBIGUOUS:
            return f"{entry.matches} {self.lockfile} rows match {entry.identity}"
        if entry.status == NO_LOCK_COMMIT:
            return f"its {self.lockfile} row records no commit"
        if entry.status == NO_CATALOG_COMMIT:
            return "the catalog has no full commit SHA"
        if entry.status == LOCK_UNREADABLE:
            return f"{self.lockfile} could not be read"
        if not self.lockfile_found:
            return "no apm.lock.yaml in this project"
        return f"no {self.lockfile} row for {entry.identity}"

    def failure_message(self, entry: LockCheckEntry) -> str:
        """Return the ``--strict-lock`` error line for *entry*."""
        if entry.status == MISMATCH:
            return self.mismatch_message(entry)
        return (
            f"Package '{entry.package}' ({entry.identity}): cannot verify catalog commit "
            f"{entry.catalog_commit or '<none>'}: {self.reason(entry)}. To verify it, "
            f"{PACK_LOCK_COMMIT_UNVERIFIED.clause()}, or pack without --strict-lock."
        )

    def summary(self) -> str | None:
        """One info line naming the entries that were not verified."""
        pending = self.not_verified
        if not pending:
            return None
        verified = sum(1 for entry in self.entries if entry.verified)
        names = ", ".join(entry.package for entry in pending)
        return (
            f"Lockfile commit check: {verified} verified, {len(pending)} not verified "
            f"({names}). Use --verbose for reasons."
        )

    def to_json_dict(self) -> dict[str, Any]:
        """Serialize the report for ``apm pack --json``."""
        return {
            "lockfile": self.lockfile if self.lockfile_found else None,
            "verified": [entry.package for entry in self.entries if entry.verified],
            "mismatched": [entry.package for entry in self.mismatches],
            "not_verified": [entry.package for entry in self.not_verified],
            "entries": [entry.to_json_dict() for entry in self.entries],
        }


def _split_host(host: str) -> tuple[str, int | None]:
    """Split ``host[:port]`` (e.g. a ported ``GITHUB_HOST``) into its parts."""
    parsed = urlsplit(f"//{host.strip()}")
    try:
        port = parsed.port
    except ValueError:
        port = None
    return (parsed.hostname or host.strip().lower()), port


def _catalog_port(pkg: ResolvedPackage) -> int | None:
    """Return the port a remote catalog source names, if any."""
    if not pkg.source_url:
        return None
    from ..models.dependency.reference import DependencyReference

    try:
        return DependencyReference.parse(pkg.source_url).port
    except Exception:
        return None


def _clean_subdir(subdir: str | None) -> str | None:
    text = (subdir or "").replace("\\", "/").strip("/")
    while text.startswith("./"):
        text = text[2:]
    return text or None


def _catalog_key(pkg: ResolvedPackage) -> tuple[str, str]:
    """Return ``(port-blind key, display identity)`` for a remote catalog entry."""
    from ..models.dependency.identity import build_dependency_unique_key, canonical_dependency_key

    host, _port = _split_host(pkg.host or default_host() or "github.com")
    subdir = _clean_subdir(pkg.subdir)
    key = build_dependency_unique_key(
        pkg.source_repo,
        host=host,
        is_virtual=subdir is not None,
        virtual_path=subdir,
    )
    identity = "/".join(part for part in (host, pkg.source_repo, subdir) if part)
    return canonical_dependency_key(key), identity


def _row_key(row: LockedDependency) -> str:
    """Return a lock row's port-blind identity in canonical form."""
    from ..models.dependency.identity import (
        build_port_blind_dependency_key,
        canonical_dependency_key,
    )

    if row.is_virtual and row.virtual_path:
        row = replace(row, virtual_path=_clean_subdir(row.virtual_path))
    return canonical_dependency_key(build_port_blind_dependency_key(row))


def _row_subdir(row: LockedDependency) -> str | None:
    """Return a lock row's normalized subdirectory, kept apart from the flat key.

    ``group/repo`` + ``sub`` and repository ``group/repo/sub`` share one key.
    """
    return _clean_subdir(row.virtual_path) if row.is_virtual else None


def _compare(
    pkg: ResolvedPackage,
    rows: Sequence[LockedDependency],
) -> LockCheckEntry:
    """Compare one remote catalog entry with its lock rows."""
    key, identity = _catalog_key(pkg)
    port = _catalog_port(pkg)
    subdir = _clean_subdir(pkg.subdir)
    matches = [
        row
        for row in rows
        if _row_key(row) == key
        and _row_subdir(row) == subdir
        and (port is None or row.port == port)
    ]
    raw_commit = pkg.commit_sha or pkg.sha
    catalog_commit = raw_commit.lower() if is_full_commit_sha(raw_commit) else None
    entry = LockCheckEntry(
        package=pkg.name,
        status=NO_LOCK_ROW,
        identity=identity,
        catalog_commit=catalog_commit or raw_commit or None,
        matches=len(matches),
    )
    if not matches:
        return entry
    if len(matches) > 1:
        return replace(entry, status=AMBIGUOUS)
    row = matches[0]
    if row.source == "registry":
        return replace(entry, status=ARCHIVE_ONLY)
    raw_lock = row.resolved_commit if isinstance(row.resolved_commit, str) else None
    lock_commit = (raw_lock or "").lower()
    if not is_full_commit_sha(lock_commit):
        return replace(entry, status=NO_LOCK_COMMIT, lock_commit=raw_lock or None)
    entry = replace(entry, lock_commit=lock_commit)
    if catalog_commit is None:
        return replace(entry, status=NO_CATALOG_COMMIT)
    return replace(entry, status=VERIFIED if catalog_commit == lock_commit else MISMATCH)


def _read_rows(project_root: Path) -> tuple[str, bool, list[LockedDependency] | None]:
    """Read every lock row, duplicates included, without migrating a legacy lockfile.

    ``LockFile.read`` validates the file but keys rows by identity, so a later
    row with the same key replaces an earlier one. The rows are rebuilt from
    the validated document so duplicate identities stay visible as ambiguous.
    Returns ``(lockfile name, found, rows)``; *rows* is ``None`` when the
    lockfile exists but cannot be read.
    """
    from ..deps.lockfile import LockedDependency, LockFile, resolve_lockfile_path_for_read
    from ..deps.lockfile_container import parse_lockfile_text
    from ..deps.lockfile_regular import read_lockfile_text

    path = resolve_lockfile_path_for_read(project_root, read_only=True)
    if not path.is_file():
        return path.name, False, []
    try:
        if LockFile.read(path) is None:
            return path.name, False, []
        document = parse_lockfile_text(read_lockfile_text(path))
        raw_rows = document.get("dependencies") or []
        rows = [LockedDependency.from_dict(row) for row in raw_rows]
    except Exception:
        logger.debug("Could not read %s for the catalog commit check", path, exc_info=True)
        return path.name, True, None
    return path.name, True, [row for row in rows if row.source != "local"]


def check_catalog_against_lock(
    project_root: Path,
    packages: Iterable[PackageEntry],
    resolved: Iterable[ResolvedPackage],
) -> LockCheckReport:
    """Compare every resolved catalog entry with ``apm.lock.yaml``.

    Local entries and entries locked by an archive hash have no commit to
    compare and are reported, never failed. Missing or ambiguous lock rows
    never count as a match.
    """
    local_names = {entry.name for entry in packages if entry.is_local}
    resolved = tuple(resolved)
    if not resolved:
        return LockCheckReport()
    lockfile, found, rows = _read_rows(project_root)
    entries: list[LockCheckEntry] = []
    for pkg in resolved:
        if pkg.name in local_names:
            entries.append(
                LockCheckEntry(package=pkg.name, status=LOCAL, identity=pkg.subdir or "")
            )
        elif rows is None:
            _key, identity = _catalog_key(pkg)
            entries.append(
                LockCheckEntry(
                    package=pkg.name,
                    status=LOCK_UNREADABLE,
                    identity=identity,
                    catalog_commit=pkg.commit_sha or pkg.sha or None,
                )
            )
        else:
            entries.append(_compare(pkg, rows))
    return LockCheckReport(entries=tuple(entries), lockfile=lockfile, lockfile_found=found)
