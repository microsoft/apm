"""Centralized security scanning gate for all APM commands.

Every command that reads or writes files passes through SecurityGate
instead of reimplementing scan→classify→decide→report inline.
Commands declare *intent* via ScanPolicy; the gate handles the rest.
"""

from __future__ import annotations

import os
import re
from collections.abc import Collection
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from ..core.remediation import HIDDEN_CHARACTERS_FLAGGED
from ..utils.path_security import (
    PathTraversalError,
    ensure_path_within,
    has_symlink_component,
    is_link_stat,
    validate_path_segments,
)
from ..utils.paths import portable_relpath
from .content_scanner import ContentScanner, ScanFinding

# ---------------------------------------------------------------------------
# Policy & Verdict
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ScanPolicy:
    """Declares how a command handles security findings.

    Attributes:
        on_critical: ``"block"`` exits / blocks deployment,
                     ``"warn"`` continues with a warning,
                     ``"ignore"`` collects findings silently.
        force_overrides: When True, ``--force`` downgrades ``block`` to ``warn``.
    """

    on_critical: Literal["block", "warn", "ignore"] = "block"
    force_overrides: bool = True

    def effective_block(self, force: bool) -> bool:
        """Return True when this policy would block deployment."""
        return self.on_critical == "block" and not (self.force_overrides and force)


# Pre-built policies — import these instead of constructing ad-hoc ones.
BLOCK_POLICY = ScanPolicy(on_critical="block", force_overrides=True)
WARN_POLICY = ScanPolicy(on_critical="warn", force_overrides=False)
REPORT_POLICY = ScanPolicy(on_critical="ignore", force_overrides=False)


@dataclass(frozen=True)
class ScanVerdict:
    """Result of a SecurityGate check."""

    findings_by_file: dict[str, list[ScanFinding]] = field(default_factory=dict)
    has_critical: bool = False
    should_block: bool = False
    critical_count: int = 0
    warning_count: int = 0
    files_scanned: int = 0
    scanned_files: frozenset[str] = frozenset()

    @property
    def has_findings(self) -> bool:
        return bool(self.findings_by_file)

    @property
    def all_findings(self) -> list[ScanFinding]:
        """Flatten findings across all files."""
        return [f for ff in self.findings_by_file.values() for f in ff]


# ---------------------------------------------------------------------------
# Gate
# ---------------------------------------------------------------------------


class SecurityGate:
    """Single entry point for security scanning across all commands."""

    @staticmethod
    def scan_files(
        root: Path,
        *,
        policy: ScanPolicy = BLOCK_POLICY,
        force: bool = False,
        path_filter=None,
        paths: Collection[str] | None = None,
    ) -> ScanVerdict:
        """Walk *root*, scan accepted regular files, and return a verdict.

        Symlinks are never followed (``followlinks=False``, ``is_symlink()``).
        When provided, *path_filter* receives a portable source-relative path
        and selects the files included in the findings report.
        When *paths* is provided, scan only those portable root-relative files
        instead of walking *root*. Other callers retain the generic walk.
        """
        findings_by_file: dict[str, list[ScanFinding]] = {}
        scanned_files: set[str] = set()

        if paths is not None:
            candidates = (_explicit_scan_candidate(root, relative) for relative in sorted(paths))
            return SecurityGate._scan_candidates(
                candidates,
                root,
                findings_by_file,
                scanned_files,
                policy,
                force,
            )

        for dirpath, _dirs, filenames in os.walk(root, followlinks=False):
            for fname in filenames:
                fpath = Path(dirpath) / fname
                if fpath.is_symlink():
                    continue
                rel = portable_relpath(fpath, root)
                if path_filter is not None and not path_filter(rel):
                    continue
                scanned_files.add(rel)
                try:
                    file_findings = ContentScanner.scan_file(fpath)
                except OSError:
                    continue
                if file_findings:
                    findings_by_file[rel] = file_findings

        return SecurityGate._build_verdict(
            findings_by_file,
            len(scanned_files),
            policy,
            force,
            scanned_files=frozenset(scanned_files),
        )

    @staticmethod
    def _scan_candidates(
        candidates,
        root: Path,
        findings_by_file: dict[str, list[ScanFinding]],
        scanned_files: set[str],
        policy: ScanPolicy,
        force: bool,
    ) -> ScanVerdict:
        """Scan explicit source paths without traversing unrelated directories."""
        for fpath in candidates:
            if fpath.is_symlink() or not fpath.is_file():
                continue
            rel = portable_relpath(fpath, root)
            scanned_files.add(rel)
            try:
                file_findings = ContentScanner.scan_file(fpath)
            except OSError:
                continue
            if file_findings:
                findings_by_file[rel] = file_findings
        return SecurityGate._build_verdict(
            findings_by_file,
            len(scanned_files),
            policy,
            force,
            scanned_files=frozenset(scanned_files),
        )

    @staticmethod
    def scan_text(
        content: str,
        filename: str,
        *,
        policy: ScanPolicy = BLOCK_POLICY,
        force: bool = False,
    ) -> ScanVerdict:
        """Scan in-memory text (compiled output, generated files)."""
        file_findings = ContentScanner.scan_text(content, filename=filename)
        findings_by_file: dict[str, list[ScanFinding]] = {}
        if file_findings:
            findings_by_file[filename] = file_findings
        return SecurityGate._build_verdict(
            findings_by_file,
            1,
            policy,
            force=force,
            scanned_files=frozenset({filename}),
        )

    @staticmethod
    def scan_texts(
        contents: dict[str, str],
        *,
        policy: ScanPolicy = BLOCK_POLICY,
        force: bool = False,
    ) -> ScanVerdict:
        """Scan a complete in-memory output batch with one policy decision."""
        findings_by_file: dict[str, list[ScanFinding]] = {}
        for filename, content in contents.items():
            file_findings = ContentScanner.scan_text(content, filename=filename)
            if file_findings:
                findings_by_file[filename] = file_findings
        return SecurityGate._build_verdict(
            findings_by_file,
            len(contents),
            policy,
            force=force,
            scanned_files=frozenset(contents),
        )

    @staticmethod
    def report(
        verdict: ScanVerdict,
        diagnostics,
        *,
        package: str = "",
        force: bool = False,
        force_action: str = "Deployed",
        force_detail: str | None = None,
    ) -> None:
        """Record findings into a DiagnosticCollector with consistent messaging."""
        if not verdict.has_findings:
            return

        if verdict.has_critical and not verdict.should_block and force:
            # --force: deployed despite critical
            diagnostics.security(
                message=(f"{force_action} with --force despite critical hidden characters"),
                package=package,
                detail=force_detail
                or (
                    f"{verdict.critical_count} critical finding(s) -- "
                    f"{HIDDEN_CHARACTERS_FLAGGED.clause()}"
                ),
                severity="critical",
            )
        elif verdict.has_critical and verdict.should_block:
            diagnostics.security(
                message=(
                    "Blocked -- critical hidden characters in source. Use --force to override."
                ),
                package=package,
                detail=f"at least {verdict.critical_count} critical, "
                f"{verdict.warning_count} warning(s)",
                severity="critical",
            )
        elif verdict.has_critical:
            # Warn-only policy with critical findings (e.g. pack, compile)
            diagnostics.security(
                message="Critical hidden characters in source files",
                package=package,
                detail=(
                    f"{verdict.critical_count} critical, "
                    f"{verdict.warning_count} warning(s) -- "
                    "run 'apm audit' to inspect"
                ),
                severity="critical",
            )
        elif verdict.warning_count > 0:
            diagnostics.security(
                message="Hidden characters in source files",
                package=package,
                detail=(
                    f"{verdict.warning_count} warning(s) -- after install, "
                    f"{HIDDEN_CHARACTERS_FLAGGED.clause()}"
                ),
                severity="warning",
            )

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    @staticmethod
    def _build_verdict(
        findings_by_file: dict[str, list[ScanFinding]],
        files_scanned: int,
        policy: ScanPolicy,
        force: bool,
        scanned_files: frozenset[str] = frozenset(),
    ) -> ScanVerdict:
        if not findings_by_file:
            return ScanVerdict(files_scanned=files_scanned, scanned_files=scanned_files)

        flat = [f for ff in findings_by_file.values() for f in ff]
        has_critical, counts = ContentScanner.classify(flat)
        should_block = has_critical and policy.effective_block(force)

        return ScanVerdict(
            findings_by_file=findings_by_file,
            has_critical=has_critical,
            should_block=should_block,
            critical_count=counts.get("critical", 0),
            warning_count=counts.get("warning", 0),
            files_scanned=files_scanned,
            scanned_files=scanned_files,
        )


# ---------------------------------------------------------------------------
# Shared utilities
# ---------------------------------------------------------------------------


def ignore_symlinks(directory: str, contents: list[str]) -> list[str]:
    """``shutil.copytree`` ignore callback that filters out symlinks."""
    return [c for c in contents if (Path(directory) / c).is_symlink()]


# Names some file systems resolve to ".git": any case, trailing dots or spaces, 8.3 short names.
_GIT_DIR_ALIAS = re.compile(r"(?:\.git|git~[0-9]+)[. ]*", re.IGNORECASE | re.ASCII)

# Codepoints HFS+ ignores when comparing names (git's is_hfs_dotgit).
_HFS_IGNORABLE = dict.fromkeys(
    [0x200C, 0x200D, 0x200E, 0x200F, *range(0x202A, 0x202F), *range(0x206A, 0x2070), 0xFEFF]
)


def is_vcs_metadata_name(name: str) -> bool:
    """Whether a path component is version-control metadata (``.git``).

    A ``.git`` directory, or a ``.git`` file (a worktree or submodule gitlink),
    holds repository state such as remote URLs, never package content. Matches
    every spelling some host opens as ``.git``: any case, trailing dots or
    spaces, the 8.3 names ``git~N``, and HFS+ ignorable codepoints.
    The one predicate for every producer (copies, archive extraction, bundle
    install, unpack, native copy) and the scan. An NTFS stream suffix
    (``.git::$INDEX_ALLOCATION``, ``.git:x``) still opens ``.git`` on Windows,
    so the name before the first ``:`` is judged.
    """
    name = name.split(":", 1)[0]
    if _GIT_DIR_ALIAS.fullmatch(name) is not None:
        return True
    if name.isascii():  # every HFS+ ignorable is non-ASCII
        return False
    folded = name.translate(_HFS_IGNORABLE)
    return folded != name and _GIT_DIR_ALIAS.fullmatch(folded) is not None


def has_vcs_metadata_part(path: str) -> bool:
    """Whether any component of a ``/`` or ``\\`` separated *path* is VCS metadata."""
    return any(is_vcs_metadata_name(part) for part in path.replace("\\", "/").split("/"))


def vcs_metadata_root(path: str) -> str | None:
    """The ``.git/`` folder a ``/``-separated *path* lies in, or ``None``.

    A gitlink file (``.git`` as the last component) is returned as written.
    """
    parts = path.split("/")
    for index, part in enumerate(parts):
        if is_vcs_metadata_name(part):
            return path if index == len(parts) - 1 else "/".join(parts[: index + 1]) + "/"
    return None


def group_vcs_metadata(paths: Collection[str]) -> list[str]:
    """*paths* with every path inside a ``.git`` folder named once as that folder."""
    return list(dict.fromkeys(vcs_metadata_root(path) or path for path in paths))


def is_generated_python_artifact(path: Path) -> bool:
    """Exclude cache trees and loose .pyc/.pyo files from copy and inventory."""
    return "__pycache__" in path.parts or path.suffix in {".pyc", ".pyo"}


def is_python_bytecode_cache_path(path: Path) -> bool:
    """Return whether *path* is bytecode stored under ``__pycache__``."""
    return "__pycache__" in path.parts and path.suffix in {".pyc", ".pyo"}


def _explicit_scan_candidate(root: Path, relative: str) -> Path:
    """Return a contained explicit scan path with no symlinked components."""
    path = Path(relative)
    if not relative or path.is_absolute():
        raise PathTraversalError(f"Explicit scan path must be root-relative: {relative!r}")
    validate_path_segments(relative, context="explicit scan path", reject_empty=True)
    candidate = root / path
    if has_symlink_component(root, candidate):
        raise PathTraversalError(f"Explicit scan path contains a symlink: {relative!r}")
    ensure_path_within(candidate, root)
    return candidate


def _is_link_entry(path: Path) -> bool:
    """Whether a listed entry is a symlink or a Windows directory junction (one lstat)."""
    try:
        return is_link_stat(path.lstat())
    except FileNotFoundError:
        return False


def ignore_non_content(directory: str, contents: list[str]) -> list[str]:
    """``shutil.copytree`` ignore callback that filters non-content artifacts.

    Excludes symlinks (security), version-control metadata (``.git``),
    interpreter-generated Python bytecode, and
    the ``.apm-pin`` cache marker, which belongs exclusively in
    ``apm_modules/`` and must not leak into deploy targets when skills are
    copied out.
    """
    # Local import keeps cache_pin as the single source of truth for the
    # marker filename. Module-level import is also safe (cache_pin has no
    # runtime imports from apm_cli.security), but keeping it lazy avoids
    # any future cycle risk if security.gate is imported during install
    # bootstrap.
    from apm_cli.install.cache_pin import MARKER_FILENAME

    return [
        c
        for c in contents
        if _is_link_entry(Path(directory) / c)
        or c == MARKER_FILENAME
        or is_vcs_metadata_name(c)
        or is_generated_python_artifact(Path(c))
    ]
