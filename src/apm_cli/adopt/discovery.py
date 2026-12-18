"""Read native target locations without importing, converting, or executing content.

The profile inversion follows @chkp-roniz's discovery work in PR #2857; the
onboarding result is restricted to existing installable local package roots.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from apm_cli.compilation.root_context_protection import catalog_root_context_markers
from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
from apm_cli.core.deployment_state import LocatorKind
from apm_cli.core.scope import manifest_file
from apm_cli.core.target_detection import SIGNAL_WHITELIST
from apm_cli.deps.lockfile import LockFile, resolve_lockfile_path_for_read
from apm_cli.integration.copilot_cowork_paths import (
    CoworkResolutionError,
    configured_cowork_skills_dir,
)
from apm_cli.integration.skill_layout import resolve_skill_layout
from apm_cli.integration.targets import (
    KNOWN_TARGETS,
    USER_ROOT_VARIABLES,
    configured_user_root,
    resolve_targets,
    scoped_profile_or_none,
)
from apm_cli.models.dependency import DependencyReference
from apm_cli.models.validation import validate_apm_package
from apm_cli.utils.path_security import PathTraversalError, has_symlink_component, is_link_stat

from .manifest_edit import local_directory, package_entry, read_manifest
from .safety import MAX_DEPTH, MAX_ENTRIES, checked_file, checked_path, checked_tree


def _inventory(root: Path, *, user_scope: bool) -> list[tuple[Path, str, Path]]:
    """Invert scope-resolved profiles, including legacy skill roots, once per path.

    Each finding carries the boundary it is read within: the scan root, or for a
    target whose user root an env variable places outside it (HERMES_HOME=/mnt/hermes)
    that validated root itself (#6784), in traversal here and admission in discover.
    """
    # Read every target where `apm install [-g]` places it: the same scope-resolved
    # profiles (resolve_targets), never a second expansion (#6784).
    # A scan reports a linked target root as unsafe below, rather than aborting, and an
    # unresolvable user root (a relative CODEX_HOME) skips only that target, as install's
    # scans do (scoped_profile_or_none).
    profiles = []
    unresolved: list[str] = []
    for name in KNOWN_TARGETS:
        try:
            profiles += resolve_targets(
                root, user_scope=user_scope, explicit_target=name, create_config=False,
                validate_project_roots=False,
            )  # fmt: skip
        except PathTraversalError:
            continue
        except CoworkResolutionError:  # several OneDrive tenants: named, never fatal here
            unresolved.append(name)
    if not user_scope:  # install refuses a dynamic user-only root at project scope
        profiles = [profile for profile in profiles if profile.project_scope_supported]
    profiles = profiles + resolve_skill_layout(profiles, legacy_skill_paths=True)
    directories: dict[Path, str] = {}
    shallow: set[Path] = set()
    outside: dict[str, tuple[Path, str]] = {}
    boundaries: dict[Path, Path] = {}
    for profile in profiles:
        configured, lexical = _as_configured(profile, root, user_scope=user_scope)
        queued: list[tuple[Path, str | None]] = []
        if profile.resolved_deploy_root is not None:
            # A dynamic root is read only where install places skills (Cowork); one with
            # no skills primitive (Copilot App's database) holds nothing to adopt.
            if "skills" in profile.primitives:
                queued.append((profile.skills_deploy_path(root), "skills"))
        else:
            queued.append((root / profile.root_dir, None))
            for primitive, mapping in profile.primitives.items():
                directory = root / (mapping.deploy_root or profile.root_dir) / mapping.subdir
                queued.append((directory, primitive if mapping.subdir else None))
        for directory, primitive in queued:
            directory = lexical(directory)
            if not _within(directory, root):
                # An env-configured root outside the scan root (HERMES_HOME=/mnt/hermes,
                # CODEX_HOME=/mnt/codex) is read within that root once validated; any
                # other is named once with why, never scanned (#6784).
                boundary, why = _source_boundary(configured, root)
                if boundary is None or not _within(directory, boundary):
                    outside.setdefault(profile.name, (configured or directory, why))
                    continue
                if primitive != "skills":
                    continue  # its skills layout only: never the listing or other mappings
                boundaries[directory] = boundary
            if primitive is None:
                shallow.add(directory)
            else:
                directories[directory] = primitive
    found: dict[Path, str] = {}
    for _, kind, relative in SIGNAL_WHITELIST:
        if kind == "file":
            candidate = root / relative
            if candidate.exists() or candidate.is_symlink():
                found[candidate] = "native"
    for name in catalog_root_context_markers():
        candidate = root / name
        if candidate.exists() or candidate.is_symlink():
            found[candidate] = "native"
    if (root / "SKILL.md").exists():
        found[root] = "package"
    count = 0
    pending = [(d, kind, 0, boundaries.get(d, root)) for d, kind in directories.items()]
    pending.extend(
        (d, "native", MAX_DEPTH, boundaries.get(d, root)) for d in shallow if d not in directories
    )
    visited: set[Path] = set()
    within: dict[Path, Path] = {}
    while pending:
        directory, kind, depth, boundary = pending.pop()
        if directory in visited:
            continue
        visited.add(directory)
        try:
            checked_path(directory, boundary)
        except ValueError:
            if directory.exists() or directory.is_symlink():
                found[directory], within[directory] = "unsafe", boundary
            continue
        if not directory.is_dir():
            continue
        if (directory / "SKILL.md").exists() or manifest_file(directory).exists():
            found[directory], within[directory] = "package", boundary
            continue
        for child in directory.iterdir():
            count += 1
            if count > MAX_ENTRIES:
                raise ValueError(
                    "Discovery entry limit exceeded. Narrow the project before retrying."
                )
            within[child] = boundary
            if child.is_symlink():
                found[child] = "unsafe"
            elif child.is_file():
                found[child] = kind
            elif child.is_dir() and depth < MAX_DEPTH:
                pending.append((child, kind, depth + 1, boundary))
            elif not child.is_dir() or kind != "native":
                found[child] = "unsafe"
    # A notice never overwrites an inventory finding: an escaping link stays unsafe.
    for name, (path, why) in outside.items():
        found.setdefault(path, f"outside:{name}:{why}")
    for name in unresolved:
        found.setdefault(root / name, f"unresolved:{name}")
    return sorted(
        ((path, kind, within.get(path, root)) for path, kind in found.items()),
        key=lambda item: item[0].as_posix(),
    )


_LEFT_TO_PROJECT = "inside-project"


def _one_per_source(supported: list, root: Path, settled: dict | None = None) -> list:
    """One candidate per resolved source (#6784): a folder reached twice, under the
    scan root and through an alias (HERMES_HOME=/alias/.claude, /alias -> HOME), passed
    each path's own checks and is recorded once, at its path under the scan root. A
    source another path already settled (managed, declared, unsafe) is never added."""
    settled = settled or {}
    chosen: dict[Path, tuple] = {}
    for candidate in sorted(supported, key=lambda item: not item[1].is_relative_to(root)):
        chosen.setdefault(candidate[1].resolve(), candidate)
    out = []
    for candidate in supported:
        resolved = candidate[1].resolve()
        if (other := settled.get(resolved)) is not None:
            candidate[0].update(
                status="unsupported",
                dependency=None,
                reason=f"The same folder as {other['path']}, {other['status']} there.",
            )
            continue
        first = chosen[resolved]
        if first is candidate:
            out.append(candidate)
        else:
            candidate[0].update(
                status="unsupported",
                dependency=None,
                reason=f"The same folder as {first[0]['path']}, recorded once there.",
            )
    return out


def _source_boundary(configured: Path | None, root: Path) -> tuple[Path | None, str]:
    """A configured user root outside *root* as the boundary it is read within, or why not.

    It must be an existing real directory (not a link) that does not hold the home
    folder and is not inside the project, so reading it never widens the scan past
    that one target's root and never records what the project scan reads (#6784).
    """
    if configured is None:
        return None, "not scanned"
    try:  # a link of any kind, a Windows junction included, is refused (lstat)
        linked = is_link_stat(os.lstat(configured))
    except OSError:
        linked = True
    if linked or not configured.is_dir():
        return None, "not scanned: the configured root is not a real directory"
    real = configured.resolve()  # containment is judged on real paths, links allowed above
    if root.resolve().is_relative_to(real):
        return None, "not scanned: the configured root contains the home folder"
    if real.is_relative_to(Path.cwd().resolve()):
        # The project scan reads it; a second, user-scope record would duplicate it.
        return None, _LEFT_TO_PROJECT
    return configured, ""


def _as_configured(profile: Any, root: Path, *, user_scope: bool) -> tuple[Path | None, Any]:
    """*profile*'s env-configured user root as written, and a map onto it (#6784).

    ``for_scope`` resolves HERMES_HOME and its kin; discovery checks the configured
    lexical path instead, so a configured root that is a link stays a link (unsafe) and
    one outside the scan root is named, whatever it resolves to.
    """
    configured, base = None, root / profile.root_dir
    if user_scope and profile.name in USER_ROOT_VARIABLES:
        configured = configured_user_root(profile.name)
    elif (dynamic := profile.resolved_deploy_root) is not None and "skills" in profile.primitives:
        # A chosen Cowork folder is resolved by its resolver; check it as written. A
        # profile that resolved while Cowork's selection fails is not Cowork's.
        try:
            chosen = configured_cowork_skills_dir()
        except CoworkResolutionError:
            chosen = None
        if chosen is not None and chosen.resolve() == dynamic.resolve():
            configured, base = chosen, dynamic
    if configured is None:
        return None, lambda path: path

    def lexical(path: Path) -> Path:
        return configured / path.relative_to(base) if path.is_relative_to(base) else path

    return configured, lexical


def _within(path: Path, root: Path) -> bool:
    """Whether *path* lies under the scan *root*, lexically: only a root an env variable
    places elsewhere (HERMES_HOME=/mnt/hermes) is outside. A link under the root that
    resolves elsewhere stays inside, so the scan still reports it unsafe."""
    lexical = Path(os.path.normpath(path))
    # The root may itself be reached through a link (macOS /var -> /private/var).
    return any(lexical.is_relative_to(base) for base in (os.path.normpath(root), root.resolve()))


def _finding_path(path: Path, root: Path, boundary: Path) -> str:
    """A finding's path: under the scan root relative, under an outside root absolute."""
    if path.is_relative_to(root):
        return path.relative_to(root).as_posix()
    if boundary != root:
        from apm_cli.core.json_envelope import local_path_field

        return local_path_field(path, mode="text")  # CI logs never name its parents
    return str(path)


_OUTSIDE_ROOTS = "outside"
_CROSSES_LINK = "link"
_ESCAPES_ITS_ROOT = "escapes"


def _managed_paths(
    consumer: Path, root: Path, boundaries: tuple[Path, ...]
) -> tuple[set[Path], list[tuple[Path, str]]]:
    """Read actual deployment claims through the canonical ledger codec: the claims
    checked within a root discovery reads, and those it skipped with why (named once)."""
    path = resolve_lockfile_path_for_read(consumer, read_only=True)
    checked_path(path, root)
    if not path.exists():
        return set(), []
    checked_file(path, root)
    lockfile = LockFile.read(path)
    if lockfile is None:
        return set(), []
    result: set[Path] = set()
    skipped: list[tuple[Path, str]] = []
    for record in DeploymentLedgerCodec.from_lockfile(lockfile).records.values():
        if record.locator.kind is LocatorKind.URI:
            continue
        profile = KNOWN_TARGETS.get(record.locator.target, next(iter(KNOWN_TARGETS.values())))
        if record.locator.kind is LocatorKind.TARGET_RELATIVE:
            profile = scoped_profile_or_none(profile, user_scope=True)
            if profile is None:
                continue
        claim = _claim_within(record.locator, profile, root, boundaries)
        if isinstance(claim, Path):
            result.add(claim)
        else:
            skipped.append(claim)
    return result, list(dict.fromkeys(skipped))  # one name per claimed path


def _claim_within(
    locator, profile, root: Path, boundaries: tuple[Path, ...]
) -> Path | tuple[Path, str]:
    """A deployment claim checked within the one root discovery reads that lexically
    holds it: the scan root, or an outside root the inventory itself reads (#6941).

    A relative locator names a path under the scan root that wrote it and is never
    re-anchored on another root (one that escapes it is named). The holding root is chosen from the claim as written
    and the claim is checked for links within it before it is resolved, never retried
    on another root. A claim under no read root, or one crossing a link inside an
    outside root, is returned as ``(path, why)``: skipped and named, never managed
    (its target is judged where the scan finds it). In the scan root a link or an
    escape still fails closed.
    """
    raw = Path(locator.value)
    if locator.kind is LocatorKind.PROJECT_RELATIVE and not raw.is_absolute():
        try:
            candidate = DeploymentLedgerCodec.resolve_locator(
                locator, project_root=root, target=profile
            )
        except PathTraversalError:  # never re-anchored on another root: named, not managed
            return (Path(os.path.normpath(root / raw)), _ESCAPES_ITS_ROOT)
        checked_path(candidate, root)
        return candidate
    lexical = raw
    if locator.kind is LocatorKind.TARGET_RELATIVE:
        if profile.managed_deploy_root is None:  # the codec names the missing root
            return DeploymentLedgerCodec.resolve_locator(locator, project_root=root, target=profile)
        lexical = Path(profile.managed_deploy_root) / raw
    held = _holding_root(lexical, (root, *boundaries))
    if held is None:
        return (lexical, _OUTSIDE_ROOTS)
    base, index = held
    if index and has_symlink_component(base, lexical):
        return (lexical, _CROSSES_LINK)
    checked_path(lexical, base)
    return DeploymentLedgerCodec.resolve_locator(locator, project_root=base, target=profile)


def _holding_root(path: Path, roots: tuple[Path, ...]) -> tuple[Path, int] | None:
    """The first of *roots* that lexically holds *path*, spelled as *path* is (as written
    or real: macOS /var is /private/var), with its index (0 is the scan root)."""
    lexical = Path(os.path.normpath(path))
    for index, held in enumerate(roots):
        for spelling in (Path(os.path.normpath(held)), held.resolve()):
            if lexical.is_relative_to(spelling):
                return spelling, index
    return None


def discover(root: Path, manifest: Path, *, user_scope: bool = False) -> dict[str, Any]:
    """Build a read-only report using normal package admission and identities."""
    _, references, _ = read_manifest(manifest, root)
    consumer = manifest.parent
    declared = {local_directory(ref, consumer) for ref in references if ref.is_local}
    slots: dict[Path, set[Path | str]] = {}
    for ref in references:
        if not ref.is_marketplace:
            identity = local_directory(ref, consumer) if ref.is_local else ref.get_unique_key()
            slot = ref.get_install_path(consumer / "apm_modules")
            slots.setdefault(slot, set()).add(identity)
    inventory = _inventory(root, user_scope=user_scope)
    # The outside roots the scan reads are the only ones a claim is admitted under (#6941).
    read_roots = {held for _, kind, held in inventory if held != root and ":" not in kind}
    owned_paths, skipped_claims = _managed_paths(consumer, root, tuple(sorted(read_roots)))
    managed = {Path(os.path.realpath(owned)) for owned in owned_paths}
    declared = {Path(os.path.realpath(source)) for source in declared}
    real_consumer = Path(os.path.realpath(consumer))
    settled: dict[Path, dict[str, Any]] = {}
    findings: list[dict[str, Any]] = []
    for slot, identities in slots.items():
        if len(identities) > 1:
            findings.append(
                {
                    "path": manifest.relative_to(root).as_posix(),
                    "kind": "manifest",
                    "status": "unsafe",
                    "reason": (
                        "Existing dependency install identity collision at "
                        f"{slot.relative_to(consumer).as_posix()}. "
                        "Remove conflicting references and retry."
                    ),
                    "dependency": None,
                }
            )
    if skipped_claims:
        from apm_cli.core.json_envelope import local_path_field

        where = "the home folder" if user_scope else "the project"
        for claimed, why in skipped_claims:
            label = local_path_field(claimed, mode="text")  # CI logs never name its parents
            place = {
                _CROSSES_LINK: "crosses a link",
                _ESCAPES_ITS_ROOT: "points outside the folder that recorded it",
            }.get(why, f"is outside {where} and every configured client root")
            findings.append(
                {
                    "path": label,
                    "kind": "native",
                    "status": "unsupported",
                    "reason": (
                        f"The deployment recorded at {label} {place}, so it was not checked "
                        "or offered for adoption."
                    ),
                    "dependency": None,
                }
            )
    supported: list[tuple[dict[str, Any], Path, Path]] = []
    root_contexts = {root / name for name in catalog_root_context_markers()}
    for path, kind, boundary in inventory:
        if kind.startswith("outside:"):
            from apm_cli.core.json_envelope import local_path_field

            name, why = kind[8:].split(":", 1)
            where = "the home folder" if user_scope else "the project"
            label = local_path_field(path, mode="text")  # CI logs never name its parents
            reason = (
                f"{name} root {label} is inside the project, so it is left to the project scan"
                if why == _LEFT_TO_PROJECT
                else f"{name} files at {label} are outside {where} and were {why}"
            )
            findings.append(
                {
                    "path": label,
                    "kind": "native",
                    "status": "unsupported",
                    "reason": reason,
                    "dependency": None,
                }
            )
            continue
        if kind.startswith("unresolved:"):
            # The resolver's first source (copilot_cowork_paths): naming it converges.
            findings.append(
                {
                    "path": kind[11:],
                    "kind": "native",
                    "status": "unsupported",
                    "reason": (
                        f"{kind[11:]} has no single skills folder, so it was not scanned. "
                        "Set APM_COPILOT_COWORK_SKILLS_DIR to the Cowork skills folder, "
                        "then run discovery again."
                    ),
                    "dependency": None,
                }
            )
            continue
        finding = {
            "path": _finding_path(path, root, boundary),
            "kind": kind,
            "status": "unsupported",
            "reason": (
                "Native context stays in place and is not adopted as an APM package; "
                "it remains valid for its tool. "
                "Copies outside known target directories such as .claude/ are not inventoried."
                if path in root_contexts
                else "Loose native content is not a package. Prepare a supported package manually."
            ),
            "dependency": None,
        }
        findings.append(finding)
        try:
            checked_path(path, boundary)
            if kind == "unsafe":
                raise ValueError("Unsafe path; use a regular directory within the discovery root.")
            # Ownership and overlap are judged on real paths: an alias of HOME reaches
            # the same folder (#6838 review); the lexical check above stays the safety one.
            real = Path(os.path.realpath(path))
            if any(real == owned or real.is_relative_to(owned) for owned in managed) or (
                path.is_dir() and any(owned.is_relative_to(real) for owned in managed)
            ):
                finding.update(
                    status="managed", reason="Already managed by the installation ledger."
                )
                continue
            if kind != "package":
                checked_file(path, boundary)
                continue
            if real == real_consumer or real_consumer.is_relative_to(real):
                finding.update(
                    status="unsafe",
                    reason="Source contains the consumer; self-dependencies are refused.",
                )
                continue
            checked_tree(path, boundary)
            if manifest_file(path).exists():
                read_manifest(manifest_file(path), boundary)
            admission = validate_apm_package(path, read_only=True)
            if not admission.is_valid:
                finding["reason"] = (
                    "Existing package admission rejected this directory. Prepare it manually."
                )
                continue
            entry = package_entry(path, consumer, user_scope=user_scope)
            finding["dependency"] = entry
            if real in declared:
                finding.update(
                    status="already-declared", reason="Existing dependency and options preserved."
                )
                continue
            if any(real.is_relative_to(other) or other.is_relative_to(real) for other in declared):
                finding.update(
                    status="unsafe", reason="Package overlaps an existing dependency source."
                )
                continue
            ref = DependencyReference.parse_from_dict(entry)
            slot = ref.get_install_path(consumer / "apm_modules")
            finding.update(
                status="supported",
                reason="Existing local package; only a dependency will be added.",
            )
            supported.append((finding, path, slot))
        except (ValueError, OSError) as exc:
            finding.update(
                status="unsafe",
                reason=f"{type(exc).__name__}: package/path rejected. Repair it and retry.",
            )
        if kind == "package" and finding["status"] != "supported":
            settled.setdefault(Path(os.path.realpath(path)), finding)
    supported = _one_per_source(supported, root, settled)
    by_slot: dict[Path, list[dict[str, Any]]] = {}
    for finding, path, slot in supported:
        by_slot.setdefault(slot, []).append(finding)
        if slot in slots and slots[slot] != {path.resolve()}:
            finding.update(
                status="unsafe", reason="Install identity collision with an existing dependency."
            )
    for group in by_slot.values():
        if len(group) > 1:
            for finding in group:
                finding.update(
                    status="unsafe",
                    reason="Install identity collision: packages share an install path.",
                )
    reals = [Path(os.path.realpath(path)) for _, path, _ in supported]
    for index, (finding, _path, _) in enumerate(supported):
        for offset, (other_finding, _other, _) in enumerate(supported[index + 1 :], index + 1):
            if reals[index].is_relative_to(reals[offset]) or reals[offset].is_relative_to(
                reals[index]
            ):
                finding.update(
                    status="unsafe",
                    reason="Overlapping package roots cannot be onboarded together.",
                )
                other_finding.update(
                    status="unsafe",
                    reason="Overlapping package roots cannot be onboarded together.",
                )
    return {
        "scope": "global" if user_scope else "project",
        "root": str(root),
        "manifest": str(manifest),
        "findings": findings,
        "additions": [item["dependency"] for item in findings if item["status"] == "supported"],
        "applied": False,
    }
