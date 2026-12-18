"""Leaf types and helpers for the uninstall engine: errors, loggers and selection records.

Moved verbatim from ``engine.py`` for file-length headroom; ``engine``
re-exports every name, so callers keep importing from there.
"""

from dataclasses import dataclass
from pathlib import PureWindowsPath
from typing import TYPE_CHECKING

from apm_cli.core.remediation import (
    LOCAL_DEPENDENCY_UNRESOLVED,
    MCP_DEPENDENCY_DECLARED,
)

from ...core.command_logger import CommandLogger
from ...deps.lockfile import LockFile
from ...integration.mcp_config_view import BUNDLE_MCP_OWNER_PREFIX
from ...models.apm_package import DependencyReference

if TYPE_CHECKING:
    pass


class KeptEditedMcpEntries(RuntimeError):
    """User-edited MCP entries a removal kept in their file and released (#4864)."""

    def __init__(self, runtime: str, entries: set[tuple[str, str]]) -> None:
        from apm_cli.install.mcp.retirement import kept_edits_note

        #: The one [!] Kept line a converged removal prints (QL ruling (1)).
        self.note = kept_edits_note(runtime, entries)
        super().__init__(self.note.rstrip("."))


class MCPUninstallCleanupError(RuntimeError):
    """Aggregate target-specific MCP cleanup failures."""

    def __init__(self, failures: list[tuple[str, Exception]]) -> None:
        self.failures = tuple(failures)
        #: Every failure already names its one remedy (a kept entry's), so the
        #: caller adds none of its own (#4864 R-U).
        #: Every failure is a user-edited entry kept and released (#4864): the removal
        #: converged, so the caller names each once and exits 0 (QL ruling (1)).
        self.released_only = bool(failures) and all(
            isinstance(error, KeptEditedMcpEntries) for _runtime, error in failures
        )
        self.remedied = self.released_only or all(
            _names_kept_remedy(error) for _runtime, error in failures
        )
        noun = "target" if len(failures) == 1 else "targets"
        details = "; ".join(f"{runtime}: {error}" for runtime, error in failures)
        super().__init__(f"MCP cleanup failed for {len(failures)} {noun}: {details}")


def warn_released_only(error: BaseException, logger: CommandLogger) -> bool:
    """A removal that only kept and released proven user edits converged (QL (1)):
    name each once as a warning and report True; any other failure returns False."""
    if not getattr(error, "released_only", False):
        return False
    for _runtime, kept in error.failures:
        logger.warning(kept.note)
    return True


def _names_kept_remedy(error: Exception) -> bool:
    from apm_cli.core.remediation import KEPT_MCP_ENTRY_UNPROVEN

    return KEPT_MCP_ENTRY_UNPROVEN.fixes_promise in str(error)


def _count_noun(count: int, singular: str, plural: str | None = None) -> str:
    """Return ``count`` with a correctly pluralized noun (``1 file``, ``2 files``)."""
    return f"{count} {singular if count == 1 else (plural or singular + 's')}"


def _is_host_local_spelling(local_path: str) -> bool:
    """Return whether a declared local path names a machine-specific location."""
    return local_path.startswith(("/", "\\", "~")) or bool(PureWindowsPath(local_path).drive)


def _progress_once(logger, printed: set[str], message: str, **kwargs) -> None:
    """Print a removal line once per run (#4331).

    Two declarations of one package share a public label, so their removal
    lines are identical; each distinct line prints once.
    """
    if message in printed:
        return
    printed.add(message)
    logger.progress(message, **kwargs)


def _is_private_local_identity(value: str) -> bool:
    """Return whether a diagnostic identity can expose a declared local path."""
    return value.startswith(("local:", "_local/")) or DependencyReference.is_local_path(value)


class _LocalRefreshLogger:
    """Redact declared source paths from local re-materialization failures."""

    def __init__(self, logger: CommandLogger, package_label: str) -> None:
        self._logger = logger
        self._package_label = package_label
        self.failed = False

    def error(self, _message: str) -> None:
        """Report a safe, actionable local refresh failure."""
        self.failed = True
        self._logger.error(
            f"Failed to refresh {self._package_label} from its declared local path. "
            f"{LOCAL_DEPENDENCY_UNRESOLVED.sentence()}"
        )


class LocalSurvivorRefreshError(RuntimeError):
    """Raised when a shared local install slot cannot preserve its survivors."""


def _warn_reachability_incomplete(reachability, logger):
    """Emit exactly one bounded warning when reachability could not be verified.

    Fires at most once per ``_uninstall_orphan_decision`` call regardless of
    how many manifests were unverifiable during the walk -- the per-node
    detail is confined to ``--verbose`` so the always-shown message stays
    a single, bounded line.
    """
    logger.warning(
        f"Skipped transitive dependency cleanup -- {len(reachability.unverifiable)} "
        "package manifest(s) could not be verified. Keeping all transitive "
        "dependencies as a precaution."
    )
    if not logger.verbose:
        logger.info("Run with --verbose to see which manifest(s) failed.")
    logger.info("Fix or restore the affected manifest(s), then re-run to complete cleanup.")
    for pkg_id, reason in reachability.unverifiable:
        if _is_private_local_identity(pkg_id):
            logger.verbose_detail("    local dependency: package manifest could not be verified")
        else:
            logger.verbose_detail(f"    {pkg_id}: {reason}")


def _mcp_server_hint(name: str, lockfile: "LockFile | None") -> str | None:
    """Route an MCP server name to the command that removes it (#3994).

    ``apm uninstall`` selects packages; an MCP server leaves with its
    declaration: the root manifest, the package that brings it in, or the
    local bundle that installed it.
    """
    if lockfile is None or name not in lockfile.mcp_servers:
        return None
    owner = lockfile.mcp_config_provenance.get(name)
    if isinstance(owner, str) and owner.startswith(BUNDLE_MCP_OWNER_PREFIX):
        return (
            f"'{name}' is an MCP server from a local bundle; "
            "'apm uninstall' cannot remove local-bundle content yet (tracked in #3887)."
        )
    if isinstance(owner, str) and owner:
        return (
            f"'{name}' is an MCP server brought in by package '{owner}'. "
            "Uninstall that package to remove it."
        )
    return (
        f"'{name}' is an MCP server, not a package. "
        f"{MCP_DEPENDENCY_DECLARED.bind(name=name).sentence()}"
    )


class _DiscardSelectionLogger:
    """Drop uninstall-worded selection diagnostics; read-only callers word their own."""

    verbose = False

    def error(self, *_args, **_kwargs) -> None:
        return None

    def warning(self, *_args, **_kwargs) -> None:
        return None

    def progress(self, *_args, **_kwargs) -> None:
        return None

    def verbose_detail(self, *_args, **_kwargs) -> None:
        return None


@dataclass(frozen=True)
class InstalledLockSelection:
    """The lock row a read-only identifier selects.

    ``installed_via`` names the marketplace the row was installed from when a
    ``plugin@marketplace`` identifier matched it through uninstall's
    provenance-mismatch fallback, so the caller can say so instead of
    auditing a different marketplace's plugin silently.
    """

    key: str
    installed_via: str | None = None


class _SurvivorRebuildLogger:
    """Logger for the survivor rebuild after an uninstall (#4160, #4219).

    Survivors are redeployed from their recorded selection, so their
    per-primitive integration lines carry no news and no package header:
    they are dropped. Warnings and errors pass through unchanged.
    """

    def __init__(self, logger: CommandLogger) -> None:
        self._logger = logger

    def tree_item(self, _message: str) -> None:
        return None

    def __getattr__(self, name: str):
        return getattr(self._logger, name)
