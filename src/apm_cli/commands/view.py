"""Top-level ``apm view`` command (renamed from ``apm info``).

Shows detailed metadata for an installed package.  Also exposes helpers
reused by the backward-compatible ``apm deps info`` alias.

``apm info`` is kept as a hidden backward-compatible alias.
"""

import json
import sys
from contextlib import nullcontext, redirect_stdout
from pathlib import Path
from typing import NoReturn

import click

from apm_cli.core.remediation import (
    DEPENDENCIES_NOT_INSTALLED,
)
from apm_cli.core.scope import manifest_file

from ..constants import APM_MODULES_DIR, SKILL_MD_FILENAME
from ..core.auth import AuthResolver
from ..core.command_logger import CommandLogger
from ..core.marketplace_view_json import error_envelope, success_envelope
from ..deps.github_downloader import GitHubPackageDownloader
from ..deps.lockfile_regular import LockfileNotRegularError
from ..models.dependency.reference import DependencyReference
from ..models.dependency.types import RemoteRef
from ..utils.credential_rendering import display_ref
from ..utils.path_security import PathTraversalError, ensure_path_within, validate_path_segments
from .deps._utils import _get_detailed_package_info

# ------------------------------------------------------------------
# Valid field names (extensible in follow-up tasks)
# ------------------------------------------------------------------
VALID_FIELDS = ("versions",)


def _json_error(code: str) -> NoReturn:
    """Write a handled view failure to stderr and exit unsuccessfully."""
    click.echo(json.dumps(error_envelope(code)), err=True)
    sys.exit(1)


def _installed_package_json(
    package: str, apm_modules_path: Path, project_root: Path, logger: CommandLogger
) -> None:
    """Emit the installed detail report without human presentation defaults."""
    from ..core.marketplace_view_json import safe_install_path, safe_source, safe_text

    if not apm_modules_path.exists():
        _json_error("modules_not_found")
    try:
        with redirect_stdout(sys.stderr):
            package_path = resolve_package_path(package, apm_modules_path, logger)
    except SystemExit:
        _json_error("package_not_found")
    if package_path is None:
        _json_error("package_not_found")
    try:
        with redirect_stdout(sys.stderr):
            info = _get_detailed_package_info(package_path, for_json=True)
            locked_ref, locked_commit, locked_source = _lookup_lockfile_ref(package, project_root)
        data = {
            key: safe_text(info.get(key)) for key in ("name", "version", "description", "author")
        }
        data.update(
            source=safe_source(locked_source or info.get("source")),
            ref=safe_text(locked_ref),
            commit=safe_text(locked_commit),
            install_path=safe_install_path(info.get("install_path")),
            context_files=info["context_files"],
            workflows=info["workflows"],
            hooks=info.get("hooks", 0),
        )
    except Exception:
        _json_error("package_read_failed")
    click.echo(json.dumps(success_envelope(data)))


# ------------------------------------------------------------------
# Shared helpers (used by both ``apm info`` and ``apm deps info``)
# ------------------------------------------------------------------


def resolve_package_path(
    package: str,
    apm_modules_path: Path,
    logger: CommandLogger,
) -> Path | None:
    """Locate the package directory inside *apm_modules_path*.

    Resolution order:
      1. Direct path match (handles ``org/repo`` and deeper sub-paths).
      2. Fallback two-level scan for short (repo-only) names.

    Returns *None* when path validation fails (traversal attempt).
    Exits via ``sys.exit(1)`` when the package cannot be found so that
    callers do not need to duplicate error handling.
    """
    # Guard: reject traversal sequences before building any path
    try:
        validate_path_segments(package, context="package name")
    except PathTraversalError as exc:
        logger.error(str(exc))
        return None

    # 1 -- direct match
    direct_match = apm_modules_path / package

    # Guard: ensure resolved path stays within apm_modules/
    try:
        ensure_path_within(direct_match, apm_modules_path)
    except PathTraversalError as exc:
        logger.error(str(exc))
        return None
    if direct_match.is_dir() and (
        manifest_file(direct_match).exists() or (direct_match / SKILL_MD_FILENAME).exists()
    ):
        return direct_match

    # 2 -- fallback scan
    for org_dir in apm_modules_path.iterdir():
        if org_dir.is_dir() and not org_dir.name.startswith("."):
            for package_dir in org_dir.iterdir():
                if package_dir.is_dir() and not package_dir.name.startswith("."):
                    if (
                        package_dir.name == package  # noqa: PLR1714
                        or f"{org_dir.name}/{package_dir.name}" == package
                    ):
                        return package_dir

    # Not found -- show available packages and exit
    logger.error(f"Package '{package}' not found in apm_modules/")
    logger.progress("Available packages:")
    for org_dir in apm_modules_path.iterdir():
        if org_dir.is_dir() and not org_dir.name.startswith("."):
            for package_dir in org_dir.iterdir():
                if package_dir.is_dir() and not package_dir.name.startswith("."):
                    click.echo(f"  - {org_dir.name}/{package_dir.name}")
    sys.exit(1)


class AmbiguousPackageName(Exception):
    """A short package name matches more than one locked dependency.

    ``keys`` are the lockfile keys, which may name a host. ``names`` are the
    host-blind names the packages are installed under in ``apm_modules/``.
    Both come from a file, so they are kept as safe ASCII for diagnostics.
    """

    def __init__(self, package: str, keys: list[str], names: list[str]):
        from apm_cli.utils.diagnostics import printable_ascii_text

        self.package = printable_ascii_text(package)
        self.keys = sorted(printable_ascii_text(key) for key in keys)
        self.names = sorted({printable_ascii_text(name) for name in names})
        super().__init__(self.message(versions=False))

    def message(self, *, versions: bool) -> str:
        """Name the candidates and suggest a command that resolves one of them.

        ``apm view NAME`` reads the installed package, whose path has no host,
        so it suggests a host-blind name. ``apm view NAME versions`` accepts
        the lockfile key, host included.
        """
        example = f"apm view {self.keys[0]} versions" if versions else f"apm view {self.names[0]}"
        return (
            f"'{self.package}' matches more than one dependency: {', '.join(self.keys)}. "
            f"Use the full name, for example '{example}'."
        )


def _find_locked_dependency(dependencies, package: str):
    """Return the locked entry for *package*: its exact key, else the key ending in ``/<package>``.

    The suffix must start at a path segment, so ``org/repo`` finds
    ``github.com/org/repo`` but ``foo`` never finds ``alpha/foo-utils``.
    Raises :class:`AmbiguousPackageName` when more than one key ends in
    ``/<package>``, instead of picking one.
    """
    dep = dependencies.get(package)
    if dep is not None:
        return dep
    matches = [key for key in dependencies if key.endswith(f"/{package}")]
    if len(matches) > 1:
        raise AmbiguousPackageName(
            package,
            matches,
            [dependencies[key].get_canonical_dependency_string() for key in matches],
        )
    return dependencies[matches[0]] if matches else None


def _lookup_lockfile_ref(package: str, project_root: Path) -> tuple[str, str, str]:
    """Return (ref, commit, source) from the lockfile for *package*, or ("", "", "")."""
    try:
        from ..deps.lockfile import LockFile, get_lockfile_path, migrate_lockfile_if_needed

        migrate_lockfile_if_needed(project_root)
        lockfile_path = get_lockfile_path(project_root)
        lockfile = LockFile.read(lockfile_path)
        if lockfile is None:
            return "", "", ""

        dep = _find_locked_dependency(lockfile.dependencies, package)
        if dep is not None:
            return dep.resolved_ref or "", dep.resolved_commit or "", dep.source or ""
    except (LockfileNotRegularError, AmbiguousPackageName):
        raise  # a FIFO lockfile is refused by name, not read as absent (#5666)
    except Exception:
        pass
    return "", "", ""


def display_package_info(
    package: str,
    package_path: Path,
    logger: CommandLogger,
    project_root: Path | None = None,
) -> None:
    """Load and render package metadata to the terminal.

    Uses a Rich panel when available, falling back to plain text.
    When *project_root* is provided, the lockfile is consulted for
    ref and commit information.
    """
    try:
        package_info = _get_detailed_package_info(package_path)

        # Look up lockfile entry for ref/commit/source info
        locked_ref = ""
        locked_commit = ""
        locked_source = ""
        if project_root is not None:
            locked_ref, locked_commit, locked_source = _lookup_lockfile_ref(package, project_root)

        try:
            from rich.panel import Panel

            from apm_cli.utils.console import new_console

            console = new_console()

            content_lines = []
            content_lines.append(f"[bold]Name:[/bold] {package_info['name']}")
            content_lines.append(f"[bold]Version:[/bold] {package_info['version']}")
            content_lines.append(f"[bold]Description:[/bold] {package_info['description']}")
            content_lines.append(f"[bold]Author:[/bold] {package_info['author']}")
            content_lines.append(f"[bold]Source:[/bold] {locked_source or package_info['source']}")
            if locked_ref:
                content_lines.append(f"[bold]Ref:[/bold] {display_ref(locked_ref)}")
            if locked_commit:
                content_lines.append(f"[bold]Commit:[/bold] {locked_commit[:12]}")
            content_lines.append(f"[bold]Install Path:[/bold] {package_info['install_path']}")
            content_lines.append("")
            content_lines.append("[bold]Context Files:[/bold]")

            for context_type, count in package_info["context_files"].items():
                if count > 0:
                    content_lines.append(f"  * {count} {context_type}")

            if not any(count > 0 for count in package_info["context_files"].values()):
                content_lines.append("  * No context files found")

            content_lines.append("")
            content_lines.append("[bold]Agent Workflows:[/bold]")
            if package_info["workflows"] > 0:
                content_lines.append(f"  * {package_info['workflows']} executable workflows")
            else:
                content_lines.append("  * No agent workflows found")

            if package_info.get("hooks", 0) > 0:
                content_lines.append("")
                content_lines.append("[bold]Hooks:[/bold]")
                content_lines.append(f"  * {package_info['hooks']} hook file(s)")

            content = "\n".join(content_lines)
            panel = Panel(
                content,
                title=f"[[i]] Package Info: {package}",
                border_style="cyan",
            )
            console.print(panel)

        except ImportError:
            # Fallback text display
            click.echo(f"[i] Package Info: {package}")
            click.echo("=" * 40)
            click.echo(f"Name: {package_info['name']}")
            click.echo(f"Version: {package_info['version']}")
            click.echo(f"Description: {package_info['description']}")
            click.echo(f"Author: {package_info['author']}")
            click.echo(f"Source: {locked_source or package_info['source']}")
            if locked_ref:
                click.echo(f"Ref: {display_ref(locked_ref)}")
            if locked_commit:
                click.echo(f"Commit: {locked_commit[:12]}")
            click.echo(f"Install Path: {package_info['install_path']}")
            click.echo("")
            click.echo("Context Files:")

            for context_type, count in package_info["context_files"].items():
                if count > 0:
                    click.echo(f"  * {count} {context_type}")

            if not any(count > 0 for count in package_info["context_files"].values()):
                click.echo("  * No context files found")

            click.echo("")
            click.echo("Agent Workflows:")
            if package_info["workflows"] > 0:
                click.echo(f"  * {package_info['workflows']} executable workflows")
            else:
                click.echo("  * No agent workflows found")

            if package_info.get("hooks", 0) > 0:
                click.echo("")
                click.echo("Hooks:")
                click.echo(f"  * {package_info['hooks']} hook file(s)")

    except AmbiguousPackageName as exc:
        logger.error(str(exc))
        sys.exit(1)
    except Exception as e:
        logger.error(f"Error reading package information: {e}")
        sys.exit(1)


def _display_marketplace_plugin(
    plugin_name: str,
    marketplace_name: str,
    logger: CommandLogger,
    *,
    output_format: str = "text",
) -> None:
    """Display metadata for a marketplace plugin.

    Fetches the marketplace manifest, finds the plugin, and renders
    its entry information (name, version, description, source).
    """
    from ..marketplace.client import fetch_or_cache
    from ..marketplace.errors import MarketplaceFetchError
    from ..marketplace.models import MarketplaceSource
    from ..marketplace.registry import get_marketplace_by_name

    # -- Fetch marketplace & plugin --
    try:
        with redirect_stdout(sys.stderr) if output_format == "json" else nullcontext():
            source: MarketplaceSource = get_marketplace_by_name(marketplace_name)
    except Exception as exc:
        if output_format == "json":
            _json_error("marketplace_not_found")
        logger.error(str(exc))
        sys.exit(1)

    from ..marketplace.errors import MarketplaceAuthError

    try:
        with redirect_stdout(sys.stderr) if output_format == "json" else nullcontext():
            manifest = fetch_or_cache(source)
    except MarketplaceAuthError as exc:
        if output_format == "json":
            _json_error("marketplace_fetch_failed")
        logger.error(str(exc))
        sys.exit(1)
    except Exception as exc:
        # Malformed manifests can raise ValueError/AttributeError/etc. from the
        # parser; JSON mode must always emit the documented error document.
        if output_format == "json":
            _json_error("marketplace_fetch_failed")
        if not isinstance(exc, (MarketplaceFetchError, ValueError)):
            raise
        logger.error(str(exc))
        if not isinstance(exc, ValueError):
            logger.progress("Check your network connection and try again.")
        sys.exit(1)

    plugin = manifest.find_plugin(plugin_name)
    if plugin is None:
        if output_format == "json":
            _json_error("plugin_not_found")
        from ..marketplace.errors import PluginNotFoundError as _PNF

        logger.error(str(_PNF(plugin_name, marketplace_name)))
        sys.exit(1)

    # -- Build info lines --
    title = f"Plugin: {plugin.name} (marketplace: {marketplace_name})"

    # Resolve canonical reference for display
    resolved_display = None
    # The hint names what install would do: an entry install refuses (#1326)
    # is shown as refused, never as installable (A6, #3967).
    install_hint = f"Install: apm install {plugin.name}@{marketplace_name}"
    try:
        from ..marketplace.dependency_confusion import admit_marketplace_resolution
        from ..marketplace.errors import DependencyConfusionError
        from ..marketplace.resolver import resolve_marketplace_plugin

        with redirect_stdout(sys.stderr) if output_format == "json" else nullcontext():
            resolution = resolve_marketplace_plugin(
                plugin_name, marketplace_name, enforce_ref_pins=False
            )
        resolved_display = resolution.canonical
        try:
            admit_marketplace_resolution(resolution)
        except DependencyConfusionError as refusal:
            install_hint = f"Install: refused -- {refusal}"
    except Exception:
        pass

    if output_format == "json":
        from ..core.marketplace_view_json import safe_plugin_source, safe_source, safe_text

        if isinstance(plugin.source, dict):
            raw_repo = plugin.source.get("repo") or plugin.source.get("url")
            repo = safe_source(raw_repo)
            source_type = safe_text(plugin.source.get("type") or plugin.source.get("source"))
            source_ref = safe_text(plugin.source.get("ref"))
            source_display = " / ".join(part for part in (source_type, repo) if part) or None
            if raw_repo and repo is None:
                source_display = None
            elif source_display and source_ref:
                source_display += f" @ {source_ref}"
        else:
            source_display = safe_plugin_source(plugin.source)
        data = {
            "name": safe_text(plugin.name),
            "marketplace": safe_text(marketplace_name),
            "version": safe_text(plugin.version),
            "description": safe_text(plugin.description),
            "source": source_display,
            "resolved": safe_source(resolved_display),
            "tags": [tag for value in plugin.tags or () if (tag := safe_text(value)) is not None],
            "install": safe_text(f"{plugin.name}@{marketplace_name}"),
        }
        click.echo(json.dumps(success_envelope(data)))
        return

    # Determine source display
    source_display = "--"
    if isinstance(plugin.source, dict):
        src_type = plugin.source.get("type", "") or plugin.source.get("source", "")
        repo = plugin.source.get("repo", "") or plugin.source.get("url", "")
        ref = plugin.source.get("ref", "")
        parts = [s for s in [src_type, repo] if s]
        source_display = " / ".join(parts)
        if ref:
            source_display += f" @ {ref}"
    elif isinstance(plugin.source, str):
        source_display = plugin.source

    try:
        from rich.panel import Panel

        from apm_cli.utils.console import new_console

        console = new_console()
        lines = []
        lines.append(f"[bold]Name:[/bold]        {plugin.name}")
        if plugin.version:
            lines.append(f"[bold]Version:[/bold]     {plugin.version}")
        if plugin.description:
            lines.append(f"[bold]Description:[/bold] {plugin.description}")
        lines.append(f"[bold]Source:[/bold]      {source_display}")
        if resolved_display:
            lines.append(f"[bold]Resolved:[/bold]    {resolved_display}")
        if plugin.tags:
            lines.append(f"[bold]Tags:[/bold]        {', '.join(plugin.tags)}")

        console.print(
            Panel(
                "\n".join(lines),
                title=title,
                border_style="cyan",
            )
        )
        click.echo("")
        click.echo(f"  {install_hint}")

    except ImportError:
        # Plain-text fallback
        click.echo(title)
        click.echo("-" * 60)
        click.echo(f"  Name:        {plugin.name}")
        if plugin.version:
            click.echo(f"  Version:     {plugin.version}")
        if plugin.description:
            click.echo(f"  Description: {plugin.description}")
        click.echo(f"  Source:      {source_display}")
        if resolved_display:
            click.echo(f"  Resolved:    {resolved_display}")
        if plugin.tags:
            click.echo(f"  Tags:        {', '.join(plugin.tags)}")
        click.echo("")
        click.echo(f"  {install_hint}")


def _manifest_failure(exc: Exception) -> str:
    """Why the project apm.yml could not be used, without repeating its contents.

    A disabled registries feature is named as such (the file is valid). A YAML
    error gives its line and column only: the parser's reason and excerpt can
    quote any value in the file. A YAML error without a location gives no
    detail at all. Other refusals render through the shared formatter.
    """
    import yaml

    from ..deps.registry.feature_gate import PackageRegistryFeatureDisabledError
    from ..utils.credential_rendering import redact_embedded_urls, redact_secrets

    def shown(text: str) -> str:
        return redact_secrets(redact_embedded_urls(text))

    if isinstance(exc, PackageRegistryFeatureDisabledError):
        return shown(str(exc))
    yaml_failure = False
    seen: BaseException | None = exc
    while seen is not None:
        yaml_failure = yaml_failure or isinstance(seen, yaml.YAMLError)
        mark = getattr(seen, "context_mark", None) or getattr(seen, "problem_mark", None)
        if mark is not None:
            return f"Failed to parse apm.yml: invalid YAML at line {mark.line + 1}, column {mark.column + 1}"
        seen = seen.__cause__ or seen.__context__
    if yaml_failure:
        return "Failed to parse apm.yml: invalid YAML"
    return f"Failed to parse apm.yml: {shown(str(exc))}"


def _display_registry_versions(
    package: str,
    dep_ref: DependencyReference,
    logger: CommandLogger,
    registry_name: str | None = None,
) -> None:
    """List available versions from the configured registry for a registry dep.

    *registry_name* forces a specific registry by name (from the merged
    registries map), bypassing the lockfile/default resolution below. An empty
    string or ``None`` falls back to the lockfile's recorded registry, then the
    configured default.
    """
    from ..deps.registry.auth import resolve_for_url
    from ..deps.registry.client import RegistryClient, RegistryError
    from ..deps.registry.config_loader import resolve_effective_registries

    repo_url = dep_ref.repo_url
    parts = [p for p in repo_url.split("/") if p]
    if len(parts) < 2:
        logger.error(f"Cannot parse owner/repo from '{package}'")
        sys.exit(1)
    owner = "/".join(parts[:-1]) if len(parts) > 2 else parts[0]
    repo = parts[-1]

    # Build the merged registries map (config.json + $APM_HOME/apm.yml + project).
    project_registries = None
    project_default = None
    manifest_error: Exception | None = None
    try:
        from ..models.apm_package import APMPackage

        apm_yml = manifest_file(Path("."))
        if apm_yml.is_file():
            pkg = APMPackage.from_apm_yml(apm_yml)
            project_registries = pkg.registries
            project_default = pkg.default_registry
    except Exception as exc:
        manifest_error = exc

    registries, default_registry = resolve_effective_registries(project_registries, project_default)
    if registries is None:
        registries = {}

    # An explicit --registry NAME forces that registry, bypassing lockfile and
    # default resolution.
    explicit = registry_name or None
    registry_url = None
    if explicit:
        registry_url = registries.get(explicit)
        if manifest_error is not None:
            # The project's apm.yml could not be used: name why (a refusal, a malformed
            # block or the disabled registries feature) and never fall back to a
            # lower-precedence registry of the same name.
            logger.error(_manifest_failure(manifest_error))
            sys.exit(1)
        if not registry_url:
            known = ", ".join(sorted(registries)) or "none configured"
            logger.error(f"Registry '{explicit}' is not configured (known: {known})")
            sys.exit(1)

    # Prefer resolved_url from lockfile: it names the exact registry used for
    # this dep and works for non-default registries without any extra lookup.
    if registry_url is None:
        try:
            from ..deps.lockfile import LockFile, get_lockfile_path

            lf_path = get_lockfile_path(Path("."))
            lf = LockFile.read(lf_path)
            if lf:
                locked = _find_locked_dependency(lf.dependencies, package)
                if locked and locked.resolved_url:
                    sep = "/v1/packages/"
                    idx = locked.resolved_url.find(sep)
                    if idx != -1:
                        registry_url = locked.resolved_url[:idx]
        except (LockfileNotRegularError, AmbiguousPackageName):
            raise
        except Exception:
            pass

    if registry_url is None:
        if not default_registry:
            logger.error(f"No registry configured; cannot list versions for '{package}'")
            sys.exit(1)
        registry_url = registries.get(default_registry) if registries else None
        if not registry_url:
            logger.error(f"Registry '{default_registry}' has no URL configured")
            sys.exit(1)

    try:
        auth = resolve_for_url(registry_url, registries or {})
        client = RegistryClient(registry_url, auth)
        versions = client.list_versions(owner, repo)
    except RegistryError as exc:
        logger.error(f"Failed to list versions for '{package}': {exc}")
        sys.exit(1)

    if not versions:
        logger.warning(f"No versions found for '{package}'. Verify the package name and registry.")
        return

    try:
        from apm_cli.utils.console import new_console, new_table

        console = new_console()
        table = new_table(
            title=f"Available versions: {package}",
            show_header=True,
            header_style="bold cyan",
        )
        table.add_column("Version", style="bold white")
        table.add_column("Published", style="dim white")

        for entry in versions:
            table.add_row(entry.version, entry.published_at)

        console.print(table)

    except ImportError:
        click.echo(f"Available versions: {package}")
        click.echo("-" * 50)
        click.echo(f"{'Version':<20} {'Published':<30}")
        click.echo("-" * 50)
        for entry in versions:
            click.echo(f"{entry.version:<20} {entry.published_at:<30}")


def _is_explicit_git_form(package: str) -> bool:
    """True when *package* is an explicit git reference (URL, SCP, or .git).

    Such references always route to the git path even when a default registry
    is configured -- they are the escape hatch for viewing git versions,
    mirroring the ``- git:`` manifest form.

    Covers transport-scheme URLs (``https://``, ``ssh://``, ``git://``),
    ``.git`` suffixes, and SCP-style ``user@host:path`` refs for ANY user
    (not just ``git@``) -- ``DependencyReference.parse`` accepts arbitrary SSH
    usernames, so the SCP check looks for ``@`` and ``:`` in the segment before
    the first ``/`` rather than a literal ``git@`` prefix. A bare shorthand
    (``owner/repo`` with an optional ``#ref``) has neither in that segment.
    """
    p = package.strip()
    if p.startswith("./") or p.startswith("../") or p.startswith("/"):
        return True
    if "://" in p or p.lower().endswith(".git"):
        return True
    head = p.split("/", 1)[0]
    return "@" in head and ":" in head


def _effective_default_registry(project_root: Path) -> str | None:
    """Return the effective default registry name (config.json + project apm.yml).

    Returns ``None`` when no default registry is configured or the registry
    feature is unavailable. Best-effort: any parsing/gate error is treated as
    "no default" so version lookups fall back to git.

    Honors the registries experimental feature gate, mirroring
    ``install/registry_wiring.get_effective_default_registry`` -- when registries
    are disabled, shorthand routing must not silently use a config.json default.
    """
    from ..deps.registry.config_loader import resolve_effective_registries
    from ..deps.registry.feature_gate import is_package_registry_enabled

    try:
        if not is_package_registry_enabled():
            return None
    except Exception:
        return None

    project_registries = None
    project_default = None
    try:
        apm_yml = manifest_file(project_root)
        if apm_yml.is_file():
            from ..models.apm_package import APMPackage

            pkg = APMPackage.from_apm_yml(apm_yml)
            project_registries = pkg.registries
            project_default = pkg.default_registry
        _, default_registry = resolve_effective_registries(project_registries, project_default)
    except Exception:
        return None
    return default_registry


def display_versions(
    package: str,
    logger: CommandLogger,
    project_root: Path | None = None,
    registry: str | None = None,
) -> None:
    """Query and display available remote versions (tags/branches).

    This is a purely remote operation -- it does NOT require the package
    to be installed locally.  It parses *package* as a
    ``DependencyReference``, queries remote refs via
    ``GitHubPackageDownloader.list_remote_refs``, and renders the result
    as a Rich table (with a plain-text fallback).

    When *package* matches the ``NAME@MARKETPLACE`` pattern, the
    marketplace manifest is fetched instead and the plugin's marketplace
    metadata is displayed.

    Registry routing (highest precedence first):

    1. ``registry`` is not ``None`` -- ``--registry`` was passed: force the
       registry path. A non-empty value names the registry; ``""`` uses the
       lockfile/default. An explicit git URL still overrides nothing here --
       the flag wins.
    2. The lockfile records the package as ``source: registry``.
    3. A default registry is configured and *package* is a plain shorthand
       (not an explicit git URL) -- mirrors how ``apm install`` routes
       shorthand to the default registry.

    Otherwise the git path is used. *project_root* scopes the lockfile and
    apm.yml lookups; pass ``None`` (``--global``) to read from the cwd.
    """
    # -- Marketplace path: NAME@MARKETPLACE --
    from ..marketplace.resolver import parse_marketplace_ref

    marketplace_ref = parse_marketplace_ref(package)
    if marketplace_ref is not None:
        plugin_name, marketplace_name, _version_spec = marketplace_ref
        _display_marketplace_plugin(plugin_name, marketplace_name, logger)
        return

    # -- Git-based path --
    try:
        dep_ref = DependencyReference.parse(package)
    except ValueError as exc:
        logger.error(f"Invalid package reference '{package}': {exc}")
        sys.exit(1)

    # (1) Explicit --registry forces the registry path.
    if registry is not None:
        _display_registry_versions(package, dep_ref, logger, registry_name=registry or None)
        return

    # (2) Detect registry dep via lockfile and route to registry API.
    # Only consult the lockfile when we have a project root with an apm.yml;
    # this prevents mis-routing when the user is outside an APM project or
    # running with --global (project_root=None).
    _pr = project_root if project_root is not None else Path(".")
    if manifest_file(_pr).is_file():
        _, _, _locked_source = _lookup_lockfile_ref(package, _pr)
        if _locked_source == "registry":
            _display_registry_versions(package, dep_ref, logger)
            return

    # (3) No lockfile signal, but a default registry is configured and the
    # reference is a plain shorthand -- consult the registry, mirroring how
    # `apm install` routes unscoped shorthands to the default registry. An
    # explicit git URL is the escape hatch to force the git path below.
    if not _is_explicit_git_form(package):
        _default_reg = _effective_default_registry(_pr)
        if _default_reg:
            logger.info(
                f"Routing to registry '{_default_reg}' (use a git URL to force the git path)"
            )
            _display_registry_versions(package, dep_ref, logger, registry_name=_default_reg)
            return

    from ..deps.egress_route import EgressSurface, is_refused

    if is_refused(EgressSurface.SOURCE_ENUMERATION):
        # State the enterprise policy only; never advise lifting it (RA-014).
        logger.error(
            f"Cannot list versions for '{package}' in registry-only mode: "
            "version listing from the source host is disabled because "
            "PROXY_REGISTRY_ONLY is set (enterprise proxy policy). To install, pin "
            "an exact version tag in apm.yml."
        )
        sys.exit(1)

    try:
        downloader = GitHubPackageDownloader(auth_resolver=AuthResolver())
        refs: list[RemoteRef] = downloader.list_remote_refs(dep_ref)
    except RuntimeError as exc:
        logger.error(f"Failed to list versions for '{package}': {exc}")
        sys.exit(1)

    if not refs:
        logger.warning(f"No versions found for '{package}'. Verify the package name and remote.")
        return

    # -- render with Rich table (fallback to plain text) ---------------
    try:
        from apm_cli.utils.console import new_console, new_table

        console = new_console()
        table = new_table(
            title=f"Available versions: {package}",
            show_header=True,
            header_style="bold cyan",
        )
        table.add_column("Name", style="bold white")
        table.add_column("Type", style="yellow")
        table.add_column("Commit", style="dim white")

        for ref in refs:
            table.add_row(
                ref.name,
                ref.ref_type.value,
                ref.commit_sha[:8],
            )

        console.print(table)

    except ImportError:
        # Plain-text fallback
        click.echo(f"Available versions: {package}")
        click.echo("-" * 50)
        click.echo(f"{'Name':<30} {'Type':<10} {'Commit':<10}")
        click.echo("-" * 50)
        for ref in refs:
            click.echo(f"{ref.name:<30} {ref.ref_type.value:<10} {ref.commit_sha[:8]:<10}")


# ------------------------------------------------------------------
# Click command
# ------------------------------------------------------------------


_VIEW_HELP = (
    "View package metadata or list remote versions.\n\n"
    "Without FIELD, displays local metadata for an installed package. "
    "With FIELD, queries specific data (may contact the remote).\n\n"
    "\b\n"
    "Fields:\n"
    "    versions    List available remote tags and branches\n\n"
    "\b\n"
    "Examples:\n"
    "    apm view org/repo                       # Local metadata\n"
    "    apm view org/repo versions              # Remote tags/branches (or registry)\n"
    "    apm view org/repo versions --registry   # From the default registry\n"
    "    apm view org/repo versions --registry myreg  # From a named registry\n"
    "    apm view https://github.com/org/repo versions  # Force the git path\n"
    "    apm view org/repo -g                    # From user scope\n"
    "    apm view --file .agents/skills/x/SKILL.md  # Who deployed this file?\n\n"
    "With --file PATH, reports the recorded owner(s) of one deployed file from\n"
    "the lockfile (read-only, exact path). Exit 0 when provenance is recorded,\n"
    "1 when it is unrecorded or an owner is unresolved, 2 on usage or state errors."
)


@click.command(
    name="view",
    help=_VIEW_HELP,
    short_help="View package metadata, versions, or file owner",
)
@click.argument("package", required=False, default=None)
@click.argument("field", required=False, default=None)
@click.option(
    "--file",
    "file_path",
    default=None,
    metavar="PATH",
    help="Show which package deployed this exact file (read-only reverse lookup).",
)
@click.option(
    "--global",
    "-g",
    "global_",
    is_flag=True,
    default=False,
    help="Inspect a package from the APM user home",
)
@click.option(
    "--format",
    "-f",
    "output_format",
    type=click.Choice(["text", "json"]),
    default="text",
    show_default=True,
    help="Output format for package details (not --file or versions).",
)
@click.option(
    "--registry",
    "registry",
    is_flag=False,
    flag_value="",
    default=None,
    metavar="[NAME]",
    help="List versions from a registry (bare to use the default, or name one). "
    "Use a full git URL to force the git path instead.",
)
def view(
    package: str | None,
    field: str | None,
    file_path: str | None,
    global_: bool,
    registry: str | None,
    output_format: str = "text",
) -> None:
    """View package metadata or list remote versions."""
    from ..core.scope import InstallScope, get_apm_dir

    logger = CommandLogger("view")

    if output_format == "json" and (file_path is not None or field == "versions"):
        raise click.UsageError("JSON output is not supported with --file or the versions field.")

    if file_path is not None:
        if package is not None or field is not None:
            raise click.UsageError("Use either PACKAGE [FIELD] or --file PATH, not both.")
        if registry is not None:
            raise click.UsageError("--registry cannot be combined with --file.")
        from .view_file import view_file

        view_file(file_path, global_=global_, logger=logger)
        return
    if package is None:
        raise click.UsageError("Missing argument 'PACKAGE'. Or pass --file PATH.")

    # Warn if --registry is supplied without the versions field (flag is ignored).
    if registry is not None and field != "versions":
        logger.warning("--registry is only valid with the versions field; flag ignored")

    # --- field validation (before any I/O) ---
    if field is not None:
        if field not in VALID_FIELDS:
            if output_format == "json":
                _json_error("invalid_field")
            valid_list = ", ".join(VALID_FIELDS)
            logger.error(f"Unknown field '{field}'. Valid fields: {valid_list}")
            sys.exit(1)

        if field == "versions":
            try:
                display_versions(
                    package,
                    logger,
                    project_root=None if global_ else Path("."),
                    registry=registry,
                )
            except AmbiguousPackageName as exc:
                logger.error(exc.message(versions=True))
                sys.exit(1)
            return

    # --- marketplace ref without explicit field -> show versions ---
    from ..marketplace.resolver import parse_marketplace_ref

    marketplace_ref = parse_marketplace_ref(package)
    if marketplace_ref is not None:
        plugin_name, marketplace_name, _version_spec = marketplace_ref
        if output_format == "json":
            _display_marketplace_plugin(
                plugin_name, marketplace_name, logger, output_format=output_format
            )
        else:
            _display_marketplace_plugin(plugin_name, marketplace_name, logger)
        return

    # --- default: show local metadata ---
    scope = InstallScope.USER if global_ else InstallScope.PROJECT
    if global_:
        project_root = get_apm_dir(scope)
        apm_modules_path = project_root / APM_MODULES_DIR
    else:
        project_root = Path(".")
        apm_modules_path = project_root / APM_MODULES_DIR

    if output_format == "json":
        _installed_package_json(package, apm_modules_path, project_root, logger)
        return

    if not apm_modules_path.exists():
        logger.error("No apm_modules/ directory found")
        logger.progress(DEPENDENCIES_NOT_INSTALLED.sentence())
        sys.exit(1)

    package_path = resolve_package_path(package, apm_modules_path, logger)
    if package_path is None:
        sys.exit(1)
    display_package_info(package, package_path, logger, project_root=project_root)
