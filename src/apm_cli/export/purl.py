"""Package URL (purl) identity + URL credential scrubbing for SBOM export.

Component identity is derived ONLY from lockfile-recorded fields. Export never
re-resolves, re-hashes, or touches the network -- the purl reflects exactly
what the lockfile recorded, nothing more.

purl scheme (per design D3):

* public git deps      -> ``pkg:<forge>/<owner>/<repo>@<commit>[#<subpath>]``
                          (``github.com``, ``gitlab.com``, ``bitbucket.org``,
                          no non-default port)
* self-hosted known    -> ``pkg:<forge>/<owner>/<repo>@<commit>``
  git forge (typed)       ``?repository_url=https:%2F%2F<host[:port]>[#<subpath>]``
* unknown / untyped    -> ``pkg:generic/<name>@<commit>``
  git forge               ``?vcs_url=git%2Bhttps:%2F%2F<host[:port]>%2F<path>[#<subpath>]``
* host-less git deps   -> ``pkg:generic/<namespace>/<name>@<commit>[#<subpath>]``
* OCI registry deps    -> ``pkg:oci/<name>@<digest>``
* local / hash-only    -> ``pkg:generic/<name>@<content_hash>`` (version omitted
                          when no hash was recorded)

Credentials embedded in any recorded URL are scrubbed before the URL appears in
SBOM output -- a token must never leak through provenance metadata.
"""

from __future__ import annotations

from urllib.parse import quote

from apm_cli.core.host_providers import url_authority
from apm_cli.deps.lockfile import LockedDependency
from apm_cli.utils.credential_rendering import redact_url_userinfo

# host_type values that have a dedicated purl type. Anything else falls back to
# ``generic`` -- honest about identity rather than asserting a forge we can't
# vouch for.
_HOST_TYPE_TO_PURL = {
    "github": "github",
    "gitlab": "gitlab",
    "bitbucket": "bitbucket",
}

# Canonical forge domains. github is the implicit default and is NOT persisted
# as a lockfile host_type (only gitlab is), so the forge for a loaded dep is
# inferred from the leading host segment of the recorded repo_url.
_HOST_DOMAIN_TO_PURL = {
    "github.com": "github",
    "gitlab.com": "gitlab",
    "bitbucket.org": "bitbucket",
}


def _host_segment(repo_url: str) -> str:
    """Return the leading host segment of ``repo_url`` (``""`` when host-less).

    ``github.com/acme/git-utils`` -> ``github.com``;
    ``acme/git-utils`` -> ``""``.
    """
    parts = [p for p in repo_url.split("/") if p]
    if parts and "." in parts[0]:
        return parts[0].lower()
    return ""


def _split_host_and_port(raw_host: str) -> tuple[str, int | None]:
    """Split ``host`` or ``host:port`` (handling bracketed IPv6 literals)."""
    host = raw_host.strip().lower()
    if not host:
        return "", None
    if host.startswith("["):
        end = host.find("]")
        if end != -1 and host[end + 1 :].startswith(":"):
            port_text = host[end + 2 :]
            if port_text.isdigit():
                return host[: end + 1], int(port_text)
        return host, None
    hostname, sep, port_text = host.rpartition(":")
    if sep and port_text.isdigit() and ":" not in hostname:
        return hostname, int(port_text)
    return host, None


def _resolve_git_host(dep: LockedDependency) -> tuple[str, int | None, bool]:
    """Return ``(hostname, port, has_conflict)`` from lockfile host fields."""
    url_hostname, url_port = _split_host_and_port(_host_segment(dep.repo_url))
    dep_hostname, dep_host_port = _split_host_and_port(dep.host or "")
    if url_hostname and dep_hostname and url_hostname != dep_hostname:
        return url_hostname, url_port if url_port is not None else dep.port, True
    hostname = url_hostname or dep_hostname
    recorded_port = dep_host_port if dep_host_port is not None else dep.port
    if url_port is not None and recorded_port is not None and url_port != recorded_port:
        return hostname, url_port, True
    port = url_port if url_port is not None else recorded_port
    return hostname, port, False


def _build_git_purl(dep: LockedDependency) -> str:
    """Build a Package URL for a commit-pinned git dependency."""
    subpath = _subpath(dep)
    hostname, port, conflict = _resolve_git_host(dep)
    explicit_type = _HOST_TYPE_TO_PURL.get((dep.host_type or "").lower())

    if not hostname:
        # Fail closed when neither repo_url nor host records a domain, while
        # preserving any namespace segments so distinct repos do not collide.
        path = _encode_path(_owner_repo(dep.repo_url)) or _encode_segment(_basename(dep.repo_url))
        return f"pkg:generic/{path}@{dep.resolved_commit}{subpath}"

    domain_type = _HOST_DOMAIN_TO_PURL.get(hostname)
    if domain_type is not None and explicit_type not in (None, domain_type):
        conflict = True
    if not conflict and domain_type is not None and port is None:
        return (
            f"pkg:{domain_type}/{_encode_path(_owner_repo(dep.repo_url))}"
            f"@{dep.resolved_commit}{subpath}"
        )

    authority = url_authority(hostname, port)
    if not conflict and explicit_type is not None:
        repo_url = quote(f"https://{authority}", safe=":[]")
        return (
            f"pkg:{explicit_type}/{_encode_path(_owner_repo(dep.repo_url))}"
            f"@{dep.resolved_commit}?repository_url={repo_url}{subpath}"
        )

    name = _encode_segment(_basename(dep.repo_url))
    owner_repo = _owner_repo(dep.repo_url)
    raw_vcs_url = (
        f"git+https://{authority}/{owner_repo}" if owner_repo else f"git+https://{authority}"
    )
    vcs_url = quote(raw_vcs_url, safe=":[]")
    return f"pkg:generic/{name}@{dep.resolved_commit}?vcs_url={vcs_url}{subpath}"


def _owner_repo(repo_url: str) -> str:
    """Strip a leading host segment from ``repo_url`` -> ``<owner>/<repo>``.

    ``github.com/acme/git-utils`` -> ``acme/git-utils``;
    ``acme/git-utils`` -> ``acme/git-utils`` (already host-less).
    """
    parts = [p for p in repo_url.split("/") if p]
    if parts and "." in parts[0]:
        parts = parts[1:]
    return "/".join(parts)


def _basename(repo_url: str) -> str:
    """Last path segment of ``repo_url`` -- the package's short name."""
    owner_repo = _owner_repo(repo_url)
    return owner_repo.split("/")[-1] if owner_repo else repo_url


def scrub_url(url: str) -> str:
    """Remove embedded credentials from *url* before it appears in SBOM output.

    Strips BOTH userinfo (``user:pass@``) and the entire query string. Query
    parameters carry no provenance value for an inventory export and are a known
    credential-leak vector (``?access_token=``, ``?token=``, SAS ``?sig=``...),
    so they are dropped wholesale rather than allow-listed. Scheme, host, port,
    path, and fragment are preserved, except ``key=value`` fragment values,
    which are masked. Returns the URL unchanged when it carries none of these.
    """
    return redact_url_userinfo(url, drop_query=True)


def _is_oci(dep: LockedDependency) -> bool:
    return bool(dep.resolved_url and dep.resolved_url.startswith("oci://"))


def _is_local(dep: LockedDependency) -> bool:
    return dep.source == "local"


def _encode_segment(segment: str) -> str:
    """Percent-encode a single purl namespace/name segment.

    Guarantees a crafted dependency name cannot inject purl-structural
    characters (``/``, ``@``, ``#``, ``?``, whitespace) into the component
    identity. Clean forge slugs (alphanumerics, ``-``, ``_``, ``.``) are
    already safe and pass through unchanged, keeping existing identities and
    golden fixtures byte-stable.
    """
    return quote(segment, safe="")


def _encode_path(owner_repo: str) -> str:
    """Percent-encode each ``/``-separated segment of an owner/repo path."""
    return "/".join(_encode_segment(p) for p in owner_repo.split("/"))


def _subpath(dep: LockedDependency) -> str:
    """Return the ``#subpath`` naming a package inside its repository, if any.

    Two packages from one repository at one commit stay distinct components.
    """
    parts = [part for part in (dep.virtual_path or "").split("/") if part not in ("", ".", "..")]
    return f"#{'/'.join(_encode_segment(part) for part in parts)}" if parts else ""


def build_purl(dep: LockedDependency) -> str:
    """Build the Package URL identity for *dep* from lockfile fields only."""
    if _is_oci(dep):
        name = _encode_segment(_basename(dep.repo_url))
        digest = dep.resolved_hash or dep.content_hash
        return f"pkg:oci/{name}@{digest}" if digest else f"pkg:oci/{name}"

    if not _is_local(dep) and dep.resolved_commit:
        return _build_git_purl(dep)

    # Local / primitive / hash-only identity.
    name = _encode_segment(_basename(dep.repo_url))
    version = dep.content_hash
    return f"pkg:generic/{name}@{version}" if version else f"pkg:generic/{name}"


__all__ = ["build_purl", "scrub_url"]
