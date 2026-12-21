"""File scanning for content integrity checks.

Extracted from ``commands/audit.py`` so the policy module can call these
without importing from the command layer.

Two scopes, because the two signals need different ones:

* :func:`scan_lockfile_packages` -- lockfile-driven. Required for anything
  compared against a recorded baseline (per-file hashes) and for per-package
  queries.
* :func:`scan_deployed_trees` -- deploy-tree-driven. Hidden-Unicode detection
  needs no baseline, so restricting it to recorded files would exempt every
  deployed file the lockfile omits (issue #2379).
"""

from __future__ import annotations

import errno
import tomllib
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import Literal

from ..deps.lockfile import LockFile, get_lockfile_path
from ..integration.base_integrator import BaseIntegrator
from ..integration.hook_bundle import is_deployed_hook_module_metadata
from ..integration.hook_integrator import native_hook_config
from ..integration.hook_native_formats import HookContentEntry, inspect_native_hooks
from ..integration.targets import TargetProfile
from ..integration.user_config_reader import parse_strict_json
from ..security.content_scanner import ContentScanner, ScanFinding, pointer_location
from ..utils.path_security import followed_user_link, open_regular_file
from .primitive_discovery import (
    PrimitiveSurface,
    iter_surface_files,
    primitive_surfaces,
    safe_surface_path,
)


@dataclass(frozen=True)
class CoverageEntry:
    """Discovery and check evidence, never an ownership or hash assertion."""

    file: str
    target: str
    kind: str
    pointer: str
    tracked: bool
    status: Literal["checked", "not-applicable", "incomplete"]
    diagnostic: str | None = None
    strippable: bool = False
    # An entry APM merged into a shared hook config, proven by its owner marker (RA-043).
    owned_entry: bool = False

    @property
    def tracking(self) -> str:
        """Name the ownership evidence: lock-recorded file, APM-marked entry, or none."""
        if self.owned_entry:
            return "apm-owned-entry"
        return "recorded-file" if self.tracked else "untracked"

    @property
    def location(self) -> str:
        """Render the file path and the JSON pointer inside it as separate parts."""
        return pointer_location(self.file, self.pointer)


@dataclass(frozen=True)
class FileScanResult:
    """Findings plus the exact repository-relative files examined."""

    findings_by_file: dict[str, list[ScanFinding]]
    scanned_files: frozenset[str]
    inventory: tuple[CoverageEntry, ...] = ()

    @property
    def incomplete(self) -> tuple[CoverageEntry, ...]:
        """Return recognized content whose prompt coverage could not be established."""
        return tuple(entry for entry in self.inventory if entry.status == "incomplete")

    @property
    def protected_files(self) -> frozenset[str]:
        """Keep shared/structured content out of whole-file Unicode remediation."""
        return frozenset(entry.file for entry in self.inventory if not entry.strippable)

    def merged(self, other: FileScanResult) -> FileScanResult:
        """Union scopes, treating ``self`` as the authoritative first scope."""
        return _merge_results((self, other))


def _merge_results(results: Iterable[FileScanResult]) -> FileScanResult:
    """Union scan evidence in linear time, retaining the first scope's metadata."""
    findings: dict[str, list[ScanFinding]] = {}
    scanned: set[str] = set()
    inventory: dict[tuple[str, str], CoverageEntry] = {}
    for result in results:
        for path, items in result.findings_by_file.items():
            findings.setdefault(path, items)
        scanned.update(result.scanned_files)
        for entry in result.inventory:
            inventory.setdefault((entry.file, entry.pointer), entry)
    return FileScanResult(findings, frozenset(scanned), tuple(inventory.values()))


def _empty_scan() -> FileScanResult:
    """Return an empty independent scan result."""
    return FileScanResult({}, frozenset())


def _is_safe_lockfile_path(rel_path: str, project_root: Path, *, user_scope: bool = False) -> bool:
    """Return True if a relative path from the lockfile is safe to read.

    Reuses the same logic as ``BaseIntegrator.validate_deploy_path``
    (no ``..``, allowed prefix, resolves within root).
    """
    return BaseIntegrator.validate_deploy_path(rel_path, project_root, user_scope=user_scope)


def _scan_directory_result(dir_path: Path, base_label: str) -> FileScanResult:
    """Recursively scan a directory and label exact project-relative paths."""
    from ..security.gate import REPORT_POLICY, SecurityGate

    verdict = SecurityGate.scan_files(dir_path, policy=REPORT_POLICY)
    return FileScanResult(
        findings_by_file={
            f"{base_label}/{rel_path}": file_findings
            for rel_path, file_findings in verdict.findings_by_file.items()
        },
        scanned_files=frozenset(f"{base_label}/{rel_path}" for rel_path in verdict.scanned_files),
    )


def _scan_files_in_dir(
    dir_path: Path,
    base_label: str,
) -> tuple[dict[str, list[ScanFinding]], int]:
    """Compatibility wrapper returning findings and unique file count."""
    result = _scan_directory_result(dir_path, base_label)
    return result.findings_by_file, len(result.scanned_files)


def _minimal_governed_prefixes(prefixes: set[str]) -> tuple[str, ...]:
    """Return non-empty prefixes with nested roots removed."""
    normalized = {prefix.rstrip("/") for prefix in prefixes if prefix.rstrip("/")}
    accepted: list[PurePosixPath] = []
    for prefix in sorted(normalized, key=lambda value: (len(PurePosixPath(value).parts), value)):
        candidate = PurePosixPath(prefix)
        if any(candidate == parent or candidate.is_relative_to(parent) for parent in accepted):
            continue
        accepted.append(candidate)
    return tuple(path.as_posix() for path in accepted)


def _label(path: Path, surface: PrimitiveSurface, project_root: Path) -> str:
    """Label external paths without disclosing an absolute user configuration root."""
    if path.is_relative_to(project_root):
        return path.relative_to(project_root).as_posix()
    return f"{surface.target}:{path.relative_to(surface.root).as_posix()}"


def _reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Reject ambiguous native configuration instead of silently dropping fields."""
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate native configuration key")
        result[key] = value
    return result


def _regular_bytes(path: Path) -> bytes:
    """The bytes of *path*; ``OSError`` unless it is a regular file that is not a link.

    A FIFO or device at a deployed path reads as not a primitive and never
    blocks (#5280). Under a ``-g`` audit, a link ``-g`` writes through (a
    stow-style merged hook config) is read as install wrote it; its target must
    itself be a regular file.
    """
    try:
        with open_regular_file(path) as handle:
            return handle.read()
    except OSError as exc:
        if exc.errno != errno.ELOOP or not followed_user_link(path):
            raise
    with open_regular_file(path, follow_links=True) as handle:
        return handle.read()


def _content_entries(
    path: Path, surface: PrimitiveSurface, recorded_hash: str | None = None
) -> tuple[HookContentEntry, ...]:
    """Extract documented prompt-bearing content, not arbitrary string values.

    *recorded_hash* is the lockfile hash of *path*, if recorded; it lets the
    hook bundle owner recognize the module metadata it deployed.
    """
    if surface.kind == "executable":
        return (HookContentEntry(""),)
    if surface.kind == "hooks":
        config = native_hook_config(surface.target)
        # Untranslated newlines: the canonical deployed-file hash alone normalizes them.
        raw = _regular_bytes(path)
        text = raw.decode("utf-8")
        # A user-owned merged config may start with a BOM; parse it as merge does (#5596).
        document = parse_strict_json(raw, path, object_pairs_hook=_reject_duplicate_keys)
        if is_deployed_hook_module_metadata(
            path, text, target_name=surface.target, recorded_hash=recorded_hash
        ):
            return (HookContentEntry(""),)
        return inspect_native_hooks(
            document,
            surface.format_id,
            container=config.event_container_key if config else "hooks",
            prompt_types=config.prompt_handler_types if config else (),
            named_containers=config.named_containers if config else False,
            shared=surface.shared,
            nested_handlers=config.nested_handlers if config else None,
        )
    # Universal newlines, as read_text gave.
    text = _regular_bytes(path).decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
    if surface.prompt_fields:
        document = tomllib.loads(text)
        return tuple(
            HookContentEntry(f"/{field}", prompt=document[field])
            if isinstance(document.get(field), str)
            else HookContentEntry(f"/{field}", error="missing or non-string native prompt field")
            for field in surface.prompt_fields
        )
    if path.suffix in {".md", ".mdc"}:
        return (HookContentEntry("", prompt=text),)
    return (HookContentEntry("", error="unsupported recognized primitive format"),)


def _scan_primitive(
    path: Path,
    surface: PrimitiveSurface,
    label: str,
    *,
    tracked: bool,
    cache: dict[PrimitiveSurface, FileScanResult] | None = None,
    recorded_hash: str | None = None,
) -> FileScanResult:
    """Check one recognized surface and retain non-applicability/coverage evidence."""
    key = replace(
        surface,
        path=path,
        pattern=None,
        target=surface.target if surface.kind == "hooks" else "",
    )
    try:
        if not safe_surface_path(surface, path):
            return _empty_scan()
        if cache is not None and key in cache:
            cached = cache[key]
            return FileScanResult(
                {
                    label: [
                        replace(finding, file=label)
                        for findings in cached.findings_by_file.values()
                        for finding in findings
                    ]
                }
                if cached.findings_by_file
                else {},
                frozenset({label}) if cached.scanned_files else frozenset(),
                tuple(
                    replace(entry, file=label, target=surface.target, tracked=tracked)
                    for entry in cached.inventory
                ),
            )
        entries = _content_entries(path, surface, recorded_hash)
    except (OSError, UnicodeError, ValueError) as exc:
        entries = (
            HookContentEntry("", error=f"cannot interpret primitive ({type(exc).__name__})"),
        )
    inventory: list[CoverageEntry] = []
    findings: list[ScanFinding] = []
    for entry in entries:
        status = (
            "incomplete"
            if entry.error
            else "checked"
            if entry.prompt is not None
            else "not-applicable"
        )
        inventory.append(
            CoverageEntry(
                label,
                surface.target,
                surface.kind,
                entry.pointer,
                tracked,
                status,
                entry.error,
                strippable=(
                    not surface.shared
                    and not entry.pointer
                    and status == "checked"
                    and not surface.external
                    and not surface.user_scope
                ),
            )
        )
        if entry.prompt is not None:
            for finding in ContentScanner.scan_text(entry.prompt, filename=label):
                findings.append(
                    replace(
                        finding,
                        pointer=entry.pointer,
                    )
                    if entry.pointer
                    else finding
                )
    result = FileScanResult(
        {label: findings} if findings else {},
        frozenset({label})
        if any(entry.status == "checked" for entry in inventory)
        else frozenset(),
        tuple(inventory),
    )
    if cache is not None:
        cache[key] = result
    return result


def _scan_deployed_trees(
    project_root: Path,
    targets: Sequence[TargetProfile] = (),
    *,
    user_scope: bool = False,
    cache: dict[PrimitiveSurface, FileScanResult] | None = None,
    personal: frozenset[str] = frozenset(),
    written_by: Mapping[Path, str] | None = None,
) -> FileScanResult:
    """Discover recognized primitives without consulting a deployment baseline.

    A file *written_by* records for another target is that target's, read by the
    claimed-file scan in its writer's format, never this surface's (#7524).
    """
    from ..integration.targets import resolve_targets

    scoped = (
        list(targets)
        if targets
        else resolve_targets(project_root, user_scope=user_scope, create_config=False)
    )
    results: list[FileScanResult] = []
    cache = {} if cache is None else cache
    for surface in primitive_surfaces(project_root, scoped, user_scope=user_scope):
        try:
            for path in iter_surface_files(surface):
                label = _label(path, surface, project_root)
                if label in personal:
                    continue  # one developer's personal copy, never the team's audit
                if (written_by or {}).get(path, surface.target) != surface.target:
                    continue
                result = _scan_primitive(
                    path,
                    surface,
                    label,
                    tracked=False,
                    cache=cache,
                )
                results.append(_mark_owned_hook_entries(result, surface, path))
        except OSError as exc:
            label = _label(surface.path, surface, project_root)
            results.append(
                FileScanResult(
                    {},
                    frozenset(),
                    (
                        CoverageEntry(
                            label,
                            surface.target,
                            surface.kind,
                            "",
                            False,
                            "incomplete",
                            f"cannot discover primitives ({type(exc).__name__})",
                        ),
                    ),
                )
            )
    return _merge_results(results)


def _mark_owned_hook_entries(
    result: FileScanResult, surface: PrimitiveSurface, path: Path
) -> FileScanResult:
    """Mark the entries a shared hook config's APM owner marker claims (RA-043)."""
    config = native_hook_config(surface.target)
    if not surface.shared or surface.kind != "hooks" or config is None:
        return result
    from ..integration.hook_ownership import apm_owned_hook_entry_pointers
    from ..integration.hook_shared_scope import edited_owned_entry_pointers

    # An edited APM entry is still APM's, never untracked (R151).
    owned = apm_owned_hook_entry_pointers(
        path, config.event_container_key
    ) | edited_owned_entry_pointers(path, config.event_container_key)
    if not owned:
        return result
    return replace(
        result,
        inventory=tuple(
            replace(entry, tracked=True, owned_entry=True)
            if any(entry.pointer == p or entry.pointer.startswith(f"{p}/") for p in owned)
            else entry
            for entry in result.inventory
        ),
    )


def scan_deployed_trees(project_root: Path) -> tuple[dict[str, list[ScanFinding]], int]:
    """Scan governed deploy trees and return findings plus unique file count."""
    result = _scan_deployed_trees(project_root)
    return result.findings_by_file, len(result.scanned_files)


def surface_candidates(
    surfaces: Sequence[PrimitiveSurface],
) -> Callable[[Path], list[PrimitiveSurface]]:
    """Return a lookup of the surfaces that may hold a path, in *surfaces* order.

    Exactly ``[s for s in surfaces if s.contains(p) or (s.pattern is not None
    and p.is_relative_to(s.path))]``: an exact surface holds only its own
    path, and a pattern surface holds its path and every descendant. Indexing
    by surface path turns one scan over every surface per claimed file into
    lookups of the path and its ancestors.
    """
    by_path: dict[Path, list[tuple[int, PrimitiveSurface]]] = {}
    for index, surface in enumerate(surfaces):
        by_path.setdefault(surface.path, []).append((index, surface))

    def candidates(path: Path) -> list[PrimitiveSurface]:
        hits = list(by_path.get(path, ()))
        for ancestor in path.parents:
            hits.extend(hit for hit in by_path.get(ancestor, ()) if hit[1].pattern is not None)
        return [surface for _index, surface in sorted(hits, key=lambda hit: hit[0])]

    return candidates


def _scan_claimed_files(
    project_root: Path,
    claims: dict[str, str],
    package_filter: str | None,
    targets: Sequence[TargetProfile] = (),
    *,
    user_scope: bool = False,
    cache: dict[PrimitiveSurface, FileScanResult] | None = None,
    recorded_hashes: dict[str, str] | None = None,
    writers: Mapping[str, str] | None = None,
) -> FileScanResult:
    """Scan one canonical deployment-claim projection.

    *writers* maps a claim to the selected target the deployment ledger records as
    its writer; that target's surface reads it (#7524).
    """
    from ..integration.targets import KNOWN_TARGETS

    # Catalog profiles classify historical claims; only selected profiles are
    # enumerated by automatic discovery.
    profiles = [
        profile
        for profile in KNOWN_TARGETS.values()
        if profile.name not in {target.name for target in targets}
        and not profile.user_root_resolver
    ] + list(reversed(targets))
    surfaces = primitive_surfaces(project_root, profiles, user_scope=user_scope)
    candidates_for = surface_candidates(surfaces)
    by_writer: dict[str, Callable[[Path], list[PrimitiveSurface]]] = {}

    def writer_candidates(name: str) -> Callable[[Path], list[PrimitiveSurface]]:
        # The writing harness's own surfaces: on a folder two harnesses share, one
        # filename pattern belongs to each, and only the writer's decides the format.
        if name not in by_writer:
            own = [target for target in targets if target.name == name]
            by_writer[name] = surface_candidates(
                primitive_surfaces(project_root, own, user_scope=user_scope)
            )
        return by_writer[name]

    results: list[FileScanResult] = []
    cache = {} if cache is None else cache
    for rel_path, owner in claims.items():
        if package_filter and owner != package_filter:
            continue

        safe_path = rel_path.rstrip("/")
        abs_path = _claim_path(project_root, rel_path, targets)
        if abs_path is None:
            continue
        writer = (writers or {}).get(rel_path)
        candidates = (writer_candidates(writer)(abs_path) if writer else []) or candidates_for(
            abs_path
        )
        try:
            if candidates and not safe_surface_path(candidates[0], abs_path):
                continue
            is_directory = abs_path.is_dir()
        except OSError as exc:
            if candidates:
                candidate = candidates[0]
                results.append(
                    FileScanResult(
                        {},
                        frozenset(),
                        (
                            CoverageEntry(
                                rel_path,
                                candidate.target,
                                candidate.kind,
                                "",
                                True,
                                "incomplete",
                                f"cannot inspect recorded primitive ({type(exc).__name__})",
                            ),
                        ),
                    )
                )
            continue
        surface = next(
            (s for s in candidates if s.contains(abs_path) or is_directory),
            None,
        )
        external = surface is not None and surface.root != project_root
        if not external and not _is_safe_lockfile_path(
            safe_path, project_root, user_scope=user_scope
        ):
            continue
        if not abs_path.exists():
            continue

        if surface is None:
            # A recorded file under an absolute user root (``COPILOT_HOME`` or
            # ``CLAUDE_CONFIG_DIR`` outside HOME) is labelled from that root.
            recorded_root = next(
                (
                    target.managed_deploy_root
                    for target in targets
                    if target.managed_deploy_root is not None
                    and abs_path.is_relative_to(target.managed_deploy_root)
                ),
                project_root,
            )
            surface = PrimitiveSurface(
                recorded_root,
                abs_path,
                "*.md" if is_directory else None,
                "recorded",
                "document" if abs_path.suffix in {".md", ".mdc"} or is_directory else "executable",
                "recorded",
                external=recorded_root != project_root,
                user_scope=user_scope,
            )
        if is_directory:
            directory_surfaces = [
                replace(candidate, path=abs_path)
                if candidate.pattern and abs_path.is_relative_to(candidate.path)
                else candidate
                for candidate in surfaces
                if candidate.path.is_relative_to(abs_path)
                or (candidate.pattern and abs_path.is_relative_to(candidate.path))
            ] or [surface]
            for directory_surface in directory_surfaces:
                try:
                    for path in iter_surface_files(directory_surface):
                        results.append(
                            _scan_primitive(
                                path,
                                directory_surface,
                                _label(path, directory_surface, project_root),
                                tracked=True,
                                cache=cache,
                            )
                        )
                except OSError as exc:
                    results.append(
                        FileScanResult(
                            {},
                            frozenset(),
                            (
                                CoverageEntry(
                                    rel_path,
                                    directory_surface.target,
                                    directory_surface.kind,
                                    "",
                                    True,
                                    "incomplete",
                                    f"cannot discover recorded primitives ({type(exc).__name__})",
                                ),
                            ),
                        )
                    )
            continue
        results.append(
            _scan_primitive(
                abs_path,
                surface,
                _label(abs_path, surface, project_root),
                tracked=True,
                cache=cache,
                recorded_hash=(recorded_hashes or {}).get(rel_path),
            )
        )

    return _merge_results(results)


def _scan_lockfile_packages(
    project_root: Path,
    package_filter: str | None = None,
    lockfile: LockFile | None = None,
) -> FileScanResult:
    """Collect the exact lockfile-driven scan result."""
    lock = lockfile if lockfile is not None else LockFile.read(get_lockfile_path(project_root))
    if lock is None:
        return _empty_scan()

    from ..core.deployment_ledger import DeploymentLedgerCodec

    claims = DeploymentLedgerCodec.legacy_deployed_file_claims(lock)
    return _scan_claimed_files(project_root, claims, package_filter)


def scan_lockfile_packages(
    project_root: Path,
    package_filter: str | None = None,
    lockfile: LockFile | None = None,
) -> tuple[dict[str, list[ScanFinding]], int]:
    """Scan deployed files tracked in apm.lock.yaml.

    Args:
        lockfile: An already-parsed lockfile for ``project_root``. When
            provided, the on-disk lockfile is not re-read.

    Returns:
        Findings grouped by path and the exact unique number of files scanned.
    """
    lock = lockfile if lockfile is not None else LockFile.read(get_lockfile_path(project_root))
    if lock is None:
        return {}, 0

    from ..core.deployment_ledger import DeploymentLedgerCodec

    claims = DeploymentLedgerCodec.legacy_deployed_file_claims(lock)
    result = _scan_claimed_files(project_root, claims, package_filter)
    return result.findings_by_file, len(result.scanned_files)


def scan_project_files(
    project_root: Path,
    *,
    package_filter: str | None = None,
    lockfile: LockFile | None = None,
    include_deployed_trees: bool,
    targets: Sequence[TargetProfile] = (),
) -> tuple[dict[str, list[ScanFinding]], int]:
    """Union lockfile and deploy-tree scopes with exact unique accounting."""
    result = scan_project_result(
        project_root,
        package_filter=package_filter,
        lockfile=lockfile,
        include_deployed_trees=include_deployed_trees,
        targets=targets,
    )
    return result.findings_by_file, len(result.scanned_files)


def scan_project_result(
    project_root: Path,
    *,
    package_filter: str | None = None,
    lockfile: LockFile | None = None,
    include_deployed_trees: bool = True,
    targets: Sequence[TargetProfile] = (),
    user_scope: bool = False,
) -> FileScanResult:
    """Return findings, discovery inventory and explicit incomplete coverage."""
    from ..core.deployment_ledger import DeploymentLedgerCodec
    from ..core.scope import get_workspace_deploy_root
    from ..integration.targets import resolve_audit_targets

    deploy_root = get_workspace_deploy_root(project_root)
    user_scope = user_scope or deploy_root != project_root.resolve()
    lock = lockfile if lockfile is not None else LockFile.read(get_lockfile_path(project_root))
    scoped = (
        tuple(targets)
        if targets
        else tuple(
            resolve_audit_targets(
                project_root,
                user_scope=user_scope,
                lockfile=lock,
            )
        )
    )
    claims = DeploymentLedgerCodec.legacy_deployed_file_claims(lock) if lock else {}
    writers = _recorded_writers(lock, scoped)
    cache: dict[PrimitiveSurface, FileScanResult] = {}
    result = _scan_claimed_files(
        deploy_root,
        claims,
        package_filter,
        scoped,
        user_scope=user_scope,
        cache=cache,
        recorded_hashes=DeploymentLedgerCodec.deployed_file_hashes(lock) if lock else {},
        writers=writers,
    )
    if include_deployed_trees:
        personal = frozenset() if user_scope else _personal_copies(deploy_root, claims)
        written_by = {
            path: target
            for claim, target in writers.items()
            if (path := _claim_path(deploy_root, claim, scoped)) is not None
        }
        result = result.merged(
            _scan_deployed_trees(
                deploy_root,
                scoped,
                user_scope=user_scope,
                cache=cache,
                personal=personal,
                written_by=written_by,
            )
        )
    return result


def _claim_path(project_root: Path, claim: str, targets: Sequence[TargetProfile]) -> Path | None:
    """The absolute path a lock *claim* names, or ``None`` for an undecodable URI."""
    if "://" not in claim:
        return project_root / claim
    return next(
        (
            target.decode_external_locator(claim, target.managed_deploy_root)
            for target in targets
            if target.managed_deploy_root is not None
            and any(claim.startswith(scheme) for scheme in target.lockfile_uri_schemes)
        ),
        None,
    )


def _recorded_writers(lock: LockFile | None, targets: Sequence[TargetProfile]) -> dict[str, str]:
    """Each claim the deployment ledger records for exactly one selected target (#7524).

    On a folder two harnesses share, the folder cannot say whose a hook file is;
    the ledger records the harness that wrote it. A claim with no such record, or
    one recorded for two targets, keeps the surface lookup. No file is read.
    """
    if lock is None:
        return {}
    from ..core.deployment_ledger import DeploymentLedgerCodec

    names = {target.name for target in targets}
    seen: dict[str, set[str]] = {}
    for record in DeploymentLedgerCodec.from_lockfile(lock).records.values():
        if record.locator.target in names:
            claim = DeploymentLedgerCodec.legacy_value(record.locator)
            seen.setdefault(claim, set()).add(record.locator.target)
    return {claim: next(iter(owners)) for claim, owners in seen.items() if len(owners) == 1}


def _personal_copies(project_root: Path, claims: Mapping[str, object]) -> frozenset[str]:
    """The exact paths this checkout's personal record claims and the team lock does not.

    Audit's verdict and output never depend on personal state (#6490). A CI run
    reads no personal state; an unreadable record excludes nothing, the one named
    exception: its copies are then scanned like any other file (a Git folder that
    cannot be examined also prints one warning).
    """
    from ..lens.ci_scope import is_ci
    from ..personal.store import audit_exclusions

    if is_ci():
        return frozenset()
    result = audit_exclusions(project_root, claims)
    if result.warning is not None:
        from ..utils.console import _rich_warning

        _rich_warning(result.warning, symbol="warning", err=True)
    return result.paths  # an unreadable record excludes nothing: audit fails toward scanning
