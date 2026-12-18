"""Turn an ``apm marketplace add`` source form into a validated registration.

Single owner of the source-to-registration step shared by
``apm marketplace add`` and the user-manifest ``marketplaces:`` reconcile
run by ``apm install -g``. Both paths parse the same SOURCE grammar, probe
the same ``marketplace.json`` locations and fetch the manifest before
anything is written to the registry.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from .errors import MarketplaceError
from .models import (
    ORIGIN_MANUAL,
    MarketplaceManifest,
    MarketplaceSource,
    url_names_remote_manifest,
)

# A marketplace alias must satisfy this pattern so it can appear on the right
# of ``@`` in ``apm install <plugin>@<marketplace>`` syntax.
ALIAS_PATTERN = re.compile(r"^[a-zA-Z0-9._-]+$")

PROBED_MANIFEST_PATHS = (
    "marketplace.json",
    ".github/plugin/marketplace.json",
    ".claude-plugin/marketplace.json",
)


# Lives beside PROBED_MANIFEST_PATHS, which its message lists; errors.py would
# have to import this module back to build it.
class MarketplaceManifestNotFoundError(MarketplaceError):
    """Raised when no ``marketplace.json`` exists at any probed location."""

    def __init__(self, display_source: str, *, local: bool = False):
        self.display_source = display_source
        hint = (
            " To register a local authoring catalog, use the path to the apm.yml "
            "file itself (for example ./my-catalog/apm.yml)."
            if local
            else ""
        )
        super().__init__(
            f"No marketplace.json found in '{display_source}'. "
            f"Checked: {', '.join(PROBED_MANIFEST_PATHS)}.{hint}"
        )


class MarketplaceCatalogPathError(MarketplaceError):
    """Raised when an explicit catalog path (``--path``) cannot be used."""


@dataclass(frozen=True)
class ParsedSource:
    """A SOURCE argument parsed through the canonical marketplace parser."""

    url: str
    kind: str
    host: str | None
    ref: str
    fragment_ref: str
    is_direct_url: bool
    # An explicit HTTPS URL ending in ``.json`` that still routes as git (#5950).
    git_routed_json: bool = False


def is_valid_alias(value: str) -> bool:
    """Return True when ``value`` is a legal marketplace alias."""
    return bool(value) and ALIAS_PATTERN.match(value) is not None


def split_source_fragment_ref(source: str) -> tuple[str, str]:
    """Split a ``#ref`` from an HTTPS git URL or OWNER/REPO shorthand source."""
    from .source_identity import is_shorthand_marketplace_source

    raw = (source or "").strip()
    if raw.lower().startswith("ssh://") and "#" in raw:
        raise ValueError("SSH URL fragments are not supported; use --ref REF instead.")
    if is_shorthand_marketplace_source(raw):
        base, _, fragment = raw.partition("#")
        return (base, fragment) if fragment else (raw, "")
    if not raw.lower().startswith("https://"):
        return raw, ""
    parsed = urlsplit(raw)
    if not parsed.fragment:
        return raw, ""
    clean_url = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, parsed.query, ""))
    return clean_url, parsed.fragment


def parse_registration_source(
    source: str, *, ref: str | None = None, host: str | None = None
) -> ParsedSource:
    """Parse SOURCE plus an optional explicit ref exactly like ``marketplace add``.

    Raises:
        ValueError: The source is malformed, combines a ``#ref`` fragment
            with an explicit ref, or names a ref that is not a branch, tag
            or commit of the catalog origin.
        PathTraversalError: The source contains a traversal sequence.
    """
    from .source_identity import parse_marketplace_source

    source_arg, fragment_ref = split_source_fragment_ref(source)
    if fragment_ref and ref is not None:
        raise ValueError(
            "Do not combine a git URL #ref with --ref or --branch. Use one ref source."
        )
    identity = parse_marketplace_source(source_arg, host)
    explicit_url = source_arg.lower().startswith("https://")
    is_direct_url = url_names_remote_manifest(identity.url, shorthand=not explicit_url)
    if not is_direct_url:
        from .catalog_ref_pins import check_catalog_ref

        for explicit in (fragment_ref or None, ref):
            if explicit is not None:
                check_catalog_ref(explicit)
    from .catalog_binding import warn_credential_query

    warn_credential_query(identity.url)
    return ParsedSource(
        url=identity.url,
        kind=identity.kind,
        host=identity.host,
        ref="" if is_direct_url else (fragment_ref or ref or "main"),
        fragment_ref=fragment_ref,
        is_direct_url=is_direct_url,
        git_routed_json=(
            explicit_url
            and not is_direct_url
            and urlsplit(identity.url).path.rstrip("/").lower().endswith(".json")
        ),
    )


def local_source_points_to_file(source: MarketplaceSource) -> bool:
    """Return True when a local source names a file (incl. an authoring apm.yml)."""
    if source.kind != "local":
        return False
    from .client import is_local_authoring_source

    try:
        return Path(source.local_path).expanduser().is_file() or is_local_authoring_source(source)
    except OSError:
        return False


def probe_registration(
    name: str,
    url: str,
    ref: str,
    *,
    is_direct_url: bool,
    offline: bool = False,
    explicit_path: str | None = None,
    origin: str = ORIGIN_MANUAL,
    credential_bound: bool = False,
) -> tuple[MarketplaceSource, MarketplaceManifest]:
    """Locate and fetch the marketplace manifest behind a parsed source.

    Returns the source to register (with the detected manifest path) and
    the fetched manifest. *origin* tags both sources, so a project-declared
    catalog is cached under its own identity, not its name.
    *credential_bound* binds *name* to a hosted catalog URL for this first
    fetch only; nothing is persisted here.

    Raises:
        MarketplaceManifestNotFoundError: No manifest at any probed path.
        MarketplaceCatalogPathError: ``explicit_path`` (an already admitted,
            repository-relative catalog path) is missing or not applicable.
        MarketplaceError: Fetching or parsing the manifest failed.
    """
    from . import client

    effective_ref = "" if is_direct_url else ref
    probe_source = MarketplaceSource(
        name=name,
        url=url,
        ref=effective_ref,
        path="" if is_direct_url else "marketplace.json",
        origin=origin,
        credential_bound=credential_bound,
    )
    from .catalog_policy import refuse_denied_catalog

    refuse_denied_catalog(probe_source)  # before the path probe contacts the catalog
    if is_direct_url or local_source_points_to_file(probe_source):
        if explicit_path is not None:
            raise MarketplaceCatalogPathError(
                "--path is not supported when SOURCE is a marketplace.json file. "
                "Pass the repository directory as SOURCE instead."
            )
        detected_path: str | None = ""
        discovered_manifest = None
    elif explicit_path is not None:
        discovered_manifest = client._fetch_file(probe_source, explicit_path)
        if discovered_manifest is None:
            at_ref = "" if probe_source.kind == "local" else f" at ref '{effective_ref}'"
            raise MarketplaceCatalogPathError(
                f"No marketplace catalog found at '{explicit_path}' in "
                f"'{probe_source.display_source}'{at_ref}. Check that --path is "
                "relative to the repository root and that the file exists."
            )
        detected_path = explicit_path
    else:
        detected_path, discovered_manifest = client._auto_detect_path_with_payload(probe_source)
    if detected_path is None:
        raise MarketplaceManifestNotFoundError(
            probe_source.display_source, local=probe_source.kind == "local"
        )

    fetch_source = MarketplaceSource(
        name=name,
        url=url,
        ref=effective_ref,
        path=detected_path,
        origin=origin,
        credential_bound=credential_bound,
    )
    manifest = client.fetch_marketplace(
        fetch_source,
        force_refresh=True,
        # Reuse the catalog response the probe just fetched from the same
        # url/ref/path instead of re-fetching it (apm#3283).
        discovery_payload=discovered_manifest,
        offline=offline,
    )
    return fetch_source, manifest
