"""Unified artifact production -- bundle + marketplace.json from one entrypoint.

The :class:`BuildOrchestrator` inspects ``apm.yml`` and runs whichever
producers are applicable:

* ``dependencies:`` block (including ``{}``) -> :class:`BundleProducer`  -> ``./build/<name>/``
* ``marketplace:`` block   -> :class:`MarketplaceProducer` -> ``.claude-plugin/marketplace.json``
* explicit ``--marketplace`` -> :class:`LocalPublicationProducer` -> native plugin files in each
  local marketplace entry folder

Producers are thin adapters around the existing
:func:`apm_cli.bundle.packer.pack_bundle` and
:class:`apm_cli.marketplace.builder.MarketplaceBuilder` -- the orchestrator
adds no new build logic, only routing.
"""

from __future__ import annotations

import enum
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

import yaml

from apm_cli.core.scope import manifest_file

from ..bundle.formats import BundleFormat
from ..utils.yaml_io import load_yaml
from .remediation import CLAUDE_PLUGIN_LAYOUT

if TYPE_CHECKING:
    from ..marketplace.local_publication import StagedEntry


class OutputKind(enum.Enum):
    """Kinds of artifacts that ``apm pack`` can produce."""

    BUNDLE = "bundle"
    MARKETPLACE = "marketplace"
    PLUGIN_MANIFEST = "plugin_manifest"
    LOCAL_PUBLICATION = "local_publication"


@dataclass
class BuildOptions:
    """Knobs collected from ``apm pack`` flags and passed to producers."""

    project_root: Path
    apm_yml_path: Path
    # Bundle-only options
    bundle_format: BundleFormat | str | None = None
    bundle_target: Any = None
    bundle_archive: bool = False
    bundle_archive_format: str = "zip"
    bundle_output: Path | None = None
    bundle_force: bool = False
    # Marketplace-only options
    marketplace_offline: bool = False
    marketplace_include_prerelease: bool = False
    marketplace_strict_metadata: bool = False
    marketplace_strict_lock: bool = False
    marketplace_formats: tuple[str, ...] | None = None
    marketplace_path_overrides: dict[str, str] | None = None
    # Local plugin publication: the run mode of an explicit --marketplace, else None
    local_publication: str | None = None
    # Common options
    dry_run: bool = False
    verbose: bool = False


@dataclass
class ProducerResult:
    """One producer's contribution to the overall build."""

    kind: OutputKind
    outputs: list[Path] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    payload: Any = None
    prepared: Any = None


@dataclass
class BuildResult:
    """Aggregated outputs and warnings from every producer that ran."""

    outputs: list[Path] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    producer_results: list[ProducerResult] = field(default_factory=list)


class BuildError(Exception):
    """User-facing build error. The CLI maps this to exit code 1."""


class MetadataEnrichmentError(BuildError):
    """Raised when strict marketplace metadata cannot be certified."""

    def __init__(self, metadata_enrichment: Any) -> None:
        """Preserve the canonical result for the CLI's error envelope."""
        self.metadata_enrichment = metadata_enrichment
        super().__init__(
            "Marketplace metadata is incomplete: " + " ".join(metadata_enrichment.warnings)
        )


class LockCommitCheckError(BuildError):
    """Raised by ``--strict-lock`` when a remote catalog commit is not the locked one."""

    def __init__(self, lock_check: Any) -> None:
        """Preserve the canonical report for the CLI's error envelope."""
        self.lock_check = lock_check
        super().__init__(
            " ".join(lock_check.failure_message(entry) for entry in lock_check.strict_failures)
        )


class ArtifactProducer(Protocol):
    """Protocol that every concrete producer must implement."""

    kind: OutputKind

    def produce(self, options: BuildOptions, logger: Any) -> ProducerResult: ...


# ---------------------------------------------------------------------------
# Bundle producer -- thin adapter around bundle.packer.pack_bundle
# ---------------------------------------------------------------------------


class BundleProducer:
    """Produce an APM bundle (or plugin bundle) from the lockfile."""

    kind = OutputKind.BUNDLE

    def produce(self, options: BuildOptions, logger: Any) -> ProducerResult:
        from ..bundle.packer import pack_bundle

        output_dir = options.bundle_output or (options.project_root / "build")
        try:
            pack_result = pack_bundle(
                project_root=options.project_root,
                output_dir=output_dir,
                fmt=options.bundle_format,
                target=options.bundle_target,
                archive=options.bundle_archive,
                archive_format=options.bundle_archive_format,
                dry_run=options.dry_run,
                force=options.bundle_force,
                logger=logger,
            )
        except (FileNotFoundError, ValueError) as exc:
            raise BuildError(str(exc)) from exc

        outputs: list[Path] = []
        if pack_result.bundle_path is not None:
            outputs.append(Path(pack_result.bundle_path))
        return ProducerResult(
            kind=OutputKind.BUNDLE,
            outputs=outputs,
            warnings=list(getattr(pack_result, "warnings", ()) or ()),
            payload=pack_result,
        )


# ---------------------------------------------------------------------------
# Marketplace producer -- thin adapter around MarketplaceBuilder
# ---------------------------------------------------------------------------


class MarketplaceProducer:
    """Produce ``.claude-plugin/marketplace.json`` from the marketplace block."""

    kind = OutputKind.MARKETPLACE

    def prepare(self, options: BuildOptions) -> _MarketplaceBuildPlan:
        """Resolve every selected marketplace output before any artifact write."""
        from ..marketplace.builder import (
            BuildOptions as MktBuildOptions,
        )
        from ..marketplace.builder import (
            MarketplaceBuilder,
            ResolveResult,
        )
        from ..marketplace.errors import BuildError as MktBuildError
        from ..marketplace.lock_check import LockCheckReport, check_catalog_against_lock
        from ..marketplace.migration import (
            ConfigSource,
            detect_config_source,
            load_marketplace_config,
        )
        from ..marketplace.output_profiles import MARKETPLACE_OUTPUTS
        from ..marketplace.yml_schema import MarketplaceYmlError

        warnings: list[str] = []

        def _warn(msg: str) -> None:
            warnings.append(msg)

        project_root = options.project_root
        try:
            source = detect_config_source(project_root)
            config = load_marketplace_config(project_root, warn_callback=_warn)
        except MarketplaceYmlError as exc:
            raise BuildError(f"marketplace config error: {exc}") from exc

        # Resolve which on-disk yml the builder should bind to (purely
        # cosmetic -- the from_config path uses the loaded config object).
        if source == ConfigSource.LEGACY_YML:
            yml_for_builder = project_root / "marketplace.yml"
        else:
            yml_for_builder = manifest_file(project_root)

        mkt_opts = MktBuildOptions(
            dry_run=options.dry_run,
            offline=options.marketplace_offline,
            include_prerelease=options.marketplace_include_prerelease,
        )
        builder = MarketplaceBuilder.from_config(
            config, project_root=project_root, options=mkt_opts
        )
        # Bind the synthetic yml path to the actual on-disk file when it
        # exists so any downstream diagnostics report a real location.
        builder._yml_path = yml_for_builder

        # Apply --marketplace filter: skip outputs not in the requested set
        active_outputs = list(config.outputs)
        if options.marketplace_formats is not None:
            active_outputs = [o for o in active_outputs if o in options.marketplace_formats]

        output_profiles: list[Any] = []
        for output_name in active_outputs:
            profile = MARKETPLACE_OUTPUTS.get(output_name)
            if profile is None:
                valid_targets = ", ".join(sorted(MARKETPLACE_OUTPUTS))
                raise BuildError(
                    f"Unknown marketplace output target: {output_name!r}. "
                    f"Valid targets: {valid_targets}"
                )
            output_profiles.append(profile)

        if not output_profiles:
            return _MarketplaceBuildPlan(
                builder=builder,
                resolve_result=ResolveResult(entries=(), errors=()),
                warnings=warnings,
                outputs=(),
                lock_check=LockCheckReport(),
            )

        try:
            resolve_result = builder.resolve()
        except MktBuildError as exc:
            raise BuildError(str(exc)) from exc

        planned_outputs: list[_PlannedMarketplaceOutput] = []
        for profile in output_profiles:
            from ..marketplace.output_profiles import resolve_effective_output_path

            output_path = resolve_effective_output_path(
                config,
                profile,
                project_root,
                options.marketplace_path_overrides,
            )
            planned_outputs.append(
                _PlannedMarketplaceOutput(
                    profile=profile,
                    output_path=output_path,
                    metadata=builder.remote_metadata_for_profile(profile, resolve_result.entries),
                )
            )

        return _MarketplaceBuildPlan(
            builder=builder,
            resolve_result=resolve_result,
            warnings=warnings,
            outputs=tuple(planned_outputs),
            lock_check=check_catalog_against_lock(
                project_root, config.packages, resolve_result.entries
            ),
        )

    @staticmethod
    def validate_strict_metadata(plan: _MarketplaceBuildPlan) -> None:
        """Fail before mutation when a selected output cannot be certified."""
        for output in plan.outputs:
            if output.metadata is not None and not output.metadata.certifiable:
                raise MetadataEnrichmentError(output.metadata)

    @staticmethod
    def validate_strict_lock(plan: _MarketplaceBuildPlan) -> None:
        """Fail before mutation when a remote catalog commit is not the locked one."""
        if plan.lock_check is not None and plan.lock_check.strict_failures:
            raise LockCommitCheckError(plan.lock_check)

    def produce_prepared(
        self,
        plan: _MarketplaceBuildPlan,
        options: BuildOptions,
    ) -> ProducerResult:
        """Write a marketplace plan whose metadata has already been resolved."""
        from ..marketplace.builder import BuildReport as MarketplaceBuildReport
        from ..marketplace.errors import BuildError as MktBuildError

        if options.marketplace_strict_metadata:
            self.validate_strict_metadata(plan)
        if options.marketplace_strict_lock:
            self.validate_strict_lock(plan)

        output_reports = []
        outputs: list[Path] = []
        for output in plan.outputs:
            try:
                output_report = plan.builder.write_output(
                    output.profile,
                    plan.resolve_result.entries,
                    output.output_path,
                    include_diff=True,
                    remote_metadata=output.metadata,
                    errors=plan.resolve_result.errors,
                )
            except MktBuildError as exc:
                raise BuildError(str(exc)) from exc
            output_reports.extend(output_report.outputs)
            if output_report.output_path is not None:
                outputs.append(Path(output_report.output_path))

        marketplace_report = MarketplaceBuildReport(outputs=tuple(output_reports))
        lock_warnings = plan.lock_check.warnings if plan.lock_check is not None else ()
        warnings = [*plan.warnings, *lock_warnings, *marketplace_report.warnings]

        return ProducerResult(
            kind=OutputKind.MARKETPLACE,
            outputs=outputs,
            warnings=warnings,
            payload=marketplace_report,
            prepared=plan,
        )

    def produce(self, options: BuildOptions, logger: Any) -> ProducerResult:
        """Prepare and write every selected marketplace output."""
        return self.produce_prepared(self.prepare(options), options)


@dataclass(frozen=True)
class _PlannedMarketplaceOutput:
    """One resolved marketplace output ready for a later write."""

    profile: Any
    output_path: Path
    metadata: Any


@dataclass(frozen=True)
class _MarketplaceBuildPlan:
    """All marketplace inputs resolved before an artifact producer writes."""

    builder: Any
    resolve_result: Any
    warnings: list[str]
    outputs: tuple[_PlannedMarketplaceOutput, ...]
    lock_check: Any = None


# ---------------------------------------------------------------------------
# Local publication producer -- native plugin files in each local entry folder
# ---------------------------------------------------------------------------


class _EntryLogger:
    """The logger the exporter gets for a local entry: it keeps warnings, drops the rest.

    The bundle producer packs the project root, never an entry, so an entry's
    warnings are reported by the publication run, under the entry's path.
    """

    verbose = False
    dry_run = False

    def __init__(self) -> None:
        self.warnings: list[str] = []

    def warning(self, message: str, *_args: Any, **_kwargs: Any) -> None:
        self.warnings.append(str(message))

    def __getattr__(self, _name: str) -> Callable[..., None]:
        return lambda *_args, **_kwargs: None


def _stage_native_files(folder: Path) -> StagedEntry:
    """The native files ``apm pack --format plugin`` generates for *folder*, from private storage."""
    from ..bundle.packer import pack_bundle
    from ..marketplace.local_publication import NATIVE_FILES, StagedEntry
    from .plugin_manifest import plugin_manifest_notes_once

    with tempfile.TemporaryDirectory(prefix="apm-local-publication-") as scratch:
        logger = _EntryLogger()
        # One note scope per entry: a shared one shows an identical warning for the first entry only.
        with plugin_manifest_notes_once():
            staged = pack_bundle(
                folder,
                Path(scratch),
                fmt=BundleFormat.CLAUDE_PLUGIN,
                logger=logger,
                read_only_lockfile=True,
            )
        bundle = Path(staged.bundle_path)
        return StagedEntry(
            files={
                name: (bundle / name).read_bytes()
                for name in NATIVE_FILES
                if (bundle / name).is_file()
            },
            warnings=tuple(dict.fromkeys([*logger.warnings, *staged.warnings])),
        )


class LocalPublicationProducer:
    """Publish the native plugin files into each local marketplace entry folder.

    :meth:`prepare` compares every destination before any producer writes;
    :meth:`produce_prepared` runs after the others and only creates missing files.
    """

    kind = OutputKind.LOCAL_PUBLICATION

    def prepare(self, options: BuildOptions) -> Any:
        """Compare every destination; raise :class:`BuildError` naming each refused file."""
        from ..marketplace.local_publication import LocalPublicationError, plan_local_publication
        from ..marketplace.migration import load_marketplace_config
        from ..marketplace.yml_schema import MarketplaceYmlError

        try:
            config = load_marketplace_config(
                options.project_root, warn_callback=lambda _message: None
            )
            return plan_local_publication(
                options.project_root,
                config.packages,
                options.local_publication,
                stage=_stage_native_files,
            )
        except MarketplaceYmlError as exc:
            raise BuildError(f"marketplace config error: {exc}") from exc
        except LocalPublicationError as exc:
            raise BuildError(str(exc)) from exc

    def produce_prepared(self, plan: Any, options: BuildOptions) -> ProducerResult:
        """Create the files the plan found missing, then report the run."""
        from ..marketplace.local_publication import LocalPublicationError, publish

        try:
            created = publish(options.project_root, plan)
        except LocalPublicationError as exc:
            raise BuildError(str(exc)) from exc
        return ProducerResult(
            kind=OutputKind.LOCAL_PUBLICATION,
            outputs=[options.project_root.joinpath(*path.split("/")) for path in created],
            warnings=list(plan.warnings),
            payload=plan,
        )

    def produce(self, options: BuildOptions, logger: Any) -> ProducerResult:
        """Prepare, then publish (for a custom producer list)."""
        return self.produce_prepared(self.prepare(options), options)


# ---------------------------------------------------------------------------
# Plugin manifest producer -- generates plugin.json for each target ecosystem
# ---------------------------------------------------------------------------


class PluginManifestProducer:
    """Produce standalone ``plugin.json`` files for each target ecosystem."""

    kind = OutputKind.PLUGIN_MANIFEST

    def produce(self, options: BuildOptions, logger: Any) -> ProducerResult:
        from ..bundle.formats import BundleFormat, coerce_bundle_format
        from ..models.manifest_targets import manifest_target_restriction
        from .errors import (
            ConflictingTargetsError,
            EmptyTargetsListError,
            UnknownTargetError,
        )
        from .plugin_manifest import (
            PLUGIN_ECOSYSTEM_PATHS,
            build_plugin_manifest,
            project_manifest_ecosystems,
            write_plugin_manifest_with_outcome,
        )

        # Read raw apm.yml to obtain targets.
        data: dict = {}
        if options.apm_yml_path.is_file():
            try:
                loaded = load_yaml(options.apm_yml_path)
                if isinstance(loaded, dict):
                    data = loaded
            except yaml.YAMLError:
                pass

        try:
            targets = manifest_target_restriction(data, options.apm_yml_path)
        except (
            ConflictingTargetsError,
            EmptyTargetsListError,
            UnknownTargetError,
        ) as exc:
            # Surface user-authored target errors instead of silently emitting
            # nothing -- e.g. declaring both 'target:' and 'targets:'.
            raise BuildError(str(exc)) from exc

        ecosystems = project_manifest_ecosystems(targets, options.bundle_format)
        has_agent_sources = any(
            (options.project_root / relative).exists()
            for relative in (".apm", "skills", "mcp.json", ".mcp.json", ".lsp.json")
        )
        if (
            coerce_bundle_format(options.bundle_format) is BundleFormat.AGENT_PLUGIN
            and targets
            and set(targets) <= {"claude"}
            and not ecosystems
            and not has_agent_sources
        ):
            raise BuildError(
                "The selected targets only request Claude plugin metadata, but Agent Plugin "
                "output is active. Add dependencies to produce an Agent Plugin bundle, "
                f"or {CLAUDE_PLUGIN_LAYOUT.clause()}."
            )

        outputs: list[Path] = []
        warnings: list[str] = []
        written: list[str] = []
        skipped: list[str] = []
        dry_run_paths: list[str] = []

        for ecosystem in ecosystems:
            manifest = build_plugin_manifest(
                options.project_root,
                options.apm_yml_path,
                ecosystem,
                logger=logger,
            )
            rel_path = PLUGIN_ECOSYSTEM_PATHS.get(ecosystem, "")
            target_path = str(options.project_root / rel_path) if rel_path else ecosystem
            write_result = write_plugin_manifest_with_outcome(
                options.project_root,
                manifest,
                ecosystem,
                dry_run=options.dry_run,
                force=options.bundle_force,
                logger=logger,
            )
            if write_result.action == "dry_run":
                dry_run_paths.append(target_path)
            elif write_result.action == "written" and write_result.path is not None:
                outputs.append(write_result.path)
                written.append(str(write_result.path))
            else:
                skipped.append(target_path)

        return ProducerResult(
            kind=OutputKind.PLUGIN_MANIFEST,
            outputs=outputs,
            warnings=warnings,
            payload={"written": written, "skipped": skipped, "dry_run": dry_run_paths},
        )


# ---------------------------------------------------------------------------
# Output detection
# ---------------------------------------------------------------------------


def detect_outputs(apm_yml_path: Path) -> set[OutputKind]:
    """Inspect ``apm.yml`` (and a sibling legacy ``marketplace.yml``) and
    return the set of producers that should run.
    """

    out: set[OutputKind] = set()
    data: dict | None = None
    if apm_yml_path.is_file():
        try:
            loaded = load_yaml(apm_yml_path)
        except yaml.YAMLError as exc:
            raise BuildError(f"Failed to parse {apm_yml_path}: {exc}") from exc
        if loaded is not None and not isinstance(loaded, dict):
            raise BuildError(f"{apm_yml_path} must be a YAML mapping at the top level.")
        data = loaded or {}

    if data and data.get("dependencies") is not None:
        out.add(OutputKind.BUNDLE)
    if data and data.get("marketplace"):
        out.add(OutputKind.MARKETPLACE)

    legacy = apm_yml_path.parent / "marketplace.yml"
    if legacy.is_file():
        out.add(OutputKind.MARKETPLACE)

    # Check target: field for plugin-manifest ecosystems (claude, copilot, codex).
    if data:
        from ..models.manifest_targets import manifest_target_restriction
        from .errors import (
            ConflictingTargetsError,
            EmptyTargetsListError,
            UnknownTargetError,
        )
        from .plugin_manifest import PLUGIN_MANIFEST_ECOSYSTEMS

        try:
            targets = manifest_target_restriction(data, apm_yml_path)
        except (
            ConflictingTargetsError,
            EmptyTargetsListError,
            UnknownTargetError,
        ) as exc:
            raise BuildError(str(exc)) from exc
        if any(t in PLUGIN_MANIFEST_ECOSYSTEMS for t in targets):
            out.add(OutputKind.PLUGIN_MANIFEST)

    return out


# ---------------------------------------------------------------------------
# Orchestrator
# ---------------------------------------------------------------------------


class BuildOrchestrator:
    """Pick the right producers for an apm.yml and run them in order."""

    def __init__(
        self,
        producers: Sequence[ArtifactProducer] | None = None,
    ) -> None:
        self._producers: list[ArtifactProducer] = (
            list(producers)
            if producers is not None
            else [
                BundleProducer(),
                MarketplaceProducer(),
                PluginManifestProducer(),
                LocalPublicationProducer(),
            ]
        )

    def run(self, options: BuildOptions, logger: Any = None) -> BuildResult:
        outputs_needed = detect_outputs(options.apm_yml_path)
        if not outputs_needed:
            from .plugin_manifest import PLUGIN_MANIFEST_ECOSYSTEMS

            ecosystems = ", ".join(f"'{name}'" for name in sorted(PLUGIN_MANIFEST_ECOSYSTEMS))
            raise BuildError(
                "apm.yml has neither 'dependencies:' nor 'marketplace:' "
                f"block, and 'targets:' includes none of {ecosystems}. "
                "Nothing to pack. Add dependencies via "
                "'apm install <pkg>', scaffold a marketplace block "
                "with 'apm marketplace init', or add one of those "
                "ecosystems to 'targets:'. See "
                "https://microsoft.github.io/apm/reference/cli/pack/."
            )
        if options.local_publication and OutputKind.MARKETPLACE in outputs_needed:
            outputs_needed.add(OutputKind.LOCAL_PUBLICATION)

        result = BuildResult()
        marketplace_plans: dict[MarketplaceProducer, _MarketplaceBuildPlan] = {}
        strict = options.marketplace_strict_metadata or options.marketplace_strict_lock
        if strict and OutputKind.MARKETPLACE in outputs_needed:
            # Strict gates resolve every catalog before any producer writes.
            for producer in self._producers:
                if isinstance(producer, MarketplaceProducer):
                    plan = producer.prepare(options)
                    if options.marketplace_strict_metadata:
                        producer.validate_strict_metadata(plan)
                    if options.marketplace_strict_lock:
                        producer.validate_strict_lock(plan)
                    marketplace_plans[producer] = plan
        # A refused local file stops the run before any producer writes.
        local_plans = {
            producer: producer.prepare(options)
            for producer in self._producers
            if isinstance(producer, LocalPublicationProducer) and producer.kind in outputs_needed
        }

        for producer in self._producers:
            if producer.kind not in outputs_needed:
                continue
            if isinstance(producer, MarketplaceProducer) and producer in marketplace_plans:
                sub = producer.produce_prepared(marketplace_plans[producer], options)
            elif isinstance(producer, LocalPublicationProducer):
                sub = producer.produce_prepared(local_plans[producer], options)
            else:
                sub = producer.produce(options, logger)
            result.outputs.extend(sub.outputs)
            result.warnings.extend(sub.warnings)
            result.producer_results.append(sub)
        return result
