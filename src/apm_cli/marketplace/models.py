"""Frozen dataclasses and JSON parser for marketplace manifests.

Supports both Copilot CLI and Claude Code marketplace.json formats.
All dataclasses are frozen for thread-safety.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qsl, quote, urlsplit

from apm_cli.cache.url_normalize import SCP_LIKE_RE as _SCP_LIKE_RE
from apm_cli.models.dependency.reference import DependencyReference
from apm_cli.utils.diagnostics import printable_ascii_text

logger = logging.getLogger(__name__)

# Registration ownership recorded in ``marketplaces.json`` (see
# ``MarketplaceSource.origin``).
ORIGIN_MANUAL = "manual"
ORIGIN_MANIFEST = "manifest"
# A root project ``apm.yml`` ``marketplaces:`` entry (#2903). Lives only in
# memory for one command; never persisted to ``marketplaces.json``.
ORIGIN_PROJECT = "project"
PERSISTED_ORIGINS = (ORIGIN_MANUAL, ORIGIN_MANIFEST)
MARKETPLACE_ORIGINS = (*PERSISTED_ORIGINS, ORIGIN_PROJECT)


# SCP-like git URL: e.g. git@host:org/repo.git -- reused canonical regex
# from apm_cli.cache.url_normalize so dependency and marketplace SCP parsing
# never drift.


def _looks_like_local_path(value: str) -> bool:
    """Heuristic for local filesystem paths and file:// URIs."""
    value = value.strip()
    if not value:
        return False
    if value.lower().startswith("file:"):
        return True
    if value.startswith(("/", "./", "../", "~", ".\\", "..\\", "~\\", "\\\\")):
        return True
    # Windows drive letter: C:\ or C:/
    return bool(len(value) >= 3 and value[1:3] in (":\\", ":/") and value[0].isalpha())


def _is_valid_remote_coordinate(value: object) -> bool:
    """Return whether a source locator parses as a non-local dependency."""
    if not isinstance(value, str) or not value.strip() or _looks_like_local_path(value):
        return False
    try:
        return not DependencyReference.parse(value.strip()).is_local
    except ValueError:
        return False


# Dict ``source`` types apm can install. A well-formed entry naming any other
# type is unsupported, not malformed (#5886).
_INSTALLABLE_SOURCE_TYPES = frozenset({"github", "url", "git-subdir", "gitlab"})


def _dict_source_type(raw: dict[str, Any]) -> str:
    """Return the normalized type of a dict plugin source, or ``""``.

    Copilot CLI uses ``source``, while other manifests use ``type`` or ``kind``.
    """
    return next(
        (
            value.strip().lower()
            for key in ("type", "source", "kind")
            if isinstance(value := raw.get(key), str) and value.strip()
        ),
        "",
    )


def _unsupported_source_type(entry: dict[str, Any]) -> str:
    """Return the source type of a well-formed entry apm cannot install, or ``""``."""
    name, raw = entry.get("name"), entry.get("source")
    if not isinstance(name, str) or not name.strip() or not isinstance(raw, dict):
        return ""
    source_type = _dict_source_type(raw)
    return "" if not source_type or source_type in _INSTALLABLE_SOURCE_TYPES else source_type


def _dict_source_error(source_type: str, repo: object, url: object) -> str | None:
    """Return a structural diagnostic for an unsupported dict plugin source."""
    has_repo = isinstance(repo, str) and "/" in repo.strip()
    has_url = isinstance(url, str) and bool(url.strip())
    safe_source_type = printable_ascii_text(source_type)
    if source_type == "npm":
        return "source: unsupported source type 'npm'"
    if not source_type and not has_repo:
        return "source: expected a supported source type or an owner/repository field"
    if source_type and source_type not in _INSTALLABLE_SOURCE_TYPES:
        return f"source: unsupported source type '{safe_source_type}'"
    if source_type == "github":
        if not has_repo:
            return "source: github requires an owner/repository field"
        if not _is_valid_remote_coordinate(repo):
            return "source: github requires a valid non-local owner/repository field"
    if source_type == "url":
        if not has_url:
            return "source: url requires a non-empty url field"
        if not _is_valid_remote_coordinate(url):
            return "source: url requires a valid non-local url field"
    if source_type in {"git-subdir", "gitlab"}:
        locator = repo if has_repo else url
        if not locator:
            return f"source: {source_type} requires an owner/repository or url field"
        if not _is_valid_remote_coordinate(locator):
            return f"source: {source_type} requires a valid non-local owner/repository or url field"
    return None


def url_names_remote_manifest(url: str, *, shorthand: bool = False) -> bool:
    """Return True when *url* is a direct hosted catalog document.

    Single source of truth for the "is this a hosted marketplace.json URL"
    decision, shared by registration parsing (``parse_registration_source``)
    and ``MarketplaceSource.is_remote_manifest_url`` so the two predicates
    cannot drift (see #692 forward-compat constraint 1: the source-kind
    discriminator stays a derived, validated string). Matches Anthropic's
    hosted ``marketplace.json`` shape: HTTPS scheme, a host, and a path whose
    final segment ends in ``marketplace.json`` (for example
    ``claude-marketplace.json``, #5950). A URL expanded from ``OWNER/REPO``
    shorthand (*shorthand*) names a repository, so only a final segment that
    is exactly ``marketplace.json`` counts there, as before.
    """
    if not url:
        return False
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        return False
    segment = (parsed.path or "").rstrip("/").rpartition("/")[2]
    if shorthand:
        return segment == "marketplace.json"
    return segment.endswith("marketplace.json")


# Query keys that name a credential in a catalog URL (closed list, #5950).
CREDENTIAL_QUERY_KEYS = frozenset(
    {
        "token",
        "access_token",
        "api_key",
        "apikey",
        "sig",
        "signature",
        "x-amz-signature",
        "x-amz-credential",
    }
)


def credential_query_keys(url: str) -> tuple[str, ...]:
    """Return the closed-list credential keys in *url*'s query, lowercased and sorted."""
    try:
        query = urlsplit(url or "").query
    except ValueError:
        return ()
    found = {
        name.lower()
        for name, _value in parse_qsl(query, keep_blank_values=True)
        if name.lower() in CREDENTIAL_QUERY_KEYS
    }
    return tuple(sorted(found))


def _extract_owner_repo_from_url(url: str) -> tuple[str, str]:
    """Best-effort owner/repo extraction. Empty strings if not derivable."""
    if not url or _looks_like_local_path(url):
        return ("", "")
    scp = _SCP_LIKE_RE.match(url)
    if scp:
        path = scp.group("path")
    else:
        try:
            parsed = urlsplit(url)
        except ValueError:
            return ("", "")
        path = parsed.path.lstrip("/")
    if path.endswith(".git"):
        path = path[: -len(".git")]
    segments = [s for s in path.split("/") if s]
    if len(segments) >= 2:
        # Multi-segment paths (GHES nested groups, GitLab subgroups) are
        # preserved by joining all segments except the last into `owner`.
        return ("/".join(segments[:-1]), segments[-1])
    if len(segments) == 1:
        return ("", segments[0])
    return ("", "")


def _local_path_from_source(value: str) -> str:
    """Normalise a local-path source to an absolute path string.

    Handles three ``file://`` shapes so Windows callers get the right answer:
    - POSIX: ``file:///abs/path`` -> ``/abs/path``
    - Windows proper: ``file:///C:/path`` -> ``C:/path``
    - Windows malformed (e.g. ``f"file://{Path}"`` where Path is ``C:\\...``):
      ``file://C:\\path`` -> ``C:\\path``
    ``urlsplit`` mis-parses the Windows-shaped forms (treats ``C:`` as a host),
    so do the strip manually after detecting a drive-letter prefix.
    """
    if value.startswith("file://"):
        rest = value[len("file://") :]
        if len(rest) >= 3 and rest[0] == "/" and rest[1].isalpha() and rest[2] == ":":
            return rest[1:]
        if len(rest) >= 2 and rest[0].isalpha() and rest[1] == ":":
            return rest
        try:
            parsed = urlsplit(value)
        except ValueError:
            return value
        return parsed.path or value
    # Plain path: expand ~ only. Avoid Path(...) round-trip which would
    # rewrite POSIX separators to backslashes on Windows.
    return os.path.expanduser(value)


@dataclass(frozen=True)
class MarketplaceSource:
    """A registered marketplace repository.

    Stored in ``~/.apm/marketplaces.json``. URL-first model: ``url`` + ``ref``
    + ``path`` are the canonical fields. Legacy ``owner`` / ``repo`` / ``host``
    / ``branch`` kwargs are accepted for backward compatibility and are
    synthesised from / into the URL during construction.
    """

    name: str  # Display name (e.g., "acme-tools")
    url: str = ""  # Canonical URL or local path; synthesised from legacy fields if absent
    ref: str = "main"  # Git ref (branch, tag, or SHA)
    path: str = "marketplace.json"  # Path to manifest within the repo
    # Legacy mirror fields -- populated either by the caller or by __post_init__.
    # Retained for backward compat with code that reads source.owner / source.repo /
    # source.host directly, and for one release of dual-emit in to_dict for downgrade.
    owner: str = ""
    repo: str = ""
    host: str = "github.com"
    branch: str = ""  # Legacy alias for ref; if both given, ref wins
    # Who owns the registration: ``manual`` (``apm marketplace add``),
    # ``manifest`` (the user manifest ``marketplaces:`` list, reconciled by
    # ``apm install -g``) or ``project`` (the root project's ``marketplaces:``
    # map, in memory only). Ownership metadata, not part of source identity.
    origin: str = field(default=ORIGIN_MANUAL, compare=False)
    # True only when the user bound this name to a hosted catalog URL with
    # ``apm marketplace add URL --name NAME``: the ``APM_MARKETPLACE_*_<NAME>``
    # credential may then be sent to that URL (see marketplace/catalog_binding.py).
    credential_bound: bool = field(default=False, compare=False)

    def __post_init__(self) -> None:
        if self.origin not in MARKETPLACE_ORIGINS:
            raise ValueError(
                f"Invalid marketplace origin {self.origin!r}; "
                f"expected one of: {', '.join(MARKETPLACE_ORIGINS)}"
            )
        if self.credential_bound is not True or self.origin == ORIGIN_PROJECT:
            # A committed apm.yml map never earns a user's name-bound credential.
            object.__setattr__(self, "credential_bound", False)
        # Reconcile ref / branch: ref is canonical. If only branch was set, copy it onto ref.
        if self.branch and self.branch != "main" and (not self.ref or self.ref == "main"):
            object.__setattr__(self, "ref", self.branch)
        # Always mirror ref onto branch for legacy readers.
        if self.ref:
            object.__setattr__(self, "branch", self.ref)

        # If URL absent but legacy fields are present, synthesise URL.
        if not self.url:
            if self.owner and self.repo:
                host = self.host or "github.com"
                owner = quote(self.owner, safe="/")
                repo = quote(self.repo, safe="/")
                from ..core.host_providers import url_authority

                object.__setattr__(self, "url", f"https://{url_authority(host)}/{owner}/{repo}")
            # If neither URL nor legacy fields are usable, leave url empty; callers/tests
            # that pass only name=... will fail later when something tries to use it.

        # Validate persisted source transport through the same admission owner
        # used by `marketplace add`; config reload must not bypass its checks.
        identity = None
        if self.url:
            from apm_cli.marketplace.source_identity import parse_marketplace_source

            identity = parse_marketplace_source(self.url)
            object.__setattr__(self, "url", identity.url)
        # An empty path marks a direct manifest (hosted URL or local file).
        if self.path or not isinstance(self.path, (str, type(None))):
            from apm_cli.marketplace.source_identity import admit_marketplace_catalog_path

            object.__setattr__(self, "path", admit_marketplace_catalog_path(self.path))

        # Backfill legacy mirror fields from URL when caller used URL-only signature.
        if self.url and self.path != "" and not self.owner and not self.repo:
            o, r = _extract_owner_repo_from_url(self.url)
            if o:
                object.__setattr__(self, "owner", o)
            if r:
                object.__setattr__(self, "repo", r)
        if identity is not None and self.path != "" and self.host == "github.com" and identity.host:
            object.__setattr__(self, "host", identity.host)
        # Only a hosted catalog URL can carry a credential binding.
        if self.credential_bound and not self.is_remote_manifest_url:
            object.__setattr__(self, "credential_bound", False)

    # -- derived properties --------------------------------------------------

    @property
    def is_remote_manifest_url(self) -> bool:
        """Return True for direct remote marketplace.json URL sources."""
        return self.path == "" and url_names_remote_manifest(self.url)

    @property
    def port(self) -> int | None:
        """Return the explicit remote URL port, if present."""
        if not self.url:
            return None
        from apm_cli.marketplace.source_identity import parse_marketplace_source

        return parse_marketplace_source(self.url).port

    @property
    def https_port(self) -> int | None:
        """The port of this marketplace's HTTPS API origin: an SSH URL's port is an
        SSH port and never names an HTTPS one (#7253)."""
        return None if self.url.lower().startswith("ssh://") else self.port

    @property
    def kind(self) -> str:
        """Derived source kind: ``local`` | ``url`` | ``github`` | ``gitlab`` | ``ado`` | ``git``.

        Classification:
        - Local filesystem path or ``file://`` URI -> ``local``
        - Direct remote marketplace.json URL (``path == ""``) -> ``url``
        - Explicit ``ssh://`` URL -> ``git`` (preserves the selected SSH transport)
        - Host classified by AuthResolver as github/ghe_cloud/ghes -> ``github``
        - Host classified as gitlab -> ``gitlab``
        - Host classified as Azure DevOps -> ``ado`` (REST items fast path with
          generic-git fallback; see ``marketplace.client._fetch_ado``)
        - Anything else (generic or SCP-like SSH to a non-classified host) -> ``git``
        """
        if not self.url or _looks_like_local_path(self.url):
            return "local"
        if self.is_remote_manifest_url:
            return "url"
        from apm_cli.marketplace.source_identity import parse_marketplace_source

        return parse_marketplace_source(self.url).kind

    @property
    def local_path(self) -> str:
        """Return the resolved local filesystem path for ``kind == "local"`` sources.

        Returns an empty string for non-local sources.
        """
        if self.kind != "local":
            return ""
        return _local_path_from_source(self.url)

    @property
    def display_source(self) -> str:
        """Compact, kind-aware string for CLI list rendering (no userinfo or query)."""
        from apm_cli.utils.credential_rendering import redact_url_userinfo

        k = self.kind
        if k in ("github", "gitlab") and self.owner and self.repo:
            return f"{self.owner}/{self.repo}"
        if k == "url":
            return redact_url_userinfo(self.url, drop_query=True)
        if k == "local":
            lp = self.local_path
            home = os.path.expanduser("~")
            if home and lp.startswith(home):
                return "~" + lp[len(home) :]
            return lp or self.url
        # generic git: strip scheme for compactness
        url = redact_url_userinfo(self.url, drop_query=True)
        for prefix in ("https://", "http://", "git://"):
            if url.startswith(prefix):
                return url[len(prefix) :]
        return url

    # -- serialisation -------------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        """Serialize to dict for JSON storage.

        Emits the new URL-first shape plus legacy ``owner``/``repo``/``host``/
        ``branch`` mirror fields for one release so downgrades can still read.
        """
        result: dict[str, Any] = {"name": self.name}
        if self.url:
            result["url"] = self.url
        if self.ref and self.ref != "main":
            result["ref"] = self.ref
        if self.path != "marketplace.json":
            result["path"] = self.path
        # Legacy mirror -- only when meaningful (suppress empty owner/repo for local sources)
        if self.owner:
            result["owner"] = self.owner
        if self.repo:
            result["repo"] = self.repo
        if self.host and self.host != "github.com":
            result["host"] = self.host
        if self.branch and self.branch != "main":
            result["branch"] = self.branch
        # Absent means manual so pre-existing registries stay byte-identical.
        if self.origin != ORIGIN_MANUAL:
            result["origin"] = self.origin
        if self.credential_bound:
            result["credential_bound"] = True
        return result

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> MarketplaceSource:
        """Deserialize from JSON dict.

        Accepts both the new URL-first shape and the legacy
        ``{name, owner, repo, host?, branch?, path?}`` shape. Legacy entries
        are upgraded transparently -- the URL is synthesised from the legacy
        fields and ``ref`` mirrors ``branch``.
        """
        url = data.get("url", "")
        ref = data.get("ref") or data.get("branch") or "main"
        # Unknown origins degrade to manual so reconcile never removes them.
        origin = data.get("origin", ORIGIN_MANUAL)
        if origin not in PERSISTED_ORIGINS:
            origin = ORIGIN_MANUAL
        return cls(
            name=data["name"],
            url=url,
            ref=ref,
            path=data.get("path", "marketplace.json"),
            owner=data.get("owner", ""),
            repo=data.get("repo", ""),
            host=data.get("host", "github.com"),
            branch=data.get("branch", ""),
            origin=origin,
            credential_bound=data.get("credential_bound") is True,
        )


@dataclass(frozen=True)
class MarketplacePlugin:
    """A single plugin entry inside a marketplace manifest."""

    name: str  # Plugin name (unique within marketplace)
    source: Any = None  # String (relative) or dict (github/url/git-subdir/gitlab)
    description: str = ""
    version: str = ""
    tags: tuple[str, ...] = ()
    source_marketplace: str = ""  # Populated during resolution

    # Dedicated registry routing per docs/proposals/registry-api.md §4.5.
    # When set, the plugin resolves through the named APM registry (rather
    # than the existing Git resolver). ``version`` is interpreted as a
    # semver range. ``registry == ""`` (default) keeps existing semantics:
    # the plugin resolves via Git and ``version`` is a Git ref/tag.
    # The discriminator is a separate field (not piggybacking on ``source``)
    # to avoid colliding with the existing source-location semantics where
    # ``source`` is a string path or ``{type: github, repo: ...}`` dict.
    registry: str = ""

    # Tag pattern declared by the marketplace producer (e.g. "{name}/{version}").
    # Stored in the ``source`` dict of marketplace.json by ``apm pack`` so that
    # the consumer-side semver resolver can honour the same naming convention.
    # ``None`` means the field was absent (old marketplace.json); the resolver
    # falls back to its built-in default in that case.
    tag_pattern: str | None = None
    manifest: dict[str, Any] | None = field(default=None, compare=False, hash=False, repr=False)

    def matches_query(self, query: str) -> bool:
        """Return True if the plugin matches a search query (case-insensitive)."""
        q = query.lower()
        return (
            q in self.name.lower()
            or q in self.description.lower()
            or any(q in tag.lower() for tag in self.tags)
        )


@dataclass(frozen=True)
class UnsupportedPlugin:
    """A catalog entry skipped because apm cannot install its source type."""

    name: str
    reason: str
    diagnostic: str

    def warning(self, marketplace_name: str) -> str:
        """Return the one-line report every refreshing command prints."""
        return f"Skipped plugin '{self.name}' in marketplace '{marketplace_name}': {self.reason}"


@dataclass(frozen=True)
class MarketplaceManifest:
    """Parsed marketplace.json content."""

    name: str
    plugins: tuple[MarketplacePlugin, ...] = ()
    owner_name: str = ""
    description: str = ""
    plugin_root: str = ""  # metadata.pluginRoot - base path for bare-name sources
    source_url: str = ""
    source_digest: str = ""
    structural_errors: tuple[str, ...] = ()
    # Well-formed entries whose source type apm cannot install (#5886). Their
    # diagnostics also appear in ``structural_errors``.
    unsupported_plugins: tuple[UnsupportedPlugin, ...] = ()

    @property
    def malformed_errors(self) -> tuple[str, ...]:
        """Structural diagnostics other than unsupported source types."""
        unsupported = {plugin.diagnostic for plugin in self.unsupported_plugins}
        return tuple(error for error in self.structural_errors if error not in unsupported)

    def find_plugin(self, plugin_name: str) -> MarketplacePlugin | None:
        """Find a plugin by exact name (case-insensitive)."""
        lower = plugin_name.lower()
        for p in self.plugins:
            if p.name.lower() == lower:
                return p
        return None

    def search(self, query: str) -> list[MarketplacePlugin]:
        """Search plugins matching a query."""
        return [p for p in self.plugins if p.matches_query(query)]


# ---------------------------------------------------------------------------
# JSON parser -- handles Copilot CLI and Claude Code marketplace.json formats
# ---------------------------------------------------------------------------

# Copilot CLI format:
#   { "name": "...", "plugins": [ { "name": "...", "repository": "owner/repo" } ] }
#
# Claude Code format:
#   { "name": "...", "plugins": [ { "name": "...", "source": { "type": "github", ... } } ] }


def _parse_plugin_entry(
    entry: dict[str, Any], source_name: str
) -> tuple[MarketplacePlugin | None, str | None]:
    """Parse one plugin entry, retaining an error when it cannot be consumed."""
    raw_name = entry.get("name", "")
    name = raw_name.strip() if isinstance(raw_name, str) else ""
    if not name:
        logger.debug("Skipping marketplace plugin entry without a name")
        return None, "name: expected a non-empty string"

    description = entry.get("description", "")
    version = entry.get("version", "")
    raw_tags = entry.get("tags", [])
    tags = tuple(raw_tags) if isinstance(raw_tags, list) else ()

    # Determine source -- Copilot uses "repository", Claude uses "source"
    source: Any = None

    if "source" in entry:
        raw = entry["source"]
        if isinstance(raw, str):
            # Relative path source (Claude shorthand)
            source = raw
        elif isinstance(raw, dict):
            source_type = _dict_source_type(raw)
            error = _dict_source_error(
                source_type,
                raw.get("repo", "") or raw.get("repository", ""),
                raw.get("url", ""),
            )
            if error is not None:
                if source_type == "npm":
                    logger.debug("Skipping npm source type for plugin '%s' (unsupported)", name)
                return None, error
            # Normalize: ensure "type" key is set for downstream resolvers
            if source_type and "type" not in raw:
                raw = {**raw, "type": source_type}
            elif not source_type and "repository" in raw:
                raw = {**raw, "type": "github", "repo": raw["repository"]}
            source = raw
        else:
            logger.debug("Skipping plugin '%s' with unrecognized source format", name)
            return None, "source: expected a string or object"
    elif "repository" in entry:
        # Copilot CLI format: "repository": "owner/repo"
        repo = entry["repository"]
        ref = entry.get("ref", "")
        if isinstance(repo, str) and "/" in repo:
            source = {"type": "github", "repo": repo}
            if ref:
                source["ref"] = ref
        else:
            logger.debug(
                "Skipping plugin '%s' with invalid repository field: %s",
                name,
                repo,
            )
            return None, "repository: expected an owner/repository string"
    else:
        logger.debug("Plugin '%s' has no source or repository field", name)
        return None, "source: expected a source or repository field"

    # Optional dedicated-registry routing (design §4.5). When ``registry``
    # is set, ``version`` is interpreted as a semver range and the plugin
    # resolves via the dedicated-registry resolver. The marketplace.json
    # parser fails closed when registry intent is malformed so resolution
    # never silently falls back to Git.
    registry_name = ""
    raw_registry = entry.get("registry")
    if raw_registry is not None:
        if isinstance(raw_registry, str) and raw_registry.strip():
            registry_name = raw_registry.strip()
        else:
            raise ValueError(
                f"Plugin {name!r} has invalid 'registry' field; expected a non-empty string"
            )

    if registry_name:
        if not version:
            raise ValueError(
                f"Plugin {name!r} routes through registry {registry_name!r} "
                "but declares no version selector"
            )
        from apm_cli.deps.registry.semver import is_semver_range

        if not is_semver_range(version):
            raise ValueError(
                f"Plugin {name!r} routes through registry {registry_name!r} "
                f"but version {version!r} is not a valid semver selector"
            )

    tag_pattern, error = _plugin_tag_pattern(name, source, version, registry=registry_name)
    if error is not None:
        return None, error

    return (
        MarketplacePlugin(
            name=name,
            source=source,
            description=description,
            version=version,
            tags=tags,
            source_marketplace=source_name,
            registry=registry_name,
            tag_pattern=tag_pattern,
            manifest={
                key: deepcopy(entry[key])
                for key in ("name", "description", "version", "lspServers", "mcpServers")
                if key in entry
            },
        ),
        None,
    )


def _plugin_tag_pattern(
    name: str, source: Any, version: Any, *, registry: str
) -> tuple[str | None, str | None]:
    """The plugin's tag pattern and an entry error, if ``source.tag_pattern`` is malformed.

    A source without ``tag_pattern`` (the Copilot CLI catalog has no such key)
    derives it from its rendered ``ref`` and the plugin ``version`` (#5963);
    ``None`` keeps the legacy default.
    """
    if not isinstance(source, dict):
        return None, None
    from .tag_pattern import TagPatternError, derive_tag_pattern, validate_tag_pattern

    raw_tp = source.get("tag_pattern")
    if raw_tp is None:
        return (None if registry else derive_tag_pattern(source.get("ref"), version)), None
    try:
        tag_pattern = validate_tag_pattern(raw_tp, context=f"Plugin {name!r} source.tag_pattern")
    except TagPatternError as exc:
        return None, f"source.tag_pattern: {printable_ascii_text(str(exc))}"
    return tag_pattern, None


def catalog_digest(data: dict[str, Any]) -> str:
    """Return the ``sha256:`` digest of a parsed catalog's canonical JSON.

    ``client._parse_catalog`` records it as ``source_digest`` for Git-hosted
    catalogs, whose fetch path has no raw response bytes. Keys are sorted and
    whitespace is removed, so the same catalog content always yields the same
    digest.
    """
    payload = json.dumps(
        data, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str
    )
    return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def parse_marketplace_json(
    data: dict[str, Any],
    source_name: str = "",
    *,
    source_url: str = "",
    source_digest: str = "",
) -> MarketplaceManifest:
    """Parse a marketplace.json dict into a ``MarketplaceManifest``.

    Accepts both Copilot CLI and Claude Code marketplace formats.
    Invalid or unsupported entries are skipped for runtime tolerance and retained
    as structural diagnostics for manifest validation.

    Args:
        data: Parsed JSON content of marketplace.json.
        source_name: Display name of the marketplace (for provenance).
        source_url: Canonical marketplace source URL for lockfile provenance.
        source_digest: SHA-256 digest of the fetched marketplace.json bytes.

    Returns:
        MarketplaceManifest: Parsed manifest with valid plugin entries.
    """
    manifest_name = data.get("name", source_name or "unknown")
    description = data.get("description", "")
    owner_name = (
        data.get("owner", {}).get("name", "")
        if isinstance(data.get("owner"), dict)
        else data.get("owner", "")
    )

    # Extract pluginRoot from metadata (base path for bare-name sources)
    metadata = data.get("metadata", {})
    plugin_root = ""
    if isinstance(metadata, dict):
        raw_root = metadata.get("pluginRoot", "")
        if isinstance(raw_root, str):
            plugin_root = raw_root.strip()

    raw_plugins = data.get("plugins", [])
    structural_errors: list[str] = []
    if not isinstance(raw_plugins, list):
        logger.warning(
            "marketplace.json 'plugins' field is not a list in '%s'",
            source_name,
        )
        structural_errors.append("plugins: expected a list")
        raw_plugins = []

    plugins: list[MarketplacePlugin] = []
    unsupported_plugins: list[UnsupportedPlugin] = []
    for index, entry in enumerate(raw_plugins):
        if not isinstance(entry, dict):
            structural_errors.append(f"plugins[{index}]: expected an object")
            continue
        plugin, error = _parse_plugin_entry(entry, source_name)
        if plugin is not None:
            plugins.append(plugin)
        elif error is not None:
            diagnostic = f"plugins[{index}].{error}"
            structural_errors.append(diagnostic)
            if _unsupported_source_type(entry):
                unsupported_plugins.append(
                    UnsupportedPlugin(
                        name=printable_ascii_text(entry["name"].strip()),
                        reason=error.removeprefix("source: "),
                        diagnostic=diagnostic,
                    )
                )

    return MarketplaceManifest(
        name=manifest_name,
        plugins=tuple(plugins),
        structural_errors=tuple(structural_errors),
        unsupported_plugins=tuple(unsupported_plugins),
        owner_name=owner_name,
        description=description,
        plugin_root=plugin_root,
        source_url=source_url,
        source_digest=source_digest,
    )
