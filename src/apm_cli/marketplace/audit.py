"""Marketplace audit: supply-chain checks for a registered marketplace.

Resolves each plugin's own ``apm.yml`` at its pinned ref and flags
``dependencies.apm`` entries that would be resolved outside the
marketplace catalogue.  Such transitive deps would resolve via git
clone and track HEAD -- **bypassing the marketplace's version
pinning** -- which defeats the supply-chain guarantee the marketplace
is supposed to provide for consumers.

This module contains only pure logic and an opt-in network fetcher; the CLI
wiring lives in :mod:`apm_cli.commands.marketplace.audit`.
"""

from __future__ import annotations

import enum
import logging
from collections.abc import Callable
from dataclasses import dataclass

import yaml

from ..utils.yaml_io import load_yaml_str
from .client import fetch_raw
from .errors import MarketplaceError
from .models import MarketplaceManifest, MarketplacePlugin, MarketplaceSource
from .resolver import _source_subdirectory, parse_marketplace_ref, resolve_local_plugin_path

logger = logging.getLogger(__name__)


class DepClassification(enum.Enum):
    """How a dependency string resolves from the consumer's perspective."""

    MARKETPLACE = "marketplace"
    LOCAL = "local"
    BYPASSES_MARKETPLACE = "bypasses_marketplace"
    EMPTY = "empty"


class FetchStatus(enum.Enum):
    """Outcome of fetching a single plugin's apm.yml."""

    OK = "ok"
    NO_MANIFEST = "no_manifest"
    UNSUPPORTED_SOURCE = "unsupported_source"
    NETWORK_ERROR = "network_error"
    PARSE_ERROR = "parse_error"


@dataclass(frozen=True)
class DepIssue:
    dep: str
    classification: DepClassification
    suggestion: str


@dataclass(frozen=True)
class PluginDepReport:
    plugin_name: str
    fetch_status: FetchStatus
    issues: tuple[DepIssue, ...] = ()
    detail: str = ""


# ---------------------------------------------------------------------------
# Pure logic
# ---------------------------------------------------------------------------


def classify_dependency(dep: str) -> DepClassification:
    """Classify an entry from ``dependencies.apm`` of a plugin's ``apm.yml``.

    Uses :func:`parse_marketplace_ref` as the authority for marketplace-ref
    grammar (so behavior stays in sync if that grammar evolves), and
    ``DependencyReference.is_local_path`` for local paths.  Anything else
    hits a git remote directly, bypassing the marketplace's version pinning.
    """
    stripped = (dep or "").strip()
    if not stripped:
        return DepClassification.EMPTY

    try:
        if parse_marketplace_ref(stripped) is not None:
            return DepClassification.MARKETPLACE
    except ValueError:
        # Semver range in marketplace ref -- still marketplace-shaped intent.
        # Let the normal install path surface that error; audit does not
        # relitigate grammar.
        return DepClassification.MARKETPLACE

    from ..models.dependency.reference import DependencyReference

    if DependencyReference.is_local_path(stripped):
        return DepClassification.LOCAL

    return DepClassification.BYPASSES_MARKETPLACE


def _suggest_replacement(dep: str) -> str:
    """Best-effort suggestion text for a bypassing dep."""
    base = dep.split("#", 1)[0]
    pkg_hint = base.rsplit("/", 1)[-1] if "/" in base else base
    if pkg_hint.endswith(".git"):
        pkg_hint = pkg_hint[: -len(".git")]
    pkg_hint = pkg_hint.strip() or "package"
    return f"publish via marketplace and depend on it as '{pkg_hint}@<marketplace>'"


def _normalize_dep_entry(entry) -> str | None:
    """Flatten a dep entry to the string shape expected by the classifier.

    Matches :meth:`DependencyReference.parse_from_dict`: a dict entry is
    either ``{git: URL, path?: SUB, ref?: REF}`` (direct git URL -- bypasses
    the marketplace) or ``{path: ./local}`` (local filesystem path).

    Returns the canonical string form, or ``None`` if the entry cannot be
    flattened (e.g. bare primitives we do not recognise).
    """
    if isinstance(entry, str):
        return entry
    if not isinstance(entry, dict):
        return None

    if "git" in entry:
        git_url = entry.get("git")
        if not isinstance(git_url, str) or not git_url.strip():
            return None
        # For classification we only care about the scheme/host shape, not
        # the sub-path or ref.  classify_dependency will inspect this and
        # see that it is not a ``name@marketplace`` ref, flagging it.
        return git_url.strip()

    if "path" in entry:
        path = entry.get("path")
        if isinstance(path, str) and path.strip():
            return path.strip()

    return None


def _collect_apm_dep_strings(apm_yml_data: dict) -> list[str]:
    """Collect dep entries from both dependencies and devDependencies.

    Handles both string and dict entry forms (the two apm.yml supports) so
    the classifier does not miss ``{git: ...}`` object-style deps, which
    also bypass the marketplace.
    """
    results: list[str] = []
    for section_name in ("dependencies", "devDependencies"):
        section = apm_yml_data.get(section_name)
        if not isinstance(section, dict):
            continue
        apm_list = section.get("apm")
        if not isinstance(apm_list, list):
            continue
        for entry in apm_list:
            flat = _normalize_dep_entry(entry)
            if flat is not None:
                results.append(flat)
    return results


# ---------------------------------------------------------------------------
# Plugin source resolution (github-dict sources only, matches resolver.py)
# ---------------------------------------------------------------------------


def _resolve_plugin_github_coords(
    plugin: MarketplacePlugin,
    fallback_host: str,
) -> tuple[str, str, str, str, str] | None:
    """Extract ``(host, owner, repo, ref, apm_yml_path)`` for a plugin.

    Returns ``None`` for plugin sources the audit cannot address (string
    sources, non-github dict types, malformed entries).  A returned value
    is safe to hand to :func:`fetch_raw`; path components have been
    traversal-checked.
    """
    source = plugin.source
    if not isinstance(source, dict):
        return None
    if source.get("type") != "github":
        return None
    repo = source.get("repo", "")
    # Require the exact ``owner/name`` shape.  Sub-paths belong in the
    # separate ``path`` field, so a value like ``owner/repo/extra`` is
    # a misconfiguration -- if we accepted it we would build a
    # malformed GitHub URL that 404s and gets silently reported as
    # NO_MANIFEST instead of UNSUPPORTED_SOURCE.
    if not isinstance(repo, str) or repo.count("/") != 1:
        return None
    owner, _, name = repo.partition("/")
    if not owner or not name:
        return None
    ref = source.get("ref") or "HEAD"
    host = source.get("host") or fallback_host or "github.com"
    try:
        path = _github_subdirectory(plugin)
    except ValueError:
        return None
    apm_yml_path = f"{path}/apm.yml" if path else "apm.yml"
    return host, owner, name, ref, apm_yml_path


def _github_subdirectory(plugin: MarketplacePlugin) -> str:
    """The github source subdirectory through install's one validator (#5635).

    Audit and install read ``subdir`` then ``path``, collapse empty segments
    and refuse the same values with the same message.
    """
    return _source_subdirectory(plugin.source, "github", plugin.name)


def _github_path_refusal(plugin: MarketplacePlugin) -> str | None:
    """Install's refusal message for a github source path, or ``None``."""
    if not isinstance(plugin.source, dict) or plugin.source.get("type") != "github":
        return None
    try:
        _github_subdirectory(plugin)
    except ValueError as exc:
        return str(exc)
    return None


# ---------------------------------------------------------------------------
# Fetchers and orchestration
# ---------------------------------------------------------------------------


def fetch_plugin_apm_yml(
    plugin: MarketplacePlugin,
    marketplace_source: MarketplaceSource,
    auth_resolver: object | None = None,
    *,
    plugin_root: str = "",
) -> tuple[FetchStatus, dict | None, str]:
    """Fetch and parse a plugin's ``apm.yml`` at its pinned ref.

    Returns a tuple ``(status, data_or_None, detail_message)``.  Never
    raises -- every failure is reported through the status enum so that a
    single bad plugin cannot abort a whole-marketplace audit run.
    """
    if marketplace_source.kind == "local" and isinstance(plugin.source, str):
        try:
            local_plugin_path = resolve_local_plugin_path(
                plugin.source,
                marketplace_source,
                plugin_root=plugin_root,
                relative_target="apm.yml",
            )
        except ValueError as exc:
            return (
                FetchStatus.UNSUPPORTED_SOURCE,
                None,
                f"local plugin source cannot be resolved: {exc}",
            )
        if not local_plugin_path.is_file():
            return FetchStatus.NO_MANIFEST, None, f"no apm.yml at '{local_plugin_path}'"
        try:
            raw = local_plugin_path.read_text(encoding="utf-8")
        except OSError as exc:
            return FetchStatus.NETWORK_ERROR, None, f"failed to read local apm.yml: {exc}"
        try:
            data = load_yaml_str(raw)
        except yaml.YAMLError as exc:
            return FetchStatus.PARSE_ERROR, None, f"malformed YAML: {exc}"
        if not isinstance(data, dict):
            return FetchStatus.PARSE_ERROR, None, "apm.yml root is not a mapping"
        return FetchStatus.OK, data, ""

    coords = _resolve_plugin_github_coords(plugin, marketplace_source.host)
    if coords is None:
        return (
            FetchStatus.UNSUPPORTED_SOURCE,
            None,
            _github_path_refusal(plugin) or "plugin source is not an addressable github manifest",
        )

    host, owner, name, ref, apm_yml_path = coords
    # A plugin on the marketplace's own host is read on the marketplace's port (#7236).
    port = marketplace_source.https_port if host == marketplace_source.host else None
    try:
        raw = fetch_raw(
            host,
            owner,
            name,
            apm_yml_path,
            ref,
            auth_resolver=auth_resolver,
            port=port,
        )
    except MarketplaceError as exc:
        return FetchStatus.NETWORK_ERROR, None, str(exc)

    if raw is None:
        return (
            FetchStatus.NO_MANIFEST,
            None,
            f"no apm.yml at '{apm_yml_path}' @ {ref}",
        )

    try:
        data = load_yaml_str(raw.decode("utf-8", errors="replace"))
    except yaml.YAMLError as exc:
        return FetchStatus.PARSE_ERROR, None, f"malformed YAML: {exc}"

    if not isinstance(data, dict):
        return FetchStatus.PARSE_ERROR, None, "apm.yml root is not a mapping"

    return FetchStatus.OK, data, ""


def check_plugin(
    plugin: MarketplacePlugin,
    marketplace_source: MarketplaceSource,
    auth_resolver: object | None = None,
    *,
    plugin_root: str = "",
    _fetcher: Callable | None = None,
) -> PluginDepReport:
    """Run audit checks against a single plugin.

    ``_fetcher`` is a test seam with the same signature as
    :func:`fetch_plugin_apm_yml`.
    """
    if _fetcher is None and marketplace_source.kind == "local":
        status, data, detail = fetch_plugin_apm_yml(
            plugin,
            marketplace_source,
            auth_resolver,
            plugin_root=plugin_root,
        )
    elif _fetcher is None:
        status, data, detail = fetch_plugin_apm_yml(
            plugin,
            marketplace_source,
            auth_resolver,
        )
    else:
        status, data, detail = _fetcher(plugin, marketplace_source, auth_resolver)
    if status != FetchStatus.OK or data is None:
        return PluginDepReport(
            plugin_name=plugin.name,
            fetch_status=status,
            detail=detail,
        )

    issues: list[DepIssue] = []
    for dep in _collect_apm_dep_strings(data):
        cls = classify_dependency(dep)
        if cls == DepClassification.BYPASSES_MARKETPLACE:
            issues.append(
                DepIssue(
                    dep=dep,
                    classification=cls,
                    suggestion=_suggest_replacement(dep),
                )
            )
    return PluginDepReport(
        plugin_name=plugin.name,
        fetch_status=FetchStatus.OK,
        issues=tuple(issues),
    )


def run_audit(
    manifest: MarketplaceManifest,
    marketplace_source: MarketplaceSource,
    auth_resolver: object | None = None,
    *,
    _fetcher: Callable | None = None,
) -> list[PluginDepReport]:
    """Run all audit checks across every plugin of a marketplace manifest.

    Each plugin is isolated: a failure inside one check produces a
    :class:`PluginDepReport` with a non-``OK`` status rather than
    propagating.
    """
    reports: list[PluginDepReport] = []
    for plugin in manifest.plugins:
        try:
            reports.append(
                check_plugin(
                    plugin,
                    marketplace_source,
                    auth_resolver,
                    plugin_root=manifest.plugin_root,
                    _fetcher=_fetcher,
                )
            )
        except Exception as exc:  # pragma: no cover -- defensive
            logger.warning("Audit check failed for plugin '%s': %s", plugin.name, exc)
            reports.append(
                PluginDepReport(
                    plugin_name=plugin.name,
                    fetch_status=FetchStatus.NETWORK_ERROR,
                    detail=f"unexpected error: {exc}",
                )
            )
    return reports
