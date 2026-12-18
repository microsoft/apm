"""CONSENT-COVERS-DEPLOY (I11): every executable an install leaves deployed was
disclosed to the user and is approved (rock R4, trust and consent).

The law is judged after every install-family step (``oracles._i11_consent_covers_deploy``)
on what the step left on disk, and never trusts a record the package itself ships:

* ENUMERATION reads the filesystem. Bin executables are every file in a ``bin/``
  folder below a ``skills/`` folder of a deploy root (``.agents/skills/<n>/bin``,
  ``~/.claude/skills/<n>/bin``), wherever any deploy route put it. Hook files,
  shared hook entries and MCP server entries are the surfaces
  ``journeys/gate.deployed_surfaces`` reads from the harness configs.
* ATTRIBUTION of a bin is by content: the installed packages on disk (every
  folder below ``apm_modules`` holding a manifest) whose tree has a file with the
  same name and the same sha256. A ``.plugin-skill-sources.json`` receipt, the
  lock's ``deployed_files`` or a symlink never decide which package shipped it.
  Hooks and MCP entries are attributed as the I4 journey oracle does.
* DISCLOSURE is what the product shows the user for that package: the
  disclosure owner ``commands/approve.scan_installed_executable_packages`` (over
  ``security.executables.scan_package_executables``), which ``apm approve
  --pending`` and ``apm policy explain`` print.
* APPROVAL is the production admission for the package and type
  (``security.trust.package_type_verdicts`` for bins, ``gate.Gates.admits`` for
  hooks and MCP) over the stores on disk: the project ``executables`` block, the
  personal ``$APM_HOME/config.json`` layer and the org policy. A disabled gate
  approves everything; it never discloses anything.

A step may also carry a ``ConsentLedger``: the consent the test's actors gave
and withdrew, in time order (``CONSENT_IDENTITY`` axis, generator/axes.py).
Then an approval also needs the ledger's consent, and the stores must not grant
what the ledger withdrew (an approval saved over a revoke or a deny made while
the question was open).

cost: one walk of each harness deploy root and of ``apm_modules`` per judged step,
one sha256 per deployed bin and per same-named, same-sized package file (read once
per step, never reused across steps), one disclosure scan of the installed
packages when anything executable is deployed.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tests.utils.artifact_snapshot import world_bytes

LAW = "I11"
# Folders no deploy route writes an executable into, or that hold package sources.
_NOT_DEPLOYED = frozenset({".git", "apm_modules", "node_modules"})
# A folder holding one of these is an installed package root.
_PACKAGE_MARKERS = ("apm.yml", "plugin.json", ".claude-plugin")
PROJECT = "<project>"


@dataclass(frozen=True)
class ConsentGrant:
    """One consent change an actor made: grant or withdraw *types* of *identity*."""

    identity: str  # version-blind package identity (lifecycle/p-exec)
    types: frozenset[str]
    granted: bool


@dataclass
class ConsentLedger:
    """The consent the test's actors gave and withdrew, in the order they made it.

    ``answer`` records a yes to the install question of the running step; it
    covers what that one install deploys (``answered``) until ``end_step``.
    ``concurrent`` records a change another actor saved while that question was
    open: it wins over the open answer for what the stores may keep (``allows``),
    the rule admission applies per package identity (#6940 review).
    """

    changes: list[ConsentGrant] = field(default_factory=list)
    step_answers: dict[str, ConsentGrant] = field(default_factory=dict)

    def change(self, identity: str, types: Iterable[str], *, granted: bool) -> None:
        self.changes.append(ConsentGrant(identity, frozenset(types), granted))

    def answer(self, identity: str, types: Iterable[str]) -> None:
        grant = ConsentGrant(identity, frozenset(types), True)
        self.step_answers[identity] = grant
        self.changes.append(grant)

    def concurrent(self, identity: str, types: Iterable[str], *, granted: bool) -> None:
        """A change saved while the question for *identity* was open: it wins."""
        answer = self.step_answers.get(identity)
        if answer is not None and answer in self.changes:
            self.changes.remove(answer)
        self.change(identity, types, granted=granted)

    def end_step(self) -> None:
        self.step_answers.clear()

    def answered(self, identity: str, exec_type: str) -> bool:
        grant = self.step_answers.get(identity)
        return grant is not None and exec_type in grant.types

    def allows(self, identity: str, exec_type: str) -> bool:
        allowed = False
        for grant in self.changes:
            if grant.identity == identity and exec_type in grant.types:
                allowed = grant.granted
        return allowed


@dataclass(frozen=True)
class ConsentRoots:
    """Where one world keeps what the law reads."""

    project: Path
    apm_home: Path
    cache: Path
    policy_source: str | None = None
    registry: Mapping[str, Mapping] = field(default_factory=dict)
    ledger: ConsentLedger | None = None


@dataclass(frozen=True)
class Deployed:
    """One deployed executable as the filesystem shows it."""

    kind: str  # bin | hooks | mcp
    where: str  # project-relative path (plus ":<server>" or "#<entry>")
    owners: frozenset[str]  # package folders (project-relative) or lock keys
    names: frozenset[str] = frozenset()  # what disclosure must name (file or server)


def _sha256(path: Path, cache: dict[str, str]) -> str:
    """The sha256 of *path*, read once per judged step (*cache* lives for one call):
    a same-sized replacement with a restored mtime is never attributed by stale bytes."""
    key = str(path)
    digest = cache.get(key)
    if digest is None:
        digest = hashlib.sha256(world_bytes(path)).hexdigest()
        cache[key] = digest
    return digest


def _walk(root: Path, *, skip_top: Iterable[str] = ()) -> Iterable[Path]:
    """Every regular file below *root*, following no link to a folder."""
    skip_top = frozenset(skip_top)
    for parent, folders, files in os.walk(root):
        here = Path(parent)
        folders[:] = [
            name
            for name in folders
            if name not in _NOT_DEPLOYED and not (here == root and name in skip_top)
        ]
        for name in files:
            path = here / name
            if path.is_file():
                yield path


def deploy_roots(project: Path) -> list[Path]:
    """The harness deploy roots of *project* (``KNOWN_TARGETS`` root folders): only
    there does a deploy route write; package sources elsewhere in the project (a
    local dependency under ``packages/``) are never deployed state."""
    from apm_cli.integration.targets import KNOWN_TARGETS

    names = {str(getattr(target, "root_dir", "") or "") for target in KNOWN_TARGETS.values()}
    return sorted(project / name for name in names if name and (project / name).is_dir())


def deployed_bins(project: Path) -> list[Path]:
    """Every bin executable a deploy route left below a ``skills/`` folder of a
    harness deploy root of *project*. Native plugin roots are judged as whole
    plugins (``_native_plugin_problems``)."""
    found = []
    for root in deploy_roots(project):
        for path in _walk(root):
            parts = path.relative_to(project).parts
            if parts[:2] == (".agents", "plugins"):
                continue
            if len(parts) >= 3 and parts[-2] == "bin" and "skills" in parts[:-2]:
                found.append(path)
    return sorted(set(found))


def package_roots(project: Path) -> list[Path]:
    """Every installed package folder below ``apm_modules`` (nested ones included)."""
    modules = project / "apm_modules"
    roots = []
    if not modules.is_dir():
        return roots
    for parent, folders, files in os.walk(modules):
        folders[:] = [name for name in folders if name != ".git"]
        here = Path(parent)
        if here != modules and any(name in files or name in folders for name in _PACKAGE_MARKERS):
            roots.append(here)
    return sorted(roots)


def _owners_by_content(project: Path, bins: list[Path]) -> dict[Path, frozenset[str]]:
    """Deployed bin -> the package folders (or the project) holding the same file."""
    wanted: dict[tuple[str, int], list[Path]] = {}
    for path in bins:
        wanted.setdefault((path.name, path.stat().st_size), []).append(path)
    owners: dict[Path, set[str]] = {path: set() for path in bins}
    hashes: dict[str, str] = {}
    sources = [(root.relative_to(project).as_posix(), root) for root in package_roots(project)]
    sources.append((PROJECT, project / ".apm"))
    for owner, root in sources:
        if not root.is_dir():
            continue
        for path in _walk_package(root):
            candidates = wanted.get((path.name, path.stat().st_size))
            if not candidates:
                continue
            digest = _sha256(path, hashes)
            for deployed in candidates:
                if _sha256(deployed, hashes) == digest:
                    owners[deployed].add(owner)
    return {path: frozenset(found) for path, found in owners.items()}


def _walk_package(root: Path) -> Iterable[Path]:
    """Every file of a package folder, following links as a copy would."""
    for parent, folders, files in os.walk(root, followlinks=True):
        folders[:] = [name for name in folders if name != ".git"]
        for name in files:
            path = Path(parent) / name
            if path.is_file():
                yield path


def disclosures(project: Path) -> dict[str, Any]:
    """Lock key -> what the product discloses for that package.

    The disclosure owner ``commands/approve.scan_installed_executable_packages``
    is what ``apm approve --pending`` and ``apm policy explain`` show; it scans
    each package where the product reads it (a local package at its source).
    """
    from apm_cli.commands.approve import scan_installed_executable_packages

    return {
        declaration.lock_key: declaration
        for declaration in scan_installed_executable_packages(project / "apm.yml")
        if declaration.lock_key
    }


def _lock_row(gates: Any, project: Path, package: Path) -> tuple[str, Any] | None:
    """The lock row installed at *package*: approval keys are named there."""
    from tests.lifecycle.journeys.gate import install_path

    lock = gates.lock
    for key, dependency in (lock.dependencies if lock is not None else {}).items():
        if install_path(project, dependency).resolve() == package.resolve():
            return key, dependency
    return None


def _identity(dependency: Any) -> str:
    from apm_cli.security.executables import canonical_exec_identity

    return canonical_exec_identity(getattr(dependency, "repo_url", "") or "")


def _bin_problems(roots: ConsentRoots, gates: Any) -> list[str]:
    from apm_cli.security.executables import locked_dependency_approval_keys
    from apm_cli.security.trust import package_type_verdicts

    project = roots.project
    bins = deployed_bins(project)
    owners = _owners_by_content(project, bins)
    declared = disclosures(project) if bins else {}
    problems = []
    for path in bins:
        where = path.relative_to(project).as_posix()
        found = owners[path]
        if PROJECT in found:
            continue
        if not found:
            problems.append(f"bin {where} deployed, but no installed package ships it")
            continue
        disclosed = [
            owner
            for owner in sorted(found)
            if path.name in _declared(declared, gates, project, owner).bin_details
        ]
        if not disclosed:
            problems.append(
                f"bin {where} deployed from {', '.join(sorted(found))}, "
                "but its disclosure never names it"
            )
            continue
        approved = False
        for owner in disclosed:
            row = _lock_row(gates, project, project / owner)
            if row is None:
                approved = approved or not gates.trust.gate_enabled
                continue
            keys = locked_dependency_approval_keys(row[1])
            verdict = package_type_verdicts(gates.trust, keys, project / owner, ["bin"])["bin"]
            approved = approved or _consented(roots, gates, row[1], "bin", verdict.allowed)
        if not approved:
            problems.append(f"bin {where} deployed from {', '.join(disclosed)}, but not approved")
    return problems


def _surface_problems(roots: ConsentRoots, gates: Any) -> list[str]:
    from tests.lifecycle.journeys import gate

    project = roots.project
    problems = []
    surfaces = gate.deployed_surfaces(project)
    declared = disclosures(project) if surfaces else {}
    bundles = _bundle_surfaces(project)
    for surface in surfaces:
        bundle = bundles.get((surface.kind, surface.where))
        if bundle is not None:
            if gates.trust.gate_enabled and not _bundle_approved(roots, bundle, surface.kind):
                problems.append(
                    f"{surface.kind} {surface.where} deployed from local bundle "
                    f"{bundle or '<unnamed>'}, but not approved"
                )
            continue
        if gate.PROJECT in surface.owners:
            continue
        if gate.UNOWNED in surface.owners:
            if gates.governed:
                problems.append(f"{surface.kind} {surface.where} deployed, but no package owns it")
            continue
        disclosed_by = [
            owner for owner in sorted(surface.owners) if _discloses(declared, owner, surface)
        ]
        if not disclosed_by:
            problems.append(
                f"{surface.kind} {surface.where} deployed from "
                f"{', '.join(sorted(surface.owners))}, but its disclosure never names it"
            )
            continue
        if not any(_admits(roots, gates, owner, surface) for owner in disclosed_by):
            problems.append(
                f"{surface.kind} {surface.where} deployed from {', '.join(disclosed_by)}, "
                "but not approved"
            )
    return problems


def _declared(declared: Mapping[str, Any], gates: Any, project: Path, owner: str) -> Any:
    """The disclosure of the package installed in the folder *owner*, or an empty one."""
    from apm_cli.security.executables import ExecutableDeclaration

    row = _lock_row(gates, project, project / owner)
    found = declared.get(row[0]) if row is not None else None
    return found if found is not None else ExecutableDeclaration(owner, owner)


def _bundle_surfaces(project: Path) -> dict[tuple[str, str], str]:
    """(kind, where) -> bundle name ("" when unnamed) of each surface a local bundle wrote.

    The local bundle side door (``apm install <bundle>``) has no lock row: its
    MCP server carries ``bundle:<name>`` provenance and its files a
    ``local-bundle`` active owner. It discloses by printing the exact
    content-bound approve command, so I11 judges its approval only.
    """
    import yaml

    lockfile = project / "apm.lock.yaml"
    try:
        data = yaml.safe_load(lockfile.read_text(encoding="utf-8")) if lockfile.is_file() else {}
    except (OSError, yaml.YAMLError):
        data = {}
    data = data if isinstance(data, dict) else {}
    found: dict[tuple[str, str], str] = {}
    for record in data.get("deployments") or ():
        if isinstance(record, dict) and record.get("active_owner") == "local-bundle":
            found[("hooks", str(record.get("value")))] = ""
    provenance = data.get("mcp_config_provenance") or {}
    for server, token in provenance.items() if isinstance(provenance, dict) else ():
        tokens = [token] if isinstance(token, str) else list(token or ())
        for item in tokens:
            if str(item).startswith("bundle:"):
                for name in _mcp_entry_names(project, str(server)):
                    found[("mcp", name)] = str(item).split(":", 1)[1]
    return found


def _mcp_entry_names(project: Path, server: str) -> list[str]:
    """The surface ids ``<config>:<server>`` an MCP server may hold in the project."""
    from tests.lifecycle.journeys import gate

    return [
        surface.where
        for surface in gate.deployed_surfaces(project)
        if surface.kind == "mcp" and surface.where.rsplit(":", 1)[-1] == server
    ]


def _bundle_approved(roots: ConsentRoots, bundle: str, exec_type: str) -> bool:
    """A content-bound grant of *exec_type* for the bundle named *bundle* (any one
    when unnamed), with no deny of that key."""
    from apm_cli.security.executables import _is_content_bound_key

    for path, manifest in (
        (roots.project / "apm.yml", True),
        (roots.apm_home / "config.json", False),
    ):
        allow, deny = _raw_store(path, manifest=manifest)
        for key, entry in allow.items():
            key = str(key)
            named = not bundle or key.split("#", 1)[0] == bundle
            if (
                _is_content_bound_key(key)
                and named
                and exec_type in _stored_types(entry)
                and exec_type not in _stored_types(deny.get(key))
            ):
                return True
    return False


def _discloses(declared: Mapping[str, Any], owner: str, surface: Any) -> bool:
    from apm_cli.security.executables import ExecutableDeclaration

    declared = declared.get(owner) or ExecutableDeclaration(owner, owner)
    if surface.kind == "mcp":
        return bool(set(surface.items) & set(declared.mcp_details))
    names = {Path(item).name for item in surface.items}
    return declared.hook_count > 0 and (not names or names <= set(declared.hook_details))


def _admits(roots: ConsentRoots, gates: Any, owner: str, surface: Any) -> bool:
    dependency = gates.lock.dependencies.get(owner) if gates.lock is not None else None
    admitted = gates.admits(owner, surface)
    if dependency is None:
        return admitted
    return _consented(roots, gates, dependency, surface.kind, admitted)


def _consented(roots: ConsentRoots, gates: Any, dependency: Any, exec_type: str, admitted: bool):
    """Approved: the production admission agrees with the ledger's latest consent, or
    the user answered yes for this type during the step being judged."""
    ledger = roots.ledger
    if ledger is None or not gates.trust.gate_enabled:
        return admitted
    identity = _identity(dependency)
    return (admitted and ledger.allows(identity, exec_type)) or ledger.answered(identity, exec_type)


def _raw_store(path: Path, *, manifest: bool) -> tuple[dict, dict]:
    """``(allow, deny)`` exactly as stored at *path*: a project ``apm.yml`` (its
    ``executables`` block or the ``allowExecutables`` alias) or a personal config."""
    import json

    import yaml

    if not path.is_file():
        return {}, {}
    try:
        text = path.read_text(encoding="utf-8")
        data = yaml.safe_load(text) if manifest else json.loads(text)
    except (OSError, ValueError, yaml.YAMLError):
        return {}, {}
    data = data if isinstance(data, dict) else {}
    block = data.get("executables")
    if manifest and not isinstance(block, dict):
        return dict(data.get("allowExecutables") or {}), {}
    block = block if isinstance(block, dict) else {}
    return dict(block.get("allow") or {}), dict(block.get("deny") or {})


def _stored_types(entry: object) -> set[str]:
    """The types a stored entry names: ``true`` or an item-pin map both grant/deny,
    and a whole-plugin pin (``plugin: sha256:...``, executables.split_item_grants)
    authorizes every executable type the plugin loads."""
    from apm_cli.security.executables import ALL_EXEC_TYPES, PLUGIN_GRANT_KEY

    if not isinstance(entry, dict):
        return set()
    types = {
        key for key, value in entry.items() if value is True or (isinstance(value, dict) and value)
    }
    pin = entry.get(PLUGIN_GRANT_KEY)
    if isinstance(pin, str) and pin:
        types.discard(PLUGIN_GRANT_KEY)
        types.update(ALL_EXEC_TYPES)
    return types


def _store_problems(roots: ConsentRoots) -> list[str]:
    """With a ledger: no store grants a type the ledger's latest consent withdrew.

    Read raw (an item-pin map is a grant), matched per version-blind identity
    as admission matches it; a deny of the identity cancels the grant.
    """
    from apm_cli.security.executables import _is_content_bound_key, canonical_exec_identity

    ledger = roots.ledger
    if ledger is None:
        return []

    def group(key: str) -> str:
        return key if _is_content_bound_key(key) else canonical_exec_identity(key)

    granted: dict[str, set[str]] = {}
    denied: dict[str, set[str]] = {}
    for path, manifest in (
        (roots.project / "apm.yml", True),
        (roots.apm_home / "config.json", False),
    ):
        allow, deny = _raw_store(path, manifest=manifest)
        for key, entry in allow.items():
            granted.setdefault(group(str(key)), set()).update(_stored_types(entry))
        for key, entry in deny.items():
            denied.setdefault(group(str(key)), set()).update(_stored_types(entry))
    problems = []
    for identity in sorted(granted):
        for exec_type in sorted(granted[identity] - denied.get(identity, set())):
            if not ledger.allows(identity, exec_type):
                problems.append(
                    f"store grants {exec_type} to {identity}, but its consent was withdrawn"
                )
    return problems


_PLUGINS_ROOT = (".agents", "plugins")


def native_plugin_roots(project: Path) -> list[Path]:
    """Every native plugin root the project holds (``.agents/plugins/<plugin>/``)."""
    plugins = project.joinpath(*_PLUGINS_ROOT)
    if not plugins.is_dir():
        return []
    return sorted(
        child for child in plugins.iterdir() if child.is_dir() and not child.name.startswith(".")
    )


def _plugin_exec_types(root: Path) -> list[str]:
    """The executable types a native plugin root loads, read from its files."""
    types = []
    bins = root / "bin"
    if bins.is_dir() and any(path.is_file() for path in bins.iterdir()):
        types.append("bin")
    hooks = root / "hooks"
    if hooks.is_dir() and any(path.suffix == ".json" for path in hooks.iterdir()):
        types.append("hooks")
    if (root / ".mcp.json").is_file():
        types.append("mcp")
    return types


def _plugin_row(gates: Any, project: Path, root: Path) -> tuple[str, Any] | None:
    """The lock row whose package is deployed as the native plugin *root*."""
    from tests.lifecycle.journeys.gate import install_path

    lock = gates.lock
    for key, dependency in (lock.dependencies if lock is not None else {}).items():
        names = {
            install_path(project, dependency).name,
            str(dependency.repo_url).rsplit("/", 1)[-1],
        }
        if root.name in names:
            return key, dependency
    return None


def _native_plugin_problems(roots: ConsentRoots, gates: Any) -> list[str]:
    """An activated native plugin runs its bin/, hooks and MCP servers as one unit:
    each must be disclosed for the package and admitted by whole-plugin admission."""
    from apm_cli.security.executables import locked_dependency_approval_keys
    from apm_cli.security.trust import package_type_verdicts
    from tests.lifecycle.journeys.gate import install_path

    project = roots.project
    problems = []
    declared: dict[str, Any] | None = None
    for root in native_plugin_roots(project):
        types = _plugin_exec_types(root)
        if not types:
            continue
        where = root.relative_to(project).as_posix()
        row = _plugin_row(gates, project, root)
        if row is None:
            if gates.governed:
                problems.append(
                    f"native plugin {where} ({', '.join(types)}) deployed, but no package owns it"
                )
            continue
        declared = disclosures(project) if declared is None else declared
        found = declared.get(row[0])
        named = set(found.exec_types) if found is not None else set()
        if not set(types) <= named:
            problems.append(
                f"native plugin {where} loads {', '.join(sorted(set(types) - named))}, "
                f"but the disclosure of {row[0]} never names it"
            )
            continue
        keys = locked_dependency_approval_keys(row[1])
        verdicts = package_type_verdicts(
            gates.trust, keys, install_path(project, row[1]), types, native=True
        )
        refused = [
            exec_type
            for exec_type in types
            if not _consented(roots, gates, row[1], exec_type, verdicts[exec_type].allowed)
        ]
        if refused:
            problems.append(
                f"native plugin {where} loads {', '.join(refused)} from {row[0]}, but not approved"
            )
    return problems


def problems(roots: ConsentRoots) -> list[str]:
    """Why the deployed state of *roots* breaks CONSENT-COVERS-DEPLOY (``[]`` when it holds)."""
    from tests.lifecycle.journeys.gate import read_gates

    gates = read_gates(
        roots.project,
        roots.apm_home,
        roots.cache,
        policy_source=roots.policy_source,
        registry=roots.registry,
    )
    return [
        *_bin_problems(roots, gates),
        *_surface_problems(roots, gates),
        *_native_plugin_problems(roots, gates),
        *_store_problems(roots),
    ]
