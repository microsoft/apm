"""APM Package data models.

This module contains the core APMPackage and PackageInfo dataclasses.
Dependency and validation types have been extracted to sibling modules
(.dependency and .validation) but are re-exported here for backward
compatibility.
"""

import logging
import os
import threading
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from ..constants import APM_YML_FILENAME
from .dependency import (
    DependencyReference,
    GitReferenceType,
    LSPDependency,
    MCPDependency,
    RemoteRef,
    ResolvedReference,
    parse_git_reference,
)
from .extension_keys import is_extension_key
from .manifest_targets import (
    _LEGACY_ALL_TARGET,
    _MANIFEST_TARGET_KEYS,
    ManifestTargetDeclaration,
    canonical_target_names,
)
from .validation import (
    InvalidVirtualPackageExtensionError,
    PackageContentType,
    PackageType,
    ValidationError,
    ValidationResult,
    validate_apm_package,
)

if TYPE_CHECKING:
    from apm_cli.agent_plugins.ir import AgentPlugin
    from apm_cli.codex_plugins.manifest import CodexCompatibilityPlugin
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.marketplace.user_manifest import DeclaredMarketplace
    from apm_cli.models.dependency.replacement import ReplacementRule

_log = logging.getLogger(__name__)

# Re-export all moved symbols so `from apm_cli.models.apm_package import X` keeps working
__all__ = [  # noqa: RUF022
    # Backward-compatible re-exports from .dependency
    "DependencyReference",
    "GitReferenceType",
    "LSPDependency",
    "MCPDependency",
    "RemoteRef",
    "ResolvedReference",
    "parse_git_reference",
    # Backward-compatible re-exports from .validation
    "InvalidVirtualPackageExtensionError",
    "PackageContentType",
    "PackageType",
    "ValidationError",
    "ValidationResult",
    "validate_apm_package",
    # Defined in this module
    "APMPackage",
    "PackageInfo",
    "build_installed_package_info",
    "caches_manifest_named",
    "clear_apm_yml_cache",
    "needs_manifest_identity",
    "invalidate_apm_yml_cache_entry",
    "surviving_dependency_refs_for_reintegration",
]

# Module-level parse cache: (resolved apm.yml path, resolved source dir,
# create_config) -> APMPackage. The source-dir half of the key is part of cache
# identity (#940)
# because two logical loads of the same apm.yml file can declare different
# anchors for relative ``local_path`` deps depending on which parent package
# declared them. Sharing one APMPackage instance across both would let the
# resolver mutate ``source_path`` and poison the cache for the other consumer.
_apm_yml_cache: dict[tuple[Path, Path | None, bool], "APMPackage"] = {}
# Guards every structural mutation of ``_apm_yml_cache``. The parallel
# pre-download executor and the BFS resolver pool both insert entries from
# worker threads while ``invalidate_apm_yml_cache_entry`` iterates the dict;
# an unguarded concurrent insert would raise ``RuntimeError: dictionary
# changed size during iteration`` and fail the install intermittently.
# Lock-free ``dict.get`` reads stay safe: the lookup executes as one
# GIL-held C-level dict operation, so it cannot observe a torn mutation.
# This read path (and the generation snapshot below) assumes the GIL;
# revisit both before supporting free-threaded CPython (PEP 703).
_apm_yml_cache_lock = threading.Lock()

# Bumped under the lock by every invalidation/clear. ``from_apm_yml``
# snapshots it BEFORE reading the file and skips its insert (still
# returning the parsed result) when the generation moved: an in-flight
# parse that read PRE-rewrite bytes must not re-poison the cache AFTER
# the rewrite's invalidation ran. Global (not per-path) on purpose --
# the cost of over-invalidation is one extra parse on the next load for
# each parse in flight when an invalidation lands (invalidations only
# fire on apm.yml rewrites during materialization, so keep them off hot
# read paths), and a per-path map would reintroduce the
# iteration/mutation problem the lock exists to solve.
_apm_yml_cache_generation = 0
# Concurrent misses of one (generation, key) parse it once (#5838); made on first miss.
_apm_yml_fills: Any = None


def _apm_yml_flight() -> Any:
    """The SingleFlight of apm.yml parses, imported on the first miss (not at import)."""
    global _apm_yml_fills
    if _apm_yml_fills is None:
        from ..core.single_flight import SingleFlight

        with _apm_yml_cache_lock:
            if _apm_yml_fills is None:
                _apm_yml_fills = SingleFlight()
    return _apm_yml_fills


# Each cached parse's file identity (st_dev, st_ino), from the stat its existence
# check takes: an APM write under another name for the same file (a symlink, a
# hard link, another casing) still finds it (#6826). The cache stays
# stale-until-invalidated (req-mf-001): only APM's writers invalidate it.
_apm_yml_cache_ids: dict[tuple[Path, Path | None, bool], tuple[int, int]] = {}
# Parses in flight, by normcased resolved name and by file identity, so a rewrite
# that lands while one parses still bumps the generation before it caches.
_apm_yml_in_flight: dict[object, int] = {}


def _identity(st: os.stat_result | None) -> tuple[int, int] | None:
    """A file's (st_dev, st_ino), or None where the filesystem reports no inode."""
    return (st.st_dev, st.st_ino) if st is not None and st.st_ino else None


# Normcased names manifests were read or resolved under: apm.yml, and the
# referent name of a symlinked one. A write under one of these names is
# identity-checked; any other write is not a manifest write and pays no stat.
_apm_yml_read_names: set[str] = set()


def _manifest_key(path: Path) -> Path:
    """``Path.resolve()``'s answer for a manifest path, without its loop-check stat.

    On Python 3.12 and earlier ``Path.resolve`` follows ``os.path.realpath`` with
    a ``stat`` that only detects a symlink loop; a write's invalidation must not
    pay it (#6826, one identity stat per manifest-named write on every Python). A
    loop just misses the cache: invalidation is no containment decision. Equal to
    :func:`apm_cli.utils.realpath.resolve_path`, the store and lookup key (pinned
    by a cell), so the two cannot diverge.
    """
    return Path(os.path.realpath(path))


def needs_manifest_identity(name: str) -> bool:
    """Whether a write named *name* must be matched by file identity (#6826).

    Only while a parse is cached or in flight, and only for a manifest name:
    ``apm.yml`` or a name a cached manifest was read or resolved under. APM
    writes manifests only under the names it reads them through; a write that
    bypasses APM stays unseen (req-mf-001). Lock-free reads.
    """
    if not (_apm_yml_cache or _apm_yml_in_flight):
        return False
    folded = os.path.normcase(name)
    return folded == os.path.normcase(APM_YML_FILENAME) or folded in _apm_yml_read_names


def clear_apm_yml_cache() -> None:
    """Clear the from_apm_yml parse cache. Call in tests for isolation."""
    global _apm_yml_cache_generation
    with _apm_yml_cache_lock:
        _apm_yml_cache_generation += 1
        _apm_yml_cache.clear()
        _apm_yml_cache_ids.clear()
        _apm_yml_read_names.clear()


def caches_manifest_named(name: str, identity: os.stat_result | None = None) -> bool:
    """Whether a cached or in-flight parse is this file (cheap, no I/O).

    Matched by the normcased resolved name, or by the identity of the file the
    writer holds (*identity*, its stat), so a write through a differently named
    symlink, a hard link or another spelling of the name is still found; any
    other write skips the resolve.
    """
    folded, ident = os.path.normcase(name), _identity(identity)
    with _apm_yml_cache_lock:
        if folded in _apm_yml_in_flight or (ident is not None and ident in _apm_yml_in_flight):
            return True
        if ident is not None and ident in _apm_yml_cache_ids.values():
            return True
        return any(os.path.normcase(key[0].name) == folded for key in _apm_yml_cache)


def invalidate_apm_yml_cache_entry(
    apm_yml_path: Path, identity: os.stat_result | None = None
) -> None:
    """Drop every cache entry for *apm_yml_path* (all source_path variants).

    MUST be called after rewriting an ``apm.yml`` on disk within a run
    (marketplace-plugin synthesis, ``stamp_plugin_version``). The cache
    assumes file content is stable for the process lifetime; a rewrite
    breaks that. Concretely (apm#2619 migration surfaced this): when a
    same-process re-download re-synthesized a marketplace plugin's
    ``apm.yml`` at ``version: 0.0.0``, ``from_apm_yml`` returned the STALE
    cached instance -- already stamped to the short commit SHA earlier in
    the run -- so ``stamp_plugin_version``'s ``version == "0.0.0"`` guard
    skipped, leaving an unstamped tree on disk whose content hash matched
    neither the lockfile record nor a fresh install's tree.
    """
    global _apm_yml_cache_generation
    resolved = _manifest_key(apm_yml_path)
    ident = _identity(identity)
    with _apm_yml_cache_lock:
        _apm_yml_cache_generation += 1
        stale = [
            k
            for k in _apm_yml_cache
            if k[0] == resolved or (ident is not None and _apm_yml_cache_ids.get(k) == ident)
        ]
        for key in stale:
            _apm_yml_cache.pop(key, None)
            _apm_yml_cache_ids.pop(key, None)


_REGISTRY_KEYS = ("insecure", "url")
_V01_REGISTRY_KEYS = ("aliases", "insecure", "url")


def _reject_unknown_registry_keys(name: str, body: dict, known: tuple[str, ...]) -> None:
    """Reject a mistyped ``registries.<name>`` key; ``x-`` extension keys are ignored."""
    from .manifest_contract import unknown_fields_ignored

    if unknown_fields_ignored():
        return
    unknown = sorted(str(key) for key in body if key not in known and not _is_extension_key(key))
    if unknown:
        raise ValueError(
            f"Registry {name!r} has unknown fields: {unknown} (known fields: {list(known)})"
        )


def _parse_v01_registries_block(
    data: dict,
    apm_yml_path: Path,
) -> tuple[dict[str, str] | None, str | None]:
    """Parse the normative OpenAPM v0.1 registry map."""
    raw = data.get("registries")
    if raw is None:
        return None, None
    if not isinstance(raw, dict):
        raise ValueError(f"OpenAPM v0.1 'registries:' in {apm_yml_path} must be a mapping")
    from ..deps.registry.url_scheme import registry_url_error

    registries: dict[str, str] = {}
    default_name = raw.get("default")
    for name, value in raw.items():
        if name == "default":
            continue
        body = {"url": value} if isinstance(value, str) else value
        if not isinstance(name, str) or not isinstance(body, dict):
            raise ValueError("OpenAPM v0.1 registry entries must be named strings or objects")
        _reject_unknown_registry_keys(name, body, _V01_REGISTRY_KEYS)
        url = body.get("url")
        error = registry_url_error(name, url, insecure=body.get("insecure"))
        if error is not None:
            raise ValueError(f"{error} (in {apm_yml_path})")
        registries[name] = url.strip()
        aliases = body.get("aliases", [])
        if aliases is not None and not isinstance(aliases, list):
            raise ValueError(f"OpenAPM v0.1 registry {name!r} aliases must be a list")
        for alias in aliases or []:
            if not isinstance(alias, str) or not alias:
                raise ValueError(f"OpenAPM v0.1 registry {name!r} has an invalid alias")
            registries[alias] = url
    if default_name is not None and (
        not isinstance(default_name, str) or default_name not in registries
    ):
        raise ValueError("OpenAPM v0.1 registries.default must name a declared registry")
    return registries or None, default_name


def manifest_registries(manifest_path: Path) -> dict[str, str] | None:
    """Return *manifest_path*'s own ``registries:`` map under its manifest contract.

    The same contract-aware parse :meth:`APMPackage.from_apm_yml` applies
    (an OpenAPM v0.1 string entry or alias counts), without the user and
    config layers. Raises like the manifest loader on an invalid file.
    """
    from ..utils.yaml_io import load_yaml
    from .manifest_contract import interpreting_manifest, negotiate_manifest_contract

    data = load_yaml(manifest_path) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{manifest_path} must be a YAML mapping")
    with interpreting_manifest(data):
        registries, _default = _parse_registries_block(
            data, manifest_path, negotiate_manifest_contract(data), create_config=False
        )
    return registries


def _parse_registries_block(
    data: dict,
    apm_yml_path: Path,
    manifest_contract,
    *,
    create_config: bool = True,
):
    """Parse the top-level ``registries:`` block per design §3.1.

    Schema::

        registries:
          corp-main:
            url: https://registry.corp.example.com/apm
          corp-other:
            url: https://other.example.com/apm
          default: corp-main           # optional; routes unscoped deps here

    Returns ``(registries_map, default_name)`` where *registries_map* is
    ``{name: url}`` and *default_name* is the value of ``default:`` (or
    ``None``). Absent block returns ``(None, None)``.
    """
    from .manifest_contract import ManifestContract

    if manifest_contract in (ManifestContract.OPENAPM_V01, ManifestContract.OPENAPM_V1):
        return _parse_v01_registries_block(data, apm_yml_path)

    from ..deps.registry.url_scheme import registry_url_error

    raw = data.get("registries")
    if raw is None:
        return None, None
    if raw != {}:
        from ..deps.registry.feature_gate import require_package_registry_enabled

        require_package_registry_enabled(
            "Top-level 'registries:' blocks",
            create_config=create_config,
        )
    if not isinstance(raw, dict):
        raise ValueError(
            f"Top-level 'registries:' block in {apm_yml_path} must be a "
            f"mapping (name -> {{url: ...}})"
        )

    default_value = raw.get("default")
    registries_map: dict[str, str] = {}
    for name, body in raw.items():
        if name == "default":
            continue
        if not isinstance(name, str) or not name.strip():
            raise ValueError(
                f"Registry name in 'registries:' block must be a non-empty string (got {name!r})"
            )
        if not isinstance(body, dict):
            raise ValueError(
                f"Registry {name!r} must be a mapping with at least 'url:' "
                f"(got {type(body).__name__})"
            )
        # Token trap: tokens must never appear in repo-tracked YAML files.
        if "token" in body:
            from ..core.remediation import REGISTRY_TOKEN_IN_MANIFEST
            from ..deps.registry.auth import registry_token_env_var

            raise ValueError(
                f"Registry {name!r}: 'token' must not appear in apm.yml. "
                f"Use the {registry_token_env_var(name)} environment variable, or "
                f"{REGISTRY_TOKEN_IN_MANIFEST.bind(name=name).clause()}."
            )
        # Reject any unknown keys to catch typos early.
        _reject_unknown_registry_keys(name, body, _REGISTRY_KEYS)
        url = body.get("url")
        error = registry_url_error(name, url, insecure=body.get("insecure"))
        if error is not None:
            raise ValueError(f"{error} (in {apm_yml_path})")
        registries_map[name] = url.strip()

    default_name: str | None = None
    if default_value is not None:
        if not isinstance(default_value, str) or not default_value.strip():
            raise ValueError(
                f"'registries.default' in {apm_yml_path} must be a non-empty "
                f"string naming one of the configured registries"
            )
        default_name = default_value.strip()
        if default_name not in registries_map:
            raise ValueError(
                f"'registries.default: {default_name}' refers to an "
                f"unconfigured registry. Configured: {sorted(registries_map.keys())}"
            )

    if not registries_map and default_name is None:
        return None, None

    return registries_map, default_name


def routes_unscoped_to_registry(dep: Any) -> bool:
    """True when *dep* is an unscoped shorthand a default registry would claim.

    Single source of truth for the routing predicate, shared with the install
    CLI's probe-skip gate (``should_skip_github_probe_for_dep``) so the two
    cannot drift apart.

    Objects that lack an ``is_local`` attribute are treated as local (returns
    False) -- fail-closed for unknown dep types. A marketplace declaration
    (``{name, marketplace}``) resolves through its catalog, which names its
    own registry and version, so the default registry never claims it (#5256).
    """
    if getattr(dep, "is_marketplace", False) is True:
        return False
    return getattr(dep, "source", None) not in {"git", "registry"} and not getattr(
        dep, "is_local", True
    )


def _route_unscoped_to_default_registry(
    dep_list: list,
    default_registry: str,
) -> None:
    """Route unscoped APM deps to *default_registry* in place.

    Two cases:
    * Object-form entries already parsed as ``source="registry"`` but with no
      ``registry_name`` (i.e. ``registry:`` key was omitted, caller relies on
      the project-level ``registries.default``).
    * String-shorthand entries with any ref — when a default registry is
      configured, all shorthands route there regardless of whether the ref
      looks like semver. A semver-shaped but malformed ref (e.g. ``^1.0``) is
      rejected later, at resolve time, so that read-only consumers of the
      manifest (``apm compile``, ``apm outdated``) are not aborted by a load.
      Use the explicit ``- git:`` object form to pin a dependency to Git when a
      default registry is active.
    """
    for dep in dep_list:
        if not isinstance(dep, DependencyReference):
            continue
        if dep.source == "registry" and dep.registry_name is None:
            dep.registry_name = default_registry
        elif routes_unscoped_to_registry(dep):
            if dep.reference:
                dep.source = "registry"
                dep.registry_name = default_registry
            else:
                raise ValueError(
                    f"no version constraint: '{dep.repo_url}' has no '#<version>' "
                    f"but would route to registry '{default_registry}'. "
                    f"Add a version selector (e.g. '{dep.repo_url}#1.0.0') or use "
                    f"'- git:' to keep this dependency on Git."
                )


# Top-level apm.yml keys this client understands. A key in this set must
# not produce an unknown-key warning. Includes fields parsed by sibling
# owners (policy, compilation, marketplace, lifecycle, executables) rather
# than stored on APMPackage. Keys matching ``x-[a-z][a-z0-9-]*`` are
# extensions, not members. ``source`` is a runtime field, not a manifest key.
_KNOWN_TOP_LEVEL_KEYS = frozenset(
    {
        "$schema",
        "name",
        "version",
        "description",
        "author",
        "license",
        "default_host",
        "target",
        "targets",
        "type",
        "scripts",
        "includes",
        "registries",
        "replace",
        "dependencies",
        "devDependencies",
        "compilation",
        "policy",
        "marketplace",
        # User manifest and root project only; the resolver refuses it in a
        # dependency (marketplace.user_manifest, #2903).
        "marketplaces",
        "allowExecutables",
        "executables",
        "lifecycle",
        # Consumed by plugin synthesis / Agent Plugin projection, not stored
        # as first-class APMPackage fields. Still known, so they must not warn.
        "homepage",
        "repository",
        "keywords",
        "tags",
        "build",
        "manifestVersion",
        "schemaVersion",
    }
)
_is_extension_key = is_extension_key


def _ascii_token(value: object) -> str:
    """Render a diagnostic token as printable ASCII."""
    text = value if isinstance(value, str) else str(value)
    return ascii(text)[1:-1]


# OpenAPM req-mf-021: reserved for v0.2; named as such, ignored, never fatal.
_RESERVED_V02_KEYS = frozenset({"workspaces"})


def _warn_unknown_manifest_keys(keys: list[str], manifest_path: Path) -> None:
    """Warn once, naming every ignored top-level key."""
    from ..utils.console import _rich_warning

    safe_path = _ascii_token(manifest_path.as_posix())
    for key in sorted(_RESERVED_V02_KEYS.intersection(keys)):
        _rich_warning(
            f"Top-level key '{key}' in {safe_path} is reserved for OpenAPM v0.2; "
            "its value is ignored in v0.1.",
            symbol="warning",
        )
    keys = [key for key in keys if key not in _RESERVED_V02_KEYS]
    if not keys:
        return
    safe_keys = ", ".join(_ascii_token(key) for key in keys)
    _rich_warning(
        f"Unknown top-level key(s) in {safe_path}: {safe_keys}. "
        "These keys were ignored. Rename each to match x-[a-z][a-z0-9-]* "
        "(for example x-custom-field) to keep it in the parsed manifest "
        "and the dependency lock entry, or remove it.",
        symbol="warning",
    )


def _collect_manifest_extensions(
    data: Mapping[str, Any],
    manifest_path: Path,
    warning_handler: Callable[[list[str], Path], None] | None = _warn_unknown_manifest_keys,
) -> dict[str, Any]:
    """Return req-ext-001 keys in declaration order and warn on other unknown keys.

    req-ext-003: extension values are not validated. Non-string keys are
    unknown, not extensions, and must not raise. The warning does not fail
    parse and does not relax manifest rewrite preservation (req-mf-006).
    """
    extensions: dict[str, Any] = {}
    unknown: list[str] = []
    for key, value in data.items():
        if _is_extension_key(key):
            extensions[str(key)] = value
            continue
        if isinstance(key, str) and key in _KNOWN_TOP_LEVEL_KEYS:
            continue
        unknown.append(key if isinstance(key, str) else str(key))
    if unknown and warning_handler is not None:
        warning_handler(unknown, manifest_path)
    return extensions


def _refuse_reserved_conflict_resolution(raw_deps: Mapping[str, Any], manifest: Path) -> None:
    """Refuse ``conflict_resolution: nest``, reserved for v0.2 (OpenAPM req-rs-013)."""
    if raw_deps.get("conflict_resolution") == "nest":
        raise ValueError(
            f"'dependencies.conflict_resolution: nest' in {_ascii_token(manifest.as_posix())} "
            "is reserved for OpenAPM v0.2 and cannot be installed (OpenAPM v0.1 "
            "Section 7.2, clause (3)). Remove the key or set it to 'intersection-pick'."
        )


def _iter_apm_dependency_lists(
    dependencies: dict[str, Any] | None,
    dev_dependencies: dict[str, Any] | None,
) -> Iterator[list[Any]]:
    """Yield each parsed ``dependencies['apm']`` / ``devDependencies['apm']`` list."""
    for bucket in (dependencies, dev_dependencies):
        if not bucket:
            continue
        apm_list = bucket.get("apm") if isinstance(bucket, dict) else None
        if isinstance(apm_list, list):
            yield apm_list


@dataclass
class APMPackage:
    """Represents an APM package with metadata."""

    name: str
    version: str
    description: str | None = None
    author: str | None = None
    license: str | None = None
    source: str | None = None  # Source location (for dependencies)
    resolved_commit: str | None = None  # Resolved commit SHA (for dependencies)
    dependencies: dict[str, list[DependencyReference | str | dict]] | None = (
        None  # Mixed types for APM/MCP/inline
    )
    dev_dependencies: dict[str, list[DependencyReference | str | dict]] | None = None
    scripts: dict[str, str] | None = None
    package_path: Path | None = None  # Local path to package
    # Absolute on-disk directory used to anchor relative ``local_path``
    # dependencies declared in this package's apm.yml (#857). For LOCAL deps
    # this is the *original* user source directory, not the apm_modules copy
    # -- so a transitive ``../sibling`` declared inside the original means
    # what a developer reading the file expects. For REMOTE deps it is the
    # clone location under apm_modules. For the root project it is the
    # project root.
    source_path: Path | None = None
    target: str | list[str] | None = (
        None  # Singular 'target:' field (legacy/CSV form). May coexist with `targets`
        # being None in apm.yml, but never both populated -- ConflictingTargetsError
        # is raised while parsing. Read by callers that only need a single value.
    )
    targets: list[str] | None = (
        None  # Plural 'targets:' field (canonical YAML-list form, #1335). Stored raw
        # so the install gate (mcp_integrator._gate_project_scoped_runtimes) can
        # re-validate via parse_targets_field with the same dict shape it sees from
        # raw apm.yml. None means the user did not declare 'targets:' at all.
    )
    canonical_targets: tuple[str, ...] = ()
    """Validated target names consumed by compile, install, and pack.

    ``target`` and ``targets`` remain compatibility projections of the
    author-facing spellings. Runtime consumers must use this tuple.
    """
    type: PackageContentType | None = (
        None  # Package content type: instructions, skill, hybrid, or prompts
    )
    includes: str | list[str] | None = None  # Include-only manifest: 'auto' or list of repo paths

    # Top-level ``registries:`` block per docs/proposals/registry-api.md §3.1.
    # Maps registry name -> base URL. None when no ``registries:`` block is present.
    registries: dict[str, str] | None = None
    # Value of ``registries.default:`` -- routes unscoped deps to this registry.
    default_registry: str | None = None
    # Value of ``default_host:`` -- the host shorthand dependencies in this
    # manifest resolve against (OpenAPM req-mf-019). None when omitted.
    default_host: str | None = None
    manifest_contract: str = "working-draft"

    # Top-level ``allowExecutables:`` block -- per-package approval for
    # executable primitives (hooks, MCP servers, bin/ executables).
    # Mirrors npm v12's ``allowScripts`` in ``package.json``.
    # Keys are package handles with pinned version; values map exec type
    # to boolean (e.g. ``{"owner/repo#v1.0": {"hooks": true}}``).
    allow_executables: dict[str, dict[str, bool]] | None = None
    agent_plugin: "AgentPlugin | None" = None
    codex_plugin: "CodexCompatibilityPlugin | None" = None
    # Vendor extension keys (``x-*``) from apm.yml, in declaration order.
    # Empty when the manifest declares none. Values are not interpreted.
    extensions: dict[str, Any] = field(default_factory=dict)

    # Root-only ``replace:`` block: typed replacement rules that redirect
    # upstream package identities to local checkouts or forks.  Only the
    # consumer root manifest owns these rules; dependency manifests must
    # not declare them (enforced by the resolver, not the parser).
    # ``None`` means the key was absent; ``[]`` means it was present but empty.
    replace_rules: "list[ReplacementRule] | None" = None

    # ``marketplaces:`` map (#2903 D3). Counts only in the user manifest and
    # the root project; the resolver refuses it in a dependency. ``None``
    # means the key was absent; ``()`` means present but empty.
    marketplaces: "tuple[DeclaredMarketplace, ...] | None" = None

    target_declaration: ManifestTargetDeclaration | None = field(
        default=None, repr=False, compare=False
    )
    """Owner of the authored ``target:`` / ``targets:`` declaration."""

    def __post_init__(self) -> None:
        """Derive the target declaration and canonical projection for direct constructions."""
        if self.target_declaration is None:
            self.target_declaration = ManifestTargetDeclaration(
                tuple(
                    (key, value)
                    for key, value in (("target", self.target), ("targets", self.targets))
                    if value is not None
                ),
                self.source_path,
            )
        if self.canonical_targets:
            return
        raw_targets: list[str] = []
        if self.targets is not None:
            raw_targets.extend(self.targets)
        elif isinstance(self.target, list):
            raw_targets.extend(self.target)
        elif isinstance(self.target, str):
            raw_targets.append(self.target)
        self.canonical_targets = canonical_target_names(raw_targets)

    @property
    def vendor_targets(self) -> tuple[str, ...]:
        """Declared ``x-<vendor>-<name>`` targets (req-tg-004); never deployed."""
        declaration = self.target_declaration
        return declaration.vendor_targets if declaration is not None else ()

    @classmethod
    def _parse_dependency_dict(cls, raw_deps: dict, label: str = "") -> dict:
        """Parse a dependencies or devDependencies dict from apm.yml.

        Args:
            raw_deps: Raw dict mapping dep type -> list of entries.
            label: Prefix for error messages (e.g. "dev " for devDependencies).
        """
        from .dependency.mcp import MCPDependency
        from .dependency.reference import DependencyReference

        parsed: dict = {}
        for dep_type, dep_list in raw_deps.items():
            if not isinstance(dep_list, list):
                continue
            if dep_type == "apm":
                parsed_deps: list = []
                for dep_entry in dep_list:
                    if isinstance(dep_entry, str):
                        try:
                            parsed_deps.append(DependencyReference.parse(dep_entry))
                        except ValueError as e:
                            from ..utils.credential_rendering import redact_source_echo

                            shown = redact_source_echo(dep_entry, dep_entry)
                            reason = redact_source_echo(str(e), dep_entry)
                            raise ValueError(f"Invalid {label}APM dependency '{shown}': {reason}")  # noqa: B904
                    elif isinstance(dep_entry, dict):
                        try:
                            parsed_deps.append(DependencyReference.parse_from_dict(dep_entry))
                        except ValueError as e:
                            from ..utils.credential_rendering import redact_source_echo

                            strings = [v for v in dep_entry.values() if isinstance(v, str)]
                            shown = {
                                key: redact_source_echo(value, value)
                                if isinstance(value, str)
                                else value
                                for key, value in dep_entry.items()
                            }
                            reason = str(e)
                            for value in strings:
                                reason = redact_source_echo(reason, value)
                            raise ValueError(f"Invalid {label}APM dependency {shown}: {reason}")  # noqa: B904
                parsed[dep_type] = parsed_deps
            elif dep_type == "mcp":
                parsed_mcp: list = []
                for dep in dep_list:
                    if isinstance(dep, str):
                        parsed_mcp.append(MCPDependency.from_string(dep))
                    elif isinstance(dep, dict):
                        try:
                            parsed_mcp.append(MCPDependency.from_dict(dep))
                        except ValueError as e:
                            raise ValueError(f"Invalid {label}MCP dependency: {e}")  # noqa: B904
                parsed[dep_type] = parsed_mcp
            elif dep_type == "lsp":
                from .dependency.lsp import LSPDependency as LSPDep

                parsed_lsp: list = []
                for dep in dep_list:
                    if isinstance(dep, str):
                        parsed_lsp.append(LSPDep.from_string(dep))
                    elif isinstance(dep, dict):
                        try:
                            parsed_lsp.append(LSPDep.from_dict(dep))
                        except ValueError as e:
                            raise ValueError(f"Invalid {label}LSP dependency: {e}")  # noqa: B904
                parsed[dep_type] = parsed_lsp
            else:
                parsed[dep_type] = [dep for dep in dep_list if isinstance(dep, (str, dict))]
        return parsed

    @classmethod
    def _parse_dependency_sections(cls, data: dict, source_manifest: Path) -> tuple:
        """Parse ``dependencies`` and ``devDependencies`` from manifest data."""
        dependencies = None
        raw_deps = data.get("dependencies")
        if raw_deps is not None:
            if not isinstance(raw_deps, dict):
                raise ValueError(
                    f"Invalid 'dependencies' in {source_manifest}: expected a mapping "
                    f"with 'apm:' and/or 'mcp:' keys, got {type(raw_deps).__name__}. "
                    "Use the structured format:\n"
                    "  dependencies:\n"
                    "    apm:\n"
                    "      - owner/repo"
                )
            _refuse_reserved_conflict_resolution(raw_deps, source_manifest)
            dependencies = cls._parse_dependency_dict(raw_deps, label="")

        # Parse devDependencies (same structure as dependencies)
        dev_dependencies = None
        raw_dev_deps = data.get("devDependencies")
        if raw_dev_deps is not None:
            if not isinstance(raw_dev_deps, dict):
                raise ValueError(
                    f"Invalid 'devDependencies' in {source_manifest}: expected a mapping "
                    f"with 'apm:' and/or 'mcp:' keys, got {type(raw_dev_deps).__name__}. "
                    "Use the structured format:\n"
                    "  devDependencies:\n"
                    "    apm:\n"
                    "      - owner/repo"
                )
            dev_dependencies = cls._parse_dependency_dict(raw_dev_deps, label="dev ")
        return dependencies, dev_dependencies

    @classmethod
    def from_mapping(
        cls,
        manifest_data: Mapping[str, Any],
        *,
        package_path: Path,
        source_path: Path | None = None,
        manifest_path: Path | None = None,
        create_config: bool = True,
        warning_handler: Callable[[list[str], Path], None] | None = _warn_unknown_manifest_keys,
        warn_deprecated: bool = True,
    ) -> "APMPackage":
        """Construct a package under its manifest contract's unknown-field rule.

        Arguments and errors are those of :meth:`_interpret_mapping`.
        """
        from .manifest_contract import interpreting_manifest

        with interpreting_manifest(manifest_data):
            return cls._interpret_mapping(
                manifest_data,
                package_path=package_path,
                source_path=source_path,
                manifest_path=manifest_path,
                create_config=create_config,
                warning_handler=warning_handler,
                warn_deprecated=warn_deprecated,
            )

    @classmethod
    def _interpret_mapping(
        cls,
        manifest_data: Mapping[str, Any],
        *,
        package_path: Path,
        source_path: Path | None,
        manifest_path: Path | None,
        create_config: bool,
        warning_handler: Callable[[list[str], Path], None] | None,
        warn_deprecated: bool,
    ) -> "APMPackage":
        """Construct a package from already interpreted manifest data.

        This is the public construction owner for manifest semantics. File
        loaders and compatibility adapters must interpret their source format,
        then delegate here rather than rebuilding dependency, registry, target,
        executable, and content-type parsing independently.

        Args:
            manifest_data: Interpreted manifest mapping.
            package_path: Directory containing the package content.
            source_path: Optional absolute directory used to anchor relative
                ``local_path`` dependencies.
            manifest_path: Source manifest path used in diagnostics. Defaults
                to ``package_path / "apm.yml"``.
            create_config: When false, missing user config is read as defaults
                without creating ``~/.apm/config.json``.
            warning_handler: Receives unknown keys and their manifest path.
                Defaults to a terminal warning. Use ``None`` for a prospective
                parse whose source manifest is diagnosed separately.
            warn_deprecated: Warn once per process when *manifest_path* is
                the consumer manifest and uses a deprecated key.

        Returns:
            A package with all compatibility projections populated.

        Raises:
            ValueError: If interpreted manifest fields are invalid.
        """
        from apm_cli.utils.realpath import resolve_path

        data = dict(manifest_data)
        from apm_cli.deps.plugin_parser import resolve_plugin_root_placeholders

        # MCP and LSP declarations keep the authored ${CLAUDE_PLUGIN_ROOT}: it is
        # bound below and rendered per target, so recorded state is portable.
        for dependency_key in ("dependencies", "devDependencies"):
            group = data.get(dependency_key)
            if isinstance(group, dict):
                data[dependency_key] = {
                    kind: (
                        entries
                        if kind in ("mcp", "lsp")
                        else resolve_plugin_root_placeholders(entries, package_path)
                    )
                    for kind, entries in group.items()
                }
            elif group is not None:
                data[dependency_key] = resolve_plugin_root_placeholders(group, package_path)
        from apm_cli.core.scope import manifest_file

        source_manifest = manifest_path or manifest_file(package_path)
        resolved_source = resolve_path(source_path) if source_path is not None else None

        from .manifest_contract import (
            announce_newer_manifest_contract,
            negotiate_manifest_contract,
        )

        manifest_contract = negotiate_manifest_contract(data)
        if announce_newer_manifest_contract(data, source_manifest):
            # A newer OpenAPM minor may define keys this APM does not know;
            # forward compatibility ignores and keeps them without a warning.
            warning_handler = None

        # Required fields
        if "name" not in data:
            raise ValueError("Missing required field 'name' in apm.yml")
        if "version" not in data:
            raise ValueError("Missing required field 'version' in apm.yml")
        if not isinstance(data["name"], str) or not data["name"].strip():
            raise ValueError("Invalid apm.yml identity: 'name' must be a non-empty string")
        if not isinstance(data["version"], str) or not data["version"].strip():
            raise ValueError("Invalid apm.yml identity: 'version' must be a non-empty string")

        # Top-level ``registries:`` block per design §3.1.
        registries, default_registry = _parse_registries_block(
            data,
            source_manifest,
            manifest_contract,
            create_config=create_config,
        )

        # ``default_host:`` (OpenAPM req-mf-019): shorthand dependencies in
        # this manifest resolve against it instead of the implementation
        # default (GITHUB_HOST or github.com).
        from .dependency.manifest_host import manifest_host_scope_for

        with manifest_host_scope_for(data) as manifest_default_host:
            dependencies, dev_dependencies = cls._parse_dependency_sections(data, source_manifest)

        from ..deps.plugin_root_render import bind_plugin_roots

        for parsed_group in (dependencies, dev_dependencies):
            for kind in ("mcp", "lsp"):
                bind_plugin_roots((parsed_group or {}).get(kind), package_path)

        # Merge user/policy registry URLs and config.json default routing.
        from ..deps.registry.config_loader import (
            resolve_effective_registries,
            user_registry_config_path,
        )

        project_registries = registries
        registries, default_registry = resolve_effective_registries(
            registries,
            default_registry,
            create_config=create_config,
        )
        if registries or default_registry:
            from ..deps.registry.feature_gate import require_package_registry_enabled

            user_source = None
            if not project_registries:
                user_source = user_registry_config_path(create_config=create_config)
            require_package_registry_enabled(
                "Registry configuration",
                create_config=create_config,
                config_source=str(user_source) if user_source else None,
            )

        # Route unscoped deps to the effective default registry when configured.
        if default_registry:
            for dep_list in _iter_apm_dependency_lists(dependencies, dev_dependencies):
                _route_unscoped_to_default_registry(dep_list, default_registry)

        # Parse allowExecutables block (npm v12-style approval gate).
        from ..security.executables import parse_allow_executables

        allow_executables = parse_allow_executables(data)

        # Parse package content type
        pkg_type = None
        if "type" in data and data["type"] is not None:
            type_value = data["type"]
            if not isinstance(type_value, str):
                raise ValueError(
                    f"Invalid 'type' field: expected string, got {type(type_value).__name__}"
                )
            try:
                pkg_type = PackageContentType.from_string(type_value)
            except ValueError as e:
                raise ValueError(f"Invalid 'type' field in apm.yml: {e}")  # noqa: B904

        # Parse includes (auto-publish opt-in): either the literal "auto" or a list of repo paths
        includes = None
        if "includes" in data and data["includes"] is not None:
            includes_value = data["includes"]
            if isinstance(includes_value, str):
                if includes_value != "auto":
                    raise ValueError("'includes' must be 'auto' or a list of strings")
                includes = "auto"
            elif isinstance(includes_value, list):
                if not all(isinstance(item, str) for item in includes_value):
                    raise ValueError("'includes' must be 'auto' or a list of strings")
                includes = list(includes_value)
            else:
                raise ValueError("'includes' must be 'auto' or a list of strings")

        # The declaration owner validates ``target:`` with the --target
        # vocabulary and ``targets:`` with the manifest vocabulary, and rejects
        # a manifest that declares both.
        target_declaration = ManifestTargetDeclaration.from_manifest(
            data, source_manifest, warn_deprecated=warn_deprecated
        )
        selection = target_declaration.selection
        target_value = selection if target_declaration.spelling == "target" else None
        targets_value = selection if target_declaration.spelling == "targets" else None
        canonical_targets = target_declaration.canonical

        extensions = _collect_manifest_extensions(data, source_manifest, warning_handler)

        from ..marketplace.user_manifest import validate_marketplaces_declaration

        marketplaces = validate_marketplaces_declaration(data, source_manifest)

        # Parse root-owned ``replace:`` block.  Only present in the consumer
        # root manifest; dependency manifests should not declare it (enforced
        # by the resolver, not here).  Parsing errors are raised as ValueError
        # to match existing manifest-key error handling.
        #
        # Contract gate (D3): when ``replace`` is present (including empty list),
        # require the source-replacements-v1 ``$schema`` so that old readers
        # (>=v0.33) reject the manifest before touching managed files.
        # Schema-less/released contracts are unchanged otherwise.
        replace_rules: list[ReplacementRule] | None = None
        raw_replace = data.get("replace")
        if raw_replace is not None:
            from .manifest_contract import (
                SOURCE_REPLACEMENTS_V1_SCHEMA_URI,
                ManifestContract,
            )

            if manifest_contract not in (ManifestContract.SOURCE_REPLACEMENTS_V1,):
                raise ValueError(
                    "'replace' requires the source-replacements-v1 manifest contract. "
                    "Add this to your apm.yml:\n"
                    f'  $schema: "{SOURCE_REPLACEMENTS_V1_SCHEMA_URI}"'
                )

            from .dependency.replacement import (
                ReplacementConfigError,
                parse_replace_block,
            )

            try:
                replace_rules = parse_replace_block(raw_replace)
            except ReplacementConfigError as exc:
                raise ValueError(str(exc)) from exc

        result = cls(
            name=data["name"],
            version=data["version"],
            description=data.get("description"),
            author=data.get("author"),
            license=data.get("license"),
            dependencies=dependencies,
            dev_dependencies=dev_dependencies,
            scripts=data.get("scripts"),
            package_path=package_path,
            source_path=resolved_source,
            target=target_value,
            targets=targets_value,
            canonical_targets=canonical_targets,
            target_declaration=target_declaration,
            type=pkg_type,
            includes=includes,
            registries=registries,
            default_registry=default_registry,
            default_host=manifest_default_host,
            manifest_contract=manifest_contract.value,
            allow_executables=allow_executables,
            extensions=extensions,
            replace_rules=replace_rules,
            marketplaces=marketplaces,
        )
        return result

    @classmethod
    def from_apm_yml(
        cls,
        apm_yml_path: Path,
        source_path: Path | None = None,
        *,
        create_config: bool = True,
    ) -> "APMPackage":
        """Load an APM package from an ``apm.yml`` file.

        Results are cached by ``(resolved apm.yml path, resolved source_path,
        create_config)`` for the lifetime of the process. ``source_path`` is
        part of the cache identity so two logical loads of the same file with
        different anchors for relative ``local_path`` dependencies each get
        their own package instance.
        """
        from apm_cli.utils.realpath import resolve_path

        # The one existence check is a stat: the file's identity comes with it.
        try:
            ident = _identity(apm_yml_path.stat())
        except (FileNotFoundError, NotADirectoryError):
            raise FileNotFoundError(f"apm.yml not found: {apm_yml_path}") from None

        resolved = resolve_path(apm_yml_path)
        resolved_source = resolve_path(source_path) if source_path is not None else None
        cache_key = (resolved, resolved_source, create_config)
        cached = _apm_yml_cache.get(cache_key)
        if cached is not None:
            return cached

        # Snapshot BEFORE reading the file: if an invalidation lands while
        # this thread parses (a concurrent rewrite of the manifest), the
        # insert below is skipped so pre-rewrite bytes cannot re-poison
        # the cache. The name and file identity are registered as in flight under
        # the same lock, so a writer of this file bumps the generation (#6826). The
        # generation is part of the fill key, so a caller that arrives after a clear
        # never joins a fill started before it (#5838).
        markers = [os.path.normcase(resolved.name)] + ([ident] if ident is not None else [])
        with _apm_yml_cache_lock:
            _apm_yml_read_names.update(
                {os.path.normcase(apm_yml_path.name), os.path.normcase(resolved.name)}
            )
            generation_snapshot = _apm_yml_cache_generation
            for marker in markers:
                _apm_yml_in_flight[marker] = _apm_yml_in_flight.get(marker, 0) + 1
        fills = _apm_yml_flight()
        stored = False
        try:
            claim = fills.claim((generation_snapshot, cache_key))
            if claim.shared:
                return claim.answer
            try:
                cached = _apm_yml_cache.get(cache_key)
                if cached is not None:
                    fills.release(claim, cached, share=True)
                    return cached
                from .manifest_io import load_manifest

                # A DuplicateManifestKeyError (ValueError) propagates as-is: its
                # message already names the file, key and lines.
                try:
                    data = load_manifest(apm_yml_path)
                except yaml.YAMLError as e:
                    raise ValueError(f"Invalid YAML format in {apm_yml_path}: {e}")  # noqa: B904

                if not isinstance(data, dict):
                    raise ValueError(f"apm.yml must contain a YAML object, got {type(data)}")

                result = cls.from_mapping(
                    data,
                    package_path=apm_yml_path.parent,
                    source_path=resolved_source,
                    manifest_path=apm_yml_path,
                    create_config=create_config,
                )
                with _apm_yml_cache_lock:
                    # A nested same-key parse inside its own fill stays local.
                    stored = _apm_yml_cache_generation == generation_snapshot
                    if stored and claim.role != "nested":
                        _apm_yml_cache[cache_key] = result
                        if ident is not None:
                            _apm_yml_cache_ids[cache_key] = ident
            finally:
                if not stored:  # an error or a stale generation: waiters parse again
                    fills.release(claim)
            fills.release(claim, result, share=True)
        finally:
            with _apm_yml_cache_lock:
                for marker in markers:
                    left = _apm_yml_in_flight[marker] - 1
                    if left:
                        _apm_yml_in_flight[marker] = left
                    else:
                        del _apm_yml_in_flight[marker]
        return result

    def get_apm_dependencies(self) -> list[DependencyReference]:
        """Get list of APM dependencies."""
        if not self.dependencies or "apm" not in self.dependencies:
            return []
        # Filter to only return DependencyReference objects
        return [dep for dep in self.dependencies["apm"] if isinstance(dep, DependencyReference)]

    def get_mcp_dependencies(self) -> list["MCPDependency"]:
        """Get list of MCP dependencies."""
        if not self.dependencies or "mcp" not in self.dependencies:
            return []
        return [
            dep for dep in (self.dependencies.get("mcp") or []) if isinstance(dep, MCPDependency)
        ]

    def has_apm_dependencies(self) -> bool:
        """Check if this package has APM dependencies."""
        return bool(self.get_apm_dependencies())

    def get_dev_apm_dependencies(self) -> list[DependencyReference]:
        """Get list of dev APM dependencies."""
        if not self.dev_dependencies or "apm" not in self.dev_dependencies:
            return []
        return [dep for dep in self.dev_dependencies["apm"] if isinstance(dep, DependencyReference)]

    def get_dev_mcp_dependencies(self) -> list["MCPDependency"]:
        """Get list of dev MCP dependencies."""
        if not self.dev_dependencies or "mcp" not in self.dev_dependencies:
            return []
        return [
            dep
            for dep in (self.dev_dependencies.get("mcp") or [])
            if isinstance(dep, MCPDependency)
        ]

    def get_all_apm_dependencies(self) -> list[DependencyReference]:
        """Get production and dev APM dependencies in manifest order."""
        return self.get_apm_dependencies() + self.get_dev_apm_dependencies()

    def has_any_apm_dependencies(self) -> bool:
        """Check if this package has any APM dependencies (prod or dev)."""
        return bool(self.get_apm_dependencies() or self.get_dev_apm_dependencies())

    def get_all_mcp_dependencies(self) -> list["MCPDependency"]:
        """Get production and dev MCP dependencies in manifest order."""
        return self.get_mcp_dependencies() + self.get_dev_mcp_dependencies()

    def get_lsp_dependencies(self) -> list["LSPDependency"]:
        """Get list of LSP dependencies."""
        if not self.dependencies or "lsp" not in self.dependencies:
            return []
        return [
            dep for dep in (self.dependencies.get("lsp") or []) if isinstance(dep, LSPDependency)
        ]

    def get_dev_lsp_dependencies(self) -> list["LSPDependency"]:
        """Get list of dev LSP dependencies."""
        if not self.dev_dependencies or "lsp" not in self.dev_dependencies:
            return []
        return [
            dep
            for dep in (self.dev_dependencies.get("lsp") or [])
            if isinstance(dep, LSPDependency)
        ]


def canonical_package_targets(package: object) -> tuple[str, ...]:
    """Return canonical targets for packages and compatibility stand-ins.

    A package declaring both ``target`` and ``targets`` raises
    ConflictingTargetsError instead of degrading to either key.
    """
    declaration = package_target_declaration(package)
    if len(declaration.fields) > 1:
        _ = declaration.selection
    canonical = getattr(package, "canonical_targets", ())
    if isinstance(canonical, (tuple, list)) and canonical:
        return tuple(canonical)
    plural = getattr(package, "targets", None)
    if isinstance(plural, list) and plural:
        return canonical_target_names(plural)
    singular = getattr(package, "target", None)
    values = singular if isinstance(singular, list) else [singular]
    return canonical_target_names(name for name in values if isinstance(name, str) and name)


def canonical_package_target_config(package: object) -> dict[str, object]:
    """Project canonical targets into the compatibility config shape.

    The projection is canonical and lossy: ``vscode`` becomes ``copilot``.
    MCP destination fidelity (``.vscode/mcp.json``) comes from the
    spelling-preserving ``selection`` that builds the effective target
    decision, which MCP and LSP installs consult before this config.

    Conflicting singular and plural fields remain present so the canonical
    parser can reject the authoring error before any MCP write.
    """
    plural = getattr(package, "targets", None)
    singular = getattr(package, "target", None)
    if isinstance(plural, list) and isinstance(singular, (str, list)):
        return {"target": singular, "targets": list(plural)}
    canonical = canonical_package_targets(package)
    if not canonical:
        return {}
    if isinstance(package, APMPackage):
        if package_target_declaration(package).selection == _LEGACY_ALL_TARGET:
            # Singular ``all`` leaves MCP/LSP runtime selection unrestricted;
            # projecting it as ``targets: [all]`` would claim it was omitted.
            return {}
        return {"targets": list(canonical)}
    if isinstance(plural, list):
        return {"targets": list(canonical)}
    if isinstance(singular, str) and len(canonical) == 1:
        return {"target": singular}
    return {"targets": list(canonical)}


def _declared_package_field(package: object, name: str) -> Any:
    """Read a stand-in package field without treating MagicMock attrs as set."""
    try:
        attrs = vars(package)
    except TypeError:
        attrs = {}
    if name in attrs:
        return attrs[name]
    value = getattr(package, name, None)
    if type(value).__module__ == "unittest.mock":
        return None
    return value


def package_target_declaration(package: object) -> ManifestTargetDeclaration:
    """Return the target declaration of a parsed package or a stand-in."""
    if package is None:
        return ManifestTargetDeclaration()
    if isinstance(package, APMPackage) and package.target_declaration is not None:
        return package.target_declaration
    return ManifestTargetDeclaration(
        tuple(
            (key, value)
            for key in _MANIFEST_TARGET_KEYS
            if (value := _declared_package_field(package, key)) is not None
        )
    )


def package_target_selection(package: object) -> str | list[str] | None:
    """Return the declared target selection handed to target decisions."""
    return package_target_declaration(package).selection


@dataclass
class PackageInfo:
    """Information about a downloaded/installed package."""

    package: APMPackage
    install_path: Path
    resolved_reference: ResolvedReference | None = None
    installed_at: str | None = None  # ISO timestamp
    dependency_ref: DependencyReference | None = (
        None  # Original dependency reference for canonical string
    )
    package_type: PackageType | None = None  # APM_PACKAGE, CLAUDE_SKILL, or HYBRID
    root_local_project_root: Path | None = None
    # Source root in the deployment output frame: live for replayed dependencies
    # (paired with deployment_frame), scratch for the replayed self-entry.
    deployment_package_root: Path | None = None
    # (replay output root, live deploy root): audit replay renders links live (#3901)
    deployment_frame: tuple[Path, Path] | None = None
    # The lockfile's deployed files for a replayed dependency (#5343).
    replay_recorded_files: frozenset[str] = frozenset()
    local_bundle_id: str | None = None  # Set only for a local bundle's hook view (#3700)
    local_bundle_approval: str | None = None  # The key that admitted those hooks (#4027)
    # Verbatim licence copies APM added after materialization (#3556); see
    # apm_cli.deps.carried_license. Empty when nothing was carried.
    carried_licenses: tuple[Any, ...] = ()
    # Skill set the lock fixes for this install (#5990): ``None`` when the
    # package is not locked (skills are discovered), ``{}`` for a lock row
    # without ``skill_paths`` (the legacy lookup), else the recorded
    # ``{name: subpath}`` map replayed without walking.
    locked_skill_paths: dict[str, str] | None = None
    # Whether the content equals this dependency's apm.lock.yaml row (#6261):
    # ``None`` when unknown (the root project), set by the install template.
    matches_lock_row: bool | None = None

    def get_canonical_dependency_string(self) -> str:
        """Get the canonical dependency string for this package.

        Used for orphan detection - this is the unique identifier as stored in apm.yml.
        For virtual packages, includes the full path (e.g., owner/repo/collections/name).
        For regular packages, just the repo URL (e.g., owner/repo).

        Returns:
            str: Canonical dependency string, or package source/name as fallback
        """
        if self.dependency_ref:
            return self.dependency_ref.get_canonical_dependency_string()
        # Fallback to package source or name
        return self.package.source or self.package.name or "unknown"

    def get_primitives_path(self) -> Path:
        """Get path to the .apm directory for this package."""
        return self.install_path / ".apm"

    def has_primitives(self) -> bool:
        """Check if the package has any primitives."""
        plugin = self.package.agent_plugin
        if plugin is not None and (plugin.components.skills or plugin.components.mcp_servers):
            return True

        apm_dir = self.get_primitives_path()
        if apm_dir.exists():
            # Check for any primitive files in .apm/ subdirectories
            for primitive_type in [
                "instructions",
                "agents",
                "contexts",
                "prompts",
                "hooks",
            ]:
                primitive_dir = apm_dir / primitive_type
                if primitive_dir.exists() and any(primitive_dir.iterdir()):
                    return True

        # Also check hooks/ at package root (Claude-native convention)
        hooks_dir = self.install_path / "hooks"
        if hooks_dir.exists() and any(hooks_dir.glob("*.json")):  # noqa: SIM103
            return True

        return False


def build_installed_package_info(
    dep_ref: DependencyReference, apm_modules_dir: Path
) -> PackageInfo | None:
    """Build a ``PackageInfo`` for a dependency that is still installed on disk.

    Shared by callers that re-integrate primitives from remaining
    dependencies after some other package is removed -- e.g. ``apm
    uninstall``'s post-removal re-sync and ``apm prune``'s hook
    reconciliation (see ``HookIntegrator.reconcile_after_removal``).
    Returns ``None`` when the dependency's install directory is missing
    or fails manifest validation, so callers can skip it rather than
    fail the broader re-integration pass.
    """
    install_path = dep_ref.get_install_path(apm_modules_dir)
    if not install_path.exists():
        return None

    result = validate_apm_package(install_path)
    package = result.package if result and result.package else None
    if not package:
        return None

    return PackageInfo(
        package=package,
        install_path=install_path,
        dependency_ref=dep_ref,
        package_type=result.package_type if result else None,
    )


def surviving_dependency_refs_for_reintegration(
    apm_package: "APMPackage",
    project_root: Path,
    *,
    lockfile: "LockFile | None" = None,
) -> list[DependencyReference]:
    """Return packages still present after removal, for clear+rebuild.

    Prefer lockfile package dependencies (direct *and* transitive,
    excluding the virtual ``"."`` self-entry). Callers that already hold
    a post-removal in-memory lockfile (``apm uninstall``) must pass it
    explicitly -- the on-disk lockfile is still stale until uninstall
    writes it. When *lockfile* is omitted, the on-disk lockfile under
    *project_root* is loaded (safe for ``apm prune``, which writes the
    lockfile before hook reconciliation).

    Falls back to ``apm_package.get_all_apm_dependencies()`` (manifest
    directs only) when no lockfile is available.
    """
    # Deferred: LockFile imports DependencyReference from this module.
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path

    resolved = lockfile
    lockfile_source = "caller-provided"
    if resolved is None:
        lockfile_source = "on-disk"
        resolved = LockFile.read(get_lockfile_path(project_root))
    if resolved is not None:
        deps = [dep.to_dependency_ref() for dep in resolved.get_package_dependencies()]
        _log.debug(
            "Survivor set for re-integration: %d package(s) from %s lockfile",
            len(deps),
            lockfile_source,
        )
        return deps
    deps = list(apm_package.get_all_apm_dependencies())
    _log.debug(
        "Survivor set for re-integration: %d package(s) from manifest fallback "
        "(lockfile unavailable)",
        len(deps),
    )
    return deps
