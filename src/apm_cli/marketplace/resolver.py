"""Resolve ``NAME@MARKETPLACE`` specifiers to canonical ``owner/repo#ref`` strings.

The ``@`` disambiguation rule:
- If input matches ``^[a-zA-Z0-9._-]+@[a-zA-Z0-9._-]+$`` (no ``/``, no ``:``),
  it is a marketplace ref.
- Everything else goes to the existing ``DependencyReference.parse()`` path.
- These inputs previously raised ``ValueError`` ("Use 'user/repo' format"),
  so this is a backward-compatible grammar extension.

For marketplaces on hosts where FQDN shorthand cannot split nested paths safely
(``gitlab.com``, self-managed GitLab **even when not** listed in ``GITLAB_HOST``,
and other non-GitHub / non-ADO FQDNs such as ``git.example.com``), in-marketplace
plugin sources under a subdirectory of the marketplace repository are resolved to a
:class:`~apm_cli.models.dependency.reference.DependencyReference` built like explicit
``git:`` + ``path:``; clone target
is only the registered marketplace project; the plugin directory is ``virtual_path``.
``github.com`` and ``*.ghe.com`` keep shorthand (no structured ref); ``*.ghe.com``
canonicals additionally carry a host prefix so downstream auth resolves at the
enterprise host instead of falling back to ``github.com`` (#1285).
:func:`resolve_marketplace_plugin` returns
:class:`MarketplacePluginResolution`, which iterates as ``(canonical, plugin)`` so
existing ``canonical, plugin = resolve_marketplace_plugin(...)`` call sites keep
working; consumers that need the structured ref use ``result.dependency_reference``.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, urlparse

from ..deps.transport_selection import initial_transport_scheme
from ..models.dependency.host_virtual import dependency_repository_owner
from ..models.dependency.reference import DependencyReference
from ..models.validation import InvalidVirtualPackageExtensionError
from ..utils.github_host import (
    build_ado_ssh_url,
    build_ssh_url,
    default_host,
    is_azure_devops_hostname,
    is_full_commit_sha,
    is_github_hostname,
    is_supported_git_host,
)
from ..utils.path_security import PathTraversalError, ensure_path_within, validate_path_segments
from .client import cached_catalog, claim_unsupported_plugin_warnings, fetch_or_cache
from .errors import PluginNotFoundError
from .models import MarketplacePlugin, MarketplaceSource
from .registry import get_marketplace_by_name
from .source_identity import marketplace_origin

logger = logging.getLogger(__name__)

_MARKETPLACE_RE = re.compile(r"^([a-zA-Z0-9._-]+)@([a-zA-Z0-9._-]+)(?:#(.+))?$")

# Characters that signal a semver range rather than a raw git ref
_SEMVER_RANGE_CHARS = re.compile(r"[~^<>=!]")
_IMPLICIT_MARKETPLACE_REFS = frozenset({"main", "HEAD"})
_SCP_LOCATOR_RE = re.compile(r"^[^@/:]+@([^:/]+):")


@dataclass(frozen=True)
class CrossRepoMisconfigRisk:
    """Signal that a cross-repo dict source (any type, #3937) on an enterprise
    GitHub-family marketplace declares a bare ``owner/repo`` whose canonical
    falls back to ``github.com`` -- the same syntactic ambiguity that powers
    a dependency-confusion attack (#1326, formerly diagnosed only as #1305).

    Attached to :class:`MarketplacePluginResolution` when the marketplace is on
    ``*.ghe.com`` and the plugin's dict source declares a bare ``owner/repo``
    that does not match the marketplace project. The resolver deliberately
    leaves these canonicals bare (PR #1292 scoped its host backfill to
    in-marketplace sources), so ``DependencyReference.parse`` defaults the host
    to ``github.com``. Two intents share this syntax -- a legitimate cross-host
    ``github.com`` open-source dep, or a misconfigured same-host entry that
    should have been ``corp.ghe.com/owner/repo`` -- and the resolver cannot
    distinguish them.

    Consumer contract (#1326, #3913):
    :func:`~apm_cli.marketplace.dependency_confusion.admit_marketplace_resolution`
    refuses the package fail-closed when this sentinel is non-``None``, on
    every install path (CLI argument, ``apm.yml`` entry, transitive
    dependency, ``apm update``) and BEFORE any outbound request to the
    package. The earlier #1305 design surfaced
    only an advisory hint on validation failure, which left the success
    path (attacker pre-stages the bare namespace on public github.com)
    silently exploitable. Cross-host explicit qualification by the
    marketplace author -- ``repo: github.com/owner/repo`` -- prevents
    the sentinel from attaching at the resolver layer (see
    :func:`_compute_cross_repo_misconfig_risk`), which is the supported
    escape hatch for declared cross-host intent.
    """

    marketplace_host: str
    bare_repo_field: str
    suggested_qualified_repo: str
    locator_field: str = "repo"


@dataclass
class MarketplacePluginResolution:
    """Outcome of :func:`resolve_marketplace_plugin`.

    Iteration yields ``(canonical, plugin)`` so callers can write
    ``canonical, plugin = resolve_marketplace_plugin(...)`` unchanged.
    When :attr:`dependency_reference` is set (GitLab-class in-marketplace
    subdirectory plugins), install logic should prefer it over
    :meth:`~apm_cli.models.dependency.reference.DependencyReference.parse`
    on :attr:`canonical` to avoid mis-parsing nested paths as GitLab project segments.
    :attr:`cross_repo_misconfig_risk` is non-``None`` only for the
    cross-repo bare-on-enterprise pattern (#1305 / #1326); install paths
    pass every resolution through
    :func:`~apm_cli.marketplace.dependency_confusion.admit_marketplace_resolution`
    so a dependency-confusion attempt cannot reach an outbound HTTP probe.
    """

    canonical: str
    plugin: MarketplacePlugin
    dependency_reference: DependencyReference | None = None
    cross_repo_misconfig_risk: CrossRepoMisconfigRisk | None = None
    source_url: str = ""
    source_digest: str = ""
    constraint: str | None = None
    resolved_tag: str | None = None
    resolved_version: str | None = None
    resolved_at: str | None = None

    def __iter__(self) -> Iterator[str | MarketplacePlugin]:
        yield self.canonical
        yield self.plugin

    def provenance(self, marketplace_name: str, plugin_name: str) -> dict[str, str]:
        """Return lockfile provenance for this resolved marketplace plugin."""
        data = {
            "discovered_via": marketplace_name,
            "marketplace_plugin_name": plugin_name,
        }
        if self.source_url:
            data["source_url"] = self.source_url
        if self.source_digest:
            data["source_digest"] = self.source_digest
        if self.constraint:
            data["constraint"] = self.constraint
        if self.resolved_tag:
            data["resolved_tag"] = self.resolved_tag
        if self.resolved_version:
            data["resolved_version"] = self.resolved_version
        if self.resolved_at:
            data["resolved_at"] = self.resolved_at
        return data


def _normalize_owner_repo_slug(repo: str) -> str:
    """Lowercase ``owner/repo`` slug with optional ``.git`` suffix stripped."""
    r = repo.strip().rstrip("/").lower()
    if r.endswith(".git"):
        r = r[:-4]
    return r


def _marketplace_project_slug(owner: str, repo: str) -> str:
    return _normalize_owner_repo_slug(f"{owner}/{repo}")


def _normalize_repo_field_for_match(repo_field: str, marketplace_host: str) -> str:
    """Normalize a repo field to a logical project path for matching.

    Accept bare ``owner/repo`` paths, host-qualified shorthand like
    ``git.epam.com/owner/repo``, and URL / SSH forms. If the field explicitly names
    a different host than the marketplace host, return an empty string so it does
    not match by suffix alone.
    """
    raw = repo_field.strip().rstrip("/")
    if raw.endswith(".git"):
        raw = raw[:-4]

    host_l = marketplace_host.strip().lower()

    if raw.startswith(("http://", "https://", "ssh://")):
        parsed = urlparse(raw)
        parsed_host = (parsed.hostname or "").strip().lower()
        if parsed_host and parsed_host != host_l:
            return ""
        return parsed.path.lstrip("/").lower()

    if raw.startswith("git@") and ":" in raw:
        host_part, path_part = raw[4:].split(":", 1)
        if host_part.strip().lower() != host_l:
            return ""
        return path_part.lstrip("/").lower()

    parts = [p for p in raw.split("/") if p]
    if len(parts) >= 3 and parts[0].strip().lower() == host_l:
        parts = parts[1:]
    return "/".join(parts).lower()


def _repo_field_matches_marketplace(
    repo_field: str, owner: str, repo: str, marketplace_host: str
) -> bool:
    """True if dict ``repo`` identifies the same project as the marketplace source."""
    if not repo_field or "/" not in repo_field:
        return False
    normalized_repo = _normalize_repo_field_for_match(repo_field, marketplace_host)
    if not normalized_repo:
        return False
    return normalized_repo == _marketplace_project_slug(owner, repo)


def _coerce_dict_plugin_type(s: dict) -> str:
    """Return normalized source ``type`` for a plugin entry dict (``type`` / ``source`` / ``kind``).

    ``type`` is case-insensitive. When it is missing, infers ``github`` or
    ``git-subdir`` from ``repo`` plus path fields so in-marketplace matching and
    ``path``/``subdir`` extraction match manifests that only set ``kind`` or omit
    ``type`` (still require a valid ``repo`` for dict sources).
    """
    for key in ("type", "source", "kind"):
        v = s.get(key, "")
        if isinstance(v, str) and v.strip():
            return v.strip().lower()
    repo = s.get("repo", "")
    if not isinstance(repo, str) or "/" not in repo.strip():
        return ""
    subdir = s.get("subdir", "")
    if isinstance(subdir, str) and subdir.strip():
        return "git-subdir"
    path = s.get("path", "")
    if isinstance(path, str) and path.strip():
        return "github"
    return "github"


def _is_in_marketplace_source(plugin: MarketplacePlugin, source: MarketplaceSource) -> bool:
    """Per spec §Interface Contract — in-marketplace detection."""
    s = plugin.source
    if s is None:
        return False
    if isinstance(s, str):
        return True
    if not isinstance(s, dict):
        return False
    source_type = _coerce_dict_plugin_type(s)
    if source_type in ("github", "git-subdir", "gitlab", "url"):
        # Same locator synonyms the resolvers and the #1326 sentinel read (#3945).
        _field, locator = _dict_source_locator(s)
        if _repo_field_matches_marketplace(locator, source.owner, source.repo, source.host):
            return True
        if source_type == "url" and is_github_hostname(source.host):
            # A ``url:`` locator embeds its path; GitHub-family repositories are
            # always ``owner/repo``, so the catalog slug is an exact prefix.
            path = _normalize_repo_field_for_match(locator.split("#", 1)[0], source.host)
            return path.startswith(f"{_marketplace_project_slug(source.owner, source.repo)}/")
    return False


def _marketplace_host_needs_explicit_git_path(host: str) -> bool:
    """True when in-repo marketplace plugins must use ``git`` + ``path`` (clone root + subdir).

    ``github.com`` and ``*.ghe.com`` virtual shorthand is reliable. Azure DevOps uses
    a different URL shape and is excluded. Self-managed GitLab FQDNs are often
    classified as ``generic`` by :meth:`AuthResolver.classify_host` when not listed in
    ``GITLAB_HOST`` / ``APM_GITLAB_HOSTS`` -- they still need explicit clone URLs so
    paths like ``registry/pkg`` are not treated as extra project namespace segments.
    """
    if not host or not str(host).strip():
        return False
    h = str(host).strip().split("/", 1)[0]
    if is_azure_devops_hostname(h):
        return False
    return not is_github_hostname(h)


def _source_needs_explicit_git_path(source: MarketplaceSource) -> bool:
    """Kind-aware variant of :func:`_marketplace_host_needs_explicit_git_path`.

    For URL-first sources, the ``kind`` derivation already encodes the routing
    decision: any host APM doesn't classify as github-family needs the explicit
    git+path canonical (mirrors the existing GitLab self-managed pattern), and
    that includes Azure DevOps (``ado``) and generic git hosts. ADO metadata is
    read via the REST items fast path with a subprocess-git fallback, but its
    plugin sources still need the explicit git+path canonical like generic git.

    Local marketplaces handle relative sources via :func:`_resolve_local_relative_source`
    on the fast path and never reach this helper.
    """
    kind = source.kind
    if kind == "github":
        return False
    if kind in ("gitlab", "git", "ado"):
        return True
    # Fall back to legacy host-based behaviour for any kind we don't recognise
    return _marketplace_host_needs_explicit_git_path(source.host)


def _needs_canonical_host_prefix(canonical: str, host: str) -> bool:
    """True when a GitHub-family enterprise host must be prefixed to ``canonical``.

    GitHub-family hosts (``github.com`` + ``*.ghe.com``) keep virtual shorthand --
    ``resolve_plugin_source`` emits a bare ``owner/repo[/path]`` canonical because
    there is no nested-group ambiguity to disambiguate. ``DependencyReference.parse``
    defaults missing hosts to ``github.com``, which is correct for ``github.com`` but
    silently mis-routes auth for every ``*.ghe.com`` marketplace.

    Returns True only for enterprise GitHub hosts (``*.ghe.com``) so the caller can
    backfill the host while preserving shorthand semantics. Idempotent: when the
    canonical already starts with ``host`` (case-insensitive) -- as happens when the
    manifest's dict source carries a host-qualified ``repo`` -- this returns False
    so the prefix is not duplicated.

    GHES (GitHub Enterprise Server, configured via ``GITHUB_HOST``) is not handled
    here. Those hosts return True from ``_marketplace_host_needs_explicit_git_path``
    (neither GitHub-family nor ADO) so ``resolve_marketplace_plugin`` builds a
    structured ``dep_ref`` upstream and this helper is never reached. The
    ``is_github_hostname`` check below is defense-in-depth that would also reject
    them if a future change ever bypassed the upstream guard.

    Also returns False when ``canonical`` is in URL form (``https://...``) or SSH
    SCP shorthand (``git@host:owner/repo``). Manifests that put a full URL in the
    ``repo`` field reach this point via ``_resolve_github_source`` (which only
    requires a ``/``); detecting those by ``":"`` in the first slash-split segment
    avoids producing malformed ``host/https://...`` canonicals. Those forms already
    carry a host and ``DependencyReference.parse`` resolves them natively.
    """
    h = (host or "").strip()
    if not h or not is_github_hostname(h) or h.lower() == "github.com":
        return False
    first_segment = canonical.split("/", 1)[0]
    if ":" in first_segment:
        return False
    return first_segment.lower() != h.lower()


def _dict_source_locator(source: dict) -> tuple[str, str]:
    """Return ``(field, locator)`` a dict source resolves from, or ``("", "")``.

    Mirrors the field fallbacks of :func:`_resolve_github_source`,
    :func:`_resolve_git_subdir_source` and :func:`_resolve_url_source`.
    """
    source_type = _coerce_dict_plugin_type(source)
    if source_type == "github":
        keys: tuple[str, ...] = ("repo", "repository")
    elif source_type in ("git-subdir", "gitlab"):
        keys = ("repo", "url")
    elif source_type == "url":
        keys = ("url",)
    else:
        return "", ""
    for key in keys:
        value = source.get(key)
        if isinstance(value, str) and value.strip():
            return key, value
    return "", ""


def _bare_dict_locator(source: dict) -> tuple[str, str] | None:
    """Return ``(field, owner/repo)`` when a dict source's locator names no host.

    URL, SCP shorthand, and host-qualified shorthand (``github.com/owner/repo``)
    declare explicit intent and return ``None``; so does a locator without ``/``.
    """
    locator_field, locator = _dict_source_locator(source)
    bare = locator.strip().lstrip("/")
    if "/" not in bare:
        return None
    # #1326: an already-host-qualified locator declares explicit intent (e.g.
    # ``repo: github.com/owner/repo`` on a ``*.ghe.com`` marketplace is an
    # unambiguous declared cross-host dependency). Only the truly-bare
    # ``owner/repo`` form is ambiguous. Extract the host from URL and SCP
    # shorthand forms too: a bare ``split("/", 1)[0]`` would classify
    # ``https://...`` as having a ``https:`` first segment (not a host).
    bare_lower = bare.lower()
    if bare_lower.startswith(("https://", "http://", "ssh://")):
        explicit_host = (urlparse(bare).hostname or "").strip()
    elif scp := _SCP_LOCATOR_RE.match(bare):
        # SCP shorthand with any user: ``git@host:owner/repo``
        explicit_host = scp.group(1).strip()
    else:
        explicit_host = bare.split("/", 1)[0]
    # ``is_supported_git_host`` accepts any valid FQDN, not an allowlist: the
    # goal is to distinguish "looks like a hostname" (explicit intent) from
    # "bare owner/repo" (ambiguous). Restricting to known hosts would refuse
    # legitimate self-hosted Git servers; the real protection is the
    # fail-closed refusal of the bare form.
    if is_supported_git_host(explicit_host):
        return None
    return locator_field, bare


def _default_host_is(host: str) -> bool:
    """True when ``GITHUB_HOST`` makes bare ``owner/repo`` resolve to *host*, so it
    never falls back to public ``github.com`` (#3945).

    Uses :func:`default_host`, which every install path sees; a manifest
    ``default_host:`` scope is not active during marketplace resolution.
    """
    return default_host().strip().lower() == host.strip().lower()


def _bare_locator_means_marketplace_host(
    plugin: MarketplacePlugin, source: MarketplaceSource
) -> bool:
    """True when a bare dict locator on a ``*.ghe.com`` marketplace names that host.

    Either it names the catalog repository itself (#1285; ``repo:`` and its
    ``repository:`` / ``url:`` synonyms, #3945), or ``GITHUB_HOST`` is the
    marketplace host (#3945). The resolver then host-qualifies the
    canonical so later parsing cannot route it anywhere else.
    """
    if not isinstance(plugin.source, dict) or _bare_dict_locator(plugin.source) is None:
        return False
    host = source.host.strip().lower()
    if not is_github_hostname(host) or host == "github.com":
        return False
    return _is_in_marketplace_source(plugin, source) or _default_host_is(host)


def _compute_cross_repo_misconfig_risk(
    plugin: MarketplacePlugin,
    source: MarketplaceSource,
    canonical: str,
) -> CrossRepoMisconfigRisk | None:
    """Identify the #1305 misconfiguration: a cross-repo dict source with a
    bare ``owner/repo`` locator on an enterprise GitHub-family marketplace.

    Returns a :class:`CrossRepoMisconfigRisk` when **all** of:

    - ``plugin.source`` is a dict of any resolvable type (``github``,
      ``git-subdir``, ``gitlab``, ``url``; #3937). A bare locator carries no
      host, so every one of them falls back to public ``github.com``.
    - the source is **not** an in-marketplace reference (PR #1292 already
      backfills the host for those; ``repo:``, ``repository:`` and ``url:``
      all count, #3945)
    - ``_needs_canonical_host_prefix`` agrees the canonical is bare and the
      host is GitHub-family enterprise (``*.ghe.com``; idempotent against
      already host-qualified, URL, and SSH forms)
    - the locator (``repo`` and its per-type fallbacks) is a non-empty,
      non-host-qualified ``owner/repo`` shorthand
    - ``GITHUB_HOST`` is not the marketplace host (#3945)

    A structured reference built from a bare locator (``type: url``, packed
    ``git-subdir``) still defaults to ``github.com``, so it does not exempt the
    source. Otherwise returns ``None``. Pure -- no logging, no side effects.
    """
    if not isinstance(plugin.source, dict):
        return None
    if _is_in_marketplace_source(plugin, source):
        return None
    if not _needs_canonical_host_prefix(canonical, source.host):
        return None
    bare_locator = _bare_dict_locator(plugin.source)
    if bare_locator is None:
        return None
    if _default_host_is(source.host):
        return None
    locator_field, bare = bare_locator
    return CrossRepoMisconfigRisk(
        marketplace_host=source.host,
        bare_repo_field=bare,
        suggested_qualified_repo=f"{source.host}/{bare}",
        locator_field=locator_field,
    )


def _marketplace_https_git_url(source: MarketplaceSource) -> str:
    """HTTPS clone URL for the registered marketplace project.

    Prefers ``source.url`` (the canonical URL stored in ``marketplaces.json``) when
    present, falling back to synthesising from legacy owner/repo/host fields. The
    canonical URL preserves quirky shapes like Azure DevOps' ``_git`` segment and
    self-managed GitLab nested groups that owner/repo round-tripping cannot
    reconstruct correctly.
    """
    url = (source.url or "").strip()
    if url and url.startswith(("https://", "http://", "git://", "ssh://")):
        return url if url.endswith(".git") else f"{url}.git"
    # SCP-like SSH (git@host:org/repo.git) -- pass through verbatim
    if url and "@" in url and ":" in url and not url.startswith("file://"):
        return url
    # Legacy synth from owner/repo/host
    segments = [p for p in f"{source.owner}/{source.repo}".split("/") if p]
    encoded = "/".join(quote(seg, safe="") for seg in segments)
    return f"https://{source.host}/{encoded}.git"


def _extract_in_repo_path_and_ref(
    plugin: MarketplacePlugin, plugin_root: str = ""
) -> tuple[str | None, str | None]:
    """Return ``(in_repo_path, ref)`` for GitLab explicit git+path resolution.

    ``in_repo_path`` is ``None`` when the plugin is the repository root (no
    subdirectory package). ``ref`` is only set for dict sources that declare it.
    """
    src = plugin.source
    if src is None:
        return None, None

    if isinstance(src, str):
        rel = src.strip("/")
        if rel.startswith("./"):
            rel = rel[2:]
        rel = rel.strip("/")

        if plugin_root and rel and rel != "." and "/" not in rel:
            root = plugin_root.strip("/")
            if root.startswith("./"):
                root = root[2:]
            root = root.strip("/")
            if root:
                rel = f"{root}/{rel}"

        if not rel or rel == ".":
            return None, None
        validate_path_segments(rel, context="relative source path")
        return rel, None

    if not isinstance(src, dict):
        return None, None

    source_type = _coerce_dict_plugin_type(src)
    ref_val = _source_pin(src)
    ref: str | None = ref_val.strip() if isinstance(ref_val, str) and ref_val.strip() else None

    if source_type in ("github", "git-subdir", "gitlab"):
        path = _source_subdirectory(src, source_type, plugin.name)
        return (path or None), ref

    return None, None


def _gitlab_in_marketplace_dependency_reference(
    source: MarketplaceSource,
    in_repo_path: str,
    ref: str | None,
) -> DependencyReference:
    """Build ``DependencyReference`` equivalent to object-form ``git`` + ``path`` (spec)."""
    entry: dict = {"git": _marketplace_https_git_url(source)}
    if in_repo_path:
        entry["path"] = in_repo_path
    if ref:
        entry["ref"] = ref
    return DependencyReference.parse_from_dict(entry)


def parse_marketplace_ref(
    specifier: str,
) -> tuple[str, str, str | None] | None:
    """Parse a ``NAME@MARKETPLACE[#ref]`` specifier.

    The optional ``#ref`` suffix carries a raw git ref (tag, branch, or
    SHA). Semver range characters (``^``, ``~``, ``>=``, ``<``, ``!=``)
    are rejected with a ``ValueError`` because marketplace refs are raw
    git refs, not version constraints.

    Returns:
        ``(plugin_name, marketplace_name, ref_or_none)`` if the
        specifier matches, or ``None`` if it does not look like a
        marketplace ref.

    Raises:
        ValueError: If the ``#`` suffix contains semver range characters.
    """
    s = specifier.strip()
    # Quick rejection: slashes and colons *before* the fragment belong to
    # other formats.  Split on ``#`` first so that refs with slashes
    # (e.g. ``feature/branch``) don't cause a false rejection.
    head = s.split("#", 1)[0]
    if "/" in head or ":" in head:
        return None
    match = _MARKETPLACE_RE.match(s)
    if match:
        ref = match.group(3)
        if ref and _SEMVER_RANGE_CHARS.search(ref):
            raise ValueError(
                "Semver ranges are not supported in marketplace refs. "
                "Use a raw git tag, branch, or SHA instead "
                "(e.g. 'plugin@mkt#v2.0.0'). "
                "See: https://microsoft.github.io/apm/consumer/installing-from-marketplaces/"
            )
        return (match.group(1), match.group(2), ref)
    return None


def _source_pin(source: dict) -> str:
    """Return the pin of a source: ``sha`` wins over ``ref``, as in Claude Code.

    A declared ``sha`` must be a full 40-character commit SHA. Anything else
    raises ``ValueError`` here, before install writes the manifest, lockfile
    or any deployed file.
    """
    sha = source.get("sha")
    if sha is None or sha == "":
        return source.get("ref", "")
    if not isinstance(sha, str) or not is_full_commit_sha(sha.strip()):
        raise ValueError(
            f"Invalid marketplace source sha {sha!r}: expected a full 40-character commit SHA."
        )
    return sha.strip()


def _resolve_github_source(source: dict, plugin_name: str | None = None) -> str:
    """Resolve a ``github`` source type to ``owner/repo[/path][#ref]``.

    Accepts ``path`` field (Copilot CLI format) as a virtual subdirectory.
    """
    repo = source.get("repo", "") or source.get("repository", "")
    ref = _source_pin(source)
    if not repo or "/" not in repo:
        raise ValueError(
            f"Invalid github source: 'repo' (or 'repository') field must be 'owner/repo', got '{repo}'"
        )
    path = _source_subdirectory(source, "github", plugin_name)
    base = f"{repo}/{path}" if path else repo
    if ref:
        return f"{base}#{ref}"
    return base


def _resolve_url_source(source: dict, plugin_name: str | None = None) -> str:
    """Resolve a ``url`` source type.

    Delegates to ``DependencyReference.parse()`` to extract the
    ``owner/repo`` coordinate from any valid Git URL (GitHub, GHES, GitLab,
    Bitbucket, ADO, SSH). This legacy string projection does not preserve
    the URL host. ``resolve_marketplace_plugin`` routes producer-emitted URL
    objects through ``DependencyReference`` before reaching this projection.
    """
    url = source.get("url", "")
    if not url:
        raise ValueError("URL source requires a non-empty 'url' field")
    try:
        dep = DependencyReference.parse(url)
    except ValueError as exc:
        raise ValueError(f"Cannot resolve URL source '{url}': {exc}") from exc
    if dep.is_local:
        raise ValueError(f"URL source '{url}' resolves to a local path, not a Git coordinate.")
    pin = _source_pin({"sha": source.get("sha"), "ref": dep.reference or ""})
    path = _source_subdirectory(source, "url", plugin_name)
    base = f"{dep.repo_url}/{path}" if path else dep.repo_url
    if pin:
        return f"{base}#{pin}"
    return base


def _source_subdirectory(source: dict, source_type: str, plugin_name: str | None = None) -> str:
    """Return the validated repository subdirectory a remote source names, or "".

    The one validator for every remote source type and route, packed and
    legacy (#5635). ``url`` sources carry the subdirectory in ``path``, as
    ``apm pack`` emits for the Copilot marketplace (#5582); the other types
    read ``subdir`` first, then ``path``. An absent, null, empty or blank
    (whitespace-only) value is absent and names the repository root, as in
    v0.39.2; :func:`_warn_blank_source_fields` names a blank field once. Any
    value that is not a string (``0``, ``false``, ``[]``, ``{}``), a control
    character, or a dot or traversal segment (also percent-encoded) is refused,
    so a malformed entry never
    installs the repository root. Empty segments collapse (``a//b`` is
    ``a/b``), so one subdirectory has exactly one lock key and a path that
    installed before still installs.

    Raises:
        ValueError: The value is refused; the message names the plugin.
    """
    if source_type not in {"github", "git-subdir", "gitlab", "url"}:
        return ""
    keys = ("path",) if source_type == "url" else ("subdir", "path")
    owner = f"Plugin '{plugin_name}' has an invalid" if plugin_name else "Invalid"
    for key in keys:
        raw = source.get(key)
        if raw is None or raw == "":
            continue
        if not isinstance(raw, str):
            raise ValueError(
                f"{owner} {source_type} source: '{key}' must be a non-empty string, "
                f"got {type(raw).__name__} {raw!r}"
            )
        if not raw.strip():
            continue  # blank is absent, as in v0.39.2 (#5635 ruling); warned once
        if any(ord(char) < 0x20 or ord(char) == 0x7F for char in raw):
            raise ValueError(f"{owner} {source_type} source path {raw!r}: control character")
        path = "/".join(part for part in raw.replace("\\", "/").strip().split("/") if part)
        if not path or (path == "." and source_type == "url"):
            # Only separators is the root. A url source's "." stays the root as in
            # v0.39.2 (which ignored url paths); the legacy routes refused "." then
            # and the validator still does (#5676 review).
            return ""
        try:
            validate_path_segments(path, context=f"{source_type} source path", reject_empty=True)
        except PathTraversalError as exc:
            detail = str(exc).removeprefix("Invalid ")
            raise ValueError(f"{owner} {detail}") from exc
        return path
    return ""


def _warn_blank_source_fields(plugin: MarketplacePlugin, emit: Callable[[str], None]) -> None:
    """Name a blank ``path``/``subdir`` that is ignored (#5635 ruling).

    v0.39.2 installed the repository root for a blank or whitespace-only value;
    it still does, and the field is named so the author can remove or fill it.
    The console prints one line per message (install's resolve phase skips a
    warning this command already printed).
    """
    source = plugin.source
    if not isinstance(source, dict):
        return
    source_type = _coerce_dict_plugin_type(source)
    keys = ("path",) if source_type == "url" else ("subdir", "path")
    blank = [k for k in keys if isinstance(source.get(k), str) and not source[k].strip()]
    if source_type not in {"github", "git-subdir", "gitlab", "url"} or not blank:
        return
    fields = " and ".join(f"'{key}'" for key in blank)
    try:
        selected = _source_subdirectory(source, source_type, plugin.name)
    except ValueError:
        return  # the refusal names the plugin instead
    destination = (
        f"subdirectory '{selected}' is installed"
        if selected
        else "the repository root is installed"
    )
    emit(
        f"Plugin '{plugin.name}' has a blank {source_type} source {fields}; it is "
        f"ignored and {destination}. Remove it, or set the plugin's subdirectory."
    )


def _resolve_git_subdir_source(
    source: dict, plugin_name: str | None = None, source_type: str = "git-subdir"
) -> str:
    """Resolve a ``git-subdir`` source type to ``owner/repo[/subdir][#ref]``."""
    repo = source.get("repo", "") or source.get("url", "")
    # Reject full URLs -- the url fallback accepts owner/repo strings only
    if "://" in repo:
        raise ValueError(
            f"Invalid git-subdir source: expected 'owner/repo' but got a URL '{repo}'. "
            f"Use source type 'url' for full URL references."
        )
    ref = _source_pin(source)
    if not repo or "/" not in repo:
        raise ValueError(
            f"Invalid git-subdir source: 'repo' (or 'url') must be 'owner/repo', got '{repo}'"
        )
    subdir = _source_subdirectory(source, source_type, plugin_name)
    base = f"{repo}/{subdir}" if subdir else repo
    if ref:
        return f"{base}#{ref}"
    return base


def _dependency_reference_from_packed_source(
    plugin: MarketplacePlugin,
    *,
    bare_host: str | None = None,
) -> DependencyReference | None:
    """Parse packed or explicitly qualified sources before catalog-local routing.

    *bare_host* host-qualifies a bare ``url:`` locator before parsing, so a
    locator known to name that host keeps its ref and path (#3945).
    """
    source = plugin.source
    if not isinstance(source, dict):
        return None

    source_type = _coerce_dict_plugin_type(source)
    if source_type == "url" or (source_type == "git-subdir" and not source.get("repo")):
        # Pack emits git-subdir repository identity in ``url``. Hand-authored
        # ``repo`` forms retain the existing marketplace-relative routing.
        remote = source.get("url")
        if bare_host and isinstance(remote, str) and remote.strip():
            remote = f"{bare_host}/{remote.strip().lstrip('/')}"
    elif source_type in {"github", "git-subdir", "gitlab"}:
        remote = source.get("repo") or source.get("repository")
        if not isinstance(remote, str) or not (
            "://" in remote or remote.startswith("git@") or _locator_is_host_qualified(remote)
        ):
            return None
        if source_type != "github" and "://" in remote:
            # Hand-authored repo URLs remain subject to the existing syntax error.
            return None
    else:
        return None
    if not isinstance(remote, str) or not remote.strip():
        return None

    entry: dict[str, object] = {"git": remote.strip()}
    path = _source_subdirectory(source, source_type, plugin.name)
    if path:
        entry["path"] = path
    declared_ref = _source_pin(source)
    if declared_ref:
        entry["ref"] = declared_ref
    dependency = DependencyReference.parse_from_dict(entry)
    if dependency.is_local:
        raise ValueError(
            f"{source_type} source '{remote}' resolves to a local path, not a Git coordinate."
        )
    return dependency


def _resolve_relative_source(
    source: str,
    marketplace_owner: str,
    marketplace_repo: str,
    plugin_root: str = "",
) -> str:
    """Resolve a relative path source to ``owner/repo[/subdir]``.

    Relative sources point to subdirectories within the marketplace repo itself.
    When *plugin_root* is set (from ``metadata.pluginRoot`` in the manifest),
    bare names (no ``/``) are resolved under that directory.
    """
    rel = _normalise_relative_plugin_source(source, plugin_root=plugin_root)
    if rel and rel != ".":
        return f"{marketplace_owner}/{marketplace_repo}/{rel}"
    return f"{marketplace_owner}/{marketplace_repo}"


def _normalise_relative_plugin_source(source: str, plugin_root: str = "") -> str:
    """Normalise + validate a relative plugin source; return the normalised rel path.

    Returns "" or "." when the plugin is the marketplace root.
    Raises ``ValueError`` for paths that would escape the marketplace root.
    """
    rel = source.strip("/")
    if rel.startswith("./"):
        rel = rel[2:]
    rel = rel.strip("/")

    if plugin_root and rel and rel != "." and "/" not in rel:
        root = plugin_root.strip("/")
        if root.startswith("./"):
            root = root[2:]
        root = root.strip("/")
        if root:
            rel = f"{root}/{rel}"

    if rel and rel != ".":
        try:
            validate_path_segments(rel, context="relative source path")
        except PathTraversalError as exc:
            raise ValueError(str(exc)) from exc
    return rel


def resolve_local_plugin_path(
    source: str,
    marketplace: MarketplaceSource,
    plugin_root: str = "",
    *,
    relative_target: str = "",
) -> Path:
    """Resolve a local plugin path inside its marketplace containment boundary.

    ``relative_target`` lets a consumer resolve a file within the plugin
    through the same symlink-aware boundary instead of appending that file
    after the directory containment check.
    """
    rel = _normalise_relative_plugin_source(source, plugin_root=plugin_root)
    base = marketplace.local_path
    if not base:
        raise ValueError(
            f"Marketplace '{marketplace.name}' is kind=local but has no resolvable "
            f"filesystem path (url={marketplace.url!r}); cannot resolve relative "
            f"plugin source '{source}'."
        )
    marketplace_path = Path(base)
    marketplace_root = marketplace_path.parent if marketplace_path.is_file() else marketplace_path
    candidate = marketplace_root if rel in ("", ".") else marketplace_root / rel
    if relative_target:
        try:
            validate_path_segments(relative_target, context="local plugin target")
        except PathTraversalError as exc:
            raise ValueError(str(exc)) from exc
        candidate /= relative_target
    try:
        return ensure_path_within(candidate, marketplace_root)
    except PathTraversalError as exc:
        raise ValueError(str(exc)) from exc


def _resolve_local_relative_source(
    source: str,
    marketplace: MarketplaceSource,
    plugin_root: str = "",
) -> str:
    """Resolve a relative source to the canonical local dependency path."""
    return str(resolve_local_plugin_path(source, marketplace, plugin_root=plugin_root))


def resolve_plugin_source(
    plugin: MarketplacePlugin,
    marketplace_owner: str = "",
    marketplace_repo: str = "",
    plugin_root: str = "",
) -> str:
    """Resolve a plugin's source to a canonical ``owner/repo[#ref]`` string.

    Handles 4 source types: relative, github, url, git-subdir.
    NPM sources are rejected with a clear message.

    Args:
        plugin: The marketplace plugin to resolve.
        marketplace_owner: Owner of the marketplace repo (for relative sources).
        marketplace_repo: Repo name of the marketplace (for relative sources).
        plugin_root: Base path for bare-name sources (from metadata.pluginRoot).

    Returns:
        Canonical ``owner/repo[#ref]`` string.

    Raises:
        ValueError: If the source type is unsupported or the source is invalid.
    """
    source = plugin.source
    if source is None:
        raise ValueError(f"Plugin '{plugin.name}' has no source defined")

    # String source = relative path
    if isinstance(source, str):
        return _resolve_relative_source(
            source, marketplace_owner, marketplace_repo, plugin_root=plugin_root
        )

    if not isinstance(source, dict):
        raise ValueError(
            f"Plugin '{plugin.name}' has unrecognized source format: {type(source).__name__}"
        )

    source_type = _coerce_dict_plugin_type(source)
    if not source_type:
        raise ValueError(
            f"Plugin '{plugin.name}' has dict source with no 'type' and no inferrable 'repo' field"
        )

    if source_type == "github":
        return _resolve_github_source(source, plugin.name)
    elif source_type == "url":
        return _resolve_url_source(source, plugin.name)
    elif source_type == "git-subdir":
        return _resolve_git_subdir_source(source, plugin.name)
    elif source_type == "gitlab":
        # GitLab-native marketplace entries mirror git-subdir (repo + path/subdir).
        return _resolve_git_subdir_source(source, plugin.name, "gitlab")
    elif source_type == "npm":
        raise ValueError(
            f"Plugin '{plugin.name}' uses npm source type which is not supported by APM. "
            f"APM requires Git-based sources. "
            f"Consider asking the marketplace maintainer to add a 'github' source."
        )
    else:
        raise ValueError(f"Plugin '{plugin.name}' has unsupported source type: '{source_type}'")


def _select_marketplace_plugin_ref(
    source: MarketplaceSource,
    plugin_ref: str | None,
) -> str | None:
    """Return the ref for an in-marketplace plugin, falling back to the registry ref.

    Shared registered-ref fallback (#1811, #1917). Invariants this helper must
    preserve:

    - A ref the plugin source already declares wins over the registered
      marketplace ref.
    - A registered ``main`` or ``HEAD`` ref stays implicit (returns ``None``):
      the repository's real default branch is unknown here, so it is never
      written into a canonical or ``DependencyReference``.

    Callers keep source eligibility, dict non-overwrite and rendering guards,
    and the later install-time ``version_spec`` raw-ref/semver override.
    """
    if plugin_ref:
        return plugin_ref
    if source.ref and source.ref not in _IMPLICIT_MARKETPLACE_REFS:
        return source.ref
    return None


def _extract_auth(
    auth_resolver: object | None,
    host: str,
    org: str | None = None,
    port: int | None = None,
    remote_url: str | None = None,
) -> tuple[str | None, str, dict[str, str] | None]:
    """Extract token, scheme, and hardened Git env for one host."""
    if auth_resolver is None:
        return None, "basic", None
    try:
        kwargs = {"org": org, "port": port}
        if remote_url is not None:
            kwargs["remote_url"] = remote_url
        ctx = auth_resolver.resolve(host, **kwargs)  # type: ignore[union-attr]
        if ctx is None:
            return None, "basic", None
        if remote_url is not None:
            from ..core.host_providers import git_transport_policy

            policy = git_transport_policy(ctx.host_info.kind, remote_url)
            token = ctx.token if policy.use_resolved_credentials else None
            return (
                token,
                ctx.auth_scheme if token else "basic",
                auth_resolver.git_env_for_remote(ctx, remote_url),  # type: ignore[union-attr]
            )
        if not ctx.token and ctx.host_info.kind != "ado":
            return None, "basic", None
        return (
            ctx.token,
            ctx.auth_scheme,
            auth_resolver.hardened_git_env_for_context(ctx),  # type: ignore[union-attr]
        )
    except Exception as exc:
        logger.debug("Could not extract auth for host '%s': %s", host, type(exc).__name__)
        return None, "basic", None


def _locator_is_host_qualified(locator: str) -> bool:
    """True when the first path segment looks like a hostname (dot or localhost)."""
    first_segment = locator.split("/", 1)[0]
    return "." in first_segment or first_segment.lower() == "localhost"


def _package_version_remote(
    plugin: MarketplacePlugin,
    source: MarketplaceSource,
    dep_ref: DependencyReference | None,
    canonical: str,
    plugin_root: str,
) -> DependencyReference:
    """Return the git remote that hosts package version tags.

    Packed and cross-repo sources publish tags on the package repository,
    not the marketplace catalog. In-marketplace packages keep the catalog
    ``owner/repo``.

    The parsed reference owns all coordinates, including an absent custom port.
    """
    if dep_ref is not None:
        return dep_ref

    if _is_in_marketplace_source(plugin, source):
        in_repo_path, ref = _extract_in_repo_path_and_ref(plugin, plugin_root=plugin_root)
        return _gitlab_in_marketplace_dependency_reference(source, in_repo_path or "", ref)
    return DependencyReference.parse(canonical)


def _package_remote_access(
    lookup: DependencyReference, auth_resolver: object | None
) -> dict[str, object]:
    """Return the ``git ls-remote`` transport and credentials for a package remote."""
    transport_scheme = initial_transport_scheme(lookup)
    if transport_scheme == "ssh":
        remote_url = (
            build_ado_ssh_url(lookup.ado_organization, lookup.ado_project, lookup.ado_repo)
            if lookup.is_azure_devops()
            else build_ssh_url(
                lookup.host,
                lookup.repo_url,
                port=lookup.port,
                user=lookup.ssh_user or "git",
            )
        )
    else:
        remote_url = lookup.to_clone_url()
    token, auth_scheme, git_env = _extract_auth(
        auth_resolver,
        lookup.host,
        org=dependency_repository_owner(lookup),
        port=lookup.port,
        remote_url=remote_url,
    )
    access: dict[str, object] = {
        "host": lookup.host,
        "token": token,
        "auth_scheme": auth_scheme,
        "auth_resolver": auth_resolver,
        "transport_scheme": transport_scheme,
        "ssh_user": lookup.ssh_user or "git",
        "remote_url": remote_url,
    }
    if git_env is not None:
        access["git_env"] = git_env
    if lookup.port is not None:
        access["port"] = lookup.port
    return access


def _may_list(lookup: DependencyReference) -> bool:
    """Whether a package remote may be listed: not under PROXY_REGISTRY_ONLY, not policy-denied."""
    from ..deps.egress_route import EgressSurface, is_refused
    from ..policy.install_preflight import identity_policy_refuses

    return not is_refused(EgressSurface.SOURCE_ENUMERATION) and not identity_policy_refuses(lookup)


def _ref_commit_lookup(
    package_remote: Callable[[], DependencyReference], auth_resolver: object | None
) -> Callable[[str], str | None]:
    """Return a function naming the commit a pinned ref selects on the package remote now.

    A full commit SHA names itself. A tag name resolves through one lazy
    ``git ls-remote`` of the package remote, an annotated tag peeled to its
    commit. Any other ref (a branch, or a name that is both a branch and a
    tag) names no fixed commit and returns ``None``; a listing failure
    propagates so the pin owner fails closed.
    """
    from .version_resolver import list_package_refs

    listed: dict[str, str] = {}

    def commit_of(ref: str) -> str | None:
        if is_full_commit_sha(ref):
            return ref.lower()
        if not listed:
            lookup = package_remote()
            if not _may_list(lookup):
                return None  # PROXY_REGISTRY_ONLY or a policy-denied source: the pin refuses
            for remote_ref in list_package_refs(
                lookup.repo_url, **_package_remote_access(lookup, auth_resolver)
            ):
                listed[remote_ref.name] = remote_ref.sha.lower()
        if ref.startswith("refs/"):
            return listed.get(ref) if ref.startswith("refs/tags/") else None
        if f"refs/heads/{ref}" in listed:
            return None
        return listed.get(f"refs/tags/{ref}")

    return commit_of


def resolve_marketplace_plugin(
    plugin_name: str,
    marketplace_name: str,
    *,
    version_spec: str | None = None,
    auth_resolver: object | None = None,
    warning_handler: Callable[[str], None] | None = None,
    enforce_ref_pins: bool = True,
    accept_ref_change: bool = False,
    cached_only: bool = False,
) -> MarketplacePluginResolution:
    """Resolve a marketplace plugin reference to a canonical string and plugin row.

    For non-GitHub, non-ADO marketplace hosts and in-marketplace subdirectory plugins,
    also returns :attr:`MarketplacePluginResolution.dependency_reference` so callers
    clone the marketplace project only and use ``virtual_path`` for the plugin directory.

    When *version_spec* is given it is treated as a raw git ref override
    that replaces the plugin's ``source.ref``.  When ``None`` the ref
    from the marketplace entry is used as-is.

    Args:
        plugin_name: Plugin name within the marketplace.
        marketplace_name: Registered marketplace name.
        version_spec: Optional raw git ref override (e.g. ``"v2.0.0"``
            or ``"main"``).  ``None`` uses the marketplace entry's
            ``source.ref``.
        auth_resolver: Optional ``AuthResolver`` instance.
        warning_handler: Optional callback for security warnings.  When
            provided, warnings (immutability violations, shadow detections)
            are forwarded here instead of being emitted through Python
            stdlib logging.  Callers typically pass
            ``CommandLogger.warning`` so warnings render through the CLI
            output system.
        enforce_ref_pins: When ``True`` (installs), a ref that contradicts the
            recorded version pin raises ``RefPinMismatchError`` and a new ref is
            staged for the install transaction. Read-only callers pass ``False``.
        accept_ref_change: When ``True`` (an explicit ``apm update`` of this
            plugin), a changed ref is staged in place of the recorded pin.
        cached_only: Read the catalog without any network request
            (:func:`~apm_cli.marketplace.client.cached_catalog`).

    Returns:
        :class:`MarketplacePluginResolution` (iterates as ``(canonical, plugin)``).

    Raises:
        MarketplaceNotFoundError: If the marketplace is not registered.
        PluginNotFoundError: If the plugin is not in the marketplace.
        MarketplaceFetchError: If the marketplace cannot be fetched.
        ValueError: If the plugin source cannot be resolved.
        RefPinMismatchError: If the resolved ref contradicts the recorded pin.
    """

    def _emit_warning(msg: str) -> None:
        """Route warning through handler when available, else stdlib."""
        if warning_handler is not None:
            warning_handler(msg)
        else:
            logger.warning("%s", msg)

    source = get_marketplace_by_name(marketplace_name)
    manifest = (
        cached_catalog(source)
        if cached_only
        else fetch_or_cache(source, auth_resolver=auth_resolver)
    )
    if warning_handler is not None:
        # Only a caller that renders warnings claims the once-per-invocation
        # report; silent provenance re-checks leave it to the resolution pass.
        for skipped in claim_unsupported_plugin_warnings(source, manifest):
            warning_handler(skipped)
    # Lock evidence names the catalog, never the machine-local alias (#3912).
    source_url = marketplace_origin(source)
    source_digest = manifest.source_digest if source_url else ""

    plugin = manifest.find_plugin(plugin_name)
    if plugin is None:
        raise PluginNotFoundError(plugin_name, marketplace_name)

    if plugin.registry:
        selector = version_spec or plugin.version
        if not selector:
            raise ValueError(f"Registry-routed plugin {plugin.name!r} has no version selector")
        source_data = plugin.source if isinstance(plugin.source, dict) else {}
        package_id = source_data.get("repo") or source_data.get("repository")
        if not isinstance(package_id, str) or package_id.count("/") != 1:
            raise ValueError(
                f"Registry-routed plugin {plugin.name!r} must declare an "
                "owner/repo repository identity"
            )
        dep_ref = DependencyReference(
            repo_url=package_id,
            reference=selector,
            source="registry",
            registry_name=plugin.registry,
        )
        return MarketplacePluginResolution(
            canonical=dep_ref.to_canonical(),
            plugin=plugin,
            dependency_reference=dep_ref,
            cross_repo_misconfig_risk=None,
            source_url=source_url,
            source_digest=source_digest,
        )

    source_kind = source.kind

    # ---- Local marketplace fast-path ----
    # Relative plugin sources resolve to a local-path canonical (consumed by
    # LocalDependencySource); dict sources (github/url/git-subdir/gitlab) keep
    # their normal resolution because they reference external repos regardless
    # of where the marketplace lives.
    if source_kind == "local" and isinstance(plugin.source, str):
        canonical = _resolve_local_relative_source(
            plugin.source, source, plugin_root=manifest.plugin_root
        )
        return MarketplacePluginResolution(
            canonical=canonical,
            plugin=plugin,
            dependency_reference=None,
            cross_repo_misconfig_risk=None,
            source_url=source_url,
            source_digest=source_digest,
        )

    # A bare locator that names the marketplace host is parsed with that host,
    # not the ``github.com`` default (#3945).
    names_marketplace_host = _bare_locator_means_marketplace_host(plugin, source)
    dep_ref: DependencyReference | None = _dependency_reference_from_packed_source(
        plugin, bare_host=source.host if names_marketplace_host else None
    )
    if dep_ref is not None:
        canonical = dep_ref.to_canonical()
    else:
        canonical = resolve_plugin_source(
            plugin,
            marketplace_owner=source.owner,
            marketplace_repo=source.repo,
            plugin_root=manifest.plugin_root,
        )
    if warning_handler is not None:  # a read-only lookup stays silent
        _warn_blank_source_fields(plugin, warning_handler)

    if dep_ref is None and _is_in_marketplace_source(plugin, source):
        in_repo_path, path_ref = _extract_in_repo_path_and_ref(
            plugin, plugin_root=manifest.plugin_root
        )
        needs_explicit_path = _source_needs_explicit_git_path(source)
        if in_repo_path and not needs_explicit_path:
            try:
                DependencyReference.parse(canonical)
            except InvalidVirtualPackageExtensionError:
                # The catalog already identifies the repository and path. A
                # dotted bundle directory need not fit shorthand's file-name
                # heuristic; the normal downloader still validates its content.
                needs_explicit_path = True
        if in_repo_path and needs_explicit_path:
            effective_ref = _select_marketplace_plugin_ref(source, path_ref)
            dep_ref = _gitlab_in_marketplace_dependency_reference(
                source, in_repo_path, effective_ref
            )
            canonical = dep_ref.to_canonical()

    # ---- Backfill host on canonical for GitHub-family enterprise hosts ----
    # ``*.ghe.com`` marketplaces keep virtual shorthand (no structured ``dep_ref``)
    # because there is no nested-group ambiguity to disambiguate, but the bare
    # canonical drops the host that ``DependencyReference.parse`` needs to route auth
    # at the enterprise host instead of falling back to ``github.com``. Backfill the
    # host so the canonical self-routes, scoped to sources where the host is
    # unambiguously the registered marketplace host: in-marketplace sources
    # (#1285) and bare locators when GITHUB_HOST is the marketplace host (#3945).
    if (
        dep_ref is None
        and (_is_in_marketplace_source(plugin, source) or names_marketplace_host)
        and _needs_canonical_host_prefix(canonical, source.host)
    ):
        canonical = f"{source.host}/{canonical}"
        logger.debug(
            "Backfilled marketplace host '%s' onto canonical for %s@%s (auth routing #1285)",
            source.host,
            plugin_name,
            marketplace_name,
        )
        if not _is_in_marketplace_source(plugin, source):
            logger.debug(
                "%s@%s: bare cross-repo locator resolved to '%s' because GITHUB_HOST is"
                " the marketplace host (#3945); host-qualify it as github.com/... for"
                " public GitHub",
                plugin_name,
                marketplace_name,
                source.host,
            )

    # ---- Cross-repo misconfig sentinel (#1305) ----
    # PR #1292's host backfill only covers in-marketplace sources. A cross-repo
    # dict source of any type with a bare ``repo`` on an enterprise
    # marketplace cannot be safely backfilled here -- the bare syntax also
    # legitimately means "a github.com open-source dep from this enterprise
    # marketplace" -- so the canonical stays bare and downstream auth routes at
    # github.com. Attach a sentinel; admit_marketplace_resolution refuses it on
    # every install path (#1326, #3913).
    cross_repo_misconfig_risk = _compute_cross_repo_misconfig_risk(plugin, source, canonical)

    # ---- Propagate marketplace registered ref (#1811) ----
    # Relative string sources on GitHub-family marketplaces have no structured
    # dep_ref, so the selected registered ref is appended to the canonical.
    if (
        dep_ref is None
        and not version_spec
        and isinstance(plugin.source, str)
        and "#" not in canonical
    ):
        canonical_ref = _select_marketplace_plugin_ref(source, None)
        if canonical_ref:
            canonical = f"{canonical}#{canonical_ref}"

    # ---- Version spec override ----
    # When version_spec is provided it either triggers semver-aware tag
    # resolution (for range expressions like ~2.1.0) or a raw ref override
    # (for plain tags/branches/SHAs like v2.0.0). Tags live on the package
    # repository; when that differs from the marketplace catalog, query the
    # package remote instead of ``source.owner/source.repo``.
    resolved_constraint: str | None = None
    resolved_tag_name: str | None = None
    resolved_version: str | None = None
    resolved_at: str | None = None
    # A risky resolution is refused by admit_marketplace_resolution; skip the
    # tag lookup so no request reaches the ambiguous package remote (#1326).
    if version_spec and cross_repo_misconfig_risk is None:
        from .version_resolver import is_version_constraint

        base = canonical.split("#", 1)[0]
        resolved_override = version_spec
        if is_version_constraint(version_spec):
            from ..deps.git_semver_resolver import utc_now_iso
            from .version_resolver import DEFAULT_TAG_PATTERN, resolve_version_constraint

            lookup = _package_version_remote(
                plugin, source, dep_ref, canonical, manifest.plugin_root
            )
            dep_ref = lookup
            effective_tag_pattern = plugin.tag_pattern
            if effective_tag_pattern is None:
                logger.debug(
                    "Plugin '%s' in marketplace '%s' has no tag_pattern; using legacy default '%s'",
                    plugin_name,
                    marketplace_name,
                    DEFAULT_TAG_PATTERN,
                )
                effective_tag_pattern = DEFAULT_TAG_PATTERN
            version_auth = {
                **_package_remote_access(lookup, auth_resolver),
                "tag_pattern": effective_tag_pattern,
            }
            tag_name, _sha = resolve_version_constraint(
                plugin_name,
                lookup.repo_url,
                version_spec,
                **version_auth,
            )
            resolved_override = tag_name
            resolved_constraint = version_spec
            resolved_tag_name = tag_name
            resolved_at = utc_now_iso()
            from .tag_pattern import build_tag_regex

            tag_match = build_tag_regex(
                effective_tag_pattern.replace("{name}", plugin_name)
            ).fullmatch(tag_name)
            if tag_match is not None:
                resolved_version = tag_match.group("version")
            logger.debug(
                "Version constraint '%s' for %s@%s resolved with pattern '%s' to tag '%s'",
                version_spec,
                plugin_name,
                marketplace_name,
                effective_tag_pattern,
                tag_name,
            )
        else:
            from .version_resolver import is_short_bare_number, require_literal_ref

            # The one listing of this remote on the raw-ref path: a raw ref skips the
            # pin lookup (_ref_commit_lookup), and it keeps that lookup's egress guards.
            literal = (
                _package_version_remote(plugin, source, dep_ref, canonical, manifest.plugin_root)
                if is_short_bare_number(version_spec)
                else None
            )
            if literal is not None and _may_list(literal):
                require_literal_ref(
                    plugin_name,
                    literal.repo_url,
                    version_spec,
                    **_package_remote_access(literal, auth_resolver),
                )
            logger.debug(
                "Using raw git ref '%s' for %s@%s",
                version_spec,
                plugin_name,
                marketplace_name,
            )
        if dep_ref is not None:
            dep_ref.reference = resolved_override
            canonical = dep_ref.to_canonical()
        else:
            canonical = f"{base}#{resolved_override}"

    # ---- Ref immutability check (trust on first use) ----
    # A recorded pin that disagrees with the resolved ref is a refusal; a new
    # or matching ref is staged and written only when the install commits.
    # Pins key on the version a range resolved to, else the plugin's declared
    # version, so a release never collides with an earlier pin. A raw ref
    # override is the consumer's own choice and neither checks nor moves the
    # publisher's pin. An explicit ``apm update`` of the plugin accepts a
    # changed ref and records it on commit.
    current_ref = canonical.split("#", 1)[1] if "#" in canonical else None
    raw_ref_override = bool(version_spec) and resolved_constraint is None
    if current_ref and enforce_ref_pins and not raw_ref_override:
        from .source_identity import catalog_pin_identity
        from .version_pins import enforce_ref_pin

        replaced_ref = enforce_ref_pin(
            marketplace_name,
            plugin_name,
            current_ref,
            version=resolved_version or plugin.version or "",
            accept_change=accept_ref_change,
            catalog=catalog_pin_identity(source),
            # A risky source is refused at admission; never contact its remote (#1326).
            commit_of=None
            if cross_repo_misconfig_risk is not None
            else _ref_commit_lookup(
                lambda: _package_version_remote(
                    plugin, source, dep_ref, canonical, manifest.plugin_root
                ),
                auth_resolver,
            ),
        )
        if replaced_ref is not None:
            accepted_by = "this update" if accept_ref_change else "--accept-ref-change"
            _emit_warning(
                f"Plugin {plugin_name}@{marketplace_name} ref changed: was "
                f"'{replaced_ref}', now '{current_ref}'. Accepted by {accepted_by}."
            )

    logger.debug(
        "Resolved %s@%s -> %s",
        plugin_name,
        marketplace_name,
        canonical,
    )

    # -- Shadow detection (advisory) --
    # Warn when the same plugin name exists in other registered
    # marketplaces.  This helps users notice potential name-squatting
    # where an attacker publishes a same-named plugin in a secondary
    # marketplace.
    try:
        from .shadow_detector import detect_shadows

        skipped: list[str] = []
        shadows = detect_shadows(
            plugin_name, marketplace_name, auth_resolver=auth_resolver, skipped=skipped
        )
        for shadow in shadows:
            _emit_warning(
                f"Plugin '{plugin_name}' also found in marketplace '{shadow.marketplace_name}'. "
                "Verify you are installing from the intended source."
            )
        if skipped:
            _emit_warning(
                f"Did not check {', '.join(repr(name) for name in skipped)} for another "
                f"'{plugin_name}': not cached, and an explicit refresh fetches only the "
                "catalogs it needs."
            )
    except Exception:
        # Shadow detection must never break installation
        logger.debug("Shadow detection failed", exc_info=True)

    return MarketplacePluginResolution(
        canonical=canonical,
        plugin=plugin,
        dependency_reference=dep_ref,
        cross_repo_misconfig_risk=cross_repo_misconfig_risk,
        source_url=source_url,
        source_digest=source_digest,
        constraint=resolved_constraint,
        resolved_tag=resolved_tag_name,
        resolved_version=resolved_version,
        resolved_at=resolved_at,
    )
