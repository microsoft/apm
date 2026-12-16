"""The OpenAPM schema ``$id`` grammar shared by every ``$schema`` negotiator.

OpenAPM publishes each JSON Schema at ``SCHEMA_BASE + <kind>-<version>.schema.json``,
where ``<version>`` is ``[v]MAJOR.MINOR[.PATCH][-rc.N]``. This module only
parses that identity and orders versions. Each negotiator decides what a
parsed version means for its own document: ``models/manifest_contract.py``
for ``apm.yml`` and ``policy/parser.py`` for ``apm-policy.yml``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

SCHEMA_BASE = "https://microsoft.github.io/apm/specs/schemas/"

# Each numeric component is bounded, so an absurdly long number is "not an id"
# (the caller's unsupported-schema path), never an int() conversion error.
_N = r"(0|[1-9][0-9]{0,8})"
_VERSION = re.compile(rf"(v)?{_N}\.{_N}(?:\.{_N})?(?:-rc\.([1-9][0-9]{{0,8}}))?")
_SUFFIX = ".schema.json"


@dataclass(frozen=True)
class SchemaVersion:
    """A version parsed from an OpenAPM schema ``$id``."""

    major: int
    minor: int
    patch: int | None
    rc: int | None
    v_prefix: bool

    @property
    def text(self) -> str:
        """The version without the ``v`` prefix, e.g. ``1.0.0-rc.1``."""
        core = f"{self.major}.{self.minor}"
        if self.patch is not None:
            core += f".{self.patch}"
        return core + (f"-rc.{self.rc}" if self.rc is not None else "")

    def sort_key(self) -> tuple[int, int, int, bool, int]:
        """Order versions; a release candidate sorts before its release."""
        return self.major, self.minor, self.patch or 0, self.rc is None, self.rc or 0


def parse_version(text: str) -> SchemaVersion | None:
    """Parse ``[v]MAJOR.MINOR[.PATCH][-rc.N]``; ``None`` when it is not one."""
    match = _VERSION.fullmatch(text)
    if match is None:
        return None
    v_prefix, major, minor, patch, rc = match.groups()
    return SchemaVersion(
        major=int(major),
        minor=int(minor),
        patch=int(patch) if patch is not None else None,
        rc=int(rc) if rc is not None else None,
        v_prefix=v_prefix is not None,
    )


def parse_schema_id(uri: object, kind: str) -> SchemaVersion | None:
    """The version a published OpenAPM ``<kind>`` schema ``$id`` names, or ``None``."""
    prefix = f"{SCHEMA_BASE}{kind}-"
    if not isinstance(uri, str) or not uri.startswith(prefix) or not uri.endswith(_SUFFIX):
        return None
    return parse_version(uri[len(prefix) : -len(_SUFFIX)])


def is_newer(named: SchemaVersion, known: SchemaVersion) -> bool:
    """Whether *named* sorts after *known*; a missing patch counts as 0.

    The one ordering every ``$schema`` negotiator uses, so ``1.0`` and
    ``1.0-rc.3`` sort after ``1.0.0-rc.2``.
    """
    return named.sort_key() > known.sort_key()
