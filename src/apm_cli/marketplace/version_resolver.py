"""Semver-aware version constraint resolution for marketplace dependencies.

Resolves a semver range (e.g. ``~2.1.0``, ``^2.0``, ``>=1.4``) against
git tags on a marketplace repository using the supplied ``tag_pattern``.
Metadata created before pattern propagation uses ``{name}--v{version}``.

Reuses the existing infrastructure:

- :class:`~apm_cli.marketplace.ref_resolver.RefResolver` for ``git ls-remote``
- :func:`~apm_cli.marketplace.tag_pattern.build_tag_regex` for tag pattern matching
- :func:`~apm_cli.marketplace._shared.iter_semver_tags` for tag iteration
- :func:`~apm_cli.marketplace.semver.satisfies_range` for range filtering
"""

from __future__ import annotations

import logging
import re

from ._shared import iter_semver_tags
from .errors import LiteralVersionNotFoundError, NoMatchingVersionError
from .ref_resolver import RefResolver, RemoteRef
from .semver import (
    RANGE_FORMS_HINT,
    looks_like_range,
    parse_range,
    prerelease_allowed,
    satisfies_range,
)
from .tag_pattern import build_tag_regex, validate_tag_pattern

logger = logging.getLogger(__name__)

_SEMVER_RANGE_CHARS = re.compile(r"[~^<>=!]")
_BARE_SEMVER = re.compile(r"^\d+\.\d+\.\d+")
_BARE_PARTIAL = re.compile(r"^\d+\.\d+$")
# Too short for a commit (APM reads 7 to 40 hex digits as one): only a tag or branch.
_SHORT_BARE_NUMBER = re.compile(r"^\d{1,6}$")

DEFAULT_TAG_PATTERN = "{name}--v{version}"


def is_semver_range(spec: str) -> bool:
    """Return True if *spec* contains semver range operators (``~``, ``^``, ``>=``, etc.)."""
    return bool(_SEMVER_RANGE_CHARS.search(spec))


def is_version_constraint(spec: str) -> bool:
    """Return True if *spec* is a semver range or bare version, not a raw git ref.

    Matches range operators (``~2.1.0``, ``^2.0``, ``>=1.4``) and bare
    version numbers (``2.1.0``).  Does NOT match branch names (``main``),
    tag names with prefixes (``v2.1.0``), or commit SHAs.
    """
    return bool(
        _SEMVER_RANGE_CHARS.search(spec)
        or _BARE_SEMVER.match(spec)
        or parse_range(spec) is not None
    )


def unreadable_version_reason(spec: str) -> str | None:
    """Why a marketplace ``version:`` cannot be resolved, or ``None`` when it can (#6702).

    A version that reads as a range but does not parse, and a bare
    ``major.minor`` (``1.4``), which a marketplace ``version:`` has no
    literal-tag reading for, are refused when the manifest is read instead of matching no
    tag at install time.
    """
    if _BARE_PARTIAL.match(spec):
        exact = ".".join([*spec.split("."), "0", "0"][:3])
        return (
            f"Invalid semver range in version {spec!r}: a bare partial version is "
            f"not a range. Use ={exact}, ~{spec} or ^{spec}."
        )
    if (is_version_constraint(spec) or looks_like_range(spec)) and parse_range(spec) is None:
        return (
            f"Invalid semver range in version {spec!r}. Use {RANGE_FORMS_HINT}, "
            "or name a literal tag such as 'v1.0.0'."
        )
    return None


def list_package_refs(
    owner_repo: str,
    *,
    host: str | None = None,
    token: str | None = None,
    auth_scheme: str = "basic",
    auth_resolver=None,
    git_env: dict[str, str] | None = None,
    port: int | None = None,
    remote_url: str | None = None,
    transport_scheme: str = "https",
    ssh_user: str = "git",
) -> list[RemoteRef]:
    """List the tags and branches of a package remote, annotated tags peeled.

    One ``git ls-remote`` through :class:`RefResolver` with the transport and
    credentials the caller resolved for that remote.
    """
    resolver_kwargs = {
        "host": host,
        "token": token,
        "auth_scheme": auth_scheme,
    }
    if git_env is not None:
        resolver_kwargs["git_env"] = git_env
    if port is not None:
        resolver_kwargs["port"] = port
    if transport_scheme != "https":
        resolver_kwargs["transport_scheme"] = transport_scheme
    if ssh_user != "git":
        resolver_kwargs["ssh_user"] = ssh_user
    if auth_resolver is not None:
        resolver_kwargs.update(
            auth_resolver=auth_resolver,
            auth_target=host,
        )
    resolver = RefResolver(**resolver_kwargs)
    try:
        return resolver.list_remote_refs(owner_repo, remote_url=remote_url)
    finally:
        resolver.close()


def is_short_bare_number(spec: str) -> bool:
    """A bare number too short to be a commit: it can only name a tag or branch."""
    return bool(_SHORT_BARE_NUMBER.match(spec))


def require_literal_ref(owner_or_plugin: str, owner_repo: str, version: str, **access) -> None:
    """Refuse a short bare-number ``version:`` that names no tag or branch (#6702).

    ``2`` stays a literal git ref; when the package remote has no ref of that
    name the install says so and names the range forms, instead of failing
    later on a fetch. One ``git ls-remote``, only for such a value.
    """
    if not is_short_bare_number(version):
        return
    names = {ref.name for ref in list_package_refs(owner_repo, **access)}
    if f"refs/tags/{version}" in names or f"refs/heads/{version}" in names:
        return
    raise LiteralVersionNotFoundError(owner_or_plugin, version, owner_repo)


def resolve_version_constraint(
    plugin_name: str,
    owner_repo: str,
    version_range: str,
    *,
    tag_pattern: str = DEFAULT_TAG_PATTERN,
    host: str | None = None,
    token: str | None = None,
    auth_scheme: str = "basic",
    auth_resolver=None,
    git_env: dict[str, str] | None = None,
    port: int | None = None,
    remote_url: str | None = None,
    transport_scheme: str = "https",
    ssh_user: str = "git",
) -> tuple[str, str]:
    """Resolve a semver range to the highest matching git tag.

    Lists tags on *owner_repo*, filters to those matching *tag_pattern*
    with *plugin_name* substituted, then returns the highest version
    satisfying *version_range*.

    Args:
        plugin_name: Plugin name used in the tag prefix
            (e.g. ``"secrets-vault"`` for tags like ``secrets-vault--v2.1.0``).
        owner_repo: Repository in ``owner/repo`` format.
        version_range: Semver range expression (e.g. ``"~2.1.0"``).
        tag_pattern: Tag naming convention. Defaults to
            ``"{name}--v{version}"``.
        host: Git host for ``git ls-remote``. Defaults to github.com.
        token: Optional auth token for private repos.
        auth_scheme: Authentication scheme from ``AuthContext``.
        remote_url: Optional canonical clone URL. When the package lives
            on a different remote than the marketplace catalog, pass the
            package URL so ``git ls-remote`` queries the repo that has
            the tags.
        transport_scheme: Initial scheme selected by the transport owner.
        ssh_user: SSH username from the selected package identity.

    Returns:
        ``(tag_name, commit_sha)`` of the highest matching version.

    Raises:
        NoMatchingVersionError: No tag satisfies the range.
    """
    tag_pattern = validate_tag_pattern(tag_pattern)
    pinned_pattern = tag_pattern.replace("{name}", plugin_name)
    tag_rx = build_tag_regex(pinned_pattern)

    refs = list_package_refs(
        owner_repo,
        host=host,
        token=token,
        auth_scheme=auth_scheme,
        auth_resolver=auth_resolver,
        git_env=git_env,
        port=port,
        remote_url=remote_url,
        transport_scheme=transport_scheme,
        ssh_user=ssh_user,
    )

    candidates: list[tuple] = []
    highest: tuple | None = None
    for sv, tag_name, sha in iter_semver_tags(refs, tag_rx):
        if highest is None or sv > highest[0]:
            highest = (sv, tag_name)
        if not prerelease_allowed(sv, version_range):
            continue
        if satisfies_range(sv, version_range):
            candidates.append((sv, tag_name, sha))

    if not candidates:
        remote_detail = f"remote='{owner_repo}'"
        if remote_url:
            remote_detail += f", remote_url='{remote_url}'"
        available = (
            f"highest available: {highest[1]}"
            if highest is not None
            else "no tag matches the pattern"
        )
        raise NoMatchingVersionError(
            plugin_name,
            version_range,
            detail=(
                f"pattern='{tag_pattern}', {remote_detail}, {available}. "
                "Verify the published tags or set version to an explicit tag "
                "such as 'v1.0.0'"
            ),
        )

    candidates.sort(key=lambda c: c[0], reverse=True)
    _best_sv, best_tag, best_sha = candidates[0]

    logger.debug(
        "Version constraint '%s' for %s resolved to tag '%s' (sha=%s)",
        version_range,
        plugin_name,
        best_tag,
        best_sha[:12],
    )

    return best_tag, best_sha
