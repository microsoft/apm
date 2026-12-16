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
from apm_cli.utils.path_security import PathTraversalError

from .harness import harness_additions, harness_findings
from .manifest_edit import local_directory, package_entry, read_manifest
from .safety import MAX_DEPTH, MAX_ENTRIES, checked_file, checked_path, checked_tree


def _inventory(root: Path, *, user_scope: bool) -> list[tuple[Path, str]]:
    """Invert scope-resolved profiles, including legacy skill roots, once per path."""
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
    outside: dict[str, Path] = {}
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
                # CODEX_HOME=/mnt/codex) is named once, never scanned or refused (#6784).
                outside.setdefault(profile.name, configured or directory)
            elif primitive is None:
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
    pending = [(directory, kind, 0) for directory, kind in directories.items()]
    pending.extend((d, "native", MAX_DEPTH) for d in shallow if d not in directories)
    visited: set[Path] = set()
    while pending:
        directory, kind, depth = pending.pop()
        if directory in visited:
            continue
        visited.add(directory)
        try:
            checked_path(directory, root)
        except ValueError:
            if directory.exists() or directory.is_symlink():
                found[directory] = "unsafe"
            continue
        if not directory.is_dir():
            continue
        if (directory / "SKILL.md").exists() or manifest_file(directory).exists():
            found[directory] = "package"
            continue
        for child in directory.iterdir():
            count += 1
            if count > MAX_ENTRIES:
                raise ValueError(
                    "Discovery entry limit exceeded. Narrow the project before retrying."
                )
            if child.is_symlink():
                found[child] = "unsafe"
            elif child.is_file():
                found[child] = kind
            elif child.is_dir() and depth < MAX_DEPTH:
                pending.append((child, kind, depth + 1))
            elif not child.is_dir() or kind != "native":
                found[child] = "unsafe"
    found.update((path, f"outside:{name}") for name, path in outside.items())
    found.update((root / name, f"unresolved:{name}") for name in unresolved)
    return sorted(found.items(), key=lambda item: item[0].as_posix())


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


def _managed_paths(consumer: Path, root: Path) -> set[Path]:
    """Read actual deployment claims through the canonical ledger codec."""
    path = resolve_lockfile_path_for_read(consumer, read_only=True)
    checked_path(path, root)
    if not path.exists():
        return set()
    checked_file(path, root)
    lockfile = LockFile.read(path)
    if lockfile is None:
        return set()
    result: set[Path] = set()
    for record in DeploymentLedgerCodec.from_lockfile(lockfile).records.values():
        if record.locator.kind is LocatorKind.URI:
            continue
        profile = KNOWN_TARGETS.get(record.locator.target, next(iter(KNOWN_TARGETS.values())))
        if record.locator.kind is LocatorKind.TARGET_RELATIVE:
            profile = scoped_profile_or_none(profile, user_scope=True)
            if profile is None:
                continue
        candidate = DeploymentLedgerCodec.resolve_locator(
            record.locator, project_root=root, target=profile
        )
        checked_path(candidate, root)
        result.add(candidate)
    return result


def discover(root: Path, manifest: Path, *, user_scope: bool = False) -> dict[str, Any]:
    """Build a read-only report using normal package admission and identities."""
    data, references, _ = read_manifest(manifest, root)
    consumer = manifest.parent
    declared = {local_directory(ref, consumer) for ref in references if ref.is_local}
    slots: dict[Path, set[Path | str]] = {}
    for ref in references:
        if not ref.is_marketplace:
            identity = local_directory(ref, consumer) if ref.is_local else ref.get_unique_key()
            slot = ref.get_install_path(consumer / "apm_modules")
            slots.setdefault(slot, set()).add(identity)
    managed = _managed_paths(consumer, root)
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
    supported: list[tuple[dict[str, Any], Path, Path]] = []
    root_contexts = {root / name for name in catalog_root_context_markers()}
    for path, kind in _inventory(root, user_scope=user_scope):
        if kind.startswith("outside:"):
            from apm_cli.core.json_envelope import local_path_field

            where = "the home folder" if user_scope else "the project"
            label = local_path_field(path, mode="text")  # CI logs never name its parents
            findings.append(
                {
                    "path": label,
                    "kind": "native",
                    "status": "unsupported",
                    "reason": f"{kind[8:]} files at {label} are outside {where} and were not scanned",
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
            "path": path.relative_to(root).as_posix() if path.is_relative_to(root) else str(path),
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
            checked_path(path, root)
            if kind == "unsafe":
                raise ValueError("Unsafe path; use a regular directory within the discovery root.")
            if any(path == owned or path.is_relative_to(owned) for owned in managed) or (
                path.is_dir() and any(owned.is_relative_to(path) for owned in managed)
            ):
                finding.update(
                    status="managed", reason="Already managed by the installation ledger."
                )
                continue
            if kind != "package":
                checked_file(path, root)
                continue
            if path == consumer or consumer.is_relative_to(path):
                finding.update(
                    status="unsafe",
                    reason="Source contains the consumer; self-dependencies are refused.",
                )
                continue
            checked_tree(path, root)
            if manifest_file(path).exists():
                read_manifest(manifest_file(path), root)
            admission = validate_apm_package(path, read_only=True)
            if not admission.is_valid:
                finding["reason"] = (
                    "Existing package admission rejected this directory. Prepare it manually."
                )
                continue
            entry = package_entry(path, consumer, user_scope=user_scope)
            finding["dependency"] = entry
            if path.resolve() in declared:
                finding.update(
                    status="already-declared", reason="Existing dependency and options preserved."
                )
                continue
            if any(path.is_relative_to(other) or other.is_relative_to(path) for other in declared):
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
    for index, (finding, path, _) in enumerate(supported):
        for other_finding, other, _ in supported[index + 1 :]:
            if path.is_relative_to(other) or other.is_relative_to(path):
                finding.update(
                    status="unsafe",
                    reason="Overlapping package roots cannot be onboarded together.",
                )
                other_finding.update(
                    status="unsafe",
                    reason="Overlapping package roots cannot be onboarded together.",
                )
    packages = [item["dependency"] for item in findings if item["status"] == "supported"]
    harness = harness_findings(root, data, user_scope=user_scope)
    findings.extend(harness)
    declared = harness_additions(harness, data)
    return {
        "scope": "global" if user_scope else "project",
        "root": str(root),
        "manifest": str(manifest),
        "findings": findings,
        "additions": [*packages, *declared["plugins"]],
        "mcp_additions": declared["mcp"],
        "marketplace_additions": declared["marketplaces"],
        "applied": False,
    }
