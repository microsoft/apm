"""Dependency identity helpers -- key derivation, canonical strings, semver guards.

Extracted from ``reference.py`` to keep that module within the source
file-length guardrail. These are pure, stateless helpers with no dependency on
``DependencyReference`` internals; both ``DependencyReference`` and
``LockedDependency`` reuse them so the two identity models share one body shape
without collapsing their distinct local-detection semantics.

``normalize_package_repo_url`` is the single casing-normalization boundary for
comparison identity. It must never be used as a display or filesystem path.
"""

import re
from dataclasses import replace
from enum import Enum
from functools import lru_cache
from typing import Any

from ...utils.github_host import default_host

# Allowed character set for a single repository path segment.
#
# ADO accepts spaces (project / repo names can contain them) but NOT tilde --
# tilde has no meaning on Azure DevOps URLs and keeping it out preserves the
# asymmetry that protects the ADO surface from inadvertent regressions.
#
# Non-ADO hosts accept tilde because Bitbucket Data Center / Server (and
# Sourcehut) use ``~username`` path segments for personal repositories
# (e.g. ``/scm/~jdoe/repo.git``). ``~`` is RFC 3986 unreserved, has no
# POSIX path-traversal meaning, and all subprocess calls in APM use
# list-form ``argv`` so there is no shell-expansion vector.
_ADO_PATH_SEGMENT_RE = r"^[a-zA-Z0-9._\- ]+$"
_NON_ADO_PATH_SEGMENT_RE = r"^[a-zA-Z0-9._~-]+$"
_PERCENT_ENCODED_NON_ADO_PATH_SEGMENT_RE = r"^(?:[a-zA-Z0-9._~-]|%[0-9A-Fa-f]{2})+$"

_POLICY_HOST_PORT_RE = re.compile(r":[0-9]{1,5}$")
# The host segment of a dependency key as an older lockfile or receipt spelled it.
# A single-label host is recognised only by its trailing dot: an owner never ends in one.
_KEY_HOST_SEGMENT_RE = re.compile(
    r"(?P<host>[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)+\.?|[A-Za-z0-9_-]+\.)(?P<port>:[0-9]{1,5})?"
)
_DEFAULT_SCHEME_PORTS: dict[str, int] = {"https": 443, "http": 80, "ssh": 22}
_ASCII_LOWER_TRANSLATION = str.maketrans(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
    "abcdefghijklmnopqrstuvwxyz",
)


class PackageIdentityCase(Enum):
    """Case-normalization extent for one package identity."""

    SENSITIVE = "sensitive"
    REPOSITORY = "repository"
    # ALL covers every repo_url segment; virtual_path remains a package boundary.
    ALL = "all"


def _split_shorthand_host_port(host_segment: str) -> tuple[str, int | None]:
    """Split and validate the host segment used by DependencyReference shorthand."""
    if ":" not in host_segment:
        return host_segment, None
    host, _, raw_port = host_segment.rpartition(":")
    error = "Invalid shorthand port. Expected an integer from 1 to 65535"
    if not host or not re.fullmatch(r"[0-9]{1,5}", raw_port):
        raise ValueError(error)
    port = int(raw_port)
    if not 1 <= port <= 65535:
        raise ValueError(error)
    return host, None if port == _DEFAULT_SCHEME_PORTS["https"] else port


class LegacyAzureDevOpsOrganizationMismatchError(ValueError):
    """A ``*.visualstudio.com`` shorthand names an organization its host does not serve."""

    def __init__(self, host: str, named: str, organization: str) -> None:
        self.host = host
        super().__init__(
            f"'{host}' serves the Azure DevOps organization '{organization}', but the "
            f"package path names '{named}'. Write it as "
            f"'{host}/{organization}/<project>/<repo>[/<path>]' or "
            f"'{host}/<project>/_git/<repo>[/<path>]'."
        )


class LegacyAzureDevOpsProjectError(ValueError):
    """A ``*.visualstudio.com`` path names no single project before ``_git``."""

    def __init__(self, host: str) -> None:
        self.host = host
        super().__init__(
            f"'{host}' paths name one Azure DevOps project before '_git'. Write it as "
            f"'{host}/<project>/_git/<repo>[/<path>]'."
        )


def legacy_visualstudio_path(
    host: str, segments: list[str], *, git_index: int | None
) -> tuple[list[str], bool]:
    """The Azure DevOps path segments of a legacy ``*.visualstudio.com`` package path.

    *segments* are the path without its ``_git`` marker; *git_index* is the
    marker's position (``None`` without one), so the repository is always the
    segment after it. Returns ``(segments, org_in_path)``. The host names the
    organization: a leading ``DefaultCollection`` (any case) is the legacy
    collection segment and is skipped, leaving ``project/repo[/path]``. Before
    ``_git`` the path names exactly one project, after an optional
    ``DefaultCollection`` or organization segment; anything else is refused,
    never re-read as another project and repository. A path without ``_git``
    and with three or more segments carries the organization first, and it
    must be the host's: another one would identify a repository the clone never
    reads. Other hosts pass through with ``org_in_path`` True.
    """
    from ...utils.github_host import is_visualstudio_legacy_hostname

    if not is_visualstudio_legacy_hostname(host):
        return segments, True
    organization = host.split(":", 1)[0].split(".", 1)[0]
    leading = segments[0].lower() if segments else ""
    if git_index is not None:
        if git_index == 1 and leading != "defaultcollection":
            return segments, False
        if git_index != 2 or len(segments) < 3:
            raise LegacyAzureDevOpsProjectError(host)
        if leading == "defaultcollection":
            return segments[1:], False
        if leading != organization.lower():
            raise LegacyAzureDevOpsOrganizationMismatchError(host, segments[0], organization)
        return segments, True
    if leading == "defaultcollection":
        return segments[1:], False
    if len(segments) <= 2:
        return segments, False
    if leading != organization.lower():
        raise LegacyAzureDevOpsOrganizationMismatchError(host, segments[0], organization)
    return segments, True


class UnderivableLegacyIdentity(ValueError):
    """A legacy-host identity whose cloned repository cannot be named."""


def legacy_clone_identities(host: str | None, subjects: tuple[str, ...]) -> tuple[str, ...]:
    """The identities a legacy ``*.visualstudio.com`` row clones, where its path disagrees.

    A lock row written before parsing checked the organization may name another
    one than its host serves (or a ``DefaultCollection`` segment); the clone reads
    the host's organization, so a deny is judged against that repository too.
    Raises :class:`UnderivableLegacyIdentity` for a row too short to name one.
    """
    from ...utils.github_host import is_visualstudio_legacy_hostname

    if not host or not is_visualstudio_legacy_hostname(host):
        return ()
    organization = host.split(":", 1)[0].split(".", 1)[0]
    derived = []
    for subject in subjects:
        segments = subject.split("/")
        if len(segments) < 3:
            raise UnderivableLegacyIdentity(subject)
        if segments[0].lower() != organization.lower():
            derived.append("/".join([organization, *segments[1:]]))
    return tuple(derived)


def normalize_package_repo_url(
    repo_url: str,
    *,
    host: str | None = None,
    source: str | None = None,
    registry_prefix: str | None = None,
    is_local: bool = False,
    is_marketplace: bool = False,
) -> str:
    """Return the canonical repository path for package identity.

    GitHub and package-registry identifiers are case-insensitive, so their
    owner/repository path is lowercase at the model boundary. Unknown git
    hosts retain their path casing because their repository semantics may be
    case-sensitive.
    """
    identity_case = classify_package_identity_case(
        host=host,
        source=source,
        registry_prefix=registry_prefix,
        is_local=is_local,
        is_marketplace=is_marketplace,
    )
    if identity_case is PackageIdentityCase.SENSITIVE:
        return repo_url
    return repo_url.lower()


def classify_package_identity_case(
    *,
    host: str | None = None,
    source: str | None = None,
    registry_prefix: str | None = None,
    is_local: bool = False,
    is_marketplace: bool = False,
) -> PackageIdentityCase:
    """Return the canonical case-normalization extent for a package identity."""
    if is_local or source == "local" or is_marketplace:
        return PackageIdentityCase.SENSITIVE
    if source == "registry" or registry_prefix:
        return PackageIdentityCase.ALL
    if folds_repository_case(host or default_host()):
        return PackageIdentityCase.REPOSITORY
    return PackageIdentityCase.SENSITIVE


# Hosts whose repository paths are case-insensitive by their own name. A fixed
# rule, never GITHUB_HOST: identity must not change with the environment
# (#5965). A GitHub Enterprise Server host keeps exact case, as Cargo does.
FOLDED_HOSTS = ("github.com",)
FOLDED_HOST_SUFFIXES = (".ghe.com",)


def folds_repository_case(host: str | None) -> bool:
    """Whether *host* compares repository paths case-insensitively (fixed rule)."""
    name = (host or "").lower()
    return name in FOLDED_HOSTS or name.endswith(FOLDED_HOST_SUFFIXES)


def is_legacy_folded_pair(
    repo_url: str, spelling: str, *, host: str | None, host_type: str | None = None
) -> bool:
    """Whether a lock row's two spellings record a fold an earlier APM made.

    APM 0.40.0 and earlier also folded a GitHub Enterprise Server host named
    by GITHUB_HOST, writing the folded path as ``repo_url`` and the declared
    spelling as ``materialization_repo_url``. Such a pair differs only by
    case, and the folded spelling is the lowercase one. Known non-GitHub
    providers never folded, so their case pairs stay distinct.
    """
    from ...core.host_providers import classify_host_provider

    if repo_url == spelling or repo_url != spelling.lower():
        return False
    try:
        kind = classify_host_provider(host or default_host(), host_type=host_type).kind
    except ValueError:
        return False
    return kind not in ("gitlab", "ado")


def is_case_insensitive_package_identity(
    *,
    host: str | None = None,
    source: str | None = None,
    registry_prefix: str | None = None,
    is_local: bool = False,
    is_marketplace: bool = False,
) -> bool:
    """Return whether repository casing is excluded from package identity."""
    return (
        classify_package_identity_case(
            host=host,
            source=source,
            registry_prefix=registry_prefix,
            is_local=is_local,
            is_marketplace=is_marketplace,
        )
        is not PackageIdentityCase.SENSITIVE
    )


def case_insensitive_identity_prefix_segments(
    repo_url: str,
    *,
    host: str | None = None,
    source: str | None = None,
    registry_prefix: str | None = None,
    is_local: bool = False,
    is_marketplace: bool = False,
) -> int:
    """Return how many leading repository path segments exclude casing."""
    identity_case = classify_package_identity_case(
        host=host,
        source=source,
        registry_prefix=registry_prefix,
        is_local=is_local,
        is_marketplace=is_marketplace,
    )
    if identity_case is PackageIdentityCase.SENSITIVE:
        return 0
    return len(repo_url.split("/"))


def deny_identity_prefix_segments(
    repo_url: str,
    *,
    host: str | None = None,
    source: str | None = None,
    registry_prefix: str | None = None,
    is_local: bool = False,
    is_marketplace: bool = False,
) -> int:
    """Repository-prefix length a policy ``deny`` compares without case (#5965).

    Identity keeps each host's case rule, but a deny pattern matches the
    repository coordinates of every git dependency in any case: a broader
    deny only blocks more, so a respelled declaration cannot pass it.
    ``allow`` and ``require`` keep the identity rule, where narrower fails
    closed. A fixed rule, never GITHUB_HOST.
    """
    identity_prefix = case_insensitive_identity_prefix_segments(
        repo_url,
        host=host,
        source=source,
        registry_prefix=registry_prefix,
        is_local=is_local,
        is_marketplace=is_marketplace,
    )
    if identity_prefix or is_local or source == "local" or is_marketplace:
        return identity_prefix
    return len(repo_url.split("/"))


@lru_cache(maxsize=512)
def normalize_package_policy_identity(
    value: str,
    *,
    case_insensitive_prefix_segments: int,
) -> str:
    """Normalize only the repository prefix of a dependency-policy operand.

    The caller must source ``case_insensitive_prefix_segments`` from
    ``case_insensitive_identity_prefix_segments``. Recursive globs end a
    positional repository prefix; virtual paths and ``#ref`` suffixes stay
    case-sensitive.
    """
    if case_insensitive_prefix_segments <= 0:
        return value

    name, separator, reference = value.partition("#")
    segments = name.split("/")
    normalized: list[str] = []
    for index, segment in enumerate(segments):
        if index >= case_insensitive_prefix_segments or "**" in segment:
            normalized.extend(segments[index:])
            break
        normalized.append(segment.translate(_ASCII_LOWER_TRANSLATION))

    normalized_name = "/".join(normalized)
    return f"{normalized_name}{separator}{reference}"


def normalize_policy_host(host: str) -> str:
    """Return the host name compared by host-qualified dependency-policy patterns.

    Host names are case-insensitive. Ports are transport details, so the
    shorthand, HTTPS and SSH spellings of one host share a policy identity; a
    ``:`` followed by one to five digits (including one on a configured default
    host such as ``GITHUB_HOST=ghes.corp.example:8443``) is removed, and so is one
    trailing DNS root dot (``ghes.corp.example.`` names the same host).
    """
    host = _POLICY_HOST_PORT_RE.sub("", host.strip())
    if host.endswith("."):
        host = host[:-1]
    return host.translate(_ASCII_LOWER_TRANSLATION)


def effective_policy_host(host: str | None, *, is_local: bool = False) -> str | None:
    """Return the policy host of a dependency, or of a hostless policy entry.

    An unwritten host resolves to the configured default host (``GITHUB_HOST``
    or ``github.com``). Local paths have no host.
    """
    if is_local:
        return None
    return normalize_policy_host(host or default_host())


def required_package_policy_hosts(entry: str) -> tuple[tuple[str | None, ...], str]:
    """Return ``(hosts, path)`` an exact ``require`` entry identifies.

    A host-qualified entry (``gitlab.example.com/group/pkg``) names that host
    only. A hostless entry names the default host, plus host-less local paths.
    The ``#ref`` suffix is excluded from *path*.
    """
    host, path = split_policy_pattern_host(entry.split("#", 1)[0])
    if host is not None:
        return (host,), path
    return (effective_policy_host(None), None), path


@lru_cache(maxsize=512)
def split_policy_pattern_host(pattern: str) -> tuple[str | None, str]:
    """Split a dependency-policy pattern into ``(host, path_pattern)``.

    The first ``/``-separated segment is a host if and only if it contains a
    dot and does not begin with one, mirroring host-qualified dependency
    shorthand. Owner names on the default host never contain a dot, so a
    dotted GitLab group must be written with its host
    (``gitlab.com/my.group/**``). Host names never begin with a dot, so
    relative local-path patterns (``./packages/**``, ``../shared/**``) stay
    hostless. A hostless pattern returns ``None`` as its host. The host
    segment is matched literally: wildcards are not expanded there, and an
    optional ``:port`` suffix is ignored.
    """
    head, separator, rest = pattern.partition("/")
    if not separator or "." not in head or head.startswith("."):
        return None, pattern
    return normalize_policy_host(head), rest


def build_dependency_unique_key(
    repo_url: str,
    *,
    host: str | None = None,
    port: int | None = None,
    source: str | None = None,
    local_path: str | None = None,
    is_virtual: bool = False,
    virtual_path: str | None = None,
    registry_prefix: str | None = None,
    declaring_parent: str | None = None,
    anchored_local_path: str | None = None,
    is_marketplace: bool = False,
) -> str:
    """Return the lockfile/dedup key for a dependency identity.

    github.com remains the implicit default so existing lockfiles keep bare
    ``owner/repo`` keys. Non-default hosts include the host segment to avoid
    collisions between the same ``owner/repo`` on different servers.
    This deliberately uses the literal ``github.com`` default rather than
    environment-specific host overrides, so lockfile keys stay portable across
    machines with different GitHub Enterprise defaults.

    A non-default *port* names a different server, so it qualifies the host
    segment (``host:port/owner/repo``), including on github.com. Parsing has
    already dropped scheme-default ports, so port-less keys are unchanged.

    Registry-proxy deps (``registry_prefix`` set, e.g. an Artifactory mirror)
    keep the bare logical key: the proxy host is a transport detail, not the
    package identity, and the manifest side always declares the upstream
    ``owner/repo`` shorthand. Host-qualifying them would break the manifest /
    lockfile key correspondence used by re-install and orphan detection.
    """
    if source == "local" and local_path:
        if anchored_local_path:
            return f"local:{anchored_local_path}"
        return local_path

    key = normalize_package_repo_url(
        repo_url,
        host=host,
        source=source,
        registry_prefix=registry_prefix,
        is_local=source == "local",
        is_marketplace=is_marketplace,
    )
    if is_virtual and virtual_path:
        key = f"{key}/{virtual_path}"

    if registry_prefix:
        return key

    normalized_host = (host or "").strip().lower()
    if port:
        return f"{normalized_host or 'github.com'}:{port}/{key}"
    if normalized_host and normalized_host != "github.com":
        return f"{normalized_host}/{key}"
    return key


def canonical_dependency_key(key: str) -> str:
    """Return *key* with its host segment in the parse-time canonical form (#5608).

    Lockfile rows, deployment owners and receipts written before host
    normalisation may spell the host segment with upper case or a trailing
    dot; :func:`build_dependency_unique_key` writes it lowercase without the
    dot. Keys without a host segment (``owner/repo``, local paths and
    ``local:`` keys) are returned unchanged.
    """
    from ...core.host_providers import bare_host

    first, _, rest = key.partition("/")
    if "/" not in rest or first.startswith((".", "~")):
        return key
    match = _KEY_HOST_SEGMENT_RE.fullmatch(first)
    if match is None:
        return key
    host = bare_host(match["host"])
    if folds_repository_case(host):  # any port: the key builder lowercases these repos alike
        # The owner/repository segments follow the host's casing rule, as the key
        # builder writes them; a virtual path keeps its case.
        owner, _, tail = rest.partition("/")
        repo, sep, virtual = tail.partition("/")
        rest = f"{owner.lower()}/{repo.lower()}{sep}{virtual}"
    if host == "github.com" and not match["port"]:
        return rest  # the key builder elides the implicit default host
    return f"{host}{match['port'] or ''}/{rest}"


def build_port_blind_dependency_key(dependency: Any) -> str:
    """Return *dependency*'s unique key with any port removed.

    Deny matching ignores the port, like :func:`normalize_policy_host`, so a
    deny cannot be bypassed by naming another port; grants compare the exact
    ported key. Lockfiles written before ports entered the key (#3927) recorded
    parents in this form. *dependency* is a dataclass with ``port`` and
    ``get_unique_key`` (``DependencyReference`` or ``LockedDependency``).
    """
    return replace(dependency, port=None).get_unique_key()


def build_canonical_dependency_string(
    repo_url: str,
    *,
    is_local: bool = False,
    local_path: str | None = None,
    is_virtual: bool = False,
    virtual_path: str | None = None,
) -> str:
    """Return the host-blind canonical string for filesystem / orphan matching.

    Host-blind by construction: it never prefixes the host, so it matches the
    host-blind ``apm_modules/`` layout. Use :func:`build_dependency_unique_key`
    for the host-qualified lockfile dedup key.

    Callers pass their own ``is_local`` signal -- ``DependencyReference``
    derives it from its ``is_local`` property while ``LockedDependency`` derives
    it from ``source == "local"`` -- so single-sourcing the body shape does not
    collapse the two identity models' distinct local-detection semantics.
    """
    if is_local and local_path:
        return local_path
    if is_virtual and virtual_path:
        return f"{repo_url}/{virtual_path}"
    return repo_url


def _path_segment_pattern(is_ado_host: bool) -> str:
    """Return the allowed-character regex for a single repo path segment."""
    return _ADO_PATH_SEGMENT_RE if is_ado_host else _NON_ADO_PATH_SEGMENT_RE


def _is_valid_registry_semver_range(spec: str) -> bool:
    """Defer importing ``deps.registry`` until call time (avoids import cycles)."""
    from ...deps.registry.semver import is_semver_range

    return is_semver_range(spec)


class InvalidSemverRangeError(ValueError):
    """Raised when a ref starts like a semver range but is invalid."""


def _looks_like_invalid_semver_range(spec: str) -> bool:
    """Return whether *spec* is written as a semver range (it failed to parse as one)."""
    from ...marketplace.semver import looks_like_range

    return looks_like_range(spec)


_BACKSLASH_LOCAL_PREFIXES = (".\\", "..\\", "~\\")


def normalise_local_path_separators(local_path: str) -> str:
    """Return *local_path* in POSIX form when it starts with a backslash prefix.

    OpenAPM v0.1 Section 4.3.1: ``.\\``, ``..\\`` and ``~\\`` local paths are
    normalised to POSIX form on read, so they resolve, anchor and pass every
    traversal and containment check exactly like ``./``, ``../`` and ``~/``.
    Windows absolute forms (``C:\\x``, ``\\\\server\\share``) are left as written.
    """
    if local_path.startswith(_BACKSLASH_LOCAL_PREFIXES):
        return local_path.replace("\\", "/")
    return local_path
