"""Registry of every ``apm.lock.yaml`` field and its compatibility class (#5549).

Each field APM reads or writes is either:

* ``additive``: an older APM that does not know it may ignore it, and keeps it
  verbatim when it rewrites the lockfile. Adding one never bumps
  ``lockfile_version``.
* ``format-bound``: an older reader must not ignore it, so introducing it (or
  changing its meaning) bumps ``lockfile_version``.

A key that is not registered here is unknown to this APM: it is preserved on
rewrite (see :mod:`apm_cli.deps.lockfile_extensions`) and named by
``apm audit --ci``. Only top-level and row-level keys are preserved, so a field
whose value is a nested mapping APM parses (``carried_licenses``,
``replacement``, ``native_plugin``, ``mcp_configs``) is format-bound: adding a
key inside it bumps ``lockfile_version``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from types import MappingProxyType
from typing import Any

ADDITIVE = "additive"
FORMAT_BOUND = "format-bound"

TOP_LEVEL = "top-level"
DEPENDENCY = "dependency"
DEPLOYMENT = "deployment"

_A, _F = ADDITIVE, FORMAT_BOUND

TOP_LEVEL_FIELDS: Mapping[str, str] = MappingProxyType(
    {
        "lockfile_version": _F,
        "generated_at": _A,
        "apm_version": _A,
        "manifest_targets": _A,
        "dependencies": _A,
        "deployments": _A,
        "mcp_servers": _A,
        "mcp_configs": _F,  # nested server configs are re-emitted as parsed
        "mcp_omissions": _A,
        "mcp_target_servers": _A,
        "mcp_config_provenance": _A,
        "lsp_servers": _A,
        "lsp_configs": _A,
        "lsp_target_servers": _A,
        "lsp_config_provenance": _A,
        "local_deployed_files": _A,
        # Recording these alone promotes the lockfile to version 4 (RA-018).
        "local_deployed_file_hashes": _F,
        "local_staged_files": _A,
        "local_staged_file_hashes": _A,
        # Replacement state requires version 3 (#3180).
        "replacements": _F,
        # Bundle-only metadata written by ``apm pack``; never a project key.
        "pack": _A,
    }
)

DEPENDENCY_FIELDS: Mapping[str, str] = MappingProxyType(
    {
        "repo_url": _A,
        "materialization_repo_url": _A,
        "alias": _A,
        "host": _A,
        "host_type": _A,
        "port": _A,
        "registry_prefix": _A,
        "resolved_commit": _A,
        "resolved_ref": _A,
        "version": _A,
        "virtual_path": _A,
        "is_virtual": _A,
        "depth": _A,
        "resolved_by": _A,
        "package_type": _A,
        "deployed_files": _A,
        "deployed_file_hashes": _A,
        # Registry sources require version 2.
        "source": _F,
        "local_path": _A,
        "declaring_parent": _A,
        "anchored_local_path": _A,
        # Framed package hashes require version 4.
        "content_hash": _F,
        "is_dev": _A,
        "discovered_via": _A,
        "marketplace_plugin_name": _A,
        "source_url": _A,
        "source_digest": _A,
        "is_insecure": _A,
        "allow_insecure": _A,
        "skill_subset": _A,
        "target_subset": _A,
        "subset_pairings": _A,
        # Written only when the discovered skills differ from the legacy lookup (#5990).
        "skill_paths": _A,
        "package_targets": _A,
        "resolved_url": _A,
        "resolved_hash": _A,
        # Git semver resolution requires version 2 (#1488).
        "constraint": _F,
        "resolved_tag": _F,
        "resolved_at": _F,
        "declared_license": _A,
        "carried_licenses": _F,
        "extensions": _A,
        # source: oci evidence record (OpenAPM 1.1-02, F11); only on version 5 locks.
        "evidence": _A,
        "exec_status": _A,
        "exec_allowed_types": _A,
        "name": _A,
        "native_plugin": _F,
        "native_declared": _A,
        # Replacement evidence requires version 3 (#3180).
        "replacement": _F,
        # Legacy key, migrated to deployed_files on read.
        "deployed_skills": _A,
    }
)

DEPLOYMENT_FIELDS: Mapping[str, str] = MappingProxyType(
    {
        # An unknown kind is refused, never ignored.
        "kind": _F,
        "target": _A,
        "value": _A,
        "runtime": _A,
        "scope": _A,
        "owners": _A,
        "active_owner": _A,
        "content_hash": _A,
    }
)

_SECTIONS: Mapping[str, Mapping[str, str]] = MappingProxyType(
    {TOP_LEVEL: TOP_LEVEL_FIELDS, DEPENDENCY: DEPENDENCY_FIELDS, DEPLOYMENT: DEPLOYMENT_FIELDS}
)


def registered_fields(section: str) -> Mapping[str, str]:
    """Return ``{field: class}`` for *section* (``top-level``, ``dependency``, ``deployment``)."""
    return _SECTIONS[section]


def unregistered_fields(section: str, keys: Iterable[object]) -> list[str]:
    """Return the sorted *keys* that *section* does not register."""
    known = _SECTIONS[section]
    return sorted({str(key) for key in keys if key not in known})


def unknown_top_level(data: Mapping[Any, Any]) -> dict[str, Any]:
    """Return the top-level keys of a lockfile document this APM does not know.

    ``x-`` vendor extension keys (req-lk-014) are among them: APM never
    interprets either kind. Non-string keys are kept too.
    """
    return {key: value for key, value in data.items() if key not in TOP_LEVEL_FIELDS}


def unknown_lockfile_fields(lock: Any) -> list[str]:
    """Name the fields in *lock* this APM does not know, ``x-`` extensions excepted.

    ``x-`` keys are vendor extensions at every mapping level, top-level and
    per-entry (req-lk-014), so none is named. Names are ``<key>`` for the top
    level, ``dependencies[].<key>`` and ``deployments[].<key>`` for rows,
    sorted and deduplicated.
    """
    names = {str(key) for key in lock._extensions if not is_vendor_key(key)}
    for dep in lock.dependencies.values():
        names.update(
            f"dependencies[].{key}" for key in dep._unknown_fields if not is_vendor_key(key)
        )
    for record in lock.deployment_ledger.records.values():
        names.update(f"deployments[].{key}" for key in record.extra if not is_vendor_key(key))
    return sorted(names)


def vendor_only(fields: Mapping[Any, Any]) -> dict[Any, Any]:
    """The ``x-`` vendor keys of a row's unknown fields: they survive a stale row (req-lk-014)."""
    return {key: value for key, value in fields.items() if is_vendor_key(key)}


def is_vendor_key(key: object) -> bool:
    """Whether *key* is an ``x-`` vendor extension key (req-lk-014)."""
    return isinstance(key, str) and key.startswith("x-")


def needs_v5(lock: Any) -> bool:
    """Whether *lock* holds anything lockfile_version "4" cannot carry (OpenAPM 1.1).

    The one predicate for the 1.1 base version "5" (amendment 1.1-03 owns it):
    a ``source: oci`` entry (1.1-02) today; 1.1-03 adds a deliberate zero skill
    selection here. Without one, the lock is written as "4" again.
    """
    return any(getattr(dep, "source", None) == "oci" for dep in lock.dependencies.values())


def v5_version(lock: Any, hashed: bool, error: type[Exception]) -> str | None:
    """``"5"`` while :func:`needs_v5` holds (refusing an unframed package hash), else ``None``."""
    if not needs_v5(lock):
        return None
    if hashed and not lock.framed_content_hashes:
        raise error("a version 5 lock needs the framed content-hash stream")
    return "5"


def oci_row_inconsistency(lock: Any) -> str | None:
    """Why a ``source: oci`` entry disagrees with its own ``resolved_url``, else ``None``.

    req-oci-005: ``resolved_hash`` must equal the digest in ``resolved_url``, and
    ``host``, ``port`` and ``repo_url`` its origin. Checked before any request.
    """
    rows = [d for d in lock.dependencies.values() if getattr(d, "source", None) == "oci"]
    if not rows:
        return None
    from .oci.reference import InvalidOciReference, parse_oci_reference

    for dep in rows:
        key = dep.get_unique_key()
        try:
            url = parse_oci_reference(dep.resolved_url or "")
        except InvalidOciReference:
            return f"apm.lock.yaml entry {key} has no valid oci:// resolved_url"
        if url.digest != dep.resolved_hash:
            return (
                f"apm.lock.yaml entry {key}: resolved_hash {dep.resolved_hash} differs from "
                f"the digest in its resolved_url ({url.digest})"
            )
        if (url.host, url.port, url.repository) != (dep.host, dep.port, dep.repo_url):
            return (
                f"apm.lock.yaml entry {key}: host, port and repo_url differ from the origin "
                f"in its resolved_url ({url.origin})"
            )
    return None


def dependency_order(dep: Any) -> tuple:
    """Lockfile entry order: depth, then repo_url (req-lk-005); stable otherwise.

    ``source: oci`` entries with equal keys are one repository on several
    registries: they are ordered by host, then port, an absent port first
    (amendment 1.1-02). Other entries keep their insertion order on ties.
    """
    if getattr(dep, "source", None) != "oci":
        return (dep.depth, dep.repo_url, "", -1)
    return (dep.depth, dep.repo_url, dep.host or "", -1 if dep.port is None else dep.port)
