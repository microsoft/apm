"""The ``oci://`` dependency reference (#6989).

Grammar (apm.yml string form)::

    oci://<registry>[:<port>]/<repository>[:<tag>]@sha256:<64 lowercase hex>

The digest is the identity and is mandatory: a tag alone can move (#879 scope,
no mutable references). The tag is a readable label that is only checked, never
trusted. Repository and tag rules follow the OCI distribution spec
("Pulling manifests"): repository components are lowercase, tags at most 128
characters.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

OCI_SCHEME = "oci://"

_HOST_LABEL = r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)"
_REGISTRY_RE = re.compile(
    rf"^(?P<host>{_HOST_LABEL}(?:\.{_HOST_LABEL})*)(?::(?P<port>[0-9]{{1,5}}))?$"
)
_PATH_COMPONENT = r"[a-z0-9]+(?:(?:\.|_|__|-+)[a-z0-9]+)*"
_REPOSITORY_RE = re.compile(rf"^{_PATH_COMPONENT}(?:/{_PATH_COMPONENT})*$")
_TAG_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$")
_DIGEST_RE = re.compile(r"^sha256:[a-f0-9]{64}$")
_MAX_REPOSITORY_LENGTH = 255


class InvalidOciReference(ValueError):
    """An ``oci://`` string does not follow the grammar; nothing was fetched."""


@dataclass(frozen=True)
class OciReference:
    """A digest-pinned OCI artifact reference."""

    host: str
    port: int | None
    repository: str
    tag: str | None
    digest: str

    @property
    def registry(self) -> str:
        """Registry authority as written: ``host`` or ``host:port``."""
        return f"{self.host}:{self.port}" if self.port is not None else self.host

    @property
    def origin(self) -> str:
        """Canonical origin of the artifact, without tag or digest."""
        return f"{self.registry}/{self.repository}"

    def to_string(self) -> str:
        """Return the apm.yml string form."""
        tag = f":{self.tag}" if self.tag else ""
        return f"{OCI_SCHEME}{self.origin}{tag}@{self.digest}"

    def resolved_url(self) -> str:
        """Return the lockfile ``resolved_url``: the origin pinned by digest."""
        return f"{OCI_SCHEME}{self.origin}@{self.digest}"


def is_oci_reference(raw: str) -> bool:
    """Whether *raw* is written in the ``oci://`` form."""
    return raw.strip().lower().startswith(OCI_SCHEME)


def _split_registry(raw: str, rest: str) -> tuple[str, int | None, str]:
    registry, sep, path = rest.partition("/")
    if not sep or not path:
        raise InvalidOciReference(
            f"'{raw}' has no repository; write oci://<registry>/<repository>@sha256:<digest>"
        )
    if "@" in registry:
        # Never echo the input: the part before '@' may be a credential.
        raise InvalidOciReference(
            "An oci:// reference carries credentials in the registry; use docker "
            "credential helpers or the registry token environment instead"
        )
    match = _REGISTRY_RE.match(registry.lower())
    if not match:
        raise InvalidOciReference(f"'{raw}' has an invalid registry host '{registry}'")
    port = None
    if match.group("port"):
        port = int(match.group("port"))
        if not 1 <= port <= 65535:
            raise InvalidOciReference(f"'{raw}' has an invalid registry port {port}")
    from ...utils.net import is_loopback_host

    if port == 443 and not is_loopback_host(match.group("host")):
        port = None  # the https default is not identity (amendment 1.1-02 entry table)
    return match.group("host"), port, path


def _split_name(raw: str, path: str) -> tuple[str, str | None, str]:
    name, at, digest = path.rpartition("@")
    if not at:
        raise InvalidOciReference(
            f"'{raw}' is not pinned by digest. OCI dependencies must end in "
            f"@sha256:<64 hex>, because a tag can move; resolve the tag once "
            f"(for example with 'oras resolve') and pin the digest it returns"
        )
    if not _DIGEST_RE.match(digest):
        algorithm = digest.partition(":")[0]
        if algorithm and algorithm != "sha256" and ":" in digest:
            raise InvalidOciReference(
                f"'{raw}' uses digest algorithm '{algorithm}'; only sha256 is supported"
            )
        raise InvalidOciReference(
            f"'{raw}' has a malformed digest; expected sha256:<64 lowercase hex>"
        )
    repository, tag = name, None
    last = name.rsplit("/", 1)[-1]
    if ":" in last:
        repository, _, tag = name.rpartition(":")
        if not _TAG_RE.match(tag):
            raise InvalidOciReference(f"'{raw}' has an invalid tag '{tag}'")
    if len(repository) > _MAX_REPOSITORY_LENGTH or not _REPOSITORY_RE.match(repository):
        raise InvalidOciReference(
            f"'{raw}' has an invalid repository '{repository}'; repository names are lowercase "
            f"letters, digits and the separators . _ __ - /"
        )
    return repository, tag, digest


def parse_oci_reference(raw: str) -> OciReference:
    """Parse and validate an ``oci://`` dependency string."""
    text = raw.strip()
    if not is_oci_reference(text):
        raise InvalidOciReference(f"'{raw}' is not an oci:// reference")
    rest = text[len(OCI_SCHEME) :]
    if any(ch in rest for ch in "#?\\ \t") or not rest.isascii():
        raise InvalidOciReference(f"'{raw}' contains characters an OCI reference cannot hold")
    host, port, path = _split_registry(raw, rest)
    repository, tag, digest = _split_name(raw, path)
    return OciReference(host=host, port=port, repository=repository, tag=tag, digest=digest)


def format_oci_reference(
    host: str, port: int | None, repository: str, tag: str | None, digest: str | None
) -> str:
    """Render a parsed reference back to its apm.yml string form."""
    registry = f"{host}:{port}" if port is not None else host
    tag_part = f":{tag}" if tag else ""
    digest_part = f"@{digest}" if digest else ""
    return f"{OCI_SCHEME}{registry}/{repository}{tag_part}{digest_part}"
