"""Validation logic and type enums for APM packages."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from ..agent_plugins.errors import AgentPluginError
from ..agent_plugins.loader import detect_agent_plugin
from ..constants import APM_DIR, SKILL_MD_FILENAME

if TYPE_CHECKING:
    from ..agent_plugins import AgentPlugin, AgentPluginDetection
    from .apm_package import APMPackage


class PackageType(Enum):
    """Types of packages that APM can install.

    This enum is used internally to classify packages based on their content
    (presence of apm.yml, SKILL.md, hooks/, plugin.json, etc.).
    """

    APM_PACKAGE = "apm_package"  # Has apm.yml (.apm/ optional when deps declared)
    CLAUDE_SKILL = "claude_skill"  # Has SKILL.md, no apm.yml
    HOOK_PACKAGE = "hook_package"  # Has hooks/hooks.json, no apm.yml or SKILL.md
    HYBRID = "hybrid"  # Has both apm.yml and SKILL.md (root)
    AGENT_PLUGIN = "agent_plugin"  # Has root plugin.json with Agent Plugins schema
    MARKETPLACE_PLUGIN = "marketplace_plugin"  # Has plugin.json or .claude-plugin/
    SKILL_BUNDLE = "skill_bundle"  # Has skills/<name>/SKILL.md (nested), apm.yml optional
    INVALID = "invalid"  # None of the above


class PackageContentType(Enum):
    """Explicit package content type declared in apm.yml.

    This is the user-facing `type` field in apm.yml that controls how the
    package is processed during install/compile:
    - INSTRUCTIONS: Compile to AGENTS.md only, no skill created
    - SKILL: Install as native skill only, no AGENTS.md compilation
    - HYBRID: Both AGENTS.md instructions AND skill installation (default)
    - PROMPTS: Commands/prompts only, no instructions or skills
    """

    INSTRUCTIONS = "instructions"  # Compile to AGENTS.md only
    SKILL = "skill"  # Install as native skill only
    HYBRID = "hybrid"  # Both (default)
    PROMPTS = "prompts"  # Commands/prompts only

    @classmethod
    def from_string(cls, value: str) -> PackageContentType:
        """Parse a string value into a PackageContentType enum.

        Args:
            value: String value to parse (e.g., "instructions", "skill")

        Returns:
            PackageContentType: The corresponding enum value

        Raises:
            ValueError: If the value is not a valid package content type
        """
        if not value:
            raise ValueError("Package type cannot be empty")

        value_lower = value.lower().strip()
        for member in cls:
            if member.value == value_lower:
                return member

        valid_types = ", ".join(f"'{m.value}'" for m in cls)
        raise ValueError(f"Invalid package type '{value}'. Valid types are: {valid_types}")


class ValidationError(Enum):
    """Types of validation errors for APM packages."""

    MISSING_APM_YML = "missing_apm_yml"
    MISSING_APM_DIR = "missing_apm_dir"
    INVALID_YML_FORMAT = "invalid_yml_format"
    MISSING_REQUIRED_FIELD = "missing_required_field"
    INVALID_VERSION_FORMAT = "invalid_version_format"
    INVALID_DEPENDENCY_FORMAT = "invalid_dependency_format"
    EMPTY_APM_DIR = "empty_apm_dir"
    INVALID_PRIMITIVE_STRUCTURE = "invalid_primitive_structure"


class InvalidVirtualPackageExtensionError(ValueError):
    """Raised when a virtual package file has an invalid extension."""

    pass


@dataclass
class ValidationResult:
    """Result of APM package validation."""

    is_valid: bool
    errors: list[str]
    warnings: list[str]
    package: APMPackage | None = None
    agent_plugin: AgentPlugin | None = None
    package_type: PackageType | None = None  # APM_PACKAGE, CLAUDE_SKILL, or HYBRID
    legacy_metadata_only: bool = False

    def __init__(self):
        self.is_valid = True
        self.errors = []
        self.warnings = []
        self.package = None
        self.agent_plugin = None
        self.package_type = None
        self.legacy_metadata_only = False

    def add_error(self, error: str) -> None:
        """Add a validation error."""
        self.errors.append(error)
        self.is_valid = False

    def add_warning(self, warning: str) -> None:
        """Add a validation warning."""
        self.warnings.append(warning)

    def has_issues(self) -> bool:
        """Check if there are any errors or warnings."""
        return bool(self.errors or self.warnings)

    def summary(self) -> str:
        """Get a summary of validation results."""
        if self.is_valid and not self.warnings:
            return "[+] Package is valid"
        elif self.is_valid and self.warnings:
            return f"[!] Package is valid with {len(self.warnings)} warning(s)"
        else:
            return f"[x] Package is invalid with {len(self.errors)} error(s)"


# Canonical order of the directories that mark a Claude Code marketplace
# plugin.  Tests assert this ordering on ``DetectionEvidence.plugin_dirs_present``
# so adding a new directory here is a public-API change.
_PLUGIN_DIRS: tuple[str, ...] = ("agents", "skills", "commands")


def _has_hook_json(package_path: Path) -> bool:
    """Check if the package has hook JSON files in hooks/ or .apm/hooks/."""
    for hooks_dir in [package_path / "hooks", package_path / APM_DIR / "hooks"]:
        if hooks_dir.exists() and any(hooks_dir.glob("*.json")):
            return True
    return False


def _canvas_extension_names(package_path: Path) -> list[str]:
    """Return sorted canvas bundle names declared under .apm/extensions/.

    A canvas bundle is a directory carrying an executable ``extension.mjs``
    marker (experimental, Copilot-only). Surfacing it lets validation treat a
    canvas-only package as non-empty and warn that it ships gated executable
    code. The scan is independent of the ``canvas`` experimental flag so an
    author is always informed about what their package contains.
    """
    try:
        from ..integration.canvas_integrator import CanvasIntegrator

        return [bundle.name for bundle in CanvasIntegrator.find_canvas_bundles(package_path)]
    except Exception:
        return []


@dataclass(frozen=True)
class DetectionEvidence:
    """Snapshot of the file-system signals that drove classification.

    Returned from :func:`gather_detection_evidence` and consumed by
    install-time observability (verbose detection traces, near-miss
    warnings, deploy-summary labelling).  Kept independent of
    :func:`detect_package_type` so that the classification function can
    keep its existing ``(PackageType, Optional[Path])`` return signature
    while observability code can pull richer detail on demand.
    """

    has_apm_yml: bool
    has_skill_md: bool
    has_hook_json: bool
    plugin_json_path: Path | None
    plugin_dirs_present: tuple[str, ...]
    has_claude_plugin_dir: bool = False
    nested_skill_dirs: tuple[str, ...] = ()
    has_plugin_manifest: bool = False

    @property
    def has_plugin_evidence(self) -> bool:
        """True if a real plugin manifest is present.

        Only ``plugin.json`` or ``.claude-plugin/`` directory count as
        plugin evidence.  Bare ``skills/``, ``agents/``, ``commands/``
        directories do NOT -- those are handled by the SKILL_BUNDLE
        classification path instead.
        """
        return self.has_plugin_manifest


def gather_detection_evidence(package_path: Path) -> DetectionEvidence:
    """Collect all package-type signals from a directory in one pass.

    Pure: no side-effects, no file mutations. Stat-cheap except when
    ``apm.yml`` is present without a ``.apm/`` directory, in which case it
    is parsed once to detect declared dependencies.  See
    :class:`DetectionEvidence` for the shape of the return value.

    Internally delegates to :class:`~.format_detection.PackageFormatRegistry`
    so each signal is gathered by its dedicated detector.

    Note: ``plugin_dirs_present`` is always populated (enumerating
    ``agents/``, ``skills/``, ``commands/`` if they exist) even when no
    plugin manifest is present, because observability callers use the field
    for near-miss warnings independently of classification.
    """
    from .format_detection import (
        _PLUGIN_DIRS,
        PackageFormatRegistry,
    )

    registry = PackageFormatRegistry()
    report = registry.detect(package_path)

    cp = report.claude_plugin
    sm = report.skill_md
    ay = report.apm_yml
    hj = report.hook_json

    plugin_json_path = cp.plugin_json_path if cp is not None else None
    has_claude_plugin_dir = cp.has_claude_plugin_dir if cp is not None else False
    has_plugin_manifest = cp is not None

    # Always enumerate plugin-layout dirs for observability (near-miss warnings
    # want to know about agents/skills/commands even when no manifest is present).
    plugin_dirs_present = tuple(name for name in _PLUGIN_DIRS if (package_path / name).is_dir())

    nested_skill_dirs = sm.nested_skill_dirs if sm is not None else ()

    return DetectionEvidence(
        has_apm_yml=ay is not None,
        has_skill_md=sm is not None and sm.skill_md_path is not None,
        has_hook_json=hj is not None,
        plugin_json_path=plugin_json_path,
        plugin_dirs_present=plugin_dirs_present,
        has_claude_plugin_dir=has_claude_plugin_dir,
        nested_skill_dirs=nested_skill_dirs,
        has_plugin_manifest=has_plugin_manifest,
    )


def detect_package_type(
    package_path: Path,
    *,
    agent_plugin_detection: AgentPluginDetection | None = None,
) -> tuple[PackageType, Path | None]:
    """Classify a package directory into a ``PackageType``.

    Thin facade over :class:`~.format_detection.PackageFormatRegistry` +
    :class:`~.format_detection.NormalizationPlanner`.  All detection logic
    lives in those classes; this function preserves the existing call-site
    signature ``(PackageType, plugin_json_path | None)``.

    Cascade order (first match wins -- implemented in NormalizationPlanner):

    1. Eligible ``apm.yml`` -- preserve root or nested skill semantics,
       otherwise select ``APM_PACKAGE``.
    2. ``AGENT_PLUGIN`` -- root ``plugin.json`` with the Agent Plugins schema.
    3. ``MARKETPLACE_PLUGIN`` -- plugin manifest present: ``plugin.json``
       OR ``.claude-plugin/`` directory.
    4. ``HYBRID`` -- root ``SKILL.md`` AND ``apm.yml`` (eligible or
       metadata-only).
    5. ``CLAUDE_SKILL`` -- root ``SKILL.md`` only (no ``apm.yml``).
    6. ``SKILL_BUNDLE`` -- nested ``skills/<x>/SKILL.md`` detected;
       ``apm.yml`` optional; no ``.apm/`` required.
    7. ``HOOK_PACKAGE`` -- ``hooks/*.json`` only, no other signals.
    8. ``INVALID`` -- nothing recognisable.

    Returns:
        A ``(package_type, plugin_json_path)`` tuple.  *plugin_json_path*
        is non-None only when ``AGENT_PLUGIN`` or ``MARKETPLACE_PLUGIN`` was matched via an
        actual ``plugin.json`` file (not via directory evidence alone).
    """
    from .format_detection import NormalizationPlanner, PackageFormatRegistry

    report = PackageFormatRegistry().detect(
        package_path,
        agent_plugin_detection=agent_plugin_detection,
    )
    pkg_type, plugin_json_path = NormalizationPlanner().plan(report)
    return pkg_type, plugin_json_path


def _apm_yml_declares_dependencies(apm_yml_path: Path) -> bool:
    """Return True iff ``apm.yml`` declares at least one dependency.

    Used by ``_validate_apm_package_with_yml`` to accept a dep-only
    ``apm.yml`` (no ``.apm/`` directory) as a valid curated aggregator
    (#1094). Any non-empty ``apm``, ``mcp`` or ``lsp`` list under
    ``dependencies`` OR ``devDependencies`` qualifies, so an LSP-only
    package is accepted from every source kind (#4214, #4257). Tolerant of malformed YAML /
    missing keys: returns False on any parse problem so callers fall
    back to the legacy "missing .apm/" diagnostic instead of silently
    accepting a malformed manifest.
    """
    try:
        from ..utils.yaml_io import load_yaml

        data = load_yaml(apm_yml_path) or {}
    except Exception:
        return False
    if not isinstance(data, dict):
        return False

    def _has_listed_deps(block: object) -> bool:
        if not isinstance(block, dict):
            return False
        # Schema requires `apm`, `mcp` and `lsp` to be lists of strings or dicts
        # (see APMPackage._parse_dependency_dict). Non-list values, or
        # lists with no parseable entries, are malformed; treat them as
        # "no declared dependencies" so the caller falls through to the
        # legacy "missing .apm/" diagnostic instead of silently accepting
        # a malformed manifest.
        for key in ("apm", "mcp", "lsp"):
            value = block.get(key)
            if isinstance(value, list) and any(isinstance(entry, (str, dict)) for entry in value):
                return True
        return False

    return _has_listed_deps(data.get("dependencies")) or _has_listed_deps(
        data.get("devDependencies")
    )


def agent_plugin_package(package_dir: Path) -> APMPackage | None:
    """The package an Agent Plugin folder declares, read through its canonical IR.

    The one reader for every consumer that walks package manifests (#7511): an
    Agent Plugin's ``apm.yml`` is a config-only sidecar (``includes: []``, no name
    or version), never a package manifest of its own. ``None`` when *package_dir*
    is not an Agent Plugin; ``ValueError`` when it is one that cannot be read.

    cost: one stat for folders without a root ``plugin.json``; else one native
    plugin load, shared by detection and validation.
    """
    root = Path(package_dir)
    if not (root / "plugin.json").is_file():
        return None
    native = detect_agent_plugin(root)
    if native is None:
        return None
    detected = detect_package_type(root, agent_plugin_detection=native)
    if detected[0] is not PackageType.AGENT_PLUGIN:
        return None
    validation = validate_apm_package(
        root, read_only=True, agent_plugin_detection=native, detected=detected
    )
    if validation.package is None:
        raise ValueError("; ".join(validation.errors) or f"invalid Agent Plugin: {package_dir}")
    return validation.package


def validate_apm_package(
    package_path: Path,
    *,
    source_path: Path | None = None,
    agent_plugin_detection: AgentPluginDetection | None = None,
    read_only: bool = False,
    create_config: bool | None = None,
    detected: tuple[PackageType, Path | None] | None = None,
) -> ValidationResult:
    """Validate that a directory contains a valid APM package or Claude Skill.

    *detected* is the caller's :func:`detect_package_type` result for
    *package_path*, taken immediately before this call with nothing written
    in between; it is consumed before any normalization writes (#5838).

    Supports six package types:
    - APM_PACKAGE: Has apm.yml (with .apm/ for own primitives, or
      dep-only as a curated dependency aggregator -- #1094)
    - CLAUDE_SKILL: Has SKILL.md but no apm.yml (auto-generates apm.yml)
    - HOOK_PACKAGE: Has hooks/*.json but no apm.yml or SKILL.md
    - MARKETPLACE_PLUGIN: Has plugin.json or .claude-plugin/ (synthesizes apm.yml)
    - HYBRID: Has both apm.yml and root SKILL.md
    - SKILL_BUNDLE: Has skills/<name>/SKILL.md, apm.yml optional

    Args:
        package_path: Path to the directory to validate
        read_only: Reject formats requiring normalization and avoid config creation.
        create_config: Whether a missing user config may be created; defaults
            to ``not read_only``.

    Returns:
        ValidationResult: Validation results with any errors/warnings
    """
    from apm_cli.core.scope import manifest_file

    config_writable = (not read_only) if create_config is None else create_config
    result = ValidationResult()

    # Check if directory exists
    if not package_path.exists():
        result.add_error(f"Package directory does not exist: {package_path}")
        return result

    if not package_path.is_dir():
        result.add_error(f"Package path is not a directory: {package_path}")
        return result

    package_root = package_path.resolve()
    if agent_plugin_detection is not None and (
        agent_plugin_detection.manifest_path.parent.resolve() != package_root
    ):
        result.add_error("Agent Plugin detection root does not match package path")
        return result

    native_detection = agent_plugin_detection
    if native_detection is None:
        native_detection = detect_agent_plugin(package_path)
    if detected is None:
        pkg_type, plugin_json_path = detect_package_type(
            package_path,
            agent_plugin_detection=native_detection,
        )
    else:
        pkg_type, plugin_json_path = detected
    if pkg_type not in {PackageType.AGENT_PLUGIN, PackageType.INVALID}:
        native_detection = None
    result.package_type = pkg_type

    if pkg_type == PackageType.INVALID:
        if native_detection is not None and native_detection.error is not None:
            result.add_error(f"Failed to process Agent Plugin: {native_detection.error}")
            return result
        # Two sub-cases of INVALID:
        # 1. apm.yml present but no .apm/ directory (or .apm is a file)
        # 2. Nothing recognizable at all
        apm_yml_path = manifest_file(package_path)
        if apm_yml_path.exists():
            apm_path = package_path / APM_DIR
            if apm_path.exists() and not apm_path.is_dir():
                result.add_error(".apm must be a directory")
            else:
                result.legacy_metadata_only = not apm_path.exists()
                result.add_error(
                    f"Not a valid APM package: {package_path.name} has apm.yml but "
                    "is missing the required .apm/ directory. "
                    "Add .apm/ with primitives (instructions, skills, etc.), "
                    "declare dependencies in apm.yml (curated aggregator), "
                    "or add skills/<name>/SKILL.md for a skill bundle."
                )
        else:
            from apm_cli.integration.skill_discovery import no_skills_reason

            reason = no_skills_reason(package_path, package_path.name)
            result.add_error(
                f"Not a valid APM package: no apm.yml, SKILL.md, hooks, or "
                f"plugin structure found in {package_path.name}. "
                "Ensure the package has SKILL.md (skill bundle), "
                "apm.yml + .apm/ (APM package), or plugin.json (Claude plugin) "
                "at its root." + (f" {reason}" if reason else "")
            )
        return result

    # Handle hook-only packages (no apm.yml or SKILL.md)
    if result.package_type == PackageType.HOOK_PACKAGE:
        return _validate_hook_package(package_path, result, source_path=source_path)

    # Handle Agent Plugins through their native immutable contract owner.
    if result.package_type == PackageType.AGENT_PLUGIN:
        return _validate_agent_plugin(
            package_path,
            plugin_json_path,
            result,
            source_path=source_path,
            detection=native_detection,
            create_config=config_writable,
        )

    # Handle Claude Skills (no apm.yml) - auto-generate minimal apm.yml
    skill_md_path = package_path / SKILL_MD_FILENAME
    if result.package_type == PackageType.CLAUDE_SKILL:
        return _validate_claude_skill(package_path, skill_md_path, result)

    # Handle Marketplace Plugins (no apm.yml) - synthesize apm.yml from plugin.json
    if result.package_type == PackageType.MARKETPLACE_PLUGIN:
        from apm_cli.codex_plugins.manifest import is_codex_compatibility_manifest

        if is_codex_compatibility_manifest(package_path, plugin_json_path):
            result = _validate_codex_plugin(package_path, result, source_path=source_path)
        elif read_only:
            result.add_error("Plugin requires normalization; prepare a local APM package manually.")
        else:
            result = _validate_marketplace_plugin(
                package_path,
                plugin_json_path,
                result,
                source_path=source_path,
            )
        return result

    # Handle Skill Bundles (nested skills/<name>/SKILL.md)
    if result.package_type == PackageType.SKILL_BUNDLE:
        return _validate_skill_bundle(
            package_path, result, source_path=source_path, create_config=config_writable
        )

    # Standard APM package or HYBRID validation (has apm.yml)
    apm_yml_path = manifest_file(package_path)

    # HYBRID packages: if .apm/ exists, fall through to standard validation
    # (back-compat for packages that ship both .apm/ primitives AND SKILL.md).
    # Otherwise validate as a skill bundle with apm.yml metadata.
    if result.package_type == PackageType.HYBRID:
        return _validate_hybrid_package(
            package_path,
            apm_yml_path,
            result,
            source_path=source_path,
            create_config=config_writable,
        )

    return _validate_apm_package_with_yml(
        package_path,
        apm_yml_path,
        result,
        source_path=source_path,
        create_config=config_writable,
    )


def _validate_agent_plugin(
    package_path: Path,
    plugin_json_path: Path | None,
    result: ValidationResult,
    *,
    source_path: Path | None = None,
    detection: AgentPluginDetection | None = None,
    create_config: bool = True,
) -> ValidationResult:
    """Validate an Agent Plugin without entering Claude normalization."""
    if plugin_json_path is None:
        result.add_error("Agent Plugin package is missing plugin.json")
        return result
    if detection is None or detection.plugin is None:
        result.add_error("Agent Plugin detection did not produce a canonical plugin")
        return result

    try:
        plugin = detection.plugin
        from ..agent_plugins.projection import project_agent_plugin_package

        package = project_agent_plugin_package(plugin, create_config=create_config)
        if source_path is not None:
            package.source_path = source_path.resolve()
    except AgentPluginError as exc:
        result.add_error(f"Failed to process Agent Plugin: {exc}")
        return result

    result.agent_plugin = plugin
    result.package = package
    for diagnostic in plugin.diagnostics:
        message = f"{diagnostic.code}: {diagnostic.message}"
        result.add_warning(message)
    result.package_type = PackageType.AGENT_PLUGIN
    return result


def _validate_hook_descriptors(package_path: Path, result: ValidationResult) -> None:
    """Validate discovered descriptors through the neutral grammar before admission."""
    import json

    from ..hook_contract import HookContractError, parse_hook_source
    from ..integration.hook_integrator import HookIntegrator
    from ..utils.path_security import PathTraversalError, ensure_path_within
    from ..utils.paths import portable_relpath

    hook_files = HookIntegrator().find_hook_files(package_path)
    if not hook_files:
        result.add_error("Hook package has no deployable hook descriptors.")
        return
    for hook_file in hook_files:
        try:
            ensure_path_within(hook_file, package_path)
            with hook_file.open(encoding="utf-8") as handle:
                parse_hook_source(json.load(handle))
        except (
            OSError,
            UnicodeError,
            json.JSONDecodeError,
            HookContractError,
            PathTraversalError,
        ) as exc:
            result.add_error(
                f"Invalid hook descriptor {portable_relpath(hook_file, package_path)}: {exc}. "
                "Fix the hook JSON and retry installation."
            )


def _validate_hook_package(
    package_path: Path,
    result: ValidationResult,
    *,
    source_path: Path | None = None,
) -> ValidationResult:
    """Admit an existing hook-only layout without synthesizing a source manifest."""
    from .apm_package import APMPackage

    _validate_hook_descriptors(package_path, result)
    if not result.is_valid:
        return result

    package_name = package_path.name

    # Create APMPackage from directory name
    package = APMPackage(
        name=package_name,
        version="1.0.0",
        description=f"Hook package: {package_name}",
        package_path=package_path,
        source_path=source_path,
        type=PackageContentType.HYBRID,
    )
    result.package = package

    return result


def _validate_claude_skill(
    package_path: Path, skill_md_path: Path, result: ValidationResult
) -> ValidationResult:
    """Validate a Claude Skill and create APMPackage directly from SKILL.md metadata.

    Args:
        package_path: Path to the package directory
        skill_md_path: Path to SKILL.md
        result: ValidationResult to populate

    Returns:
        ValidationResult: Updated validation result
    """
    from apm_cli.utils.yaml_io import load_frontmatter

    from .apm_package import APMPackage

    try:
        with open(skill_md_path, encoding="utf-8") as f:
            post = load_frontmatter(f)

        skill_name = post.metadata.get("name", package_path.name)
        skill_description = post.metadata.get("description", f"Claude Skill: {skill_name}")
        skill_license = post.metadata.get("license")

        result.package = APMPackage(
            name=skill_name,
            version="unknown",
            description=skill_description,
            license=skill_license,
            package_path=package_path,
            type=PackageContentType.SKILL,
        )
    except Exception as e:
        result.add_error(f"Failed to process {SKILL_MD_FILENAME}: {e}")
        return result

    return result


def _validate_skill_bundle(
    package_path: Path,
    result: ValidationResult,
    *,
    source_path: Path | None = None,
    create_config: bool = True,
) -> ValidationResult:
    """Validate a SKILL_BUNDLE package (nested skills/<name>/SKILL.md).

    For each ``skills/<name>/`` with a SKILL.md:
    - Validate path segments (no traversal).
    - Ensure resolved path is within package_path/skills.
    - Validate frontmatter: name field equals ``<name>``, description present,
      ASCII-only content.
    - Collect errors with the ``skills/<name>/SKILL.md`` path.

    apm.yml is OPTIONAL: if present, parse + merge metadata; if absent,
    synthesize APMPackage from the bundle (name from directory, version 0.0.0).

    Args:
        package_path: Path to the package directory
        result: ValidationResult to populate

    Returns:
        ValidationResult: Updated validation result
    """
    from ..utils.path_security import (
        ensure_path_within_resolved,
        resolve_for_containment,
        validate_path_segments,
    )
    from ..utils.yaml_io import load_frontmatter
    from .apm_package import APMPackage

    skills_dir = package_path / "skills"
    from apm_cli.core.scope import manifest_file

    apm_yml_path = manifest_file(package_path)

    from apm_cli.integration.skill_discovery import (
        DEFAULT_LIMITS,
        package_skills,
        read_frontmatter_prefix,
        walks_package,
    )
    from apm_cli.utils.yaml_io import loads_frontmatter

    # Enumerate nested skill dirs: the discovery owner for a package without
    # apm.yml (#5990), APM's own skills/<name>/ layout otherwise.
    # APM's skills/<name>/ layout fails closed as before; a package without
    # apm.yml adds the skills the discovery owner finds elsewhere (#5990).
    nested_dirs = (
        [d for d in sorted(skills_dir.iterdir()) if d.is_dir() and (d / SKILL_MD_FILENAME).exists()]
        if skills_dir.is_dir()
        else []
    )
    labels: dict[Path, str] = {}
    if walks_package(package_path):
        discovery = package_skills(package_path)
        for warning in discovery.warnings:
            result.add_warning(warning)
        for message in discovery.conflict_messages():
            result.add_warning(message)
        # Every skill a selection may name is package content; install picks or refuses.
        for skill in discovery.path_selectable():
            if PurePosixPath(skill.subpath).parent.as_posix() != "skills":
                nested_dirs.append(package_path / skill.subpath)
                labels[package_path / skill.subpath] = skill.subpath

    if not nested_dirs:
        result.add_error(
            f"No valid skills found in {package_path.name}. A skill is a folder with a "
            "SKILL.md whose frontmatter has a name and a description."
            if labels or not skills_dir.is_dir()
            else f"SKILL_BUNDLE detected but no valid skills/<name>/SKILL.md found "
            f"in {package_path.name}/skills/"
        )
        return result

    # Read-only loop: the base is observed once here; each SKILL.md is resolved at use.
    resolved_skills_dir = resolve_for_containment(skills_dir) if skills_dir.is_dir() else None
    resolved_package_dir = resolve_for_containment(package_path)
    skill_names: list[str] = []
    for skill_dir in nested_dirs:
        name = skill_dir.name
        label = labels.get(skill_dir, f"skills/{name}")

        # Path safety: reject traversal in directory name
        try:
            validate_path_segments(name, context=label)
        except ValueError as e:
            result.add_error(str(e))
            continue

        # Path safety: ensure resolved SKILL.md is within skills/
        skill_md_path = skill_dir / SKILL_MD_FILENAME
        try:
            ensure_path_within_resolved(
                skill_md_path,
                resolved_package_dir if skill_dir in labels else resolved_skills_dir,
            )
        except ValueError as e:
            result.add_error(str(e))
            continue

        # Validate frontmatter: a discovered skill through the owner's bounded reader.
        try:
            if skill_dir in labels:
                block = read_frontmatter_prefix(skill_md_path, DEFAULT_LIMITS.max_frontmatter_bytes)
                post = loads_frontmatter(block)
            else:
                with open(skill_md_path, encoding="utf-8") as f:
                    post = load_frontmatter(f)
        except Exception as e:
            result.add_error(f"{label}/SKILL.md: failed to parse frontmatter: {e}")
            continue

        # Name field must equal directory name (if present)
        fm_name = post.metadata.get("name", "")
        if fm_name and fm_name != name:
            result.add_warning(
                f"{label}/SKILL.md: frontmatter name '{fm_name}' "
                f"does not match directory name '{name}' "
                f"(APM will use directory name '{name}' for deployment)"
            )

        # Description must be present
        fm_desc = post.metadata.get("description", "")
        if not fm_desc:
            result.add_warning(f"{label}/SKILL.md: missing 'description' in frontmatter")

        # ASCII-only check on frontmatter values (warn only -- many real-world
        # packages use non-ASCII descriptions, e.g. i18n skill repos)
        for key, val in post.metadata.items():
            if isinstance(val, str) and not val.isascii():
                result.add_warning(
                    f"{label}/SKILL.md: frontmatter field '{key}' contains non-ASCII characters"
                )
                break

        skill_names.append(name)

    if not skill_names and result.errors:
        # All skills failed validation
        return result

    # Build APMPackage: use apm.yml if present, otherwise synthesize
    if apm_yml_path.exists():
        try:
            package = APMPackage.from_apm_yml(
                apm_yml_path, source_path=source_path, create_config=create_config
            )
        except (ValueError, FileNotFoundError) as e:
            result.add_error(f"Invalid apm.yml: {e}")
            return result
    else:
        # Synthesize minimal APMPackage from bundle directory
        package = APMPackage(
            name=package_path.name,
            version="0.0.0",
            description=f"Skill bundle: {package_path.name}",
            package_path=package_path,
            type=PackageContentType.SKILL,
        )

    result.package = package
    return result


def _validate_hybrid_package(
    package_path: Path,
    apm_yml_path: Path,
    result: ValidationResult,
    *,
    source_path: Path | None = None,
    create_config: bool = True,
) -> ValidationResult:
    """Validate a HYBRID package (apm.yml + SKILL.md).

    Two sub-cases:

    1. ``.apm/`` directory present -- fall through to the standard
       ``_validate_apm_package_with_yml`` path for full back-compat.
    2. No ``.apm/`` -- treat as a *skill bundle* whose metadata comes from
       ``apm.yml`` (authoritative for name/version/license/deps) and whose
       runtime behavior is driven by ``SKILL.md``.  This is the Genesis
       layout: ``apm.yml`` + ``SKILL.md`` + optional sub-directories at
       repo root, no ``.apm/``.

    Args:
        package_path: Path to the package directory
        apm_yml_path: Path to apm.yml
        result: ValidationResult to populate

    Returns:
        ValidationResult: Updated validation result
    """
    # Back-compat: if .apm/ exists, the author intends independent primitives.
    apm_dir = package_path / APM_DIR
    if apm_dir.exists() and apm_dir.is_dir():
        return _validate_apm_package_with_yml(
            package_path,
            apm_yml_path,
            result,
            source_path=source_path,
            create_config=create_config,
        )

    # --- Skill-bundle path (no .apm/) ---
    from .apm_package import APMPackage

    # Parse apm.yml -- authoritative for APM-owned fields.
    try:
        package = APMPackage.from_apm_yml(
            apm_yml_path, source_path=source_path, create_config=create_config
        )
    except (ValueError, FileNotFoundError) as e:
        result.add_error(f"Invalid apm.yml: {e}")
        return result

    # Require SKILL.md present and minimally readable.
    skill_md_path = package_path / SKILL_MD_FILENAME
    if not skill_md_path.exists():
        result.add_error(f"HYBRID package missing {SKILL_MD_FILENAME}")
        return result

    try:
        from apm_cli.utils.yaml_io import load_frontmatter

        with open(skill_md_path, encoding="utf-8") as f:
            load_frontmatter(f)  # Parse only to surface malformed frontmatter.

        # Metadata model for HYBRID packages: apm.yml.description and
        # SKILL.md frontmatter description are INDEPENDENT fields with
        # different consumers and MUST NOT be merged.
        #
        #   * apm.yml.description -> human tagline rendered by `apm view`,
        #     `apm search`, `apm deps list`, marketplace/registry indexes.
        #   * SKILL.md description -> agent-runtime invocation matcher
        #     (per agentskills.io), consumed verbatim by Claude/Copilot/etc.
        #     APM never reads or mutates this field; the file is copied
        #     byte-for-byte into <target>/skills/<name>/ at integrate time.
        #
        # Authors who ship a HYBRID package are expected to populate both
        # descriptions independently. The pack-time check in
        # `apm_cli.bundle.packer` warns when apm.yml.description is missing
        # so the human-facing surfaces (search/listings) do not degrade
        # silently while the agent runtime keeps working.

    except Exception as e:
        result.add_warning(f"Could not parse {SKILL_MD_FILENAME} frontmatter: {e}")

    result.package = package
    # package_type already set to HYBRID by the caller
    return result


def _validate_codex_plugin(
    package_path: Path,
    result: ValidationResult,
    *,
    source_path: Path | None = None,
) -> ValidationResult:
    """Project native identity without a synthetic manifest or loose MCP extraction."""
    from apm_cli.codex_plugins.manifest import load_codex_compatibility_manifest

    from .apm_package import APMPackage

    try:
        plugin = load_codex_compatibility_manifest(package_path)
    except (OSError, ValueError) as error:
        result.add_error(f"Invalid Codex compatibility plugin: {error}")
        return result
    result.package_type = PackageType.MARKETPLACE_PLUGIN
    result.package = APMPackage(
        name=plugin.name,
        version=plugin.version,
        package_path=package_path,
        source_path=source_path or package_path,
        codex_plugin=plugin,
    )
    return result


def _validate_marketplace_plugin(
    package_path: Path,
    plugin_json_path: Path | None,
    result: ValidationResult,
    *,
    source_path: Path | None = None,
) -> ValidationResult:
    """Validate a Claude plugin and synthesize apm.yml.

    plugin.json is **optional** per the spec.  When present it provides
    metadata (name, version, description ...).  When absent the plugin name is
    derived from the directory name and all other fields default gracefully.

    Args:
        package_path: Path to the package directory
        plugin_json_path: Path to plugin.json if found, or None
        result: ValidationResult to populate
        source_path: Original source directory for resolving relative dependencies

    Returns:
        ValidationResult: Updated validation result with MARKETPLACE_PLUGIN type
    """
    from apm_cli.codex_plugins.manifest import is_codex_compatibility_manifest

    from ..deps.plugin_parser import normalize_plugin_directory
    from .apm_package import APMPackage

    if is_codex_compatibility_manifest(package_path, plugin_json_path):
        return _validate_codex_plugin(package_path, result, source_path=source_path)

    try:
        from ..core.scope import manifest_file
        from ..utils.yaml_io import sealed_bytes

        # An image sealed against its unchanged source this run (#5838) is
        # already normalized; its verified manifest is served from memory.
        apm_yml_path = manifest_file(package_path)
        if sealed_bytes(apm_yml_path) is None:
            # Normalize the plugin directory; plugin.json is optional metadata
            apm_yml_path = normalize_plugin_directory(package_path, plugin_json_path)

        # Load the synthesized apm.yml
        package = APMPackage.from_apm_yml(apm_yml_path, source_path=source_path)
        result.package = package
        result.package_type = PackageType.MARKETPLACE_PLUGIN

    except Exception as e:
        result.add_error(f"Failed to process Claude plugin: {e}")
        return result

    return result


def validate_legacy_marketplace_plugin(
    package_path: Path,
    plugin_json_path: Path | None,
    *,
    source_path: Path | None = None,
) -> ValidationResult:
    """Normalize a detected legacy plugin without changing format precedence."""
    return _validate_marketplace_plugin(
        package_path,
        plugin_json_path,
        ValidationResult(),
        source_path=source_path,
    )


def _validate_apm_package_with_yml(
    package_path: Path,
    apm_yml_path: Path,
    result: ValidationResult,
    *,
    source_path: Path | None = None,
    create_config: bool = True,
) -> ValidationResult:
    """Validate a standard APM package with apm.yml.

    Args:
        package_path: Path to the package directory
        apm_yml_path: Path to apm.yml
        result: ValidationResult to populate

    Returns:
        ValidationResult: Updated validation result
    """
    from .apm_package import APMPackage

    # Try to parse apm.yml
    try:
        package = APMPackage.from_apm_yml(
            apm_yml_path, source_path=source_path, create_config=create_config
        )
        result.package = package
    except (ValueError, FileNotFoundError) as e:
        result.add_error(f"Invalid apm.yml: {e}")
        return result

    # Check for .apm directory
    apm_dir = package_path / APM_DIR
    if not apm_dir.exists():
        # Dep-only packages (apm.yml with dependencies, no .apm/) are valid
        # curated aggregators (#1094). Only fail if there are no dependencies
        # either -- that's the original "unfinished package" diagnostic.
        if _apm_yml_declares_dependencies(apm_yml_path):
            return result
        result.add_error(
            f"Missing required directory: {APM_DIR}/ -- "
            "an APM package with apm.yml needs either a .apm/ directory "
            "containing primitives, or dependencies declared in apm.yml. "
            "Alternatively, add a SKILL.md to make this a skill bundle."
        )
        return result

    if not apm_dir.is_dir():
        result.add_error(f"{APM_DIR} must be a directory")
        return result

    # Check if .apm directory has any content
    primitive_types = ["instructions", "chatmodes", "contexts", "prompts"]
    has_primitives = False

    for primitive_type in primitive_types:
        primitive_dir = apm_dir / primitive_type
        if primitive_dir.exists() and primitive_dir.is_dir():
            # Check if directory has any markdown files
            md_files = list(primitive_dir.glob("*.md"))
            if md_files:
                has_primitives = True
                # Validate each primitive file has basic structure
                for md_file in md_files:
                    try:
                        content = md_file.read_text(encoding="utf-8")
                        if not content.strip():
                            result.add_warning(
                                f"Empty primitive file: {md_file.relative_to(package_path)}"
                            )
                    except Exception as e:
                        result.add_warning(
                            f"Could not read primitive file {md_file.relative_to(package_path)}: {e}"
                        )

    # Also check for hooks (JSON files in .apm/hooks/ or hooks/)
    if not has_primitives:
        has_primitives = _has_hook_json(package_path)

    # Canvas extensions: experimental, Copilot-only bundles that ship an
    # executable extension.mjs. They count as primitives (so a canvas-only
    # package is not mis-flagged as empty) and earn an explicit warning that
    # they are gated executable code.
    canvas_names = _canvas_extension_names(package_path)
    if canvas_names:
        has_primitives = True
        result.add_warning(
            "Canvas extension(s) found (experimental, Copilot-only): "
            f"{', '.join(canvas_names)}. These ship executable extension.mjs "
            "code; consumers must enable the 'canvas' experimental flag, and "
            "dependents must approve the package via 'apm approve <pkg>' to install them."
        )

    if not has_primitives:
        result.add_warning(f"No primitive files found in {APM_DIR}/ directory")

    # Version format validation (basic semver check)
    if package and package.version is not None:
        # Defensive cast in case YAML parsed a numeric like 1 or 1.0
        version_str = str(package.version).strip()
        if not re.match(r"^\d+\.\d+\.\d+", version_str):
            result.add_warning(
                f"Version '{version_str}' doesn't follow semantic versioning (x.y.z)"
            )

    return result
