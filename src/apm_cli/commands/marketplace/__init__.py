"""Marketplace CLI package.

This package keeps click group wiring, shared helpers, and compatibility
exports for the marketplace command surface.
"""

from __future__ import annotations

import builtins
import json
import logging
import re
import sys
import traceback
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import click

from apm_cli.core.remediation import (
    MARKETPLACE_ADD_FAILED,
    MARKETPLACE_BUILD_REMOVED,
    MARKETPLACE_CONFIG_MISSING,
    MARKETPLACE_SEARCH_FORMAT,
    MARKETPLACES_NONE_REGISTERED,
)
from apm_cli.utils import interactive

from ...core.command_logger import CommandLogger
from ...core.marketplace_view_json import error_envelope, safe_source, safe_text, success_envelope
from ...install.locking import serialized_lifecycle
from ...marketplace.builder import BuildOptions, BuildReport, MarketplaceBuilder, ResolvedPackage
from ...marketplace.errors import (
    BuildError,
    GitLsRemoteError,
    HeadNotAllowedError,
    MarketplaceEgressRefusedError,
    MarketplaceFetchError,
    MarketplaceNotFoundError,
    MarketplaceYmlError,
    NoMatchingVersionError,
    OfflineMissError,
    RefNotFoundError,
)
from ...marketplace.git_stderr import translate_git_stderr
from ...marketplace.migration import (
    ConfigSource,
    detect_config_source,
    load_marketplace_config,
    migrate_marketplace_yml,
)
from ...marketplace.ref_resolver import RefResolver, RemoteRef
from ...marketplace.registration import (
    ALIAS_PATTERN,
    is_valid_alias,
    local_source_points_to_file,
    split_source_fragment_ref,
)
from ...marketplace.semver import SemVer, parse_semver, satisfies_range
from ...marketplace.yml_schema import load_marketplace_yml
from ...utils.console import STATUS_SYMBOLS
from ...utils.path_security import (
    PathTraversalError,
    validate_path_segments,
)
from .._helpers import _get_console, _is_interactive

if TYPE_CHECKING:
    from ...marketplace.models import MarketplaceSource

logger = logging.getLogger(__name__)

# Restore builtins shadowed by subcommand names
list = builtins.list


# Compatibility exports: the canonical owner is ``marketplace.registration``.
_ALIAS_PATTERN = ALIAS_PATTERN
_is_valid_alias = is_valid_alias
_split_source_fragment_ref = split_source_fragment_ref
_local_source_points_to_file = local_source_points_to_file


# ---------------------------------------------------------------------------
# Custom group for organised --help output
# ---------------------------------------------------------------------------


class MarketplaceGroup(click.Group):
    """Custom group that organises commands by audience."""

    _consumer_commands = [  # noqa: RUF012
        "add",
        "list",
        "browse",
        "search",
        "update",
        "remove",
        "validate",
    ]
    _authoring_commands = [  # noqa: RUF012
        "init",
        "check",
        "outdated",
        "audit",
        "package",
        "migrate",
    ]

    def get_command(self, ctx, cmd_name):
        # The 'build' subcommand was removed in favour of the unified
        # 'apm pack' entrypoint. Surface a hard error with a migration
        # hint rather than silently aliasing.
        if cmd_name == "build":
            raise click.UsageError(
                f"'apm marketplace build' was removed. {MARKETPLACE_BUILD_REMOVED.sentence()}"
            )
        return super().get_command(ctx, cmd_name)

    def format_commands(self, ctx, formatter):
        sections = [
            ("Consumer commands", self._consumer_commands),
            ("Authoring commands", self._authoring_commands),
        ]

        for section_name, cmd_names in sections:
            commands = []
            for name in cmd_names:
                cmd = self.get_command(ctx, name)
                if cmd is None:
                    continue
                if getattr(cmd, "hidden", False):
                    continue
                help_text = cmd.get_short_help_str(limit=150)
                commands.append((name, help_text))
            if commands:
                with formatter.section(section_name):
                    formatter.write_dl(commands)


def _load_yml_or_exit(logger):
    """Load ``./marketplace.yml`` from CWD or exit with an appropriate code.

    Returns the parsed ``MarketplaceYml`` on success.
    Calls ``sys.exit(1)`` on ``FileNotFoundError`` and
    ``sys.exit(2)`` on ``MarketplaceYmlError`` (schema/parse errors).
    """
    yml_path = Path.cwd() / "marketplace.yml"
    if not yml_path.exists():
        logger.error(
            f"No marketplace.yml found. {MARKETPLACE_CONFIG_MISSING.sentence()}",
            symbol="error",
        )
        sys.exit(1)
    try:
        return load_marketplace_yml(yml_path)
    except MarketplaceYmlError as exc:
        logger.error(f"marketplace.yml schema error: {exc}", symbol="error")
        sys.exit(2)


def _load_config_or_exit(logger):
    """Load the marketplace config from CWD (apm.yml or marketplace.yml).

    Returns ``(project_root, config)``. Exits with code 1 when no config
    is found or both files coexist; exits with code 2 on validation errors.
    Emits a deprecation warning when the legacy file is in use.
    """
    project_root = Path.cwd()
    try:
        config = load_marketplace_config(
            project_root,
            warn_callback=lambda msg: logger.warning(msg, symbol="warning"),
        )
    except MarketplaceYmlError as exc:
        msg = str(exc)
        if msg.startswith("No marketplace config"):
            logger.error(msg, symbol="error")
            sys.exit(1)
        if msg.startswith("Both apm.yml"):
            logger.error(msg, symbol="error")
            sys.exit(1)
        logger.error(f"marketplace config error: {exc}", symbol="error")
        sys.exit(2)
    return project_root, config


def _warn_duplicate_names(logger, yml):
    """Emit a warning for each duplicate package name in *yml*."""
    seen: dict[str, int] = {}
    for idx, entry in enumerate(yml.packages):
        lower = entry.name.lower()
        if lower in seen:
            logger.warning(
                f"Duplicate package name '{entry.name}' "
                f"(packages[{seen[lower]}] and packages[{idx}]). "
                f"Consumers will see duplicate entries in browse.",
                symbol="warning",
            )
        else:
            seen[lower] = idx


def _find_duplicate_names(yml):
    """Return a diagnostic string if *yml* contains duplicate package names."""
    seen: dict[str, int] = {}
    duplicates: list[str] = []
    for idx, entry in enumerate(yml.packages):
        lower = entry.name.lower()
        if lower in seen:
            duplicates.append(f"'{entry.name}' (packages[{seen[lower]}] and packages[{idx}])")
        else:
            seen[lower] = idx
    if duplicates:
        return f"Duplicate names: {', '.join(duplicates)}"
    return ""


@click.group(cls=MarketplaceGroup, help="Manage marketplaces for discovery and governance")
@click.pass_context
def marketplace(ctx):
    """Register, browse, and search marketplaces."""


from .plugin import package  # noqa: E402

marketplace.add_command(package)


def _check_gitignore_for_marketplace_json(logger):
    """Warn if .gitignore contains a rule that would ignore marketplace outputs."""
    gitignore_path = Path.cwd() / ".gitignore"
    if not gitignore_path.exists():
        return

    try:
        lines = gitignore_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return

    patterns = {
        "marketplace.json",
        "**/marketplace.json",
        "/marketplace.json",
        ".claude-plugin/marketplace.json",
        ".agents/plugins/marketplace.json",
        "*.json",
    }
    for line in lines:
        stripped = line.strip()
        # Skip blank and commented lines
        if not stripped or stripped.startswith("#"):
            continue
        if stripped in patterns:
            logger.warning(
                "Your .gitignore ignores marketplace.json. "
                "Track apm.yml plus generated marketplace files such as "
                ".claude-plugin/marketplace.json and .agents/plugins/marketplace.json. "
                "Remove the .gitignore rule or add explicit unignore entries.",
                symbol="warning",
            )
            return


def _parse_marketplace_source(source: str, host_flag: str | None) -> tuple[str, str, str | None]:
    """Compatibility adapter for the canonical marketplace source owner."""
    from ...marketplace.source_identity import parse_marketplace_source

    identity = parse_marketplace_source(source, host_flag)
    return identity.url, identity.kind, identity.host


# Backward-compat alias for any external callers.
_parse_marketplace_repo = _parse_marketplace_source


def _marketplace_add_unsupported_host_error(
    resolved_host: str,
    quoted_repo: str,
    quoted_host: str,
    host_kind: str,
) -> str:
    """User-facing error when ``apm marketplace add`` rejects the resolved host.

    *quoted_repo* and *quoted_host* must already be ``shlex.quote``-safe for shell
    copy-paste (see call sites).
    """
    if host_kind == "ado":
        return (
            f"Host '{resolved_host}' is not supported for marketplace registration.\n"
            "APM marketplaces must be hosted on GitHub, GitHub Enterprise, or GitLab."
        )
    return (
        f"Host '{resolved_host}' is not supported.\n"
        "Supported marketplace hosts: github.com, *.ghe.com, "
        "GitHub Enterprise Server (configure GITHUB_HOST), "
        "and GitLab (gitlab.com or self-managed via GITLAB_HOST or APM_GITLAB_HOSTS).\n\n"
        "To use GitHub Enterprise Server on this host:\n"
        f"  export GITHUB_HOST={quoted_host}\n"
        "Then re-run:\n"
        f"  apm marketplace add {quoted_repo}\n\n"
        "To use self-managed GitLab on this host:\n"
        f"  export GITLAB_HOST={quoted_host}\n"
        "(or list the host in APM_GITLAB_HOSTS for multiple instances.)\n"
        "Then re-run:\n"
        f"  apm marketplace add {quoted_repo}\n"
    )


_ADD_EPILOG = """
\b
Examples:
  apm marketplace add owner/repo
  apm marketplace add ./apm.yml --name alice-dev
  apm marketplace add github.com/owner/repo
  apm marketplace add https://github.com/owner/repo#v1.0.0
  apm marketplace add https://catalog.example.com/marketplace.json --name catalog
  apm marketplace add https://gitlab.com/group/repo
  apm marketplace add https://dev.azure.com/org/proj/_git/repo --name apm-mkt
  apm marketplace add git@gitea.example.com:org/repo.git --name custom
  apm marketplace add ssh://git@gitea.example.com:2222/org/repo.git --name custom
  apm marketplace add /srv/marketplaces/agent-forge --name agent-forge
  apm marketplace add acme/skills --path catalogs/frontend/marketplace.json --name acme-frontend
"""


def _require_credential_binding(name: str | None, url: str, *, is_direct_url: bool) -> bool:
    """Return whether this registration binds *name* to a hosted catalog URL.

    A hosted catalog registered with --name binds that name to the URL for its
    APM_MARKETPLACE_* credential. Checked before any network access.
    """
    credential_bound = is_direct_url and name is not None
    if credential_bound:
        from ...marketplace.catalog_binding import require_binding_available
        from ...marketplace.registry import get_registered_marketplaces

        require_binding_available(name, url, get_registered_marketplaces())
    return credential_bound


@marketplace.command(help="Register a marketplace", epilog=_ADD_EPILOG)
@click.argument("source", metavar="SOURCE", required=True)
@click.option("--name", "-n", default=None, help="Display name (defaults to repo name)")
@click.option(
    "--ref",
    "-r",
    default=None,
    help="Git ref (branch, tag, or commit). Default: main. Applies to git-backed sources only.",
)
@click.option("--branch", "-b", default=None, help="Deprecated alias for --ref", hidden=True)
@click.option(
    "--host",
    default=None,
    help="Git host FQDN for OWNER/REPO shorthand (default: github.com)",
)
@click.option(
    "--path",
    "catalog_path",
    default=None,
    metavar="PATH",
    help=(
        "Repository-relative path to the marketplace JSON file, for "
        "files outside the default locations. Skips auto-discovery."
    ),
)
@click.option("--verbose", "-v", is_flag=True, help="Show detailed output")
@click.option(
    "--yes",
    "-y",
    is_flag=True,
    help="Replace an alias already registered to another catalog without prompting",
)
@click.option(
    "--offline",
    is_flag=True,
    help="Read local apm.yml without network (remote entries need commit SHAs)",
)
@serialized_lifecycle
def add(source, name, ref, branch, host, catalog_path, verbose, yes=False, offline=False):
    """Register a marketplace.

    SOURCE accepts: OWNER/REPO shorthand, HOST/OWNER/REPO shorthand, a full
    HTTPS git URL with optional ``#ref`` (GitHub, GitLab, Azure DevOps,
    Gitea, Bitbucket Server, or any self-hosted git server), a hosted
    ``marketplace.json`` URL, an SSH URL (``git@host:org/repo.git`` or
    ``ssh://git@host:2222/org/repo.git``),
    a local filesystem path (including an explicitly selected ``apm.yml``),
    or a ``file://`` URI.

    Without --path, APM looks for marketplace.json at the repository root,
    then .github/plugin/, then .claude-plugin/. Use --path to select another
    catalog in the same repository, for example one per audience.
    """
    logger = CommandLogger("marketplace-add", verbose=verbose)
    try:
        from ...marketplace.client import is_local_authoring_source
        from ...marketplace.models import MarketplaceSource
        from ...marketplace.registration import (
            MarketplaceCatalogPathError,
            MarketplaceManifestNotFoundError,
            parse_registration_source,
            probe_registration,
        )
        from ...marketplace.registry import add_marketplace
        from ...marketplace.source_identity import (
            admit_marketplace_catalog_path,
            parse_marketplace_source,
        )

        # --branch stays as a hidden CLI-only alias for --ref for one release.
        # Normalize it here; the shared parser owns the rest of the SOURCE
        # grammar (#ref fragments, ref precedence, direct-URL classification),
        # exactly as the user-manifest ``marketplaces:`` reconcile does.
        if ref is not None and branch is not None:
            logger.error(
                "--ref and --branch are mutually exclusive. Use --ref (--branch is a deprecated alias).",
                symbol="error",
            )
            sys.exit(1)
        explicit_ref = ref if ref is not None else branch

        try:
            parsed = parse_registration_source(source, ref=explicit_ref, host=host)
        except PathTraversalError:
            logger.error(
                f"Invalid source '{source}': contains a path-traversal sequence. "
                f"Remove '..', '.', or '~' from each path segment."
            )
            sys.exit(1)
        except ValueError as exc:
            logger.error(str(exc), symbol="error")
            sys.exit(1)
        url, kind, resolved_host = parsed.url, parsed.kind, parsed.host
        fragment_ref = parsed.fragment_ref
        effective_ref = parsed.ref
        is_direct_url = parsed.is_direct_url
        _note_git_routed_json(logger, parsed.git_routed_json)
        # Without a #ref fragment the source is the argument itself.
        source_arg = source.strip()
        _confirm_alias_replacement(logger, name, url, yes)

        # --host is meaningful only for shorthand OWNER/REPO inputs. For URL
        # / SSH / local-path inputs the host is already embedded; warn that
        # --host is being ignored rather than silently overriding.

        if host is not None and is_direct_url:
            logger.warning(
                "--host is ignored when SOURCE is a hosted marketplace.json URL.",
                symbol="warning",
            )
        elif host is not None and kind == "local":
            logger.warning(
                "--host is ignored when SOURCE is a local filesystem path.",
                symbol="warning",
            )
        elif (
            host is not None
            and host.strip().lower() != (resolved_host or "").lower()
            and kind in ("git", "github", "gitlab")
            and parse_marketplace_source(url).transport in {"https", "ssh", "scp"}
        ):
            logger.warning(
                "--host is ignored when SOURCE is a full URL.",
                symbol="warning",
            )

        explicit_path = None
        if catalog_path is not None:
            if is_direct_url:
                logger.error(
                    "--path is not supported for hosted marketplace.json URLs; "
                    "the URL already names the catalog file. Remove --path.",
                    symbol="error",
                )
                sys.exit(1)
            try:
                explicit_path = admit_marketplace_catalog_path(catalog_path)
            except ValueError as exc:
                logger.error(
                    f"Invalid --path '{catalog_path}': {exc}. Use a path relative to the "
                    "repository root that names a marketplace JSON file, "
                    "for example catalogs/frontend/marketplace.json.",
                    symbol="error",
                )
                sys.exit(1)

        if name is not None and not _is_valid_alias(name):
            logger.error(
                f"Invalid marketplace name: '{name}'. "
                f"Names must only contain letters, digits, '.', '_', and '-' "
                f"(required for 'apm install plugin@marketplace' syntax).",
                symbol="error",
            )
            sys.exit(1)

        # Surface progress before the slow probe + fetch (5-30s for generic-git)
        # so the user sees activity instead of staring at a blank terminal.
        provisional_label = name or (
            _default_alias_from_remote_url(url) if is_direct_url else _default_alias_from_url(url)
        )
        logger.start(f"Registering marketplace '{provisional_label}'...", symbol="gear")
        if _should_warn_unpinned_git_url(
            source_arg, kind, is_direct_url, fragment_ref, explicit_ref is not None
        ):
            from ...marketplace.source_identity import parse_marketplace_source

            if parse_marketplace_source(url).transport in {"ssh", "scp"}:
                warning = (
                    "Pin this git marketplace with --ref v1.0.0 to avoid mutable branch updates."
                )
            else:
                warning = (
                    "Pin this git marketplace with a #ref (for example, "
                    f"{source_arg}#v1.0.0) or --ref to avoid mutable branch updates."
                )
            logger.warning(warning, symbol="warning")

        # Probe for marketplace.json location. The probe source's name is a
        # placeholder -- the probe only consults url/ref/path/kind.
        probe_name = provisional_label
        if offline and not is_local_authoring_source(
            MarketplaceSource(name=probe_name, url=url, ref=effective_ref)
        ):
            logger.error(
                "--offline requires an explicitly selected local apm.yml. "
                "Omit --offline to register a JSON or repository source."
            )
            sys.exit(1)
        credential_bound = _require_credential_binding(name, url, is_direct_url=is_direct_url)
        try:
            fetch_source, manifest = probe_registration(
                probe_name,
                url,
                effective_ref,
                is_direct_url=is_direct_url,
                offline=offline,
                explicit_path=explicit_path,
                credential_bound=credential_bound,
            )
        except (MarketplaceManifestNotFoundError, MarketplaceCatalogPathError) as exc:
            logger.error(str(exc), symbol="error")
            sys.exit(1)
        except MarketplaceFetchError as exc:
            if isinstance(exc, MarketplaceEgressRefusedError):
                raise
            # Nothing is registered yet, so 'apm marketplace update' cannot retry (#3994).
            detail = f": {exc.reason}" if exc.reason else ""
            logger.error(
                f"Failed to fetch marketplace '{probe_name}'{detail}. It was not "
                f"registered. {MARKETPLACE_ADD_FAILED.sentence()}",
                symbol="error",
            )
            sys.exit(1)
        detected_path = fetch_source.path
        plugin_count = len(manifest.plugins)

        manifest_name = (manifest.name or "").strip()
        if name is not None:
            display_name = name
            alias_source = "--name flag"
        elif manifest_name and _is_valid_alias(manifest_name):
            display_name = manifest_name
            alias_source = f"manifest.name ('{manifest_name}')"
        else:
            display_name = probe_name
            if manifest_name and not _is_valid_alias(manifest_name):
                logger.warning(
                    f"Manifest declares name '{manifest_name}' which is not a "
                    f"valid alias (must match [a-zA-Z0-9._-]+). "
                    f"Falling back to repo name.",
                    symbol="warning",
                )
                alias_source = f"derived name (manifest.name '{manifest_name}' invalid)"
            else:
                alias_source = "derived name (manifest.name missing)"

        assert _is_valid_alias(display_name), (  # noqa: S101
            f"Resolved marketplace alias '{display_name}' failed validation"
        )

        logger.verbose_detail(f"    Source: {fetch_source.display_source}")
        logger.verbose_detail(
            f"    Source type: {_display_source_kind(fetch_source.kind, is_direct_url)}"
        )
        if not is_direct_url:
            logger.verbose_detail(f"    Ref: {effective_ref}")
        if explicit_path is not None:
            logger.verbose_detail(f"    Catalog path: {detected_path} (--path)")
        elif detected_path:
            logger.verbose_detail(f"    Detected path: {detected_path}")
        elif not is_direct_url:
            logger.verbose_detail("    Detected path: direct local file")
        logger.verbose_detail(f"    Alias source: {alias_source}")

        _confirm_alias_replacement(logger, None if name else display_name, url, yes)
        final_source = MarketplaceSource(
            name=display_name,
            url=url,
            ref="" if is_direct_url else effective_ref,
            path=detected_path,
            credential_bound=credential_bound,
        )
        _warn_if_replacing_catalog(logger, final_source, explicit_path is not None)
        _warn_if_duplicate_origin(logger, final_source)
        add_marketplace(final_source)

        logger.success(
            f"Marketplace '{display_name}' registered ({plugin_count} plugin{'' if plugin_count == 1 else 's'})",
            symbol="check",
        )
        if manifest.structural_errors:
            count = len(manifest.structural_errors)
            plural = "entry" if count == 1 else "entries"
            logger.warning(
                f"Marketplace '{display_name}' contains {count} unsupported or malformed plugin "
                f"{plural}; "
                f"run `apm marketplace validate {display_name}` for details.",
                symbol="warning",
            )
        if manifest.description:
            logger.verbose_detail(f"    {manifest.description}")

        if name is None and display_name != probe_name:
            logger.progress(
                f"Install plugins with: apm install <plugin>@{display_name}",
                symbol="info",
            )

    except Exception as e:
        logger.error(f"Failed to register marketplace: {e}")
        if verbose:
            logger.progress(traceback.format_exc(), symbol="info")
        sys.exit(1)


def _note_git_routed_json(logger: CommandLogger, git_routed_json: bool) -> None:
    """Say which URLs are hosted catalogs when a ``.json`` URL routes as git (#5950)."""
    if git_routed_json:
        logger.progress(
            "Only HTTPS URLs whose file name ends in 'marketplace.json' are fetched "
            "as hosted catalogs; this URL is treated as a git repository.",
            symbol="info",
        )


def _should_warn_unpinned_git_url(
    source: str,
    kind: str,
    is_direct_url: bool,
    fragment_ref: str,
    explicit_ref: bool,
) -> bool:
    """Return True when a git URL source uses the implicit mutable default ref."""
    if is_direct_url or fragment_ref or explicit_ref:
        return False
    if kind not in {"github", "gitlab", "git", "ado"}:
        return False
    from ...marketplace.source_identity import parse_marketplace_source

    return parse_marketplace_source(source).transport in {"https", "ssh", "scp"}


def _confirm_alias_replacement(
    logger: CommandLogger, alias: str | None, url: str, yes: bool
) -> None:
    """Confirm before an alias moves to another catalog; refuse when nobody can answer.

    Re-registering the same catalog needs no confirmation. ``--yes`` replaces
    without a prompt; a non-interactive run without it is refused, so an
    alias never silently changes the catalog it names. ``None`` (no alias
    known yet) checks nothing.
    """
    from ...marketplace.registry import get_registered_marketplaces
    from ...marketplace.source_identity import same_marketplace_origin

    if alias is None:
        return
    lower = alias.lower()
    existing = next((s for s in get_registered_marketplaces() if s.name.lower() == lower), None)
    if existing is None or existing.url == url or same_marketplace_origin(existing.url, url):
        return
    where = existing.display_source
    if yes:
        logger.warning(f"Replacing marketplace '{existing.name}' ({where}).", symbol="warning")
        return
    if sys.stdin.isatty() and interactive.confirm(
        f"Marketplace '{existing.name}' is registered to {where}. Replace it?", default=False
    ):
        return
    logger.error(
        f"Marketplace '{existing.name}' is already registered to {where}. "
        "Re-run with --yes to replace it, or use --name to keep both.",
        symbol="error",
    )
    sys.exit(1)


def _warn_if_replacing_catalog(
    logger: CommandLogger, source: MarketplaceSource, explicit_path: bool
) -> None:
    """Warn before a registration silently replaces a different catalog.

    Only fires when a catalog path is involved (``--path`` now, or a custom
    path on the existing entry), so registrations without ``--path`` keep
    their existing replace-by-name behaviour.
    """
    from ...marketplace.registry import get_registered_marketplaces

    for existing in get_registered_marketplaces():
        if existing.name.lower() != source.name.lower():
            continue
        if (existing.url, existing.path) == (source.url, source.path):
            return
        if explicit_path or existing.path != source.path:
            where = existing.display_source
            if existing.path:
                where += f", path '{existing.path}'"
            logger.warning(
                f"Replacing marketplace '{existing.name}' ({where}). "
                "Use --name to keep both registrations.",
                symbol="warning",
            )
        return


def _warn_if_duplicate_origin(logger: CommandLogger, source: MarketplaceSource) -> None:
    """Warn when another alias already registers the same catalog (#3912)."""
    from ...marketplace.catalog_origin import (
        duplicate_origin_warning,
        registrations_sharing_origin,
    )
    from ...marketplace.registry import get_registered_marketplaces

    for existing in registrations_sharing_origin(source, get_registered_marketplaces()):
        logger.warning(duplicate_origin_warning(source, existing), symbol="warning")


def _display_source_kind(kind: str, is_direct_url: bool) -> str:
    """Return a human-readable source kind for verbose CLI output."""
    if is_direct_url:
        return "hosted marketplace.json URL"
    labels = {
        "github": "GitHub repository",
        "gitlab": "GitLab repository",
        "ado": "Azure DevOps repository",
        "git": "generic git repository",
        "local": "local filesystem path",
    }
    return labels.get(kind, kind)


def _default_alias_from_remote_url(url: str) -> str:
    """Derive a stable default alias for a direct remote marketplace.json URL."""
    try:
        parsed = urlsplit(url)
    except ValueError:
        return "marketplace"
    host = (parsed.hostname or "marketplace").lower().split(":", 1)[0]
    path_segments = [seg for seg in (parsed.path or "").split("/") if seg]
    parent = ""
    if len(path_segments) >= 2 and path_segments[-1].lower() == "marketplace.json":
        parent = path_segments[-2]
    if parent:
        alias = f"{host}-{parent}"
        return re.sub(r"[^a-zA-Z0-9._-]", "_", alias).strip("._-") or host
    return host


def _default_alias_from_url(url: str) -> str:
    """Derive a default marketplace alias from a parsed URL.

    Strips ``.git`` suffix, trailing slashes, and uses the last
    path-segment. For ``file://`` URLs the alias falls back to the
    final filesystem segment.
    """
    from urllib.parse import urlparse

    parsed = urlparse(url) if "://" in url else None
    if parsed and parsed.path:
        tail = parsed.path.rstrip("/").rsplit("/", 1)[-1]
    else:
        tail = url.rstrip("/").rsplit("/", 1)[-1]
    if tail.endswith(".git"):
        tail = tail[:-4]
    # Defensive: alias regex disallows '.' at end + arbitrary characters,
    # but it tolerates dots and dashes inside which covers normal repo names.
    return tail or "marketplace"


@marketplace.command(name="list", help="List registered marketplaces")
@click.option("--verbose", "-v", is_flag=True, help="Show detailed output")
@click.option(
    "--format",
    "-f",
    "output_format",
    type=click.Choice(["text", "json"]),
    default="text",
    help="Output format (default: text)",
)
def list_cmd(verbose: bool, output_format: str = "text") -> None:
    """Show all registered marketplaces."""
    logger = CommandLogger("marketplace-list", verbose=verbose)
    try:
        from ...marketplace.registry import get_registered_marketplaces

        sources = get_registered_marketplaces()

        if output_format == "json":
            rows = [
                {
                    "name": safe_text(s.name),
                    "source": safe_source(
                        s.display_source if s.kind in {"github", "gitlab"} else s.url
                    ),
                    "ref": safe_text(s.ref),
                    "path": safe_text(s.path),
                }
                for s in sources
            ]
            click.echo(
                json.dumps(
                    success_envelope(sorted(rows, key=lambda row: (row["name"] or "").casefold()))
                )
            )
            return

        if not sources:
            logger.progress(
                f"No marketplaces registered. {MARKETPLACES_NONE_REGISTERED.sentence()}",
                symbol="info",
            )
            return

        console = _get_console()
        if not console:
            # Colorama fallback
            logger.progress(f"{len(sources)} marketplace(s) registered:", symbol="info")
            for s in sources:
                logger.tree_item(f"  {s.name}  ({s.display_source})")
            return

        from apm_cli.utils.console import new_table

        table = new_table(
            title="Registered Marketplaces",
            show_header=True,
            header_style="bold cyan",
            border_style="cyan",
        )
        table.add_column("Name", style="bold white", no_wrap=True)
        table.add_column("Source", style="white")
        table.add_column("Ref", style="cyan")
        table.add_column("Path", style="dim")

        for s in sources:
            table.add_row(s.name, s.display_source, s.ref, s.path)

        console.print()
        console.print(table)
        logger.progress(
            "Use 'apm marketplace browse <name>' to see plugins",
            symbol="info",
        )

    except Exception as e:
        if output_format == "json":
            click.echo(json.dumps(error_envelope("marketplace_list_failed")), err=True)
            sys.exit(1)
        logger.error(f"Failed to list marketplaces: {e}")
        if verbose:
            logger.progress(traceback.format_exc(), symbol="info")
        sys.exit(1)


@marketplace.command(help="Browse plugins in a marketplace")
@click.argument("name", required=True)
@click.option("--verbose", "-v", is_flag=True, help="Show detailed output")
@click.option(
    "--format",
    "-f",
    "output_format",
    type=click.Choice(["text", "json"]),
    default="text",
    help="Output format (default: text)",
)
@click.option(
    "--offline",
    is_flag=True,
    help="Read local apm.yml without network (remote entries need commit SHAs)",
)
def browse(name: str, verbose: bool, offline: bool = False, output_format: str = "text") -> None:
    """Show available plugins in a marketplace."""
    logger = CommandLogger("marketplace-browse", verbose=verbose)
    try:
        from ...marketplace.client import fetch_marketplace
        from ...marketplace.registry import get_marketplace_by_name

        source = get_marketplace_by_name(name)
        logger.start(f"Fetching plugins from '{name}'...", symbol="search")

        manifest = fetch_marketplace(source, force_refresh=True, offline=offline)

        if output_format == "json":
            rows = [
                {
                    "name": safe_text(p.name),
                    "description": safe_text(p.description),
                    "version": safe_text(p.version),
                    "install": safe_text(f"{p.name}@{name}"),
                }
                for p in manifest.plugins
            ]
            click.echo(
                json.dumps(
                    success_envelope(sorted(rows, key=lambda row: (row["name"] or "").casefold()))
                )
            )
            return

        if not manifest.plugins:
            logger.warning(f"Marketplace '{name}' has no plugins")
            return

        # A list, not a table: install names run long, and a table squeezed
        # to the terminal width truncates exactly the text users copy.
        import shutil
        import textwrap

        width = max(40, shutil.get_terminal_size((80, 24)).columns)
        logger.success(f"{len(manifest.plugins)} plugin(s) in '{name}':", symbol="check")
        for p in manifest.plugins:
            version = f"  ({p.version})" if p.version else ""
            click.echo(f"  {p.name}@{name}{version}")
            if p.description:
                for line in textwrap.wrap(p.description, width=width - 6):
                    click.echo(f"      {line}")
        logger.progress(
            f"Install a plugin: apm install <plugin-name>@{name}",
            symbol="info",
        )

    except Exception as e:
        if output_format == "json":
            code = (
                "marketplace_not_found"
                if isinstance(e, MarketplaceNotFoundError)
                else "marketplace_fetch_failed"
            )
            click.echo(json.dumps(error_envelope(code)), err=True)
            sys.exit(1)
        logger.error(f"Failed to browse marketplace: {e}")
        if verbose:
            logger.progress(traceback.format_exc(), symbol="info")
        sys.exit(1)


def _warn_unsupported_plugins(logger, marketplace_name, manifest):
    """Report each catalog entry a refresh skipped for its source type (#5886)."""
    for plugin in manifest.unsupported_plugins:
        logger.warning(plugin.warning(marketplace_name), symbol="warning")


@marketplace.command(
    short_help="Refresh marketplace cache (all, or NAME)",
    help=(
        "Revalidate cached marketplace data for NAME, or for every registered "
        "marketplace if NAME is omitted. Exits 1 if any marketplace fails to "
        "revalidate; its last valid cached copy is kept."
    ),
)
@click.argument("name", required=False, default=None)
@click.option("--verbose", "-v", is_flag=True, help="Show detailed output")
@serialized_lifecycle
def update(name, verbose):
    """Refresh cached marketplace data (one or all).

    Each catalog must revalidate; a failed refresh keeps the last valid
    cached copy and makes the command exit nonzero (#3279).
    """
    logger = CommandLogger("marketplace-update", verbose=verbose)
    try:
        from ...marketplace.client import fetch_marketplace
        from ...marketplace.registry import (
            get_marketplace_by_name,
            get_registered_marketplaces,
        )

        if name:
            source = get_marketplace_by_name(name)
            logger.start(f"Refreshing marketplace '{name}'...", symbol="gear")
            manifest = fetch_marketplace(source, require_fresh=True)
            logger.success(
                f"Marketplace '{name}' updated ({len(manifest.plugins)} plugin{'' if len(manifest.plugins) == 1 else 's'})",
                symbol="check",
            )
            _warn_unsupported_plugins(logger, source.name, manifest)
            return

        sources = get_registered_marketplaces()
        if not sources:
            logger.progress("No marketplaces registered.", symbol="info")
            return
        logger.start(f"Refreshing {len(sources)} marketplace(s)...", symbol="gear")
        failed = []
        for s in sources:
            try:
                manifest = fetch_marketplace(s, require_fresh=True)
                logger.tree_item(
                    f"  {s.name} ({len(manifest.plugins)} plugin{'' if len(manifest.plugins) == 1 else 's'})"
                )
                _warn_unsupported_plugins(logger, s.name, manifest)
            except Exception as exc:
                failed.append(s.name)
                logger.error(f"  {s.name}: {exc}", symbol="error")
                if verbose:
                    logger.progress(traceback.format_exc(), symbol="info")
        if failed:
            logger.error(
                f"Refreshed {len(sources) - len(failed)} of {len(sources)} marketplace(s); "
                f"failed: {', '.join(failed)}",
                symbol="error",
            )
            sys.exit(1)
        logger.success("Marketplace cache refreshed", symbol="check")

    except Exception as e:
        logger.error(f"Failed to update marketplace: {e}")
        if verbose:
            logger.progress(traceback.format_exc(), symbol="info")
        sys.exit(1)


@marketplace.command(help="Remove a registered marketplace")
@click.argument("name", required=True)
@click.option("--yes", "-y", is_flag=True, help="Skip confirmation prompt")
@click.option("--verbose", "-v", is_flag=True, help="Show detailed output")
@serialized_lifecycle
def remove(name, yes, verbose):
    """Unregister a marketplace."""
    logger = CommandLogger("marketplace-remove", verbose=verbose)
    try:
        from ...marketplace.client import clear_marketplace_cache
        from ...marketplace.registry import get_marketplace_by_name, remove_marketplace

        # Verify it exists first
        source = get_marketplace_by_name(name)

        if not yes:
            if not _is_interactive():
                logger.error(
                    "Use --yes to skip confirmation in non-interactive mode",
                    symbol="error",
                )
                sys.exit(1)
            confirmed = interactive.confirm(
                f"Remove marketplace '{source.name}' ({source.display_source})?",
                default=False,
            )
            if not confirmed:
                logger.progress("Cancelled", symbol="info")
                return

        remove_marketplace(name)
        clear_marketplace_cache(source=source)
        logger.success(f"Marketplace '{name}' removed", symbol="check")

    except Exception as e:
        logger.error(f"Failed to remove marketplace: {e}")
        if verbose:
            logger.progress(traceback.format_exc(), symbol="info")
        sys.exit(1)


def _render_build_error(logger, exc):
    """Render a BuildError with actionable hints."""
    if isinstance(exc, GitLsRemoteError):
        logger.error(exc.summary_text, symbol="error")
        if exc.hint:
            logger.progress(f"Hint: {exc.hint}", symbol="info")
    elif isinstance(exc, NoMatchingVersionError):
        logger.error(str(exc), symbol="error")
        logger.progress(
            "Check that your version range matches published tags.",
            symbol="info",
        )
    elif isinstance(exc, RefNotFoundError):
        logger.error(str(exc), symbol="error")
        logger.progress(
            "Verify the ref is spelled correctly and the remote is reachable.",
            symbol="info",
        )
    elif isinstance(exc, HeadNotAllowedError):
        logger.error(str(exc), symbol="error")
    elif isinstance(exc, OfflineMissError):
        logger.error(str(exc), symbol="error")
        logger.progress(
            "Run a build online first to populate the cache.",
            symbol="info",
        )
    else:
        logger.error(f"Build failed: {exc}", symbol="error")


def _render_build_table(logger, report):
    """Render the resolved-packages table (Rich with colorama fallback)."""
    console = _get_console()
    if not console:
        # Colorama fallback
        for pkg in report.resolved:
            sha_short = pkg.sha[:8] if pkg.sha else "--"
            ref_kind = "tag" if not pkg.ref.startswith("refs/heads/") else "branch"
            logger.tree_item(f"  [+] {pkg.name}  {pkg.ref}  {sha_short}  ({ref_kind})")
        return

    from rich.text import Text

    from apm_cli.utils.console import new_table

    table = new_table(
        title="Resolved Packages",
        show_header=True,
        header_style="bold cyan",
        border_style="cyan",
    )
    table.add_column("Status", style="green", no_wrap=True, width=6)
    table.add_column("Package", style="bold white", no_wrap=True)
    table.add_column("Version", style="cyan")
    table.add_column("Commit", style="dim")
    table.add_column("Ref Kind", style="white")

    for pkg in report.resolved:
        sha_short = pkg.sha[:8] if pkg.sha else "--"
        # Determine ref kind
        ref_kind = "tag"
        if pkg.ref and not parse_semver(pkg.ref.lstrip("vV")):
            ref_kind = "ref"
        table.add_row(Text("[+]"), pkg.name, pkg.ref, sha_short, ref_kind)

    console.print()
    console.print(table)


class _OutdatedRow:
    """Simple container for outdated table row data."""

    __slots__ = (
        "current",
        "latest_in_range",
        "latest_overall",
        "name",
        "note",
        "range_spec",
        "status",
    )

    def __init__(self, name, current, range_spec, latest_in_range, latest_overall, status, note):
        self.name = name
        self.current = current
        self.range_spec = range_spec
        self.latest_in_range = latest_in_range
        self.latest_overall = latest_overall
        self.status = status
        self.note = note


def _load_current_versions():
    """Load current ref versions from marketplace.json if present."""
    mkt_path = Path.cwd() / "marketplace.json"
    if not mkt_path.exists():
        return {}
    try:
        data = json.loads(mkt_path.read_text(encoding="utf-8"))
        result = {}
        for plugin in data.get("plugins", []):
            name = plugin.get("name", "")
            src = plugin.get("source", {})
            if isinstance(src, dict):
                result[name] = src.get("ref", "--")
        return result
    except (json.JSONDecodeError, OSError):
        return {}


def _extract_tag_versions(refs, entry, yml, include_prerelease):
    """Extract (SemVer, tag_name) pairs from remote refs for a package entry."""
    from ...marketplace._shared import iter_semver_tags
    from ...marketplace.tag_pattern import (
        build_tag_regex,
        infer_tag_pattern_from_refs,
    )

    def _collect(pattern: str) -> list:
        tag_rx = (
            build_tag_regex(pattern, name=entry.name)
            if "{name}" in pattern
            else build_tag_regex(pattern)
        )
        collected = []
        for sv, tag_name, _ in iter_semver_tags(refs, tag_rx):
            if sv.is_prerelease and not (include_prerelease or entry.include_prerelease):
                continue
            collected.append((sv, tag_name))
        return collected

    pattern = entry.tag_pattern or yml.build.tag_pattern
    results = _collect(pattern)
    if not results:
        inferred = infer_tag_pattern_from_refs(refs, entry.name)
        if inferred and inferred != pattern:
            logger.debug(
                "Configured tag pattern %r matched no tags for %s; inferred %r",
                pattern,
                entry.name,
                inferred,
            )
            results = _collect(inferred)
    return results


def _render_outdated_table(logger, rows):
    """Render the outdated-packages table."""
    console = _get_console()
    if not console:
        for row in rows:
            note = f"  ({row.note})" if row.note else ""
            logger.tree_item(
                f"  {row.status} {row.name}  current={row.current}  "
                f"latest-in-range={row.latest_in_range}  "
                f"latest={row.latest_overall}{note}"
            )
        return

    from rich.text import Text

    from apm_cli.utils.console import new_table

    table = new_table(
        title="Package Version Status",
        show_header=True,
        header_style="bold cyan",
        border_style="cyan",
    )
    table.add_column("Status", style="green", no_wrap=True, width=6)
    table.add_column("Package", style="bold white", no_wrap=True)
    table.add_column("Current", style="white")
    table.add_column("Range", style="dim")
    table.add_column("Latest in Range", style="cyan")
    table.add_column("Latest Overall", style="yellow")

    for row in rows:
        note = ""
        if row.note:
            note = f" ({row.note})"
        table.add_row(
            Text(row.status),
            row.name,
            row.current,
            row.range_spec,
            row.latest_in_range + note,
            row.latest_overall,
        )

    console.print()
    console.print(table)


class _CheckResult:
    """Container for per-entry check results."""

    __slots__ = ("error", "name", "reachable", "ref_ok", "version_found")

    def __init__(self, name, reachable, version_found, ref_ok, error):
        self.name = name
        self.reachable = reachable
        self.version_found = version_found
        self.ref_ok = ref_ok
        self.error = error


_CHECK_FLAG_HEADERS = ("Reachable", "Version Found", "Ref OK")


def _check_table_min_width(results) -> int:
    """Width the check table needs before Rich crushes a column to ``..``.

    Six columns cost 7 borders plus 2 padding cells each; Status is fixed at
    6, the Package column never wraps, and every other header must fit whole.
    """
    longest_name = max((len(r.name) for r in results), default=0)
    package = max(len("Package"), longest_name)
    flags = sum(len(header) for header in _CHECK_FLAG_HEADERS)
    return 7 + 6 * 2 + 6 + package + flags + len("Detail")


def _render_check_list(console, results):
    """Render check results as a list when the table cannot fit the terminal.

    Same narrow-terminal approach as ``apm marketplace browse``: a squeezed
    table truncates exactly the text users read, so each entry gets its own
    lines and the detail wraps instead.
    """
    import textwrap

    width = max(40, console.width)

    def emit(line: str) -> None:
        console.print(line, markup=False, highlight=False, soft_wrap=True)

    console.print()
    emit("Entry Health Check:")
    for r in results:
        flags = (r.reachable, r.version_found, r.ref_ok)
        emit(f"  {'[+]' if r.ref_ok else '[x]'} {r.name}")
        emit(
            "      "
            + "  ".join(
                f"{header}: {'[+]' if ok else '[x]'}"
                for header, ok in zip(_CHECK_FLAG_HEADERS, flags, strict=True)
            )
        )
        detail = f"Detail: {r.error if r.error else 'OK'}"
        for line in textwrap.wrap(detail, width=width - 6) or [detail]:
            emit(f"      {line}")


def _render_check_table(logger, results):
    """Render the check-results table."""
    console = _get_console()
    if not console:
        for r in results:
            icon = "[+]" if r.ref_ok else "[x]"
            detail = r.error if r.error else "OK"
            logger.tree_item(f"  {icon} {r.name}: {detail}")
        return

    width = getattr(console, "width", None)
    # A console that reports no integer width keeps the table (RA-032 lists only
    # when a known terminal width cannot fit it).
    if isinstance(width, int) and width < _check_table_min_width(results):
        _render_check_list(console, results)
        return

    from rich.text import Text

    from apm_cli.utils.console import new_table

    table = new_table(
        title="Entry Health Check",
        show_header=True,
        header_style="bold cyan",
        border_style="cyan",
    )
    table.add_column("Status", no_wrap=True, width=6)
    table.add_column("Package", style="bold white", no_wrap=True)
    table.add_column("Reachable", style="white", justify="center")
    table.add_column("Version Found", style="white", justify="center")
    table.add_column("Ref OK", style="white", justify="center")
    table.add_column("Detail", style="dim")

    for r in results:
        reach = "[+]" if r.reachable else "[x]"
        ver = "[+]" if r.version_found else "[x]"
        ref = "[+]" if r.ref_ok else "[x]"
        detail = r.error if r.error else "OK"
        table.add_row(
            Text("[+]" if r.ref_ok else "[x]"),
            r.name,
            Text(reach),
            Text(ver),
            Text(ref),
            detail,
        )

    console.print()
    console.print(table)


class _DoctorCheck:
    """Container for a single doctor check result."""

    __slots__ = ("detail", "informational", "name", "passed")

    def __init__(self, name, passed, detail, informational=False):
        self.name = name
        self.passed = passed
        self.detail = detail
        self.informational = informational


def _doctor_status_icon(check: _DoctorCheck) -> str:
    """Return the status symbol for a doctor check."""
    if not check.passed:
        return STATUS_SYMBOLS["warning"] if check.informational else STATUS_SYMBOLS["error"]
    return STATUS_SYMBOLS["info"] if check.informational else STATUS_SYMBOLS["check"]


def _render_doctor_table(logger, checks):
    """Render the doctor results table."""
    console = _get_console()
    if not console:
        for c in checks:
            icon = _doctor_status_icon(c)
            logger.tree_item(f"  {icon} {c.name}: {c.detail}")
        return

    from rich.text import Text

    from apm_cli.utils.console import new_table

    table = new_table(
        title="Environment Diagnostics",
        show_header=True,
        header_style="bold cyan",
        border_style="cyan",
    )
    table.add_column("Check", style="bold white", no_wrap=True)
    table.add_column("Status", no_wrap=True, width=6)
    table.add_column("Detail", style="white")

    for c in checks:
        icon = _doctor_status_icon(c)
        table.add_row(c.name, Text(icon), Text(c.detail))

    console.print()
    console.print(table)


@click.command(
    name="search",
    help="Search plugins in a marketplace (QUERY@MARKETPLACE)",
)
@click.argument("expression", required=True, metavar="QUERY@MARKETPLACE")
@click.option("--limit", default=20, show_default=True, help="Max results to show")
@click.option("--verbose", "-v", is_flag=True, help="Show detailed output")
@click.option(
    "--format",
    "-f",
    "output_format",
    type=click.Choice(["text", "json"]),
    default="text",
    help="Output format (default: text)",
)
def search(expression: str, limit: int, verbose: bool, output_format: str = "text") -> None:
    """Search for plugins in a specific marketplace.

    Use QUERY@MARKETPLACE format, e.g.:  apm search security@skills
    """
    logger = CommandLogger("marketplace-search", verbose=verbose)
    try:
        from ...marketplace.client import search_marketplace
        from ...marketplace.registry import get_marketplace_by_name

        if "@" not in expression:
            if output_format == "json":
                click.echo(json.dumps(error_envelope("invalid_search_expression")), err=True)
                sys.exit(1)
            logger.error(
                f"Invalid format: '{expression}'. {MARKETPLACE_SEARCH_FORMAT.sentence()} "
                "For example: apm search security@skills"
            )
            sys.exit(1)

        query, marketplace_name = expression.rsplit("@", 1)
        if not query or not marketplace_name:
            if output_format == "json":
                click.echo(json.dumps(error_envelope("invalid_search_expression")), err=True)
                sys.exit(1)
            logger.error(
                f"Both QUERY and MARKETPLACE are required. {MARKETPLACE_SEARCH_FORMAT.sentence()} "
                "For example: apm search security@skills"
            )
            sys.exit(1)

        try:
            source = get_marketplace_by_name(marketplace_name)
        except MarketplaceNotFoundError:
            if output_format == "json":
                click.echo(json.dumps(error_envelope("marketplace_not_found")), err=True)
                sys.exit(1)
            logger.error(
                f"Marketplace '{marketplace_name}' is not registered. "
                "Use 'apm marketplace list' to see registered marketplaces."
            )
            sys.exit(1)

        logger.start(f"Searching '{marketplace_name}' for '{query}'...", symbol="search")
        results = search_marketplace(query, source)[:limit]

        if output_format == "json":
            rows = [
                {
                    "name": safe_text(p.name),
                    "description": safe_text(p.description),
                    "install": safe_text(f"{p.name}@{marketplace_name}"),
                }
                for p in results
            ]
            click.echo(
                json.dumps(
                    success_envelope(sorted(rows, key=lambda row: (row["name"] or "").casefold()))
                )
            )
            return

        if not results:
            logger.warning(
                f"No plugins found matching '{query}' in '{marketplace_name}'. "
                f"Try 'apm marketplace browse {marketplace_name}' to see all plugins."
            )
            return

        console = _get_console()
        if not console:
            # Colorama fallback
            logger.success(f"Found {len(results)} plugin(s):", symbol="check")
            for p in results:
                desc = f" -- {p.description}" if p.description else ""
                logger.tree_item(f"  {p.name}@{marketplace_name}{desc}")
            logger.progress(
                f"Install: apm install <plugin-name>@{marketplace_name}",
                symbol="info",
            )
            return

        from apm_cli.utils.console import new_table

        table = new_table(
            title=f"Search Results: '{query}' in {marketplace_name}",
            show_header=True,
            header_style="bold cyan",
            border_style="cyan",
        )
        table.add_column("Plugin", style="bold white", no_wrap=True)
        table.add_column("Description", style="white", ratio=1)
        table.add_column("Install", style="green")

        for p in results:
            desc = p.description or "--"
            if len(desc) > 60:
                desc = desc[:57] + "..."
            table.add_row(p.name, desc, f"{p.name}@{marketplace_name}")

        console.print()
        console.print(table)
        logger.progress(
            f"Install: apm install <plugin-name>@{marketplace_name}",
            symbol="info",
        )

    except SystemExit:
        raise
    except Exception as e:
        if output_format == "json":
            click.echo(json.dumps(error_envelope("marketplace_search_failed")), err=True)
            sys.exit(1)
        logger.error(f"Search failed: {e}")
        logger.verbose_detail(traceback.format_exc())
        sys.exit(1)


marketplace.add_command(search)


from .audit import audit  # noqa: E402
from .check import check  # noqa: E402
from .init import init  # noqa: E402
from .migrate import migrate  # noqa: E402
from .outdated import outdated  # noqa: E402
from .validate import validate  # noqa: E402

# Public surface: the click group + per-command callables. Domain types are
# re-exported from canonical sources for backward compatibility with tests
# and external consumers that patch via this package path. Submodules import
# their domain types from the canonical sources directly, not from here.
__all__ = [
    "BuildError",
    "BuildOptions",
    "BuildReport",
    "ConfigSource",
    "GitLsRemoteError",
    "HeadNotAllowedError",
    "MarketplaceBuilder",
    "MarketplaceGroup",
    "MarketplaceNotFoundError",
    "MarketplaceYmlError",
    "NoMatchingVersionError",
    "OfflineMissError",
    "PathTraversalError",
    "RefNotFoundError",
    "RefResolver",
    "RemoteRef",
    "ResolvedPackage",
    "SemVer",
    "add",
    "audit",
    "browse",
    "check",
    "detect_config_source",
    "init",
    "list_cmd",
    "load_marketplace_config",
    "load_marketplace_yml",
    "marketplace",
    "migrate",
    "migrate_marketplace_yml",
    "outdated",
    "package",
    "parse_semver",
    "remove",
    "satisfies_range",
    "search",
    "translate_git_stderr",
    "update",
    "validate",
    "validate_path_segments",
]
