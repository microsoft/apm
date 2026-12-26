"""SBOM serialization from a recorded lockfile (issue #1777, U5).

Produces an inventory export -- NOT a security attestation -- in either
CycloneDX or SPDX JSON. Every value is read from the lockfile as recorded:
export never re-resolves, never re-hashes, and never touches the network or the
filesystem. Output is deterministic (components sorted by purl, a pinned
timestamp, stable key order) so two runs over the same lockfile are
byte-identical.

License rendering follows the npm-faithful three-state model:

* declared + valid SPDX id  -> CycloneDX ``license.id`` / SPDX expression text
* declared SPDX expression   -> CycloneDX ``expression``  / SPDX expression text
* declared named assertion   -> CycloneDX ``license.name``/ SPDX literal text
  (e.g. ``UNLICENSED``)         -- an assertion, NEVER NOASSERTION
* not declared               -> CycloneDX OMITS licenses  / SPDX ``NOASSERTION``
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from typing import TYPE_CHECKING, Any

from .formats import FORMAT_CYCLONEDX, FORMAT_SPDX, SUPPORTED_FORMATS
from .purl import build_purl, scrub_url
from .spdx import KIND_EXPRESSION, KIND_ID, classify_declared_license

if TYPE_CHECKING:
    from apm_cli.deps.lockfile import LockedDependency, LockFile

CYCLONEDX_SPEC_VERSION = "1.5"
SPDX_VERSION = "SPDX-2.3"

_NOASSERTION = "NOASSERTION"


def _component_name(dep: LockedDependency) -> str:
    """Human-readable component name from lockfile fields."""
    parts = [p for p in dep.repo_url.split("/") if p]
    if parts and "." in parts[0]:
        parts = parts[1:]
    return "/".join(parts) if parts else dep.repo_url


def _component_version(dep: LockedDependency) -> str | None:
    """Best display version, lockfile-recorded only (no synthesis)."""
    return dep.version or dep.resolved_commit or dep.resolved_hash or dep.content_hash


def _cyclonedx_licenses(declared: str | None) -> list[dict[str, Any]] | None:
    """CycloneDX ``licenses`` array for a declared value, or None to OMIT.

    CycloneDX has no NOASSERTION token, so an undeclared license is represented
    by the ABSENCE of the array -- exactly how ``npm sbom`` behaves.
    """
    if not declared:
        return None
    result = classify_declared_license(declared)
    if result.kind == KIND_ID:
        return [{"license": {"id": result.value}}]
    if result.kind == KIND_EXPRESSION:
        return [{"expression": result.value}]
    return [{"license": {"name": result.value}}]


def _spdx_license_declared(declared: str | None) -> str:
    """SPDX ``licenseDeclared`` -- the verbatim value or literal NOASSERTION."""
    if not declared:
        return _NOASSERTION
    return declared


# content_hash is APM's package tree hash (lockfile spec), not an archive
# digest; name it so SBOM consumers do not hash a download to compare.
_TREE_HASH_ALGORITHM = "apm-package-tree-sha256"
_TREE_HASH_NOTE = (
    f"Checksum is the {_TREE_HASH_ALGORITHM} content_hash from apm.lock.yaml, "
    "not an archive digest; verify it with 'apm audit'."
)


def _sha256_hex(dep: LockedDependency) -> str | None:
    """The lockfile-recorded SHA-256 content hash as bare hex, when recorded."""
    algorithm, _, digest = (dep.content_hash or "").partition(":")
    if algorithm.lower() == "sha256" and digest:
        return digest.lower()
    return None


def _external_references(dep: LockedDependency) -> list[dict[str, str]]:
    """Scrubbed distribution reference, when a source URL was recorded."""
    if not dep.resolved_url:
        return []
    return [{"type": "distribution", "url": scrub_url(dep.resolved_url)}]


def _key_digest(dep: LockedDependency) -> str:
    """Opaque SHA-256 hex digest of the lockfile key (never embeds local paths)."""
    return hashlib.sha256(dep.get_unique_key().encode("utf-8")).hexdigest()


def _sorted_deps(lockfile: LockFile) -> list[tuple[str, LockedDependency]]:
    """(purl, dep) pairs sorted deterministically by purl then key digest.

    The synthetic ``<self>`` entry (the project's own local content) is skipped
    -- the SBOM inventories dependencies, not the root project itself.
    """
    pairs = [
        (build_purl(dep), dep) for dep in lockfile.dependencies.values() if dep.repo_url != "<self>"
    ]
    pairs.sort(key=lambda item: (item[0], _key_digest(item[1])))
    return pairs


def _build_cyclonedx(lockfile: LockFile, timestamp: str) -> dict[str, Any]:
    pairs = _sorted_deps(lockfile)
    purl_counts = Counter(purl for purl, _ in pairs)
    used_refs: set[str] = set()
    components: list[dict[str, Any]] = []
    for purl, dep in pairs:
        if purl_counts[purl] == 1 and purl not in used_refs:
            bom_ref = purl
        else:
            candidate = f"{purl}|{_key_digest(dep)[:12]}"
            bom_ref = candidate
            suffix = 2
            while bom_ref in used_refs:
                bom_ref = f"{candidate}-{suffix}"
                suffix += 1
        used_refs.add(bom_ref)
        comp: dict[str, Any] = {
            "type": "library",
            "name": _component_name(dep),
            "purl": purl,
            "bom-ref": bom_ref,
        }
        version = _component_version(dep)
        if version:
            comp["version"] = version
        licenses = _cyclonedx_licenses(dep.declared_license)
        if licenses is not None:
            comp["licenses"] = licenses
        digest = _sha256_hex(dep)
        if digest:
            comp["hashes"] = [{"alg": "SHA-256", "content": digest}]
            comp["properties"] = [{"name": "apm:hash-algorithm", "value": _TREE_HASH_ALGORITHM}]
        refs = _external_references(dep)
        if refs:
            comp["externalReferences"] = refs
        components.append(comp)
    return {
        "bomFormat": "CycloneDX",
        "specVersion": CYCLONEDX_SPEC_VERSION,
        "version": 1,
        "metadata": {
            "timestamp": timestamp,
            "tools": [{"vendor": "APM", "name": "apm lock export"}],
        },
        "components": components,
    }


def _build_spdx(lockfile: LockFile, timestamp: str) -> dict[str, Any]:
    packages: list[dict[str, Any]] = []
    for index, (purl, dep) in enumerate(_sorted_deps(lockfile)):
        spdx_id = f"SPDXRef-Package-{index}"
        download = scrub_url(dep.resolved_url) if dep.resolved_url else _NOASSERTION
        pkg: dict[str, Any] = {
            "SPDXID": spdx_id,
            "name": _component_name(dep),
            "downloadLocation": download or _NOASSERTION,
            # The SBOM inventories packages; it never lists their files.
            "filesAnalyzed": False,
            # APM records provenance, it never CONCLUDES a license.
            "licenseConcluded": _NOASSERTION,
            "licenseDeclared": _spdx_license_declared(dep.declared_license),
            "externalRefs": [
                {
                    "referenceCategory": "PACKAGE-MANAGER",
                    "referenceType": "purl",
                    "referenceLocator": purl,
                }
            ],
        }
        version = _component_version(dep)
        if version:
            pkg["versionInfo"] = version
        digest = _sha256_hex(dep)
        if digest:
            pkg["checksums"] = [{"algorithm": "SHA256", "checksumValue": digest}]
            pkg["comment"] = _TREE_HASH_NOTE
        packages.append(pkg)
    return {
        "spdxVersion": SPDX_VERSION,
        "dataLicense": "CC0-1.0",
        "SPDXID": "SPDXRef-DOCUMENT",
        "name": "apm-sbom",
        "documentNamespace": f"https://spdx.org/spdxdocs/apm-sbom-{timestamp}",
        "creationInfo": {
            "created": timestamp,
            "creators": ["Tool: apm lock export"],
        },
        "packages": packages,
    }


def export_sbom(lockfile: LockFile, fmt: str, *, timestamp: str) -> str:
    """Serialize *lockfile* to a deterministic SBOM JSON string.

    *fmt* is ``cyclonedx`` or ``spdx``. *timestamp* is caller-pinned so output
    is reproducible. Raises ``ValueError`` for an unsupported format.
    """
    normalized = fmt.lower()
    if normalized == FORMAT_CYCLONEDX:
        doc = _build_cyclonedx(lockfile, timestamp)
    elif normalized == FORMAT_SPDX:
        doc = _build_spdx(lockfile, timestamp)
    else:
        raise ValueError(f"Unsupported SBOM format: {fmt!r}. Use one of {SUPPORTED_FORMATS}.")
    return json.dumps(doc, indent=2, sort_keys=True) + "\n"


__all__ = ["export_sbom"]
