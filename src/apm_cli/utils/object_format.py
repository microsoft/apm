"""The one owner of the unsupported Git object-format refusal (#6503).

APM's mirrors and lockfile pins are SHA-1. A commit id with 64 hex digits comes
from a SHA-256 repository, which APM refuses with one clear error.
"""

from __future__ import annotations

import re

# A SHA-256 repository names objects with 64 hex digits (#6503).
_SHA256_OBJECT_ID = re.compile(r"[0-9a-fA-F]{64}")
SHA256_UNSUPPORTED = (
    "SHA-256 repositories are not supported yet; use a local 'path' dependency "
    "that points at a checkout of this repository instead"
)


class UnsupportedObjectFormatError(RuntimeError):
    """The dependency's repository uses an object format APM cannot fetch yet."""


def refuse_unsupported_object_id(oid: str | None) -> None:
    """The one owner of the SHA-256 refusal: raise on a 64-hex object id (#6503)."""
    if oid and _SHA256_OBJECT_ID.fullmatch(oid):
        raise UnsupportedObjectFormatError(SHA256_UNSUPPORTED)
