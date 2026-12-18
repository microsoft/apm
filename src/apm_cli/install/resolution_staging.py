"""Rollback-scoped staging for dependency resolution writes."""

from __future__ import annotations

import contextlib
import os
import re
import threading
import uuid
from hashlib import sha256
from pathlib import Path

from filelock import FileLock, Timeout

from apm_cli.core.remediation import CASING_MIGRATION_SOURCE_MISSING
from apm_cli.utils.file_ops import robust_replace
from apm_cli.utils.path_security import ensure_path_within, safe_rmtree
from apm_cli.utils.realpath_win import release_held
from apm_cli.utils.staging_guard import STAGING_DIR_NAME

# Matches both the current 12-hex-char staging root name and the 32-hex-char
# (full uuid4().hex) name used before the MAX_PATH fix, so upgrading APM does
# not strand orphaned staging roots created by an older version (issue #2896).
_STAGING_NAME = re.compile(r"[0-9a-f]{12}|[0-9a-f]{32}")


def _publish_no_clobber(staged: Path, destination: Path) -> None:
    """Rename *staged* to *destination* only if nothing is there, in one atomic step.

    Windows ``rename`` never replaces; macOS has ``renamex_np(RENAME_EXCL)`` and
    Linux ``renameat2(RENAME_NOREPLACE)``. Without such a call the publish
    fails (the fast apply then rolls back and the full install runs).
    """
    if os.name == "nt":
        os.rename(staged, destination)
        return
    import ctypes
    import ctypes.util
    import errno
    import sys

    libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
    source, target = os.fsencode(staged), os.fsencode(destination)
    if sys.platform == "darwin" and hasattr(libc, "renamex_np"):
        result = libc.renamex_np(source, target, ctypes.c_uint(0x4))  # RENAME_EXCL
    elif sys.platform.startswith("linux") and hasattr(libc, "renameat2"):
        result = libc.renameat2(-100, source, -100, target, ctypes.c_uint(1))  # NOREPLACE
    else:
        raise OSError(errno.ENOSYS, "no atomic no-replace rename on this platform")
    if result != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), str(destination))


def _activity_lock(lock_path: Path) -> FileLock:
    """Another run's activity lock: releasing it never removes its file (Windows unlinks)."""
    if os.name == "nt":
        return FileLock(str(lock_path), preserve_lock_file=True)
    return FileLock(str(lock_path))


def _identity(path: Path) -> tuple[int, int] | None:
    try:
        info = os.lstat(path)
    except OSError:
        return None
    return (info.st_dev, info.st_ino)


class ResolutionStagingSession:
    """Track paths mutated during resolution and restore them on failure."""

    def __init__(self, apm_modules_dir: Path) -> None:
        """Create an empty staging session rooted below ``apm_modules``."""
        self._modules_dir = apm_modules_dir
        self._modules_existed = apm_modules_dir.exists()
        # Missing parents (``~/.apm`` at user scope) go with an empty rollback.
        self._missing_parents: list[Path] = []
        parent = apm_modules_dir.parent
        while not parent.exists() and parent != parent.parent:
            self._missing_parents.append(parent)
            parent = parent.parent
        # 12 hex chars (48 bits) is ample entropy for one install session and
        # keeps staged paths well clear of Windows MAX_PATH (issue #2896).
        self._staging_root = apm_modules_dir / STAGING_DIR_NAME / uuid.uuid4().hex[:12]
        self._staging_lock_path = self._staging_root.with_suffix(".lock")
        self._staging_lock: FileLock | None = None
        self._backups: dict[Path, Path | None] = {}
        # An earlier install's journals still unsettled when this session opens (#6403):
        # its replay may need any leftover backup, so none is reclaimed by content.
        from apm_cli.core.scope import workspace_marked

        self._replay_pending = workspace_marked(apm_modules_dir.parent)
        # Destinations a re-selection pass may replace once more (#6797, F1').
        self._reselected: set[Path] = set()
        self._replacement_by_destination: dict[Path, Path] = {}
        self._destination_by_replacement: dict[Path, Path] = {}
        self._relocations: list[tuple[Path, Path]] = []
        # No-clobber publications: rollback removes one only while it is still that directory.
        self._published: dict[Path, tuple[int, int]] = {}
        self._lock = threading.Lock()

    def prepare_path(self, path: Path) -> None:
        """Record *path* and preserve its pre-resolution contents if present."""
        resolved = ensure_path_within(path, self._modules_dir)
        with self._lock:
            if resolved in self._backups:
                return
            backup: Path | None = None
            if resolved.exists():
                self._acquire_staging_lock()
                # Opaque slots: a nested copy staged before its parent never
                # occupies the parent's backup path.
                backup = self._isolated_staging_path("backups", resolved)
                backup.parent.mkdir(parents=True, exist_ok=True)
                release_held(resolved)
                resolved.replace(backup)
            self._backups[resolved] = backup

    def prior_copy(self, path: Path) -> Path | None:
        """Where the copy *path* held before resolution is kept until commit or rollback."""
        try:
            resolved = ensure_path_within(path, self._modules_dir)
        except Exception:
            return None
        with self._lock:
            return self._backups.get(resolved)

    def owns_path(self, path: Path) -> bool:
        """Return whether this session already replaced, or is replacing, *path*.

        Several local sources can share one ``_local/<name>`` slot. The first
        one refreshes it during resolution; the download callback uses this to
        let the others reuse that copy instead of staging the slot twice (#3401).

        A reserved but unpublished slot still holds the previous live content,
        so this is only safe while callers serialise download-then-activate per
        slot. The resolver does so for local packages with one lock per install
        path (``APMDependencyResolver._local_materialization_locks``).
        """
        resolved = ensure_path_within(path, self._modules_dir)
        with self._lock:
            return resolved in self._backups or resolved in self._replacement_by_destination

    def prepare_replacement(self, path: Path) -> Path:
        """Return an isolated download path without disturbing *path*.

        A path :meth:`reselect` marked may replace this run's earlier copy (#6797).
        """
        resolved = ensure_path_within(path, self._modules_dir)
        replacement = self._isolated_staging_path("replacements", resolved)
        replacement = ensure_path_within(replacement, self._staging_root)
        with self._lock:
            if resolved in self._backups and resolved not in self._reselected:
                raise RuntimeError(f"Path is already staged for replacement: {resolved}")
            if resolved in self._replacement_by_destination:
                raise RuntimeError(f"Path already has a replacement in progress: {resolved}")
            self._acquire_staging_lock()
            if replacement.exists():
                safe_rmtree(replacement, self._staging_root)
            replacement.parent.mkdir(parents=True, exist_ok=True)
            self._replacement_by_destination[resolved] = replacement
            self._destination_by_replacement[replacement] = resolved
        from apm_cli.integration.skill_discovery import alias_package_root

        alias_package_root(replacement, resolved)  # its locked skills follow it (#5990)
        return replacement

    def publish_replacement(self, replacement: Path, *, clobber: bool = True) -> Path:
        """Activate a prepared replacement and return its live path.

        With ``clobber=False`` an existing destination is never backed up and
        replaced: the publish is atomic no-replace (:func:`_publish_no_clobber`)
        and fails with :class:`FileExistsError` instead.
        """
        from apm_cli.integration.skill_discovery import forget_walk

        staged = ensure_path_within(replacement, self._staging_root)
        with self._lock:
            resolved = self._destination_by_replacement.get(staged)
            if resolved is None:
                raise RuntimeError(f"Replacement path is not reserved by this session: {staged}")
            forget_walk()  # no walk outlives a publish; touches no file
            if resolved in self._backups:
                if resolved not in self._reselected:
                    raise RuntimeError(f"Path is already staged for replacement: {resolved}")
                return self._publish_reselection(staged, resolved)
            if not staged.exists():
                raise FileNotFoundError(f"Replacement path was not materialized: {staged}")
            if not clobber:
                resolved.parent.mkdir(parents=True, exist_ok=True)
                # The rename keeps the directory's identity: take it from the staged
                # copy, so a destination substituted after the rename is never ours.
                info = os.lstat(staged)
                release_held(resolved)
                _publish_no_clobber(staged, resolved)
                self._published[resolved] = (info.st_dev, info.st_ino)
                self._backups[resolved] = None  # rollback removes what this created
                self._replacement_by_destination.pop(resolved)
                self._destination_by_replacement.pop(staged)
                return resolved

            backup: Path | None = None
            if resolved.exists():
                backup = self._isolated_staging_path("backups", resolved)
                backup.parent.mkdir(parents=True, exist_ok=True)
                self._backups[resolved] = backup
                robust_replace(resolved, backup)
            else:
                self._backups[resolved] = None
            try:
                resolved.parent.mkdir(parents=True, exist_ok=True)
                robust_replace(staged, resolved)
            except BaseException as activation_error:
                if backup is not None and backup.exists() and not resolved.exists():
                    try:
                        robust_replace(backup, resolved)
                    except (OSError, ValueError) as recovery_error:
                        raise OSError(
                            f"Could not activate {staged} at {resolved}: {activation_error}. "
                            f"Could not restore prior package from {backup}: {recovery_error}. "
                            "Prior data is retained for recovery; close programs using these "
                            "paths and inspect the backup before retrying."
                        ) from activation_error
                raise
            self._replacement_by_destination.pop(resolved)
            self._destination_by_replacement.pop(staged)
            return resolved

    def reselect(self, path: Path) -> None:
        """Let a re-selection pass replace *path* once more (#6797, F1').

        Only a destination this session already published: its backup still holds
        the pre-install original, so a rollback restores that, never this pass's copy.
        """
        from apm_cli.core.scope import manifest_file
        from apm_cli.models.apm_package import invalidate_apm_yml_cache_entry

        resolved = ensure_path_within(path, self._modules_dir)
        with self._lock:
            if resolved in self._backups:
                self._reselected.add(resolved)
        # The lower release rewrites apm.yml at both paths within this run.
        for root in (resolved, self._isolated_staging_path("replacements", resolved)):
            invalidate_apm_yml_cache_entry(manifest_file(root))

    def _publish_reselection(self, staged: Path, resolved: Path) -> Path:
        """Swap this session's earlier copy at *resolved* for *staged* (lock held)."""
        if not staged.exists():
            raise FileNotFoundError(f"Replacement path was not materialized: {staged}")
        if resolved.exists():
            safe_rmtree(resolved, self._modules_dir)
        resolved.parent.mkdir(parents=True, exist_ok=True)
        robust_replace(staged, resolved)
        self._reselected.discard(resolved)
        self._replacement_by_destination.pop(resolved)
        self._destination_by_replacement.pop(staged)
        return resolved

    def discard_replacement(self, replacement: Path) -> None:
        """Discard a failed prepared replacement without touching the live path."""
        staged = ensure_path_within(replacement, self._staging_root)
        with self._lock:
            resolved = self._destination_by_replacement.get(staged)
            if resolved is None:
                return
            if staged.exists():
                safe_rmtree(staged, self._staging_root)
            self._replacement_by_destination.pop(resolved)
            self._destination_by_replacement.pop(staged)

    def relocate_path(self, source: Path, destination: Path) -> None:
        """Move one existing package path and journal the rename for rollback."""
        ensure_path_within(source, self._modules_dir)
        ensure_path_within(destination, self._modules_dir)
        with self._lock:
            if source.parts == destination.parts:
                return
            release_held(source)
            release_held(destination)
            if source.is_symlink():
                raise ValueError(
                    f"Refusing to migrate symlinked package directory: {source}. "
                    "Replace the symlink with the installed package and retry."
                )
            if not source.exists():
                raise FileNotFoundError(
                    f"Package directory disappeared before casing migration: {source}. "
                    f"{CASING_MIGRATION_SOURCE_MISSING.sentence()}"
                )
            if destination.exists():
                if not os.path.samefile(source, destination):
                    raise FileExistsError(
                        f"Package directory already exists at {destination}. "
                        "Inspect both case variants and remove the duplicate before retrying."
                    )
                self._replace_case_only(source, destination)
                self._relocations.append((source, destination))
                return
            destination.parent.mkdir(parents=True, exist_ok=True)
            source.replace(destination)
            self._relocations.append((source, destination))
            # A move into a case-variant parent can strand empty source
            # ancestors that later lookups count as a second package
            # directory; rollback recreates them via source.parent.mkdir().
            self._remove_empty_parents(source.parent)

    def commit(self) -> list[tuple[Path, str]]:
        """Discard preserved pre-resolution contents after successful validation."""
        cleanup_issues: list[tuple[Path, str]] = []
        with self._lock:
            # Deleting backups is irreversible. Never roll back to a partially
            # removed backup if post-validation disposal itself fails.
            self._backups.clear()
            self._replacement_by_destination.clear()
            self._destination_by_replacement.clear()
            self._relocations.clear()
            try:
                self._remove_staging_root()
            except (OSError, ValueError) as exc:
                cleanup_issues.append(
                    (self._staging_root, f"could not remove committed staging: {exc}")
                )
            finally:
                cleanup_issues.extend(self._release_staging_lock())
        return cleanup_issues

    def remove_abandoned_roots(self, *, reclaim_redeployed: bool = False) -> list[tuple[Path, str]]:
        """Remove inactive backups created by lock-aware APM versions.

        With *reclaim_redeployed* (only once this run committed), a dead run's obsolete
        backups (:meth:`_backups_obsolete`) go with its root and lock (#6403).
        """
        try:
            return self._remove_abandoned_staging_roots(reclaim_redeployed)
        except Exception as exc:
            return [
                (
                    self._staging_root.parent,
                    f"unexpected cleanup error: {exc}",
                )
            ]

    def rollback(self) -> list[tuple[Path, str]]:
        """Remove session-created paths and restore every replaced path."""
        from apm_cli.integration.skill_discovery import forget_walk

        forget_walk()  # restored trees are walked again
        cleanup_issues: list[tuple[Path, str]] = []
        blocked_paths: set[Path] = set()
        blocked_ancestors: set[Path] = set()

        def block_recovery(*paths: Path) -> None:
            for path in paths:
                blocked_paths.add(path)
                blocked_ancestors.update(path.parents)

        def defer_overlapping_recovery(recovery_path: Path, *paths: Path) -> bool:
            if not any(
                path in blocked_ancestors or not blocked_paths.isdisjoint((path, *path.parents))
                for path in paths
            ):
                return False
            # A deferred ancestor also blocks its other children: restoring them
            # now would consume backups that the ancestor's retry can overwrite.
            block_recovery(*paths)
            cleanup_issues.append(
                (
                    recovery_path,
                    f"deferred recovery of {paths[0]} because overlapping recovery failed; "
                    "preserve the retained data and resolve the reported obstruction first",
                )
            )
            return True

        release_held(self._modules_dir)  # rollback renames and deletes anywhere below
        with self._lock:
            for path, backup in reversed(self._backups.items()):
                if defer_overlapping_recovery(backup or path, path):
                    continue
                try:
                    if backup is not None and backup.exists():
                        if path.exists():
                            safe_rmtree(path, self._modules_dir)
                        path.parent.mkdir(parents=True, exist_ok=True)
                        backup.replace(path)
                    elif backup is None:
                        current = _identity(path)
                        if current is not None and current != self._published.get(path, current):
                            block_recovery(path)
                            cleanup_issues.append((path, "replaced after publish; left in place"))
                            continue
                        if path.exists():
                            safe_rmtree(path, self._modules_dir)
                        self._remove_empty_parents(path.parent)
                except (OSError, ValueError) as exc:
                    block_recovery(path)
                    cleanup_issues.append((backup or path, f"could not restore {path}: {exc}"))
            for source, destination in reversed(self._relocations):
                try:
                    recovery_paths = (
                        ensure_path_within(source, self._modules_dir),
                        ensure_path_within(destination, self._modules_dir),
                    )
                    if defer_overlapping_recovery(destination, *recovery_paths):
                        continue
                    if destination.exists():
                        source.parent.mkdir(parents=True, exist_ok=True)
                        if source.exists() and os.path.samefile(source, destination):
                            self._replace_case_only(destination, source)
                        else:
                            destination.replace(source)
                    self._remove_empty_parents(destination.parent)
                except (OSError, ValueError) as exc:
                    block_recovery(source, destination)
                    cleanup_issues.append((destination, f"could not restore {source}: {exc}"))
            try:
                # Never dispose of prior data after a failed restoration.
                if not cleanup_issues:
                    self._remove_staging_root()
            except (OSError, ValueError) as exc:
                cleanup_issues.append((self._staging_root, f"could not remove staging: {exc}"))
            finally:
                cleanup_issues.extend(self._release_staging_lock())
            cleanup_issues.extend(self.remove_created_modules_dir())
            try:
                for created in self._missing_parents:
                    if created.is_dir() and not any(created.iterdir()):
                        created.rmdir()
            except OSError as exc:
                cleanup_issues.append(
                    (self._modules_dir, f"could not remove empty directory: {exc}")
                )
            if not cleanup_issues:
                self._backups.clear()
                self._replacement_by_destination.clear()
                self._destination_by_replacement.clear()
                self._relocations.clear()
        return cleanup_issues

    def remove_created_modules_dir(self) -> list[tuple[Path, str]]:
        """Remove ``apm_modules`` when this session created it and it is still empty."""
        try:
            if (
                not self._modules_existed
                and self._modules_dir.is_dir()
                and not self._modules_dir.is_symlink()
                and not any(self._modules_dir.iterdir())
            ):
                release_held(self._modules_dir)
                self._modules_dir.rmdir()
        except OSError as exc:
            return [(self._modules_dir, f"could not remove empty directory: {exc}")]
        return []

    def _remove_empty_parents(self, path: Path) -> None:
        """Remove empty migration-created parents below ``apm_modules``."""
        ensure_path_within(path, self._modules_dir)
        while path != self._modules_dir and path.exists() and not any(path.iterdir()):
            release_held(path)
            path.rmdir()
            path = path.parent

    def _isolated_staging_path(self, bucket: str, destination: Path) -> Path:
        """Return an opaque slot so nested destinations never overlap."""
        modules = ensure_path_within(self._modules_dir, self._modules_dir)
        relative = destination.relative_to(modules).as_posix().encode("utf-8")
        # 16 hex chars (64 bits) of the digest is enough to make collisions
        # between the destinations staged in one session negligible, while
        # keeping staged paths well clear of Windows MAX_PATH (issue #2896).
        slot = sha256(relative).hexdigest()[:16]
        return self._staging_root / bucket / slot

    @staticmethod
    def _replace_case_only(source: Path, destination: Path) -> None:
        """Rename an entry through a sibling so case-insensitive filesystems update spelling."""
        release_held(source)
        try:
            source.replace(destination)
            if any(child.name == destination.name for child in destination.parent.iterdir()):
                return
        except OSError:
            if not source.exists() and destination.exists():
                return
        temporary = source.with_name(f".apm-case-migration-{uuid.uuid4().hex}")
        source.replace(temporary)
        try:
            temporary.replace(destination)
        except BaseException:
            temporary.replace(source)
            raise

    def _remove_staging_root(self) -> None:
        if self._staging_root.exists():
            safe_rmtree(self._staging_root, self._modules_dir)
        staging_parent = self._staging_root.parent
        if staging_parent.exists() and not any(staging_parent.iterdir()):
            with contextlib.suppress(OSError):
                staging_parent.rmdir()

    def _acquire_staging_lock(self) -> None:
        """Mark this session active before preserving any package contents."""
        if self._staging_lock is not None:
            return
        staging_parent = self._staging_root.parent
        ensure_path_within(staging_parent, self._modules_dir)
        staging_parent.mkdir(parents=True, exist_ok=True)
        ensure_path_within(self._staging_lock_path, staging_parent)
        if self._staging_lock_path.is_symlink():
            raise ValueError(f"Refusing symlinked staging lock: {self._staging_lock_path}")
        lock = FileLock(str(self._staging_lock_path), thread_local=False)
        lock.acquire(timeout=0)
        self._staging_lock = lock

    def _release_staging_lock(self) -> list[tuple[Path, str]]:
        """Release and remove this session's staging activity marker."""
        if self._staging_lock is None:
            return []
        try:
            self._staging_lock.release()
        except Exception as exc:
            self._staging_lock = None
            return [(self._staging_lock_path, f"could not release activity lock: {exc}")]
        self._staging_lock = None
        try:
            ensure_path_within(self._staging_lock_path, self._staging_root.parent)
            self._staging_lock_path.unlink(missing_ok=True)
        except (OSError, ValueError) as exc:
            return [(self._staging_lock_path, f"could not remove activity lock: {exc}")]
        staging_parent = self._staging_root.parent
        try:
            if staging_parent.exists() and not any(staging_parent.iterdir()):
                staging_parent.rmdir()
        except OSError as exc:
            return [(staging_parent, f"could not remove empty staging directory: {exc}")]
        return []

    def _backups_obsolete(self, backups: Path, committed: list) -> bool:
        """Whether every backup slot under *backups* is obsolete once this run committed.

        A slot is the digest of its destination below ``apm_modules``
        (:meth:`_isolated_staging_path`). When the committed lockfile records a package
        at that exact destination, at any depth, the slot is obsolete only if the bytes
        there match the row's ``content_hash``: validated redeployment, never a folder
        that merely exists, such as the ancestor of a nested package (#7004 review).
        A slot no lock row names (#6403, a since-removed package) is obsolete when no
        earlier install's replay is pending and its content matches no committed
        ``content_hash``: a pre-commit kill's slot still holds a locked package and
        stays. Nothing is reclaimed when the lockfile cannot be read. *committed*
        memoizes that read for one sweep.
        """
        try:
            slots = {entry.name for entry in backups.iterdir()}
        except OSError:
            return False
        if not slots:
            return True  # killed between the folder and the first move: nothing to lose
        if not committed:
            committed.append(self._committed_packages())
        if committed[0] is None:
            return False
        redeployed, held = committed[0]
        leftover = slots - redeployed.keys()
        if not all(redeployed[slot]() for slot in slots - leftover):
            return False  # a locked destination whose bytes do not match: its backup stays
        if not leftover:
            return True
        if self._replay_pending:
            return False
        return not any(held(backups / slot) for slot in leftover)

    def _committed_packages(self):
        """The committed lockfile as two probes, or ``None`` when it cannot be read.

        ``redeployed`` maps the slot of each locked package's destination to a check that
        the bytes there match the row's ``content_hash`` (a row without one never
        matches); ``held`` asks whether a backup holds any locked package by content.
        Cost: one lockfile read and one path digest per row, then one package digest per
        leftover slot and hash stream, only when leftover backups exist (no
        ``apm_modules`` walk).
        """
        from apm_cli.deps.carried_license import carried_license_paths
        from apm_cli.deps.lockfile import LockFile, get_lockfile_path
        from apm_cli.utils.content_hash import compute_package_hash

        try:
            lock = LockFile.read(get_lockfile_path(self._modules_dir.parent))
        except Exception:
            return None
        if lock is None:
            return None
        rows = [dep for dep in lock.dependencies.values() if dep.content_hash]

        def digest(dep, folder: Path) -> str:
            exclude = carried_license_paths(getattr(dep, "carried_licenses", None) or ())
            framed = getattr(dep, "content_hash_framed", True)
            return compute_package_hash(folder, exclude=exclude, framed=framed)

        def matches(dep, destination: Path) -> bool:
            if not dep.content_hash or destination.is_symlink() or not destination.is_dir():
                return False
            try:
                return digest(dep, destination) == dep.content_hash
            except Exception:
                return False  # unreadable: never proven redeployed

        def held(slot: Path) -> bool:
            seen: dict[tuple, str] = {}
            for dep in rows:
                exclude = carried_license_paths(getattr(dep, "carried_licenses", None) or ())
                stream = (getattr(dep, "content_hash_framed", True), tuple(sorted(exclude)))
                try:
                    if stream not in seen:
                        seen[stream] = digest(dep, slot)
                except Exception:
                    return True  # unreadable: never proven obsolete
                if seen[stream] == dep.content_hash:
                    return True
            return False

        modules = ensure_path_within(self._modules_dir, self._modules_dir)

        def destination_of(dep) -> Path | None:
            try:
                destination = dep.to_dependency_ref().get_install_path(modules)
                ensure_path_within(destination, modules)
            except Exception:
                return None  # no destination below apm_modules: nothing to vouch for
            return destination

        redeployed = {}
        for dep in lock.dependencies.values():
            destination = destination_of(dep)
            if destination is not None:
                relative = destination.relative_to(modules).as_posix().encode("utf-8")
                slot = sha256(relative).hexdigest()[:16]
                redeployed[slot] = lambda dep=dep, destination=destination: matches(
                    dep, destination
                )
        return redeployed, held

    def _remove_abandoned_staging_roots(
        self, reclaim_redeployed: bool = False
    ) -> list[tuple[Path, str]]:
        """Remove inactive, APM-named staging roots left by earlier runs."""
        issues: list[tuple[Path, str]] = []
        committed: list = []  # the committed lockfile's probes, read once on need
        staging_parent = self._staging_root.parent
        if not staging_parent.is_dir() or staging_parent.is_symlink():
            return issues
        try:
            ensure_path_within(staging_parent, self._modules_dir)
            candidates = list(staging_parent.iterdir())
        except (OSError, ValueError) as exc:
            return [(staging_parent, f"could not inspect staging directory: {exc}")]
        for candidate in candidates:
            if (
                candidate != self._staging_lock_path
                and candidate.suffix == ".lock"
                and _STAGING_NAME.fullmatch(candidate.stem) is not None
                and candidate.is_file()
                and not candidate.is_symlink()
                and not candidate.with_suffix("").exists()
            ):
                orphan_lock = _activity_lock(candidate)
                try:
                    orphan_lock.acquire(timeout=0)
                except (OSError, Timeout):
                    continue
                try:
                    issues.append(
                        (
                            candidate,
                            "orphaned activity lock remains without a staging directory",
                        )
                    )
                finally:
                    with contextlib.suppress(Exception):
                        orphan_lock.release()
                continue
            if (
                candidate == self._staging_root
                or _STAGING_NAME.fullmatch(candidate.name) is None
                or candidate.is_symlink()
                or not candidate.is_dir()
            ):
                continue
            lock_path = candidate.with_suffix(".lock")
            if not lock_path.exists():
                issues.append(
                    (
                        candidate,
                        "legacy backup has no activity lock and may belong to a running install",
                    )
                )
                continue
            if lock_path.is_symlink() or not lock_path.is_file():
                issues.append((candidate, "activity lock is not a regular file"))
                continue
            try:
                ensure_path_within(lock_path, staging_parent)
                candidate_lock = _activity_lock(lock_path)
                candidate_lock.acquire(timeout=0)
            except (OSError, Timeout, ValueError):
                continue
            # A root that stays (its backups needed, or its delete failed) keeps its activity
            # lock: without it every later install would name it a legacy backup that may
            # belong to a running one.
            kept = True
            try:
                backups = candidate / "backups"
                if backups.exists() and not (
                    reclaim_redeployed and self._backups_obsolete(backups, committed)
                ):
                    issues.append(
                        (
                            candidate,
                            "prior package backups remain; inspect and recover before deleting",
                        )
                    )
                    continue
                safe_rmtree(candidate, staging_parent)
                kept = False
            except (OSError, ValueError) as exc:
                issues.append((candidate, f"could not remove backup: {exc}"))
                continue
            finally:
                try:
                    candidate_lock.release()
                except Exception as exc:
                    issues.append((lock_path, f"could not release cleanup lock: {exc}"))
                else:
                    try:
                        if not kept:
                            lock_path.unlink(missing_ok=True)
                    except OSError as exc:
                        issues.append((lock_path, f"could not remove cleanup lock: {exc}"))
        with contextlib.suppress(OSError):
            if not any(staging_parent.iterdir()):
                staging_parent.rmdir()
        return issues
