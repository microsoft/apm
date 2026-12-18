"""Explicit negotiation between normative and working manifest contracts.

OpenAPM versions from 1.0.0-rc.1 on publish manifest resources named
``manifest-MAJOR.MINOR.PATCH[-rc.N].schema.json`` (grammar in
``models/openapm_schema_id.py``). A ``$schema`` naming a
later version of a major this APM reads loads under the newest version it
knows of that major (OpenAPM forward compatibility, #6625); an unknown major
fails closed. ``0.x`` identities match only exactly: 0.x minors may break.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from .openapm_schema_id import SCHEMA_BASE as _SCHEMAS
from .openapm_schema_id import SchemaVersion, is_newer, parse_schema_id, parse_version

OPENAPM_V01_SCHEMA_URI = f"{_SCHEMAS}manifest-v0.1.schema.json"
OPENAPM_V0141_SCHEMA_URI = f"{_SCHEMAS}manifest-v0.1.41.schema.json"
OPENAPM_V0148_SCHEMA_URI = f"{_SCHEMAS}manifest-v0.1.48.schema.json"
# Proposed amendment 0.1.89: the 0.1.48 contract that also admits `targets: []` (req-mf-030).
OPENAPM_V0189_SCHEMA_URI = f"{_SCHEMAS}manifest-v0.1.89.schema.json"
OPENAPM_1_0_0_RC1_SCHEMA_URI = f"{_SCHEMAS}manifest-1.0.0-rc.1.schema.json"
# Candidate working-draft contract for source replacements (issue #3180).
# Unpublished until doc/schema/spec/release deliverables; do not claim ratified.
SOURCE_REPLACEMENTS_V1_SCHEMA_URI = f"{_SCHEMAS}manifest-source-replacements-v1.schema.json"


class ManifestContract(str, Enum):
    """Manifest contracts understood by this loader."""

    WORKING_DRAFT = "working-draft"
    OPENAPM_V01 = "openapm-v0.1"
    OPENAPM_V1 = "openapm-1"
    SOURCE_REPLACEMENTS_V1 = "source-replacements-v1"


_EXACT_CONTRACTS = {
    OPENAPM_V01_SCHEMA_URI: ManifestContract.OPENAPM_V01,
    OPENAPM_V0141_SCHEMA_URI: ManifestContract.OPENAPM_V01,
    OPENAPM_V0148_SCHEMA_URI: ManifestContract.OPENAPM_V01,
    OPENAPM_V0189_SCHEMA_URI: ManifestContract.OPENAPM_V01,
    OPENAPM_1_0_0_RC1_SCHEMA_URI: ManifestContract.OPENAPM_V1,
    SOURCE_REPLACEMENTS_V1_SCHEMA_URI: ManifestContract.SOURCE_REPLACEMENTS_V1,
}
# The newest OpenAPM version this APM reads, per major from 1 on.
_NEWEST_KNOWN = {1: ("1.0.0-rc.1", ManifestContract.OPENAPM_V1)}


class UnsupportedManifestContractError(ValueError):
    """Raised when ``$schema`` names a contract this client cannot load."""


@dataclass(frozen=True)
class ManifestContractChoice:
    """The contract a manifest loads under, and the newer version it named, if any."""

    contract: ManifestContract
    newer_version: str | None = None
    understood_version: str | None = None


def _manifest_version(schema_uri: object) -> SchemaVersion | None:
    """A ``manifest-MAJOR.MINOR.PATCH[-rc.N]`` version from major 1 on; else ``None``."""
    version = parse_schema_id(schema_uri, "manifest")
    if version is None or version.v_prefix or version.patch is None or version.major == 0:
        return None
    return version


def _unsupported(schema_uri: object, reason: str = "") -> UnsupportedManifestContractError:
    supported = "".join(f"  {uri}\n" for uri in _EXACT_CONTRACTS)
    return UnsupportedManifestContractError(
        f"Unsupported apm.yml $schema contract: {schema_uri!r}.{reason}\n"
        f"Use a supported explicit contract:\n{supported.rstrip()}"
    )


def choose_manifest_contract(data: dict) -> ManifestContractChoice:
    """Select the loader contract for ``data['$schema']``; raise if none applies."""
    schema_uri = data.get("$schema")
    if schema_uri is None:
        return ManifestContractChoice(ManifestContract.WORKING_DRAFT)
    exact = _EXACT_CONTRACTS.get(schema_uri) if isinstance(schema_uri, str) else None
    if exact is not None:
        return ManifestContractChoice(exact)
    named = _manifest_version(schema_uri)
    if named is None:
        raise _unsupported(schema_uri)
    major, version = named.major, named.text
    known = _NEWEST_KNOWN.get(major)
    if known is None:
        majors = ", ".join(str(m) for m in sorted(_NEWEST_KNOWN))
        raise _unsupported(
            schema_uri,
            f" It names OpenAPM {version}, major {major}; this APM reads OpenAPM major "
            f"{majors} ({_NEWEST_KNOWN[min(_NEWEST_KNOWN)][0]} or a later version of that "
            "major). Upgrade APM to read this manifest. A contract below is safe only if "
            "the manifest uses nothing beyond what that contract supports.",
        )
    understood, contract = known
    understood_version = parse_version(understood)
    if understood_version is None or not is_newer(named, understood_version):
        raise _unsupported(schema_uri)
    return ManifestContractChoice(contract, newer_version=version, understood_version=understood)


def negotiate_manifest_contract(data: dict) -> ManifestContract:
    """Select a loader contract from the standard ``$schema`` identity."""
    return choose_manifest_contract(data).contract


_ANNOUNCED: set[tuple[str, str]] = set()


def announce_newer_manifest_contract(data: dict, manifest_path: Path) -> bool:
    """Print once per manifest and version that it names a newer OpenAPM version.

    Returns whether the manifest names a newer version, so the caller can
    leave fields this APM does not know unreported: the specification's
    forward-compatibility rules ignore them.
    """
    choice = choose_manifest_contract(data)
    if choice.newer_version is None:
        return False
    key = (manifest_path.as_posix(), choice.newer_version)
    if key not in _ANNOUNCED:
        _ANNOUNCED.add(key)
        from ..utils.console import _rich_info

        _rich_info(
            f"{manifest_path.as_posix()} targets OpenAPM {choice.newer_version}, newer than "
            f"OpenAPM {choice.understood_version}, the newest version this APM reads. It is "
            f"read under {choice.understood_version} rules; fields this APM does not know "
            "are ignored and kept.",
            symbol="info",
        )
    return True


@contextmanager
def newer_contract_announcements_unrecorded() -> Iterator[None]:
    """A silent probe parse records no newer-OpenAPM notice as shown, so the
    command's own parse still prints it once (#6660's <VAR> probe)."""
    shown = set(_ANNOUNCED)
    try:
        yield
    finally:
        _ANNOUNCED.clear()
        _ANNOUNCED.update(shown)


_UNKNOWN_FIELDS_IGNORED: ContextVar[bool] = ContextVar(
    "apm_manifest_unknown_fields_ignored", default=False
)


@contextmanager
def interpreting_manifest(data: Mapping) -> Iterator[None]:
    """Scope one manifest interpretation to its contract's unknown-field rule.

    Inside a manifest that names a newer version of a known major, nested
    validators ignore fields they do not know instead of rejecting them
    (OpenAPM forward compatibility); every other manifest keeps the exact
    contract. The rule never outlives this interpretation.
    """
    try:
        newer = choose_manifest_contract(dict(data)).newer_version is not None
    except UnsupportedManifestContractError:
        newer = False
    token = _UNKNOWN_FIELDS_IGNORED.set(newer)
    try:
        yield
    finally:
        _UNKNOWN_FIELDS_IGNORED.reset(token)


def unknown_fields_ignored() -> bool:
    """Whether the manifest being interpreted ignores fields this APM does not know."""
    return _UNKNOWN_FIELDS_IGNORED.get()
