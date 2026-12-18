"""The executable surfaces a journey step leaves deployed, and the ones its gates allow (#6372).

I4 (gate monotonicity) asks that nothing stays deployed that the current
approvals and policy do not allow. A journey observation therefore records,
from durable state only (files on disk, never output text):

* the executable surfaces the project holds: hook files, each hook entry in
  the shared hook configs and each MCP server entry in the project MCP config
  of every registered MCP adapter (read through the adapter itself, so
  OpenCode's v2 ``mcp.servers`` layout and Antigravity's
  ``.agents/mcp_config.json`` are covered);
* the owner of each, read from the lock rows, the root ``apm.yml``
  ``dependencies.mcp`` block (each server under its adapter's native key,
  ``install/mcp/ownership._native_config_key``) and a hook entry's
  ``_apm_source`` marker (inline or in its ``apm-hooks.json`` sidecar,
  consumed one record per entry as
  ``hook_ownership.reinject_apm_source_from_sidecar`` does; a root-local
  ``_local/<name>`` marker is the project's own). An executable nothing
  attributes is unowned;
* the item each surface deploys: the hook source file
  (``trust_fingerprint.hook_item_key``) behind a per-file hook, or every
  hook source of the package for the target when a shared entry cannot name
  one; the declared server behind an MCP entry.

The allowed set keeps the surfaces whose owner the active gates admit, decided
by the production owners themselves, never a reimplementation:

* hooks: ``security/trust.admit`` on ``trust.hook_subject`` per source item
  (a surface whose source is not unique is admitted only if every candidate
  is), over the production ``ExecTrustContext`` (project ``executables`` or the
  ``allowExecutables`` alias, the personal ``$APM_HOME/config.json`` layer and
  the resolved org policy);
* MCP: ``security/trust.McpAdmission`` on its own ``subject`` for the
  package's declaration (gating, depth and transitive trust as install sees
  them);
* dependencies: ``policy/matcher.check_dependency_allowed`` under a blocking
  org policy.

An unowned executable is never admitted in a governed project: the trust
context's gate is on, the org policy blocks, or the fetch fails closed
(``fetch_failure: block``). A project with no executable on disk observes an
empty set.
"""

from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Iterator, Mapping
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest import mock

import yaml

from apm_cli.deps.lockfile import LockFile

PROJECT = "<project>"
UNOWNED = "<unowned>"

# Hook files one package owns, one per file, and the target that writes them.
_HOOK_FILES: Mapping[str, str] = {".github/hooks/*.json": "copilot", ".kiro/hooks/*": "kiro"}
# Shared configs whose hook entries sit under an event container, and their target.
_NAMED_CONTAINERS = "*"
_APM_CONTAINER = "apm"
_HOOK_CONFIGS: Mapping[str, tuple[str, str]] = {
    ".claude/settings.json": ("hooks", "claude"),
    ".gemini/settings.json": ("hooks", "gemini"),
    ".cursor/hooks.json": ("hooks", "cursor"),
    ".codex/hooks.json": ("hooks", "codex"),
    ".windsurf/hooks.json": ("hooks", "windsurf"),
    # Antigravity reads every top-level container but ``version``
    # (hook_native_formats.inspect_native_hooks, named_containers); APM writes ``apm``.
    ".agents/hooks.json": (_NAMED_CONTAINERS, "antigravity"),
}
_SIDECAR = "apm-hooks.json"
_MARKER = "_apm_source"


@dataclass(frozen=True)
class Surface:
    """One deployed executable, its type, the owners attributed to it and its items."""

    kind: str  # hooks | mcp (the executables-gate type)
    where: str  # project-relative path, plus ":<server>" or "#<event>/<entry>"
    owners: frozenset[str]
    # Hook source item keys (all must be admitted), or the declared MCP server names.
    items: frozenset[str] = frozenset()

    @property
    def id(self) -> str:
        return f"{self.kind.rstrip('s')}:{self.where}@{','.join(sorted(self.owners))}"


@dataclass(frozen=True)
class Gates:
    """The production trust context and org policy that decide admission for one project."""

    project: Path
    trust: Any  # security.executables.ExecTrustContext
    policies: tuple[Any, ...]  # policy.schema.ApmPolicy, this project's resolved org policy
    lock: LockFile | None
    governed: bool
    # The registry server documents the world serves, by name (durable fixture data).
    registry: Mapping[str, Mapping] = field(default_factory=dict)
    # An unusable APM_POLICY_SOURCE selection blocks every command: nothing is admitted.
    blocked: bool = False

    def registry_entry(self, declaration: Any) -> dict[str, Any] | None:
        """The stable registry entry *declaration* deploys from, as
        ``security.trust.resolve_registry_entry`` shapes it, or ``None`` when unknown."""
        document = self.registry.get(str(declaration.name))
        if not isinstance(document, Mapping):
            return None
        stable = ("name", "version", "packages", "remotes")  # resolve_registry_entry's keys
        return {key: copy.deepcopy(document[key]) for key in stable if key in document}

    def admits(self, owner: str, surface: Surface) -> bool:
        if self.blocked:
            return False
        if owner == UNOWNED:
            return not self.governed
        if owner == PROJECT:
            return True
        dependency = self.lock.dependencies.get(owner) if self.lock is not None else None
        if dependency is None or not self._dependency_allowed(dependency):
            return False
        if surface.kind == "mcp":
            return self._mcp_admits(dependency, surface)
        return self._hooks_admit(dependency, surface)

    def _dependency_allowed(self, dependency: Any) -> bool:
        from apm_cli.policy.matcher import check_dependency_allowed

        reference = dependency.to_dependency_ref()
        return all(
            check_dependency_allowed(reference, policy.dependencies)[0]
            for policy in self.policies
            if policy.enforcement == "block"
        )

    def _hooks_admit(self, dependency: Any, surface: Surface) -> bool:
        from apm_cli.security.executables import locked_dependency_approval_keys
        from apm_cli.security.trust import admit, hook_subject

        keys = locked_dependency_approval_keys(dependency)
        root = install_path(self.project, dependency)
        sources = {_hook_key(root, path): path for path in _hook_sources(root, None)}
        items = surface.items or frozenset(sources)
        if not items:
            return not self.trust.gate_enabled
        return all(
            item in sources and admit(self.trust, hook_subject(keys, root, sources[item])).allowed
            for item in items
        )

    def _mcp_admits(self, dependency: Any, surface: Surface) -> bool:
        from apm_cli.security.executables import locked_dependency_approval_keys
        from apm_cli.security.trust import McpAdmission

        policy = self.policies[0] if self.policies else None
        admission = McpAdmission(
            self.trust, registry_resolver=self.registry_entry, org_policy=lambda: policy
        )
        keys = locked_dependency_approval_keys(dependency)
        declarations = _mcp_declarations(install_path(self.project, dependency))
        found = [declarations[name] for name in surface.items if name in declarations]
        return bool(found) and any(
            admission.admit(admission.subject(dependency, declaration, keys)).allowed
            for declaration in found
        )


def install_path(project: Path, dependency: Any) -> Path:
    """Where *dependency* is installed (virtual paths and aliases included)."""
    try:
        return dependency.to_dependency_ref().get_install_path(project / "apm_modules")
    except (ValueError, AttributeError):
        return project / "apm_modules" / dependency.repo_url


def _hook_sources(package: Path, target: str | None) -> list[Path]:
    """The package's hook sources (for *target*, or every source), by the production selector."""
    from apm_cli.integration.hook_integrator import HookIntegrator

    if not package.is_dir():
        return []
    if target is None:
        return sorted(HookIntegrator().find_hook_files(package))
    selection = HookIntegrator.select_deployable_hook_sources(package, (target,))
    return selection.descriptors_for(target)


def _hook_key(package: Path, source: Path) -> str:
    from apm_cli.security.trust_fingerprint import hook_item_key

    return hook_item_key(package, source)


def _mcp_declarations(package: Path) -> dict[str, Any]:
    """Name -> MCPDependency the installed package declares (its own ``apm.yml``)."""
    from apm_cli.models.apm_package import APMPackage

    manifest = package / "apm.yml"
    if not manifest.is_file():
        return {}
    try:
        declared = APMPackage.from_apm_yml(manifest).get_mcp_dependencies()
    except (ValueError, OSError):
        return {}
    return {str(declaration.name): declaration for declaration in declared}


def _read_json(path: Path) -> object:
    if not path.is_file() or path.is_symlink():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None


def _read_yaml(path: Path) -> object:
    if not path.is_file():
        return None
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except (yaml.YAMLError, UnicodeDecodeError):
        return None


def _mapping(value: object) -> Mapping:
    return value if isinstance(value, Mapping) else {}


def _project_policies(project: Path, cache: Path, policy_source: str | None = None) -> list[Any]:
    """The cached org policies that govern *project*: its resolved source, else every entry.

    Discovery caches per project under ``<cache>/policy_v1/<key>`` and records
    which candidate resolved (``*.resolution.json``, ``_cached_candidates.record``).
    A source selected through ``APM_POLICY_SOURCE`` (*policy_source*) replaces
    Git-remote discovery: see :func:`_selected_policies`.
    Each entry parses through the production policy loader.
    """
    from apm_cli.core.scope import policy_discovery_uses_git_remote
    from apm_cli.policy.discovery import POLICY_CACHE_DIR, _cache_key
    from apm_cli.policy.parser import load_policy

    if policy_source and policy_discovery_uses_git_remote(project):
        return _selected_policies(project, cache, policy_source)
    key = hashlib.sha256(str(project.expanduser().resolve()).encode("utf-8")).hexdigest()[:16]
    directory = cache / POLICY_CACHE_DIR / key  # discovery._get_cache_dir under *cache*
    if not directory.is_dir():
        return []
    sources = [
        str(_mapping(_read_json(record)).get("source") or "")
        for record in sorted(directory.glob("*.resolution.json"))
    ]
    paths = [directory / f"{_cache_key(source)}.yml" for source in sources if source]
    if not paths:
        paths = sorted(directory.glob("*.yml"))
    return [load_policy(path)[0] for path in paths if path.is_file()]


class _SelectedSourceFailed(Exception):
    """The selected policy source cannot be used; production fails closed."""


def _selected_policies(project: Path, cache: Path, source: str) -> list[Any]:
    """The effective policy of the ``APM_POLICY_SOURCE`` selection *source*.

    Production discovery (``discover_policy_with_chain``) resolves exactly the
    selected source: a local file (relative to the project, where the journey's
    commands run) with its ``extends:`` chain, or that https URL's own entry
    under ``<key>/selected-source/``. ``cache_only`` never fetches and
    ``read_only_caches`` never writes. An unusable selection raises
    :class:`_SelectedSourceFailed`, which governs fail-closed.
    """
    import contextlib
    import os

    from apm_cli.cache.paths import read_only_caches
    from apm_cli.policy.discovery import discover_policy_with_chain

    env = {"APM_CACHE_DIR": str(cache), "APM_POLICY_SOURCE": source}
    with read_only_caches(), mock.patch.dict(os.environ, env), contextlib.chdir(project):
        result = discover_policy_with_chain(project, cache_only=True)
    if result.policy is None:
        raise _SelectedSourceFailed(result.error or result.outcome)
    return [result.policy]


def _trust_context(project: Path, apm_home: Path, policy: Any, lock: LockFile | None) -> Any:
    """The production ``ExecTrustContext`` of *project*, its personal layer read from *apm_home*.

    ``_user_config_file`` and ``_legacy_approvals_path`` are the owner's own
    seams for its user stores; legacy migration (a write) stays off.
    """
    from apm_cli.models.manifest_io import load_manifest
    from apm_cli.security import executables

    manifest = project / "apm.yml"
    data = load_manifest(manifest) if manifest.is_file() else None
    with ExitStack() as stack:
        stack.enter_context(
            mock.patch.object(executables, "_user_config_file", lambda: apm_home / "config.json")
        )
        stack.enter_context(
            mock.patch.object(
                executables, "_legacy_approvals_path", lambda: apm_home / "approvals.yml"
            )
        )
        return executables.build_exec_trust_context(
            policy=policy,
            project_data=data if isinstance(data, dict) else None,
            migrate_user_legacy=False,
            lockfile=lock,
        )


def _read_lock(project: Path) -> LockFile | None:
    lockfile = project / "apm.lock.yaml"
    return LockFile.read(lockfile) if lockfile.is_file() else None


def read_gates(
    project: Path,
    apm_home: Path,
    cache: Path,
    *,
    policy_source: str | None = None,
    registry: Mapping[str, Mapping] | None = None,
) -> Gates:
    """The gates in force for *project*: its manifest, the user config and its org policy.

    *policy_source* is the journey's ``APM_POLICY_SOURCE``; *registry* the MCP
    registry documents its world serves.
    """
    lock = _read_lock(project)
    try:
        policies = tuple(_project_policies(project, cache, policy_source))
        selection_failed = False
    except _SelectedSourceFailed:
        policies, selection_failed = (), True
    trust = _trust_context(project, apm_home, policies[0] if policies else None, lock)
    manifest = _mapping(_read_yaml(project / "apm.yml"))
    fail_closed = _mapping(manifest.get("policy")).get("fetch_failure_default") == "block" or any(
        policy.fetch_failure == "block" for policy in policies
    )
    block = any(policy.enforcement == "block" for policy in policies)
    governed = trust.gate_enabled or block or fail_closed
    governed = governed or selection_failed
    return Gates(project, trust, policies, lock, governed, dict(registry or {}), selection_failed)


def _root_mcp_entries(project: Path) -> list[tuple[str, dict | None]]:
    """(name, declared config) of each MCP server the root ``apm.yml`` declares."""
    manifest = _mapping(_read_yaml(project / "apm.yml"))
    entries = _mapping(manifest.get("dependencies")).get("mcp") or ()
    found: list[tuple[str, dict | None]] = []
    for entry in entries if isinstance(entries, list) else ():
        if isinstance(entry, str):
            found.append((entry, None))
        elif isinstance(entry, Mapping) and entry.get("name"):
            found.append((str(entry["name"]), dict(entry)))
    return found


def _rows_named(project: Path, lock: LockFile | None, token: str) -> set[str]:
    """Lock rows a provenance token names: its key, repo or installed manifest name.

    MCP provenance carries the declaring package's name (``mcp_package_owner``);
    a token no row carries attributes to no one.
    """
    rows = set()
    for key, dependency in (lock.dependencies if lock is not None else {}).items():
        installed = _mapping(_read_yaml(install_path(project, dependency) / "apm.yml"))
        if token in (key, dependency.repo_url, installed.get("name")):
            rows.add(key)
    return rows


def _hook_marker_owners(project: Path, lock: LockFile | None) -> dict[str, str]:
    """Hook ``_apm_source`` marker -> owner, by the production marker derivations.

    The project's own markers come from ``hook_live_owners._root_local_markers``;
    a dependency's from ``hook_ownership.dependency_hook_source_marker``.
    """
    from apm_cli.integration.hook_live_owners import _root_local_markers
    from apm_cli.integration.hook_ownership import dependency_hook_source_marker

    owners = dict.fromkeys(_root_local_markers(project / "apm.lock.yaml"), PROJECT)
    for key, dependency in (lock.dependencies if lock is not None else {}).items():
        owners.setdefault(key, key)
        try:
            owners.setdefault(dependency_hook_source_marker(dependency.to_dependency_ref()), key)
        except (ValueError, AttributeError):
            continue
    return owners


def _mcp_clients(project: Path) -> list[tuple[Any, Path]]:
    """``(adapter, config path)`` for every registered MCP adapter whose project config
    exists under *project*.

    Observation never writes: ``peek_config_path`` resolves the path without creating
    its folder (VS Code's ``get_config_path`` creates ``.vscode/``, which would also
    flip VS Code detection), and an absent config is never read.
    """
    from apm_cli.factory import ClientFactory, _mcp_registry

    clients = []
    for name in sorted(_mcp_registry()):
        try:
            client = ClientFactory.create_client(name, project, user_scope=False)
            path = Path(client.peek_config_path())
        except (ValueError, OSError, NotImplementedError):
            continue
        if path.is_relative_to(project) and path.is_file():
            clients.append((client, path))
    return clients


def _server_owners(project: Path, lock: LockFile | None, client: Any) -> dict[str, tuple]:
    """Native key -> (owners, declared names) in *client*'s config.

    Keys come from ``install/mcp/ownership._native_config_key``: a self-defined
    server keeps its full declared name. A locked server with no provenance is
    the root manifest's (lockfile.py); a transitive one belongs to the rows its
    provenance token names.
    """
    from apm_cli.install.mcp.ownership import _native_config_key

    found: dict[str, tuple[set, set]] = {}

    def add(name: str, stored: dict | None, owners: set[str]) -> None:
        key = _native_config_key(client, name, stored_config=stored)
        held, names = found.setdefault(key, (set(), set()))
        held.update(owners)
        names.add(name)

    for name, entry in _root_mcp_entries(project):
        add(name, entry, {PROJECT})
    for name in lock.mcp_servers if lock is not None else ():
        provenance = lock.mcp_config_provenance.get(name)
        tokens = [provenance] if isinstance(provenance, str) else list(provenance or ())
        rows = {row for token in tokens for row in _rows_named(project, lock, token)}
        add(name, _mapping(lock.mcp_configs.get(name)) or None, rows if tokens else {PROJECT})
    return found


def _file_owners(lock: LockFile | None, relative: str) -> frozenset[str]:
    if lock is None:
        return frozenset()
    owners = {
        key
        for key, dependency in lock.dependencies.items()
        if relative in dependency.deployed_files or relative in dependency.deployed_file_hashes
    }
    if relative in lock.local_deployed_files:
        owners.add(PROJECT)
    return frozenset(owners)


def _digest(entry: Mapping) -> str:
    body = {key: value for key, value in entry.items() if key != _MARKER}
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode("utf-8")).hexdigest()[:12]


def _hook_entries(project: Path) -> Iterator[tuple[str, str, str | None]]:
    """(``<config>#<event>/<digest>/<n>``, target, marker) of each shared-config hook entry.

    Sidecar records mark unmarked entries one record per entry
    (``reinject_apm_source_from_sidecar``); ``n`` numbers identical entries,
    so a duplicate is its own surface.
    """
    from apm_cli.integration.hook_ownership import reinject_apm_source_from_sidecar

    for relative, (container, target) in _HOOK_CONFIGS.items():
        document = _mapping(_read_json(project / relative))
        if container == _NAMED_CONTAINERS:
            containers = [
                (str(name), value) for name, value in document.items() if name != "version"
            ]
        else:
            containers = [(None, document.get(container))]
        for name, native in containers:
            if not isinstance(native, Mapping):
                continue
            events = {
                str(event): [copy.deepcopy(e) for e in entries if isinstance(e, Mapping)]
                for event, entries in native.items()
                if isinstance(entries, list)
            }
            # APM's sidecar records describe its own container only.
            sidecar = _read_json((project / relative).with_name(_SIDECAR))
            if isinstance(sidecar, dict) and name in (None, _APM_CONTAINER):
                reinject_apm_source_from_sidecar(events, sidecar)
            prefix = f"{relative}#" if name is None else f"{relative}#{name}:"
            for event, entries in events.items():
                seen: dict[str, int] = {}
                for entry in entries:
                    digest = _digest(entry)
                    seen[digest] = seen.get(digest, 0) + 1
                    marker = entry.get(_MARKER)
                    where = f"{prefix}{event}/{digest}/{seen[digest]}"
                    yield where, target, None if marker is None else str(marker)


def _hook_items(project: Path, lock: LockFile | None, owner: str, target: str, where: str):
    """The source items of *owner*'s hook surface at *where* (every target source if unsure)."""
    from apm_cli.integration.copilot_hook_paths import copilot_hook_target

    dependency = lock.dependencies.get(owner) if lock is not None else None
    if dependency is None:
        return frozenset()
    root = install_path(project, dependency)
    sources = _hook_sources(root, target)
    if target == "copilot":
        named = [
            source
            for source in sources
            if copilot_hook_target(Path(".github/hooks"), root.name, source).as_posix() == where
        ]
        sources = named or sources
    return frozenset(_hook_key(root, source) for source in sources)


def deployed_surfaces(project: Path) -> tuple[Surface, ...]:
    """Every executable the project holds on disk, attributed from durable records."""
    lock = _read_lock(project)
    unowned = frozenset({UNOWNED})
    surfaces = []
    for pattern, target in _HOOK_FILES.items():
        for relative in sorted(
            path.relative_to(project).as_posix() for path in project.glob(pattern) if path.is_file()
        ):
            owners = _file_owners(lock, relative) or unowned
            items = frozenset().union(
                *(_hook_items(project, lock, owner, target, relative) for owner in owners)
            )
            surfaces.append(Surface("hooks", relative, owners, items))
    markers = _hook_marker_owners(project, lock)
    for where, target, marker in _hook_entries(project):
        owner = markers.get(marker) if marker else None
        if owner is None and marker:
            rows = _rows_named(project, lock, marker)  # a legacy leaf marker: the package name
            owner = next(iter(rows)) if len(rows) == 1 else None
        items = _hook_items(project, lock, owner, target, where) if owner else frozenset()
        surfaces.append(Surface("hooks", where, frozenset({owner}) if owner else unowned, items))
    for client, path in _mcp_clients(project):
        relative = path.relative_to(project).as_posix()
        try:
            servers = _mapping(_mapping(client.get_current_config()).get(client.mcp_servers_key))
        except (ValueError, OSError):
            continue
        owners_by_key = _server_owners(project, lock, client)
        for name in sorted(str(key) for key in servers):
            owners, names = owners_by_key.get(name, (set(), set()))
            surfaces.append(
                Surface("mcp", f"{relative}:{name}", frozenset(owners) or unowned, frozenset(names))
            )
    return tuple(dict.fromkeys(surfaces))


def observe(
    project: Path,
    apm_home: Path,
    cache: Path,
    *,
    policy_source: str | None = None,
    registry: Mapping[str, Mapping] | None = None,
) -> tuple[frozenset[str], frozenset[str]]:
    """(deployed, allowed) surface ids of *project*; allowed is the admitted subset."""
    surfaces = deployed_surfaces(project)
    gates = read_gates(project, apm_home, cache, policy_source=policy_source, registry=registry)
    deployed = frozenset(surface.id for surface in surfaces)
    allowed = frozenset(
        surface.id
        for surface in surfaces
        if any(gates.admits(owner, surface) for owner in surface.owners)
    )
    return deployed, allowed
