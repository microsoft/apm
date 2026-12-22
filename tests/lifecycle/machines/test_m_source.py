"""M-SOURCE: every dependency form through every resolving command (#4096).

PROMISE: P-INV-I1..I9 -- every install, update, uninstall, prune, compile and
lock step keeps the cross-cutting laws, whatever form declared the package
(source: tests/lifecycle/oracles.py).
PROMISE: P-OWN-prospective-dry-run-install-plan -- ``--dry-run`` writes nothing
and names every package the real command then changes (source:
src/apm_cli/install/dry_run_plan.py; docs: "Show what would change without
writing files").
CELL: OP x SRC x PRIM (T3, ``t3_cells``) and DRYRUN x OP x SRC (T5, ``t5_cells``).

Forms: shorthand, git object (any host shape), local path (diamond parents,
LSP, canvas), marketplace object, ``plugin@marketplace``, local bundle, native
Claude plugin, package registry object (experimental ``registries``), MCP
registry server and inline MCP server. ``apm lock`` has no ``--dry-run`` flag,
so its T5 cells are ``real`` only; the local bundle is a side door with no
manifest entry, so only ``install`` applies to it (update, prune and uninstall
of a bundle are U8 rule cells of the covering replay); an MCP server
is removed by editing ``apm.yml`` (``apm uninstall`` refuses it: a U8 refusal
cell of the covering replay).

Context ids ``X|<op>|<form>|<FACTOR>=<value>`` (``X_CONTEXT``) name the state a
real step ran in: scope, network, target change, gate, a clean prior
deployment and the ``--force``, ``--update``, ``--frozen`` and ``--target``
modifiers. A step earns one only when its form is acted on in that state, and
the generator reads it as the assignment {OP, SRC, FACTOR}.

A dry-run step must leave every durable byte unchanged (I5 read-only); the real
command then runs and every package whose lock row, deployed skill or MCP entry
it changed must be named in the preview. The preview lists every locally known
dependency, so the comparison is ``real <= preview``; when the preview declares
itself incomplete ("Orphan removals are not previewed") removed rows are exempt.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath

import pytest
from hypothesis import strategies as st
from hypothesis.stateful import initialize, rule, run_state_machine_as_test

from apm_cli.integration.targets import KNOWN_TARGETS
from tests.lifecycle.generator.rules import FIRST_PARTY_MCP_CELL
from tests.lifecycle.known import KnownFailure
from tests.lifecycle.machines._kit import (
    Bench,
    KnownCell,
    MachineBase,
    Step,
    WorldPool,
    _quiet_lock,
    earned_cells,
    machine_settings,
)
from tests.lifecycle.model.expected import expected_deployed
from tests.lifecycle.model.state import UNGATED_KINDS, ModelState
from tests.lifecycle.oracles import Evidence, Observation, check_obligation
from tests.lifecycle.receipts import current_node
from tests.lifecycle.rows import _PROJECT_HOME_ALLOWED, _SURFACE_GLOBS
from tests.lifecycle.world import registry
from tests.lifecycle.world.packages import _BIN as BIN
from tests.lifecycle.world.packages import _CANVAS as CANVAS
from tests.lifecycle.world.packages import _SESSION_HOOK as SESSION_HOOK
from tests.lifecycle.world.packages import INERT_COMMAND
from tests.lifecycle.world.packages import _skill as skill_text
from tests.lifecycle.world.routes import PROXY_HOST, PROXY_PREFIX
from tests.lifecycle.world.scopes import use_registry_proxy
from tests.lifecycle.world.services import (
    API_HOST,
    GITHUB_HOST,
    HOST_ALIASES,
    MARKETPLACE_NAME,
    MARKETPLACE_REPO,
    ORG,
    RAW_HOST,
    REGISTRY_HOST,
    REGISTRY_SERVER,
)
from tests.utils.local_package import LocalPackageFactory


@pytest.fixture(autouse=True)
def lifecycle_output_oracle():
    """Replace the global output hook: every machine step already checks I6, I8 and I9
    through ``check_cross_cutting``, which also honors the strict known cells below."""
    yield


pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise(
        "P-INV-I1",
        "P-INV-I2",
        "P-INV-I4",
        "P-INV-I5",
        "P-INV-I6",
        "P-INV-I7",
        "P-INV-I8",
        "P-INV-I9",
        "P-OWN-prospective-dry-run-install-plan",
        "P-OWN-dependency-identity-materialization",
        "P-OWN-effective-install-target-selection",
        "P-OWN-host-reference-coordinates",
    ),
]

OPS = (
    "install",
    "update",
    "uninstall",
    "prune",
    "compile",
    "lock",
    "marketplace",
    "audit",
    "approve-deny",
)
FORMS = (
    "shorthand",
    "git-object",
    "local-path",
    "marketplace-object",
    "plugin-at-mkt",
    "bundle",
    "native",
    "pkg-registry",
    "mcp-registry",
    "inline-mcp",
    "local-mkt",
    "file-mkt",
)
# A GHES host on a non-default port: the lock key carries host and port (HOSTID).
PORTED = "ghes-port"
_PORT = 8443
SHAPES = ("github", *HOST_ALIASES, PORTED)
TARGET_SETS = (("copilot",), ("copilot", "claude"), ("claude",))
NETWORK = ("online", "offline", "proxy-only")
REF = "v1.0.0"
MARKET = MARKETPLACE_NAME
WORLD_HOSTS = frozenset(
    {
        GITHUB_HOST,
        API_HOST,
        RAW_HOST,
        REGISTRY_HOST,
        registry.HOST,
        PROXY_HOST,
        *(host for host, _ in HOST_ALIASES.values()),
    }
)
# A self-defined MCP server (``install --mcp NAME -- <command>``); its command never runs.
INLINE_SERVER = "p-inline"
# MCP server slots -> the server name their ``dependencies.mcp`` entry carries.
_MCP_SERVERS = {"p-registry": REGISTRY_SERVER, INLINE_SERVER: INLINE_SERVER}
# The exact names a configured or locked entry of each slot may carry (a registry
# server is keyed by its full id or by its short name).
_MCP_NAMES = {
    "p-registry": frozenset({REGISTRY_SERVER, REGISTRY_SERVER.rsplit("/", 1)[-1]}),
    INLINE_SERVER: frozenset({INLINE_SERVER}),
}
_CLOSED_PROXY = "http://127.0.0.1:9"
_NO_DRY_RUN = frozenset({"lock", "marketplace", "approve-deny"})
# Ops that do not resolve: they may keep what is deployed (``apm lock`` never deletes).
_KEEPING = frozenset({"lock", "compile", "marketplace"})
# Ops that act with a local bundle in place: they keep it (keeps_local_bundles).
_BUNDLE_OPS = frozenset({"lock", "compile"})
# A local package that ships only an instruction (author_doc).
DOC_PACKAGE = "p-doc"
# Forms a marketplace catalog declares: ``apm marketplace update`` acts on their source.
# Local catalogs: a directory (marketplace-local) and a direct marketplace.json file
# (marketplace-file); each lists one plugin carrying every observable primitive.
LOCAL_CATALOGS: Mapping[str, tuple[str, str]] = {
    "local-mkt": ("lifecycle-local", "p-lmkt"),
    "file-mkt": ("lifecycle-file", "p-fmkt"),
}
_MARKET_FORMS = frozenset({"marketplace-object", "plugin-at-mkt", *LOCAL_CATALOGS})
_MARKET_CACHE = ".apm/cache/marketplace"
_PINS = f"{_MARKET_CACHE}/version-pins.json"
_PINS_LOCK = f"{_MARKET_CACHE}/version-pins.lock"  # writers serialize on it (#5169)
# The marketplace catalog cache a project install may refresh under APM_HOME.
_CATALOG_CACHE = (
    f"{_MARKET_CACHE}/{MARKETPLACE_NAME}.json",
    f"{_MARKET_CACHE}/{MARKETPLACE_NAME}.meta.json",
)
# What a package change is: its resolved content and deployment, not graph
# bookkeeping such as ``resolved_by`` (a diamond child re-parented on uninstall).
_ROW_CONTENT = ("resolved_commit", "version", "content_hash", "deployed_file_hashes")
_INCOMPLETE = re.compile(r"Orphan removals are not previewed|Dry run incomplete")
_BUNDLE_PREVIEW = re.compile(r"Would deploy \d+ file\(s\) from local bundle")
_PREVIEW_PATH = re.compile(r"^\s*\.?[\w-]+(?:/[\w.-]+)+\s*$")
_PREVIEW_LINE = re.compile(r"^\s*\[[i!+\-~]\]\s+(?:-\s+)?(\S+)")


@dataclass(frozen=True)
class Choice:
    """One dependency form and the world package it declares.

    ``kinds`` are what the oracle observes; ``prims`` are the primitives the
    package carries, which name its T3 cells (a native plugin is observed as
    one gated ``native`` unit but carries a skill and an MCP server or bin/).
    """

    form: str
    package: str
    kinds: frozenset[str]
    carries: frozenset[str] | None = None

    @property
    def prims(self) -> frozenset[str]:
        return self.kinds if self.carries is None else self.carries

    @property
    def slot(self) -> str:
        """Forms of one identity share a slot: declaring one replaces the other."""
        if self.package == "p-skill":
            return "remote-skill"
        return "remote-exec" if self.package == "p-exec" else self.package


_SKILL = frozenset({"skill"})
# The world's kit packages (p-kit from the registry, p-pack as a local bundle).
_KIT = frozenset({"skill", "hook", "canvas", "lsp", "other-file"})
_EXEC = frozenset({"hook", "bin", "mcp"})
_NATIVE = frozenset({"native"})
CHOICES = (
    Choice("shorthand", "p-skill", _SKILL),
    Choice("git-object", "p-skill", _SKILL),
    Choice("marketplace-object", "p-skill", _SKILL),
    Choice("plugin-at-mkt", "p-exec", _EXEC),
    Choice("bundle", "p-exec-bundle", _EXEC),
    Choice("bundle", "p-lsp-bundle", frozenset({"lsp"})),
    Choice("bundle", "p-pack-bundle", _KIT),
    Choice("local-path", "p-parent", _SKILL),
    Choice("local-path", "p-parent2", _SKILL),
    Choice("local-path", "p-lsp", frozenset({"lsp"})),
    Choice("local-path", "p-canvas", frozenset({"canvas"})),
    Choice("native", "p-native-claude", _NATIVE, frozenset({"skill", "mcp"})),
    Choice("native", "p-native-claude-bin", _NATIVE, frozenset({"skill", "bin"})),
    Choice("native", "p-native-claude-exec", _NATIVE, frozenset({"skill", "hook", "lsp"})),
    Choice("local-path", DOC_PACKAGE, frozenset({"other-file"})),
    Choice("pkg-registry", "p-skill", _SKILL),
    Choice("pkg-registry", "p-exec", _EXEC),
    Choice("pkg-registry", "p-kit", _KIT),
    Choice("mcp-registry", "p-registry", frozenset({"mcp"})),
    *(
        Choice(
            form,
            package,
            frozenset({"skill", "hook", "bin", "mcp", "lsp", "canvas", "other-file"}),
        )
        for form, (_, package) in LOCAL_CATALOGS.items()
    ),
    Choice("inline-mcp", INLINE_SERVER, frozenset({"mcp"})),
    # The LSP and canvas packages from git, from the world's git catalog and from the
    # package registry (one identity with the local package: declaring any of them
    # replaces it; see remote_source_pass).
    *(
        Choice(form, package, frozenset({kind}))
        for package, kind in (("p-lsp", "lsp"), ("p-canvas", "canvas"))
        for form in ("shorthand", "marketplace-object", "pkg-registry")
    ),
    # The native plugin with bin/ from the world's git catalog (a skill next to an
    # executable, so approve decides it).
    Choice("marketplace-object", "p-native-claude-bin", _NATIVE, frozenset({"skill", "bin"})),
)
_BY_FORM: dict[str, Choice] = {}
for _choice in CHOICES:
    _BY_FORM.setdefault(_choice.form, _choice)
_SWAPPED = ("p-lsp", "p-canvas", "p-native-claude-bin")
_LOCAL_FORMS = frozenset({"local-path", "native"})
_REMOTE_SWAPS = tuple(c for c in CHOICES if c.package in _SWAPPED and c.form not in _LOCAL_FORMS)
_LOCAL_SWAPS = tuple(c for c in CHOICES if c.package in _SWAPPED and c.form in _LOCAL_FORMS)
_REMOTE_FORMS = frozenset(
    {
        "shorthand",
        "git-object",
        "marketplace-object",
        "plugin-at-mkt",
        "pkg-registry",
        "mcp-registry",
    }
)
_REGISTRY_SKILL, _REGISTRY_EXEC = (
    next(c for c in CHOICES if c.form == "pkg-registry" and c.package == name)
    for name in ("p-skill", "p-exec")
)
_REGISTRY_KIT = next(c for c in CHOICES if c.form == "pkg-registry" and c.package == "p-kit")
_MCP_FORMS = frozenset({"mcp-registry", "inline-mcp"})
_CLI_FORMS = frozenset({"plugin-at-mkt", "bundle", *_MCP_FORMS})
_DIAMOND = frozenset({"p-parent", "p-parent2"})
# Observed packages and their kinds (registry and bundle deploy no observed surface).
KINDS: Mapping[str, frozenset[str]] = {
    "p-skill": _SKILL,
    "p-exec": _EXEC,
    "p-child": _SKILL,
    # A native plugin is gated as one unit; its carried skill and MCP server are observed
    # too, so an unapproved native deployment is an I4 violation (bin/ has no surface here).
    **{
        c.package: c.kinds | c.prims
        for c in CHOICES
        if c.form in ("local-path", "native", *LOCAL_CATALOGS)
    },
    "p-kit": _KIT,
    "p-pack": _KIT,
}
# Local bundles whose surfaces the model tracks, by the package name they deploy as
# (p-pack's skill deploys ungated on install; the other bundles only park executables).
_MODELED_BUNDLES: Mapping[str, str] = {"p-pack-bundle": "p-pack"}
# At project scope a Claude plugin deploys whole to .agents/plugins for claude and copilot
# (#3921): its carried skill and MCP server get no loose surface. The model expects only
# the gated native unit; the oracle still observes the carried kinds, so a loose deploy fails.
_EXPECTED_KINDS: Mapping[str, frozenset[str]] = {
    **KINDS,
    **{c.package: c.kinds for c in CHOICES if c.form == "native"},
}
_NAMES = sorted({*KINDS, "p-registry", INLINE_SERVER}, key=len, reverse=True)


# Rule (e), #7186 (ledger N12): the p-exec bundle ships p-exec-mcp, the server every
# declared form of the p-exec package ships. A native install of the bundle (claude
# among the targets) refuses it while that package is declared, its server parked or
# written; a loose install refuses it once the package's server is written, as on main.
# Refused, it writes nothing (Law C) and the bundle keeps its earlier loose install.
_SERVER_TWINS = {"p-exec-bundle": ("remote-exec", "p-exec-mcp")}
_OWNED_REFUSAL = "Bundle MCP server name conflicts with another owner: {server}"
# The p-lsp bundle's LSP server shares the name of the local p-lsp package's: once the
# bundle is approved and installed it owns the server, and the manifest install of p-lsp
# is refused (an installed bundle owner never transfers). The spine leaves it parked.
_PARKED_BUNDLES = frozenset({"p-lsp-bundle"})


def decides(choice: Choice) -> bool:
    """Whether ``apm approve``/``apm deny`` decide *choice*: a package with executables.

    A root-declared MCP server is first-party: the gate never governs it and
    ``approve`` finds no installed package to decide (U-FIRST-PARTY-MCP).
    """
    return (
        choice.form not in _MCP_FORMS
        and choice.package not in _PARKED_BUNDLES
        and bool(choice.prims - UNGATED_KINDS)
    )


_DECIDED_FORMS = frozenset(c.form for c in CHOICES if decides(c))


# The keys main writes for a declared local plugin row with its native record
# (declared_license only for a licensed package): an explicit bundle adds no key.
_LOCAL_NATIVE_ROW_KEYS = frozenset(
    {
        "content_hash",
        "declared_license",
        "local_path",
        "name",
        "native_declared",
        "native_plugin",
        "package_type",
        "repo_url",
        "source",
        "version",
    }
)


def _assert_explicit_bundle_row(lock, spec: str) -> None:
    """D6 = B (QL 03:15): a natively installed explicit bundle is declared by its
    path, so its one lock row is exactly ``_local/<archive>``, with main's keys."""
    name = Path(spec).name
    # This bundle's row only, by its declared path: another local plugin may sit beside it.
    rows = [
        row
        for row in (lock.get_package_dependencies() if lock else ())
        if row.native_plugin is not None and Path(row.local_path or "").name == name
    ]
    for row in rows:
        assert row.repo_url == f"_local/{name}", (row.repo_url, name)
        keys = set(row.to_dict())
        assert keys <= _LOCAL_NATIVE_ROW_KEYS, sorted(keys - _LOCAL_NATIVE_ROW_KEYS)


def applies(op: str, form: str) -> bool:
    """Whether *op* acts on a dependency of *form* (see the module docstring)."""
    if op == "marketplace":
        return form in _MARKET_FORMS
    if op == "audit":
        return True  # audit scans every deployed package, local bundles included
    if op == "approve-deny":
        return form in _DECIDED_FORMS
    if form == "bundle":
        return op == "install" or op in _BUNDLE_OPS
    return not (form in _MCP_FORMS and op == "uninstall")


def acts(op: str, choice: Choice) -> bool:
    """Whether *op* acts on the package of *choice* (its T3 cells)."""
    return applies(op, choice.form) and (op != "approve-deny" or decides(choice))


def t3_cells() -> frozenset[str]:
    """OP x SRC x PRIM obligation cells."""
    return frozenset(
        f"T3|{op}|{choice.form}|{kind}"
        for op in OPS
        for choice in CHOICES
        if acts(op, choice)
        for kind in choice.prims
    )


def t5_cells() -> frozenset[str]:
    """DRYRUN x OP x SRC obligation cells."""
    return frozenset(
        f"T5|{mode}|{op}|{form}"
        for op in OPS
        for form in FORMS
        if applies(op, form)
        for mode in (("real",) if op in _NO_DRY_RUN else ("dry-run", "real"))
    )


_COMMON = (
    "SCOPE=project",
    "NET=online",
    "TGT=single-unchanged",
    "TGT=multi-unchanged",
    "SELECT=on",
    "FORCE=on",
    "UPDATE=on",
)
_UNAPPROVED = "GATE=unapproved-exec"
# ModelState decision -> its GATE factor value.
_GATE_LEVEL = {"denied": "denied-executable"}
# Executable-gate levels decide_pass drives each package with executables through.
_DECIDED = ("GATE=allowed", "GATE=denied-executable", "GATE=revoked-after-deploy")
# GATE=none: the gate-off pass (no ``executables`` block, the default user path).
_MANIFEST_CONTEXT = (*_COMMON, _UNAPPROVED, "GATE=none", "FROZEN=on")
# A root-declared MCP server has no executable-gate level (first-party, never parked).
_ROOT_MCP_CONTEXT = (*_COMMON, "GATE=none", "FROZEN=on")


def _hostid(hostid: str, lock: str | None) -> tuple[str, ...]:
    """The HOSTID context of a step, alone and with the lock state it started from."""
    return (f"HOSTID={hostid}", *((f"HOSTID={hostid}|LOCK={lock}",) if lock else ()))


# Ops whose HOSTID cells the spine earns, with the lock state each starts from.
_HOST_LOCKS = (("install", "stale"), ("lock", "consistent"), ("update", None), ("uninstall", None))
# (op, form) -> the context ids its real steps must earn (``context_pass`` and the
# ordinary steps of the spine reach every one).
X_CONTEXT: Mapping[tuple[str, str], tuple[str, ...]] = {
    ("install", "inline-mcp"): _ROOT_MCP_CONTEXT,
    ("install", "mcp-registry"): _ROOT_MCP_CONTEXT,
    ("install", "plugin-at-mkt"): (*_MANIFEST_CONTEXT, *_hostid("bare-default", "absent")),
    ("install", "native"): _MANIFEST_CONTEXT,
    ("install", "pkg-registry"): _MANIFEST_CONTEXT,
    # A local bundle has no manifest entry (``install --frozen`` never reads it) and
    # its install refuses ``--update`` (exit 2).
    ("install", "bundle"): (*(c for c in _COMMON if c != "UPDATE=on"), _UNAPPROVED),
    ("update", "marketplace-object"): ("DEPLOYED=clean",),
    # ``apm marketplace update NAME`` with catalog-declared packages installed.
    ("marketplace", "marketplace-object"): (
        "SCOPE=project",
        "NET=online",
        "TGT=single-unchanged",
        "SELECT=on",
        "DEPLOYED=clean",
    ),
    ("marketplace", "plugin-at-mkt"): ("TGT=multi-unchanged", _UNAPPROVED, "GATE=none"),
    # HOSTID (E1), read from the lock row: the default host, a host on a port, the proxy.
    **{
        (op, "git-object"): (*_hostid("bare-default", lock), *_hostid("qualified-host-port", lock))
        for op, lock in _HOST_LOCKS
    },
    **{(op, "shorthand"): _hostid("proxy-logical", lock) for op, lock in _HOST_LOCKS},
    ("update", "pkg-registry"): ("DEPLOYED=clean",),
    **{("install", form): (*_MANIFEST_CONTEXT, "DEPLOYED=clean") for form in LOCAL_CATALOGS},
}
# decide_pass: each package with executables is installed at every decided gate level;
# a local bundle is installed again once approved.
X_CONTEXT = {
    **X_CONTEXT,
    **{
        ("install", form): (*X_CONTEXT[("install", form)], *_DECIDED)
        for form in ("plugin-at-mkt", "native", "pkg-registry", *LOCAL_CATALOGS)
    },
    ("install", "bundle"): (*X_CONTEXT[("install", "bundle")], "GATE=allowed"),
    ("marketplace", "plugin-at-mkt"): (*X_CONTEXT[("marketplace", "plugin-at-mkt")], *_DECIDED),
}
_FLAG_CONTEXT = {
    "--force": "FORCE=on",
    "--update": "UPDATE=on",
    "--frozen": "FROZEN=on",
    "--target": "SELECT=on",
}


def rule_cells() -> frozenset[str]:
    """Rule cells the spine witnesses directly (U-FIRST-PARTY-MCP)."""
    return frozenset({FIRST_PARTY_MCP_CELL})


def x_cells() -> frozenset[str]:
    """Context obligation cells (see the module docstring)."""
    return frozenset(
        f"X|{op}|{form}|{context}"
        for (op, form), contexts in X_CONTEXT.items()
        for context in contexts
    )


def package_name(token: str) -> str | None:
    """The world package a preview or lock token names (``../p-child`` -> p-child)."""
    last = token.rstrip("/").rsplit("/", 1)[-1].split("#", 1)[0].split("@", 1)[0]
    return next((name for name in _NAMES if last.startswith(name)), None)


def preview_names(output: str) -> frozenset[str]:
    names = {
        package_name(match.group(1))
        for match in map(_PREVIEW_LINE.match, output.splitlines())
        if match
    }
    # A local bundle preview lists the paths it would deploy, one per line, after
    # "Would deploy N file(s) from local bundle"; each names its package in a segment.
    listing = False
    for line in output.splitlines():
        if _BUNDLE_PREVIEW.search(line):
            listing = True
        elif listing and _PREVIEW_PATH.match(line):
            parts = PurePosixPath(line.strip()).parts
            names |= {package_name(part) for part in parts}
            names |= {package_name(PurePosixPath(line.strip()).stem.split(".")[0])}
        else:
            listing = False
    return frozenset(name for name in names if name)


def real_changes(before: Observation, after: Observation) -> tuple[frozenset[str], frozenset[str]]:
    """(changed-or-added, removed) package names between two observations."""
    rows_before, rows_after = _rows(before), _rows(after)
    changed = {name for name, row in rows_after.items() if rows_before.get(name) != row}
    removed = set(rows_before) - set(rows_after)
    difference = before.artifacts.snapshot("project").diff(after.artifacts.snapshot("project"))
    for path in difference.added | difference.removed | difference.changed:
        parts = path.split("/")
        if parts[:2] == [".agents", "skills"] and len(parts) > 2:
            name = package_name(parts[2])
            (removed if path in difference.removed and len(parts) == 3 else changed).add(name)
    for server in _mcp_servers(before) ^ _mcp_servers(after):
        changed.add(package_name(server))
    return frozenset(changed - {None}), frozenset(removed - {None})


def _rows(observation: Observation) -> dict[str, dict]:
    lock = observation.lock
    if lock is None:
        return {}
    return {
        name: {key: dependency.to_dict().get(key) for key in _ROW_CONTENT}
        for dependency in lock.get_package_dependencies()
        if (name := package_name(dependency.repo_url or dependency.name or ""))
    }


def _mcp_servers(observation: Observation) -> frozenset[str]:
    path = observation.deploy_root / ".mcp.json"
    if not path.is_file():
        return frozenset()
    return frozenset(json.loads(path.read_text(encoding="utf-8")).get("mcpServers") or {})


# Strict known cells this machine discharges; #4214, #4572 and #4639 are fixed (LSP-only
# packages survive uninstall; a git -> registry switch drops the stale .apm-pin; a
# local-catalog plugin keeps its marketplace identity under install --frozen).
KNOWN_CELLS: tuple[KnownCell, ...] = ()


def _instruction_text(package: str) -> str:
    # A file-type glob keeps a per-file rule on every deployed target; Claude routes
    # '**' instructions to AGENTS.md through compile instead (#3939, #4005).
    return f'---\napplyTo: "**/*.py"\n---\n\nFollow the {package} conventions.\n'


def author_catalog(root: Path, name: str, package: str, *, as_file: bool) -> Path:
    """A local catalog listing one plugin: skill, hook, bin, MCP, LSP, canvas and an instruction.

    Returns the source ``apm marketplace add`` takes: the catalog directory, or (with
    *as_file*) its ``marketplace.json``, whose relative plugin sources resolve from
    the file's own directory (marketplace/resolver.py resolve_local_plugin_path).
    """
    factory = LocalPackageFactory(root / "plugins")
    plugin = factory.create(
        package,
        version="1.0.0",
        mcp_dependencies=[
            {
                "name": f"{package}-mcp",
                "registry": False,
                "transport": "stdio",
                "command": INERT_COMMAND,
                "args": ["--stdio"],
            }
        ],
        lsp_dependencies=[
            {
                "name": f"{package}-server",
                "command": INERT_COMMAND,
                "args": ["--stdio"],
                "extensionToLanguage": {".fixture": "fixture"},
            }
        ],
    )
    factory.add_skill(plugin, package, skill_text(package, f"Use {package}."))
    factory.add_instruction(plugin, package, _instruction_text(package))
    factory.add_hook(plugin, "session", SESSION_HOOK)
    factory.add_canvas(plugin, package, CANVAS, assets={PurePosixPath("icon.txt"): b"c\n"})
    script = plugin.root / "bin" / package
    script.parent.mkdir(parents=True)
    script.write_text(BIN, encoding="ascii")
    script.chmod(0o755)
    document = {
        "name": name,
        "owner": {"name": "APM Lifecycle"},
        "plugins": [
            {
                "name": package,
                "description": f"Lifecycle local catalog plugin {package}",
                "source": f"./{plugin.root.relative_to(root).as_posix()}",
            }
        ],
    }
    catalog = root / "marketplace.json" if as_file else root / ".claude-plugin" / "marketplace.json"
    catalog.parent.mkdir(parents=True, exist_ok=True)
    catalog.write_text(json.dumps(document, indent=2) + "\n", encoding="ascii")
    return catalog if as_file else root


class SourceMachine(MachineBase):
    """Reference model of dependency forms, checked against the real CLI at project scope."""

    known = KNOWN_CELLS

    def __init__(self, bench: Bench) -> None:
        super().__init__(bench, ModelState(), KINDS)
        self.slots: dict[str, Choice] = {}
        self.entries: dict[str, object] = {}
        self.shape = "github"
        self.network = "online"
        self.converged = False
        self.registered = False
        # Slot -> targets of the last resolving step that handled it: a later step under
        # the same targets is "unchanged" for that slot.
        self.resolved_targets: dict[str, frozenset[str]] = {}
        # Bundle slot -> targets its files were copied into: ``apm install <bundle>`` is
        # imperative (reference/cli/install.md), so a manifest install after a target
        # widening deploys nothing new for it; a dropped target stays dropped.
        self.bundle_targets: dict[str, frozenset[str]] = {}
        self.lock_before = "absent"
        self.proxy = False
        # Local catalog form -> its marketplace.json (the file ``marketplace update`` reads).
        self.catalogs: dict[str, Path] = {}
        # A dependency left apm_modules/ (undeclared, or moved between a local path and a
        # remote checkout): install drops its files and lock rows and keeps the checkout,
        # which ``apm prune`` then removes (docs: reference/cli/install.md, stale files).
        self.prune_pending = False
        # A declared team's AGENTS.md carries every instruction (#5393, #6981), so a
        # step that changed the instruction set leaves one compile to write it; every
        # compile after that one is a byte no-op (I2). ``noop_compiles`` counts the
        # converged compiles I2 judged: the negative control.
        self.compile_pending = False
        self.noop_compiles = 0
        # Each install of a bundle whose server another declared package also ships:
        # (route, outcome). The discriminator the spine records: main admits the loose
        # install while that package's server is parked and refuses it once written; the
        # native route refuses at the first conflicting step (_SERVER_TWINS).
        self.twin_installs: list[tuple[str, str]] = []

    def instruction_set(self) -> frozenset[tuple[str, bytes]]:
        """Every instruction file compile reads: project sources and installed packages."""
        project = Path(self.bench.world.project)
        found = set()
        for root in (project / ".apm", project / "apm_modules"):
            if root.is_dir():
                for path in root.rglob("*.instructions.md"):
                    if path.is_file():
                        found.add((path.relative_to(project).as_posix(), path.read_bytes()))
        return frozenset(found)

    # -- model -----------------------------------------------------------------

    def declared_model(self) -> ModelState:
        names = {c.package for c in self.slots.values() if c.package in KINDS}
        names |= {
            _MODELED_BUNDLES[c.package]
            for c in self.slots.values()
            if c.package in _MODELED_BUNDLES
        }
        names |= {"p-skill"} if "remote-skill" in self.slots else set()
        names |= {"p-exec"} if "remote-exec" in self.slots else set()
        if names & _DIAMOND:
            names.add("p-child")
        return ModelState(
            declared=frozenset(names),
            decisions=self.model.decisions,
            revoked=self.model.revoked,
            targets=self.model.targets,
            exec_gate=self.model.exec_gate,
        )

    def remote(self) -> bool:
        return any(choice.form in _REMOTE_FORMS for choice in self.slots.values())

    def exits(self, op: str, *, dry_run: bool = False) -> frozenset[int]:
        if op == "compile" and not self.bench.lock_path.is_file():
            return frozenset({1})  # "No APM content found to compile"
        if self.network == "offline" and self.remote() and op in ("install", "update", "lock"):
            return frozenset({0, 1})
        return frozenset({0})

    def cells(self, op: str, mode: str, choices: Collection[Choice]) -> list[str]:
        cells = []
        for choice in choices:
            if not acts(op, choice):
                continue
            cells.append(f"T5|{mode}|{op}|{choice.form}")
            cells += [f"T3|{op}|{choice.form}|{kind}" for kind in choice.prims]
        return cells

    def contexts(self, step: Step, op: str, args: tuple[str, ...], choice: Choice) -> list[str]:
        """The ``X`` ids of *choice* that this successful real step of *op* ran in."""
        found = {f"SCOPE={self.bench.scope}"}
        if self.network == "online":
            found.add("NET=online")
        if self.model.targets == self.resolved_targets.get(choice.slot, self.model.targets):
            shape = "single" if len(self.model.targets) == 1 else "multi"
            found.add(f"TGT={shape}-unchanged")
        found |= {context for flag, context in _FLAG_CONTEXT.items() if flag in args}
        if op == "marketplace" and MARKET in args:
            found.add("SELECT=on")  # ``apm marketplace update NAME`` names one catalog
        # GATE=none is "no executables gate configured" (factors.py GateLevel "none");
        # with the gate on, only the executable kinds of a package have a gate level.
        # A local bundle is modeled (approved, deployed) under its package's name.
        name = _MODELED_BUNDLES.get(choice.package, choice.package)
        if "executables" not in self.bench.manifest():
            found.add("GATE=none")
        elif choice.form not in _MCP_FORMS:
            # The project's own MCP servers are first-party: the gate never parks them.
            gated = choice.kinds - UNGATED_KINDS
            levels = {self.model.gate(name, kind) for kind in gated}
            found |= {f"GATE={_GATE_LEVEL.get(level, level)}" for level in levels}
        if any(cell.startswith(f"{name}/") for cell in step.before.deployed):
            found.add("DEPLOYED=clean")
        hostid = None
        if any(c.startswith("HOSTID=") for c in X_CONTEXT.get((op, choice.form), ())):
            hostid = self.hostid(step.before if op == "uninstall" else step.after, choice)
        if hostid is not None:
            lock = "absent" if step.before.lock is None else self.lock_before
            found |= {f"HOSTID={hostid}", f"HOSTID={hostid}|LOCK={lock}"}
        listed = X_CONTEXT.get((op, choice.form), ())
        return [f"X|{op}|{choice.form}|{context}" for context in sorted(found & set(listed))]

    # -- manifest ----------------------------------------------------------------

    def entry(self, choice: Choice) -> object:
        packages = self.bench.world.packages
        if choice.form == "shorthand":
            return f"lifecycle/{choice.package}#{REF}"
        if choice.form == "git-object":
            return {"git": f"{self.host_url()}/{choice.package}.git", "ref": REF}
        if choice.form == "marketplace-object":
            return {"name": choice.package, "marketplace": MARKET}
        if choice.form in LOCAL_CATALOGS:
            return {"name": choice.package, "marketplace": LOCAL_CATALOGS[choice.form][0]}
        if choice.form == "pkg-registry":
            return {
                "registry": registry.NAME,
                "id": f"lifecycle/{choice.package}",
                "version": "1.0.0",
            }
        if choice.package == DOC_PACKAGE:
            return str(self.author_doc())
        return packages[choice.package].spec

    def host_url(self) -> str:
        """URL prefix of the world's repositories under the current host shape."""
        services = self.bench.world.services
        if self.shape != PORTED:
            return services.host_alias(self.shape)
        host, prefix = HOST_ALIASES["ghes"]
        return f"https://{host}:{_PORT}/{prefix}"

    def declared_hostid(self, choice: Choice) -> str | None:
        """The HOSTID shape *choice*'s declaration must produce in the lock (E1)."""
        if self.proxy:
            return "proxy-logical" if choice.form == "shorthand" else None
        if choice.form == "git-object":
            return {"github": "bare-default", PORTED: "qualified-host-port"}.get(self.shape)
        return "bare-default" if choice.form in ("shorthand", "plugin-at-mkt") else None

    def hostid(self, observation: Observation, choice: Choice) -> str | None:
        """The declared HOSTID once the lock row records it exactly: host, port, prefix, key."""
        hostid = self.declared_hostid(choice)
        if hostid is None:
            return None
        lock = observation.lock
        # Rule (e), D6 = B (QL 03:15): an explicit bundle install declares the bundle,
        # so its `_local/<archive>` row is another form's; only this form's rows count.
        rows = [
            row
            for row in (lock.get_package_dependencies() if lock else ())
            if package_name(row.repo_url or "") == choice.package
            and not (row.repo_url or "").startswith("_local/")
        ]
        assert len(rows) == 1, f"{choice.package}: lock rows {[r.repo_url for r in rows]}"
        row = rows[0]
        repo = f"lifecycle/{choice.package}"
        ghes = HOST_ALIASES["ghes"][0]
        expected = {
            "bare-default": (GITHUB_HOST, None, None, repo),
            "qualified-host-port": (ghes, _PORT, None, f"{ghes}:{_PORT}/{repo}"),
            "proxy-logical": (PROXY_HOST, None, PROXY_PREFIX, repo),
        }[hostid]
        found = (row.host, row.port, row.registry_prefix, row.get_unique_key())
        assert found == expected, f"{hostid} lock row of {choice.package}: {found} != {expected}"
        return hostid

    def selector(self, choice: Choice) -> str:
        """The ``apm uninstall`` argument that selects *choice*."""
        if choice.form in ("marketplace-object", "plugin-at-mkt"):
            return f"{choice.package.split('-bundle')[0]}@{MARKET}"
        if choice.form in LOCAL_CATALOGS:
            return f"{choice.package}@{LOCAL_CATALOGS[choice.form][0]}"
        if choice.form in ("shorthand", "pkg-registry"):
            return f"lifecycle/{choice.package}"
        entry = self.entries[choice.slot]
        return entry["git"] if isinstance(entry, dict) and "git" in entry else str(entry)

    def write_slot(self, slot: str, entry: object | None) -> None:
        data = self.bench.manifest()
        deps = data.setdefault("dependencies", {})
        if slot in _MCP_SERVERS:
            server = _MCP_SERVERS[slot]
            deps["mcp"] = [m for m in deps.get("mcp") or [] if server not in str(m)]
        else:
            old = self.entries.get(slot)
            deps["apm"] = [e for e in deps.get("apm") or [] if e != old]
            if entry is not None:
                deps["apm"].append(entry)
        self.bench.write_manifest(data)

    # -- steps -------------------------------------------------------------------

    def command(
        self,
        op: str,
        args: tuple[str, ...],
        choices: Collection[Choice],
        dry_run: bool,
        verify: Callable[[Step], None] | None = None,
        exits: frozenset[int] | None = None,
    ) -> Step:
        """Run *op* (after its ``--dry-run`` preview when asked) and credit T3/T5 cells."""
        # The lock state this step starts from (absent is read from the observation).
        self.lock_before = "consistent" if self.converged else "stale"
        requested = self.declared_model()
        if op == "uninstall":
            requested = self._without(requested, choices)
        allowed = requested if op not in _KEEPING else self._keeping(requested)
        preview = self.preview(op, args, choices) if dry_run and op not in _NO_DRY_RUN else None
        converged = self.converged and self.network != "offline" and op != "uninstall"
        converged = converged and not (op == "prune" and self.prune_pending)
        converged = converged and not (op == "compile" and self.compile_pending)
        instructions = self.instruction_set()
        step = self.step(
            (op, *args),
            exits=exits or self.exits(op),
            cells=self.cells(op, "real", choices),
            converged=converged,
            model=allowed,
            allowed={"home": (*_PROJECT_HOME_ALLOWED, *_CATALOG_CACHE, _PINS, _PINS_LOCK)},
        )
        self.egress(step)
        if step.result.returncode == 0:
            if verify is not None:
                verify(step)
            if op == "prune":
                self.prune_pending = False
            if op == "compile":
                self.compile_pending = False
                self.noop_compiles += converged
            elif self.instruction_set() != instructions:
                self.compile_pending = True
            self.credit(step, op, args, choices, preview)
            self.model = requested
            self.converged = op not in _KEEPING or self.converged
            if op not in _KEEPING:
                for choice in choices:
                    self.resolved_targets[choice.slot] = self.model.targets
            for slot in self.bundle_targets:
                self.bundle_targets[slot] &= self.model.targets
        return step

    def preview(
        self, op: str, args: tuple[str, ...], choices: Collection[Choice]
    ) -> tuple[Step, frozenset[str]] | None:
        step = self.step(
            (op, *args, "--dry-run"),
            exits=self.exits(op, dry_run=True),
            cells=self.cells(op, "dry-run", choices),
            read_only=True,
            mutating=False,
            allowed={"home": (*_PROJECT_HOME_ALLOWED, *_CATALOG_CACHE)},
        )
        self.egress(step)
        if step.result.returncode != 0:
            return None
        for cell in self.cells(op, "dry-run", choices):
            if cell.startswith("T5|"):
                check_obligation(
                    cell,
                    strength="e2e-evidence",
                    before=step.before,
                    after=step.after,
                    result=step.result,
                    evidence=Evidence(unchanged=_DURABLE, exit=0),
                )
        output = f"{step.result.stdout}\n{step.result.stderr}"
        incomplete = frozenset({"*incomplete"}) if _INCOMPLETE.search(output) else frozenset()
        return step, preview_names(output) | incomplete

    def credit(
        self, step: Step, op: str, args: tuple[str, ...], choices: Collection[Choice], preview
    ) -> None:
        observed = expected = True
        if preview is not None:
            changed, removed = real_changes(preview[0].before, step.after)
            named = preview[1]
            unnamed = changed - named
            if "*incomplete" not in named:
                unnamed |= removed - named
            observed, expected = sorted(unnamed), []
        self.instructions_witnessed(step, op, choices)
        cells = self.cells(op, "real", choices)
        for choice in choices:
            if applies(op, choice.form):
                cells += self.contexts(step, op, args, choice)
        for cell in dict.fromkeys(cells):
            if cell in KNOWN_CELLS_BY_ID:
                continue
            check_obligation(
                cell,
                strength="e2e-evidence",
                before=step.before,
                after=step.after,
                result=step.result,
                evidence=Evidence(
                    unchanged={"outside": ("*",)},
                    exit=0,
                    expected=expected,
                    observed=observed,
                ),
            )

    def instructions_witnessed(self, step: Step, op: str, choices: Collection[Choice]) -> None:
        """An other-file credit needs its evidence: each package's instruction under every
        current target that deploys instructions, with its text, recorded in the lock."""
        docs = [c for c in choices if "other-file" in c.prims and acts(op, c)]
        if not docs or op == "uninstall":
            return
        from apm_cli.core.deployment_ledger import DeploymentLedgerCodec

        lock = step.after.lock
        recorded: set[str] = set()
        if lock is not None:
            recorded |= {p for dep in lock.get_package_dependencies() for p in dep.deployed_files}
            recorded |= set(lock.local_deployed_files)
            recorded |= set(DeploymentLedgerCodec.local_bundle_paths(lock))
            recorded |= set(DeploymentLedgerCodec.deployed_file_hashes(lock))
        for choice in docs:
            # A local bundle deploys its source package's instruction (p-pack-bundle -> p-pack).
            name = _MODELED_BUNDLES.get(choice.package, choice.package)
            targets = self.model.targets
            if choice.form == "bundle":
                targets &= self.bundle_targets.get(choice.slot, targets)
            for target in sorted(targets):
                mapping = KNOWN_TARGETS[target].primitives.get("instructions")
                if mapping is None:
                    continue
                relative = (
                    f"{KNOWN_TARGETS[target].root_dir}/{mapping.subdir}/{name}{mapping.extension}"
                )
                path = step.after.deploy_root / relative
                where = f"{op} {choice.form} {choice.package}: {relative}"
                assert path.is_file(), f"{where} is not deployed"
                text = path.read_text(encoding="utf-8")
                assert f"Follow the {name} conventions." in text, f"{where}: {text!r}"
                assert relative in recorded, f"{where} is not recorded in the lock"

    def egress(self, step: Step) -> None:
        """Proxy-only law: online, every request reaches a world host through the proxy."""
        log = self.bench.world.services.egress_log()
        self.bench.world.services.reset()
        if self.network == "offline":
            assert not log, f"offline step reached the proxy: {log}"
            return
        strays = [
            entry for entry in log if entry["host"] not in WORLD_HOSTS or entry["status"] == 502
        ]
        assert not strays, f"{step.op.name} reached hosts outside the world: {strays}"

    def _without(self, model: ModelState, choices: Collection[Choice]) -> ModelState:
        slots = {c.slot for c in choices}
        kept = {k: v for k, v in self.slots.items() if k not in slots}
        saved, self.slots = self.slots, kept
        try:
            return self.declared_model()
        finally:
            self.slots = saved

    def _keeping(self, model: ModelState) -> ModelState:
        return model.declare(*self.model.declared)

    def _choices(self) -> list[Choice]:
        return list(self.slots.values())

    # -- rules (at most ten) -----------------------------------------------------

    @initialize()
    def register_marketplace(self) -> None:
        """``apm marketplace add``: register, repeat (I2), and refuse an unknown catalog (I7)."""
        url = self.bench.world.services.marketplace_url
        for converged in (False, True):
            self.egress(self.marketplace_add(url, {0}, converged))
        self.egress(self.marketplace_add(url.rsplit("/", 1)[0] + "/no-such-catalog", {1}, False))
        self.registered = True

    def ensure_catalog(self, form: str) -> None:
        """Author and register the local catalog of *form* once (``apm marketplace add``)."""
        if form in self.catalogs:
            return
        name, package = LOCAL_CATALOGS[form]
        root = self.bench.world.root / "catalogs" / name
        source = author_catalog(root, name, package, as_file=form == "file-mkt")
        self.egress(self.marketplace_add(str(source), {0}, False))
        self.catalogs[form] = (
            source if source.is_file() else root / ".claude-plugin" / "marketplace.json"
        )

    def refresh_marketplace(self, *, every: bool = False) -> None:
        """``apm marketplace update [NAME]``: revalidates catalog caches, never the project.

        Named, it revalidates the world's git catalog; with *every*, all registered ones.
        A local catalog is read without a cache, so each one gains a probe plugin first:
        its refreshed plugin count proves the command re-read that catalog.
        """
        choices = [
            c
            for c in self._choices()
            if c.form in _MARKET_FORMS and (every or c.form not in LOCAL_CATALOGS)
        ]
        args = ("marketplace", "update") if every else ("marketplace", "update", MARKET)
        probed = {c.form: self.catalogs[c.form] for c in choices if c.form in LOCAL_CATALOGS}
        saved = {form: path.read_bytes() for form, path in probed.items()}
        for path in probed.values():
            document = json.loads(path.read_text(encoding="ascii"))
            probe = {**document["plugins"][0]}
            probe["name"] = f"{probe['name']}-probe"
            document["plugins"].append(probe)
            path.write_text(json.dumps(document, indent=2) + "\n", encoding="ascii")
        step = self.step(
            args,
            exits={0},
            cells=self.cells("marketplace", "real", choices),
            mutating=True,
            forbidden={"project": ("*",), "outside": ("*",)},
            allowed={"home": (*_PROJECT_HOME_ALLOWED, *_CATALOG_CACHE, _PINS, _PINS_LOCK)},
        )
        catalog = [
            entry
            for entry in self.bench.world.services.egress_log()
            if entry["status"] == 200 and f"/{ORG}/{MARKETPLACE_REPO}" in entry["path"]
        ]
        assert catalog, "marketplace update revalidated nothing (no catalog request)"
        output = f"{step.result.stdout}\n{step.result.stderr}"
        for form, path in probed.items():
            name = LOCAL_CATALOGS[form][0]
            refreshed = re.search(rf"^\s*{re.escape(name)} \(2 plugins\)\s*$", output, re.M)
            assert refreshed, f"marketplace update did not re-read {name}: {output}"
            path.write_bytes(saved[form])
        self.egress(step)
        cells = self.cells("marketplace", "real", choices)
        for choice in choices:
            cells += self.contexts(step, "marketplace", args, choice)
        for cell in dict.fromkeys(cells):
            check_obligation(
                cell,
                strength="e2e-evidence",
                before=step.before,
                after=step.after,
                result=step.result,
                evidence=Evidence(unchanged={"project": ("*",), "outside": ("*",)}, exit=0),
            )

    def marketplace_add(self, url: str, exits: set[int], converged: bool) -> Step:
        return self.step(
            ("marketplace", "add", url),
            exits=exits,
            converged=converged,
            mutating=True,
            forbidden={"project": ("*",), "outside": ("*",)},
            allowed={},
        )

    @rule(choice=st.sampled_from(CHOICES), dry_run=st.booleans())
    def declare(self, choice: Choice, dry_run: bool) -> None:
        if choice.form in LOCAL_CATALOGS:
            self.ensure_catalog(choice.form)
        if choice.form in _CLI_FORMS:
            self.declare_by_cli(choice, dry_run)
            return
        entry = self.entry(choice)

        def change() -> None:
            self.write_slot(choice.slot, entry)

        had = self.slots.get(choice.slot)
        self.edit(f"declare-{choice.form}", change)
        if had is not None and had.form != choice.form and _LOCAL_FORMS & {had.form, choice.form}:
            self.prune_pending = True  # the checkout moves between _local/ and a remote path
        self.entries[choice.slot] = entry
        self.slots[choice.slot] = choice
        self.converged = False

    def declare_by_cli(self, choice: Choice, dry_run: bool, flags: tuple[str, ...] = ()) -> None:
        if choice.form == "mcp-registry":
            args: tuple[str, ...] = ("--mcp", REGISTRY_SERVER)
        elif choice.form == "inline-mcp":
            args = ("--mcp", INLINE_SERVER, "--", INERT_COMMAND, "--stdio")
        elif choice.form == "bundle":
            source = choice.package.removesuffix("-bundle")
            args = (self.bench.world.packages[f"{source}:bundle"].spec, *flags)
        else:
            args = (f"p-exec@{MARKET}",)
        had = self.slots.get(choice.slot)
        if had is not None and had.form != choice.form:
            self.undeclare(choice.slot)  # one identity, one declaring form
            had = None
        before = self._apm_entries()
        self.slots[choice.slot] = choice
        self.converged = False
        copied = self.bundle_targets.get(choice.slot)
        refused = self.owner_refuses(choice)
        route = self.bundle_route(choice) if choice.form == "bundle" else "loose"
        if choice.form == "bundle":
            self.bundle_targets[choice.slot] = self.model.targets
        step = self.command(
            "install",
            args,
            (choice,),
            dry_run and choice.form not in _MCP_FORMS and not refused,
            exits=frozenset({1}) if refused else None,
        )
        if refused:
            self.assert_owner_refusal(step, choice)
        twin = _SERVER_TWINS.get(choice.package)
        if twin is not None and twin[0] in self.slots and not dry_run:
            outcome = "refused" if refused else "admitted"
            self.twin_installs.append((route, outcome))
            if not refused:
                # The loose admission, as on main: the bundle installs and records itself.
                assert step.result.returncode == 0, step.result.stderr
        if step.result.returncode != 0:
            if choice.form == "bundle":
                self.bundle_targets.pop(choice.slot)
                if copied is not None:
                    self.bundle_targets[choice.slot] = copied
            if had is None:
                self.slots.pop(choice.slot)
            return
        if choice.form == "bundle":
            _assert_explicit_bundle_row(step.after.lock, args[0])
        added = [entry for entry in self._apm_entries() if entry not in before]
        # Rule (e), D6 = B: a native explicit bundle install declares its path, as a
        # plugin-at-mkt install declares its entry; undeclaring the slot removes it.
        if choice.form in ("plugin-at-mkt", "bundle") and added:
            self.entries[choice.slot] = added[0]

    def owner_refuses(self, choice: Choice) -> bool:
        """Whether ``apm install <bundle>`` refuses *choice* for a server another owns."""
        twin = _SERVER_TWINS.get(choice.package)
        if twin is None or twin[0] not in self.slots:
            return False
        if self.bundle_route(choice) == "native":
            return True  # native: the declared owner holds the name, parked or written
        lock = _quiet_lock(self.bench.lock_path)
        owner = None if lock is None else lock.mcp_config_provenance.get(twin[1])
        return owner is not None and not owner.startswith("bundle:")

    def bundle_route(self, choice: Choice) -> str:
        """The route ``apm install <bundle>`` takes: native for a Claude target once the
        bundle's plugin would run (gate off, or every gated kind of it approved; bin/
        follows --trust-bin), else 1.0.0's local-bundle route (rule (e), #7186)."""
        if "claude" not in self.model.targets:
            return "loose"
        if not self.model.exec_gate:
            return "native"
        name = _MODELED_BUNDLES.get(choice.package, choice.package)
        kinds = set(KINDS.get(name, choice.prims)) - set(UNGATED_KINDS) - {"bin"}
        allowed = all(self.model.decisions.get((name, kind)) == "allowed" for kind in kinds)
        return "native" if allowed else "loose"

    def assert_owner_refusal(self, step: Step, choice: Choice) -> None:
        """The refusal names the server and leaves every project root byte-equal."""
        server = _SERVER_TWINS[choice.package][1]
        output = f"{step.result.stdout}\n{step.result.stderr}"
        assert _OWNED_REFUSAL.format(server=server) in output, output
        diff = step.before.artifacts.snapshot("project").diff(
            step.after.artifacts.snapshot("project")
        )
        assert not (diff.added | diff.removed | diff.changed), diff
        assert step.before.lock == step.after.lock

    def _apm_entries(self) -> list:
        return list(self.bench.manifest().get("dependencies", {}).get("apm") or [])

    @rule(slot=st.sampled_from(sorted({c.slot for c in CHOICES})))
    def undeclare(self, slot: str) -> None:
        if slot not in self.slots:
            return
        self.edit(f"undeclare-{self.slots[slot].form}", lambda: self.write_slot(slot, None))
        self.prune_pending = True
        self.slots.pop(slot)
        self.entries.pop(slot, None)
        self.converged = False

    @rule(
        op=st.sampled_from(("install", "update", "prune", "compile", "lock")), dry_run=st.booleans()
    )
    def reconcile(self, op: str, dry_run: bool) -> None:
        args = ("--yes",) if op == "update" else ()
        choices = [c for c in self._choices() if applies(op, c.form)]
        bundles = op in _BUNDLE_OPS and any(c.form == "bundle" for c in choices)
        self.command(
            op, args, choices, dry_run, verify=self.keeps_local_bundles if bundles else None
        )

    def keeps_local_bundles(self, step: Step) -> None:
        """lock and compile keep every local bundle's deployment-ledger record (a bundle has no
        manifest entry, so nothing may resolve it away)."""
        from apm_cli.core.deployment_ledger import DeploymentLedgerCodec

        def bundles(observation: Observation) -> frozenset[str]:
            lock = observation.lock
            if lock is None:
                return frozenset()
            return DeploymentLedgerCodec.local_bundle_values(
                DeploymentLedgerCodec.from_lockfile(lock)
            )

        recorded, kept = bundles(step.before), bundles(step.after)
        assert kept == recorded, f"{step.op.name}: {sorted(recorded)} -> {sorted(kept)}"

    def author_doc(self) -> Path:
        """A local package that ships only an instruction (other-file), authored once."""
        root = self.bench.world.root / "authored" / DOC_PACKAGE
        if not root.exists():
            factory = LocalPackageFactory(root.parent)
            package = factory.create(DOC_PACKAGE, version="1.0.0")
            factory.add_instruction(package, DOC_PACKAGE, _instruction_text(DOC_PACKAGE))
        return root

    def gate_off_pass(self) -> None:
        """No executables gate: every declared form deploys without approval (GATE=none).

        Restoring the gate then retires every package executable that is no longer
        approved, while the project's own MCP servers (declared in its apm.yml, so
        first-party) stay configured.
        """
        saved = self.bench.manifest()["executables"]

        def set_gate(value: object) -> Callable[[], None]:
            def change() -> None:
                data = self.bench.manifest()
                data.pop("executables", None)
                if value is not None:
                    data["executables"] = value
                self.bench.write_manifest(data)

            return change

        self.edit("executables-gate-off", set_gate(None))
        self.model = self.model.with_exec_gate(False)
        self.converged = False
        manifest = [c for c in self._choices() if c.form != "bundle"]
        self.command("install", (), manifest, False, verify=self.gate_off_deploys_everything)
        self.refresh_marketplace(every=True)
        self.edit("executables-gate-on", set_gate(saved))
        self.model = self.model.with_exec_gate(True)
        self.converged = False
        self.command("install", (), manifest, False, verify=self.gate_on_keeps_first_party_mcp)

    def audit_pass(self) -> None:
        """``apm audit --dry-run`` then ``apm audit`` on the converged project.

        Read-only for every declared form, local bundles included; without ``--strip``
        the dry run audits the same way and changes nothing.
        """
        choices = [c for c in self._choices() if acts("audit", c)]
        for mode, args in (("dry-run", ("audit", "--dry-run")), ("real", ("audit",))):
            cells = self.cells("audit", mode, choices)
            step = self.step(
                args,
                exits={0},
                cells=cells,
                read_only=True,
                mutating=False,
                allowed={"home": (*_PROJECT_HOME_ALLOWED, *_CATALOG_CACHE)},
            )
            self.egress(step)
            credited = cells if mode == "real" else [c for c in cells if c.startswith("T5|")]
            for cell in dict.fromkeys(credited):
                check_obligation(
                    cell,
                    strength="e2e-evidence",
                    before=step.before,
                    after=step.after,
                    result=step.result,
                    evidence=Evidence(unchanged=_DURABLE, exit=0),
                )

    def decide(self, args: tuple[str, ...], choices: Collection[Choice], says: str) -> Step:
        """One ``apm approve`` / ``apm deny`` step: it writes only the project's apm.yml.

        *says* is the line each decided package must print (``{name}`` is its name).
        """
        cells = self.cells("approve-deny", "real", choices)
        step = self.step(
            args,
            exits={0},
            cells=cells,
            mutating=True,
            forbidden={"project": ("*",), "outside": ("*",)},
            allowed={"project": ("apm.yml",), "home": _PROJECT_HOME_ALLOWED},
        )
        self.egress(step)
        lines = [says.format(name=re.escape(c.package.removesuffix("-bundle"))) for c in choices]
        for cell in dict.fromkeys(cells):
            check_obligation(
                cell,
                strength="e2e-evidence",
                before=step.before,
                after=step.after,
                result=step.result,
                evidence=Evidence(
                    unchanged={"project": ("apm.lock.yaml",), "outside": ("*",)},
                    exit=0,
                    output_matches=lines,
                ),
            )
        return step

    def _decided(self, verdict: str, choices: Collection[Choice]) -> ModelState:
        model = self.model
        for choice in choices:
            name = _MODELED_BUNDLES.get(choice.package, choice.package)
            kinds = KINDS.get(name, choice.prims)
            model = getattr(model, verdict)(name, kinds)
        return model

    def reinstall(self, manifest: list[Choice], *, refresh: bool) -> None:
        """``apm install`` under the current gate decisions (I4), then the catalog refresh."""
        self.converged = False
        self.command("install", (), manifest, False, verify=self.deploys_what_the_model_allows)
        if refresh:
            self.refresh_marketplace(every=True)

    def decide_pass(self, *, refresh: bool = True) -> None:
        """``apm approve`` / ``apm deny`` on the converged project, every hint executed.

        Each package with executables goes through every executable-gate level, and an
        install (and, with *refresh*, ``marketplace update``) runs at each one:

        - allowed: ``approve --all`` pins them (never a root-declared MCP server: R5,
          U-FIRST-PARTY-MCP);
        - denied-executable: ``deny`` of every one, then the ``apm install`` its hint
          names retires their executables (I4);
        - revoked-after-deploy: approved again, with each local bundle approved by the
          content key ``approve --pending`` prints and installed again as that hint
          says (after the deny: the p-exec bundle's hook file shares the p-exec
          package's name), then the approvals are withdrawn from apm.yml; the
          install retires what they allowed.
        """
        saved = self.bench.manifest().get("executables")
        decisions = self.model.decisions
        manifest = [c for c in self._choices() if c.form != "bundle"]
        packages = [c for c in manifest if acts("approve-deny", c)]
        approved = r"\[\+\] Approved \S*{name} at these exact"
        step = self.decide(("approve", "--all"), packages, approved)
        ids = re.findall(r"^\[\+\] Approved (\S+) at these exact", step.result.stdout, re.M)
        self.model = self._decided("approve", packages)
        self.reinstall(manifest, refresh=refresh)

        step = self.decide(("deny", *ids), packages, r"\[i\] Denied \S*{name}")
        hint = "Run 'apm install' to remove executables already deployed"
        assert hint in step.result.stdout, step.result.stdout
        self.model = self._decided("deny", packages)
        self.reinstall(manifest, refresh=refresh)

        self.decide(("approve", *ids), packages, approved)
        self.model = self._decided("approve", packages)
        bundles = [c for c in self._choices() if c.form == "bundle" and decides(c)]
        if bundles:
            pending = self.step(
                ("approve", "--pending"),
                exits={0},
                read_only=True,
                mutating=False,
                allowed={"home": _PROJECT_HOME_ALLOWED},
            )
            keys = re.findall(r"^\s*apm approve '([^']+)'\s*$", pending.result.stdout, re.M)
            for choice in bundles:
                source = choice.package.removesuffix("-bundle")
                key = next(k for k in keys if k.startswith(f"{source}#"))
                self.decide(("approve", key), [choice], "{name}")
                self.model = self._decided("approve", [choice])
                self.declare_by_cli(choice, False)  # the hint: install the bundle again
        self.reinstall(manifest, refresh=False)
        self.twin_owner_pass(bundles)

        def restore() -> None:
            data = self.bench.manifest()
            data.pop("executables", None)
            if saved is not None:
                data["executables"] = saved
            self.bench.write_manifest(data)

        self.edit("executables-revoke", restore)
        self.model = self._decided("revoke", [*packages, *bundles])
        self.reinstall(manifest, refresh=refresh)
        self.model = replace(self.model, decisions=decisions, revoked=frozenset())

    def twin_owner_pass(self, bundles: Collection[Choice]) -> None:
        """Rule (e), #7186: an approved bundle whose server the declared p-exec package
        has written is refused on either route, writing nothing: by 1.0.0's local-bundle
        route as on main, and natively once a Claude target makes its plugin run."""
        twins = [c for c in bundles if c.package in _SERVER_TWINS]
        if not twins or _SERVER_TWINS[twins[0].package][0] not in self.slots:
            return
        here = next(t for t in TARGET_SETS if frozenset(t) == frozenset(self.model.targets))
        self.declare_by_cli(twins[0], False)
        if "claude" not in here:
            self.retarget(next(t for t in TARGET_SETS if set(here) < set(t) and "claude" in t))
            self.reconcile("install", False)
            self.declare_by_cli(twins[0], False)
            self.retarget(here)
            self.reconcile("install", False)

    def remote_source_pass(self) -> None:
        """The LSP and canvas packages from git, the git catalog and the registry.

        Each remote form replaces the local package (one identity), is reconciled,
        audited, approved by name and installed (allowed), has that approval withdrawn
        and is installed again (revoked-after-deploy, I4), then is uninstalled; the
        local packages are declared again.
        """
        approved = r"\[\+\] Approved \S*{name} at these exact"
        for choice in _REMOTE_SWAPS:
            self.declare(choice, False)
            for op in ("install", "update", "prune", "compile", "lock"):
                self.reconcile(op, False)
            self.audit_pass()
            if choice.form in _MARKET_FORMS:
                self.refresh_marketplace()
            saved = self.bench.manifest().get("executables")
            decisions = self.model.decisions
            manifest = [c for c in self._choices() if c.form != "bundle"]
            self.decide(("approve", choice.package), [choice], approved)
            self.model = self._decided("approve", [choice])
            self.reinstall(manifest, refresh=False)

            def restore(saved: object = saved) -> None:
                data = self.bench.manifest()
                data.pop("executables", None)
                if saved is not None:
                    data["executables"] = saved
                self.bench.write_manifest(data)

            self.edit("executables-revoke", restore)
            self.model = self._decided("revoke", [choice])
            self.reinstall(manifest, refresh=False)
            self.model = replace(self.model, decisions=decisions, revoked=frozenset())
            self.uninstall(choice.slot, True)
        for choice in _LOCAL_SWAPS:
            self.declare(choice, False)
        self.reconcile("install", False)

    def deploys_what_the_model_allows(self, step: Step) -> None:
        """A resolving step deploys exactly the observable surfaces the model allows.

        A local bundle's executables deploy only with an approval of that exact bundle
        content and a bundle install; a manifest install never re-installs a bundle, so
        the project gate (even off) does not deploy them.
        """
        model = self.declared_model()
        bundled = set(_MODELED_BUNDLES.values())
        wanted = {
            "/".join(cell)
            for cell in expected_deployed(model, _EXPECTED_KINDS)
            if (cell[1], cell[2]) in _SURFACE_GLOBS
            and not (
                cell[0] in bundled
                and cell[1] not in UNGATED_KINDS
                and model.decisions.get((cell[0], cell[1])) != "allowed"
            )
        }
        # Rule (e), D6 = B: the explicit p-exec bundle install declares it, and it loads
        # natively for Claude and Copilot; its plugin owns the p-exec MCP server name,
        # so the p-exec package's server gets no loose entry while the bundle is declared.
        # With the p-exec package declared first the native install is refused
        # (_SERVER_TWINS), so only a declared bundle path takes the name.
        declared = self.entries.get("p-exec-bundle")
        if "p-exec-bundle" in self.slots and declared in self._apm_entries():
            wanted -= {f"p-exec/mcp/{target}" for target in ("claude", "copilot")}
        deployed = set(step.after.deployed)
        assert deployed == wanted, f"deployed {sorted(deployed)}, model {sorted(wanted)}"

    def root_mcp_problems(self, step: Step) -> list[str]:
        """The project's declared MCP servers that are not configured or not locked."""
        lock = step.after.lock
        places = {
            "configured in .mcp.json": set(_mcp_servers(step.after)),
            "recorded in the lock": set(lock.mcp_servers if lock else ()),
        }
        problems = []
        for choice in self._choices():
            if choice.form in _MCP_FORMS:
                names = _MCP_NAMES[choice.package]
                problems += [
                    f"{choice.package} not {place}"
                    for place, found in places.items()
                    if not names & found
                ]
        return problems

    def gate_off_deploys_everything(self, step: Step) -> None:
        """No gate: every allowed surface is deployed and no MCP server is parked."""
        self.deploys_what_the_model_allows(step)
        # A plugin that ships bin/ stays parked without --trust-bin, gate or not.
        plugins = self.bench.deploy_root / ".agents" / "plugins"
        missing = [
            c.package
            for c in self._choices()
            if c.form == "native"
            and "bin" not in c.prims
            and not (plugins / c.package / ".claude-plugin").is_dir()
        ]
        assert not missing, f"native plugins not deployed whole: {missing}"
        parked = [
            c.package
            for c in self._choices()
            if c.form == "native" and "bin" in c.prims and (plugins / c.package).exists()
        ]
        assert not parked, f"bin/ plugins deployed without --trust-bin: {parked}"
        problems = self.root_mcp_problems(step)
        assert not problems, "; ".join(problems)
        output = f"{step.result.stdout}\n{step.result.stderr}"
        assert "Parked MCP server" not in output, output

    def gate_on_keeps_first_party_mcp(self, step: Step) -> None:
        """Gate restored: package executables retire; the project's own MCP servers stay.

        Witnesses U-FIRST-PARTY-MCP: with the gate on and nothing approved, every MCP
        server the project declares is configured, locked and never parked.
        """
        self.deploys_what_the_model_allows(step)
        problems = self.root_mcp_problems(step)
        output = f"{step.result.stdout}\n{step.result.stderr}"
        roots = [_MCP_NAMES[c.package] for c in self._choices() if c.form in _MCP_FORMS]
        assert roots, "the gate-on step needs a root-declared MCP server to witness"
        names = set().union(*roots)
        problems += [f"{name} parked" for name in names if f"Parked MCP server '{name}'" in output]
        assert not problems, "; ".join(problems)
        check_obligation(
            FIRST_PARTY_MCP_CELL,
            strength="e2e-evidence",
            before=step.before,
            after=step.after,
            result=step.result,
            evidence=Evidence(present={"project": (".mcp.json",)}, exit=0),
        )

    def context_pass(self) -> None:
        """Install every declared form under --force/--update/--target and --frozen, multi-target."""
        self.retarget(TARGET_SETS[1])
        self.reconcile("install", False)
        selected = ("--target", ",".join(sorted(self.model.targets)))
        manifest = [c for c in self._choices() if c.form != "bundle"]
        self.command("install", ("--force", "--update", *selected), manifest, False)
        self.command("install", ("--frozen",), manifest, False)
        # A bundle whose server another declared package owns is refused (rule (e),
        # _SERVER_TWINS); the CLI forms then run on a bundle whose names are free.
        for choice in self._choices():
            if choice.form == "bundle" and self.owner_refuses(choice):
                self.declare_by_cli(choice, False)
        bundle = next(
            (
                c
                for c in self._choices()
                if c.form == "bundle"
                and c.package not in _PARKED_BUNDLES
                and not self.owner_refuses(c)
            ),
            None,
        )
        if bundle is not None:
            # The first install under the new targets widens them; the second is unchanged.
            self.declare_by_cli(bundle, False)
            self.declare_by_cli(bundle, False, ("--force", *selected))
        self.refresh_marketplace(every=True)
        self.retarget(TARGET_SETS[0])
        self.reconcile("install", False)

    @rule(slot=st.sampled_from(sorted({c.slot for c in CHOICES})), dry_run=st.booleans())
    def uninstall(self, slot: str, dry_run: bool) -> None:
        choice = self.slots.get(slot)
        if choice is None or not applies("uninstall", choice.form):
            return
        self.command("uninstall", (self.selector(choice),), (choice,), dry_run)
        if self.entries.get(slot) not in self._apm_entries():
            self.slots.pop(slot, None)
            self.entries.pop(slot, None)

    def uninstall_together(self, choices: Collection[Choice], dry_run: bool) -> None:
        """One ``apm uninstall`` naming several declared packages."""
        chosen = [c for c in choices if self.slots.get(c.slot) is c]
        if not chosen:
            return
        self.command("uninstall", tuple(map(self.selector, chosen)), chosen, dry_run)
        for choice in chosen:
            if self.entries.get(choice.slot) not in self._apm_entries():
                self.slots.pop(choice.slot, None)
                self.entries.pop(choice.slot, None)

    @rule(mode=st.sampled_from(NETWORK))
    def network_mode(self, mode: str) -> None:
        env = self.bench.world.env
        proxy = self.bench.world.services.proxy_url

        def change() -> None:
            for name in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "ALL_PROXY"):
                env.pop(name, None)
            env["HTTPS_PROXY"] = env["https_proxy"] = _CLOSED_PROXY if mode == "offline" else proxy
            env["NO_PROXY"] = env["no_proxy"] = "" if mode == "proxy-only" else "localhost"
            if mode == "proxy-only":
                env["HTTP_PROXY"] = env["ALL_PROXY"] = proxy

        self.edit(f"network-{mode}", change)
        self.network = mode
        self.bench.world.services.reset()

    @rule(chosen=st.sampled_from(TARGET_SETS))
    def retarget(self, chosen: tuple[str, ...]) -> None:
        targets = chosen

        def change() -> None:
            data = self.bench.manifest()
            data["targets"] = list(targets)
            self.bench.write_manifest(data)

        self.edit("retarget-" + "-".join(targets), change)
        self.model = self.model.with_targets(*targets)
        self.converged = False

    @rule(shape=st.sampled_from(SHAPES))
    def host_alias(self, shape: str) -> None:
        self.shape = shape
        self.declare(_BY_FORM["git-object"], False)

    def hostid_pass(self) -> None:
        """A host on a non-default port and the registry proxy through the lock lifecycle.

        The default host earns its HOSTID cells on the spine's ordinary git steps.
        """
        env = self.bench.world.env
        for shape in (PORTED, "proxy"):
            if shape == "proxy":
                self.edit(
                    "registry-proxy-on", lambda: use_registry_proxy(self.bench.world, only=False)
                )
                self.proxy = True
                self.declare(_BY_FORM["shorthand"], False)
            else:
                self.host_alias(shape)
            for op in ("install", "lock", "update"):
                self.reconcile(op, False)
            self.uninstall("remote-skill", False)
        names = ("PROXY_REGISTRY_URL", "PROXY_REGISTRY_TOKEN", "PROXY_REGISTRY_ONLY")
        self.edit("registry-proxy-off", lambda: [env.pop(name, None) for name in names])
        self.proxy = False


_DURABLE = {
    "home": (_PINS, _PINS_LOCK),
    "project": (
        "apm.yml",
        "apm.lock.yaml",
        "apm_modules",
        ".agents",
        ".github",
        ".claude",
        ".mcp.json",
    ),
    "outside": ("*",),
}


def replay_spine(machine: SourceMachine) -> None:
    """Visit every T3 and T5 cell: each form through each op, with and without --dry-run."""
    machine.register_marketplace()
    for choice in CHOICES:
        if choice.form in ("local-path", "native", *LOCAL_CATALOGS):
            machine.declare(choice, False)
    machine.declare(_REGISTRY_KIT, False)
    for form in ("plugin-at-mkt", "bundle", "mcp-registry", "inline-mcp"):
        for choice in CHOICES:
            if choice.form == form:
                machine.declare(choice, True)
    remote_skills = (*(_BY_FORM[f] for f in ("shorthand", "git-object", "marketplace-object")),)
    remote_skills += (_REGISTRY_SKILL,)
    for choice in remote_skills:
        machine.declare(choice, False)
        for op in ("install", "update", "prune", "compile", "lock"):
            machine.reconcile(op, True)
        machine.audit_pass()
        if choice.form == "marketplace-object":
            machine.refresh_marketplace()
        if choice is _REGISTRY_SKILL:
            machine.context_pass()
            machine.gate_off_pass()
            machine.decide_pass()
    machine.remote_source_pass()
    # p-lsp still survives this uninstall (#4214).
    machine.uninstall("remote-skill", False)
    for slot in ("remote-exec", "p-lsp"):
        machine.uninstall(slot, True)
    machine.declare(_REGISTRY_EXEC, False)
    for op in ("install", "update", "prune", "compile", "lock"):
        machine.reconcile(op, True)
    machine.decide_pass(refresh=False)
    machine.audit_pass()
    machine.uninstall("remote-exec", True)
    for choice in remote_skills:
        machine.declare(choice, False)
        machine.reconcile("install", False)
        machine.uninstall("remote-skill", True)
    machine.uninstall_together([c for c in CHOICES if c.form in LOCAL_CATALOGS], True)
    for slot in (
        "p-parent",
        "p-canvas",
        "p-native-claude",
        "p-native-claude-bin",
        "p-native-claude-exec",
        DOC_PACKAGE,
        "p-kit",
    ):
        machine.uninstall(slot, True)
    for slot in _MCP_SERVERS:
        machine.undeclare(slot)
    machine.reconcile("prune", False)
    for shape in HOST_ALIASES:
        machine.host_alias(shape)
        machine.reconcile("install", False)
    for targets in (*TARGET_SETS[1:], TARGET_SETS[0]):
        machine.retarget(targets)
        machine.reconcile("install", False)
    for mode in NETWORK[1:] + NETWORK[:1]:
        machine.network_mode(mode)
        machine.reconcile("install", False)
    machine.hostid_pass()


def test_source_spine_covers_every_form_and_op(lifecycle_template, tmp_path: Path) -> None:
    """Every OP x SRC x PRIM and DRYRUN x OP x SRC cell earns an oracle receipt."""
    machine = SourceMachine(Bench(WorldPool(lifecycle_template, tmp_path).fresh(), "project"))
    replay_spine(machine)
    # Negative control: a compile after an install that left the instruction set unchanged
    # stays converged, so I2 still judges it a byte no-op.
    assert machine.noop_compiles >= 1, machine.noop_compiles
    # The co-declared pair: loose admitted while the declared server is parked, loose
    # refused once it is written (main's refusal), native refused at the first conflict.
    expected_twins = {("loose", "admitted"), ("loose", "refused"), ("native", "refused")}
    assert expected_twins <= set(machine.twin_installs), machine.twin_installs
    strict = {cell.label for cell in machine.known}
    assert machine.expected_seen == strict, sorted(strict - machine.expected_seen)
    earned = earned_cells(current_node(), "T") | earned_cells(current_node(), "X|")
    earned |= earned_cells(current_node(), "rule|")
    expected = t3_cells() | t5_cells() | x_cells() | rule_cells()
    missing = expected - earned - set(KNOWN_CELLS_BY_ID)
    assert not missing, f"T3/T5/X/rule cells without an oracle receipt: {sorted(missing)}"


def _cache_bytes(bench: Bench) -> dict[str, bytes]:
    """Every byte under apm_modules plus the lockfile: the I2 fixpoint surface."""
    modules = bench.manifest_dir / "apm_modules"
    files = {
        path.relative_to(bench.manifest_dir).as_posix(): path.read_bytes()
        for path in sorted(modules.rglob("*"))
        if path.is_file()
    }
    files[bench.lock_path.name] = bench.lock_path.read_bytes()
    return files


def test_git_to_registry_switch_drops_the_stale_cache_pin(
    lifecycle_template, tmp_path: Path
) -> None:
    """X|install|pkg-registry|UPDATE=on (law I2, #4572).

    PROMISE: P-INV-I2 -- a converged project is a byte fixpoint: after a git ->
    registry source switch the first install drops the git ``.apm-pin`` (owner:
    src/apm_cli/install/cache_pin.py), so a repeat install and ``install --update``
    change no bytes. Control: a registry -> git switch writes a fresh marker.
    """
    from apm_cli.install.cache_pin import MARKER_FILENAME, verify_marker

    bench = Bench(WorldPool(lifecycle_template, tmp_path).fresh(), "project")
    machine = SourceMachine(bench)
    pin = bench.manifest_dir / "apm_modules" / "lifecycle" / "p-skill" / MARKER_FILENAME

    def locked_commit() -> str | None:
        rows = machine.observe().lock.dependencies
        return next(r.resolved_commit for r in rows.values() if "p-skill" in r.repo_url)

    machine.declare(_BY_FORM["shorthand"], False)
    machine.reconcile("install", False)
    commit = locked_commit()
    assert pin.is_file() and commit, "a git install writes the cache pin"
    verify_marker(pin.parent, commit)

    machine.declare(_REGISTRY_SKILL, False)
    machine.reconcile("install", False)
    assert locked_commit() is None
    assert not pin.exists(), "the first registry install must drop the stale git .apm-pin"

    converged = _cache_bytes(bench)
    for args in ((), ("--update",)):
        machine.command("install", args, [_REGISTRY_SKILL], False)
        assert _cache_bytes(bench) == converged, f"install {args} changed bytes (I2)"
    audit = bench.run(("audit",))
    assert audit.returncode == 0, f"{audit.stdout}\n{audit.stderr}"

    machine.declare(_BY_FORM["shorthand"], False)
    machine.reconcile("install", False)
    commit = locked_commit()
    assert pin.is_file() and commit, "a registry -> git switch writes a fresh cache pin"
    verify_marker(pin.parent, commit)


# Every ordered pair of TARGET_SETS, in one walk: A B C A C B A.
_EVERY_TARGET_TRANSITION = (*TARGET_SETS, TARGET_SETS[0], TARGET_SETS[2], *TARGET_SETS[1::-1])
# A harness folder a local source may already sit in -> the harness it deploys in place for.
_IN_PLACE_ROOTS = {".claude/skills": "claude", ".agents/skills": "copilot"}

# Two local sources whose directories share one name (#6544): one _local/review slot.
_SAME_BASENAME = ("./vendor-a/review", "./vendor-b/review")


def _project_bytes(root: Path) -> dict[str, bytes | None]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes() if path.is_file() else None
        for path in sorted(root.rglob("*"))
    }


@pytest.mark.promise("P-LAW-ownership.preserve_unowned")
@pytest.mark.parametrize("folder", sorted(_IN_PLACE_ROOTS))
def test_retarget_never_retires_a_local_source_inside_a_harness_folder(
    lifecycle_template, tmp_path: Path, folder: str
) -> None:
    """X|install|local-path|TARGETS=switch with the source inside a harness folder (#6553).

    PROMISE: P-LAW-ownership.preserve_unowned -- a local dependency declared at
    ``./<harness>/skills/<x>`` deploys in place for that harness; no retarget may
    retire the folder, the user's only copy (owner:
    src/apm_cli/integration/protected_sources.py). Control: the other harness's
    copy exists exactly while that harness is targeted, so a switch away still
    cleans a real deployment.
    """
    bench = Bench(WorldPool(lifecycle_template, tmp_path).fresh(), "project")
    project = bench.manifest_dir
    source = project / folder / "p-inplace"
    (source / "resources").mkdir(parents=True)
    (source / "SKILL.md").write_text(skill_text("p-inplace", "Use p-inplace."), encoding="ascii")
    (source / "resources" / "notes.txt").write_bytes(b"the user's only copy\n")
    original = _project_bytes(source)
    in_place = _IN_PLACE_ROOTS[folder]
    other = next(root for root, harness in _IN_PLACE_ROOTS.items() if harness != in_place)
    copy = project / other / "p-inplace" / "SKILL.md"
    data = bench.manifest()
    data["dependencies"] = {"apm": [{"path": f"./{folder}/p-inplace"}]}
    previous: tuple[str, ...] = ()
    for targets in _EVERY_TARGET_TRANSITION:
        data["targets"] = list(targets)
        bench.write_manifest(data)
        for op in ("install", "prune"):
            result = bench.run((op,))
            step = f"{previous} -> {targets} {op}"
            assert result.returncode == 0, f"{step}: {result.stdout}\n{result.stderr}"
            assert _project_bytes(source) == original, f"{step} changed the local source"
            want = any(t != in_place for t in targets)
            assert copy.is_file() == want, f"{step}: {other} copy present={copy.is_file()}"
        previous = targets


@pytest.mark.promise(
    "P-LAW-reference.distinct_declarations_distinct_slots", "P-LAW-outcome.status_matches_state"
)
def test_local_sources_sharing_a_basename_are_refused_by_every_resolving_op(
    lifecycle_template, tmp_path: Path
) -> None:
    """X|<op>|local-path|SLOT=shared for install, update and lock (#6544).

    PROMISE: P-LAW-reference.distinct_declarations_distinct_slots -- two root local
    dependencies whose directories share a name never share ``apm_modules/_local/<name>``:
    each resolving op fails naming both before any write (owner: MaterializationSlots,
    src/apm_cli/models/dependency/materialization.py). Control: the printed remedy, an
    ``alias:`` on one, lets every op succeed and deploys both skills.
    """
    bench = Bench(WorldPool(lifecycle_template, tmp_path).fresh(), "project")
    project = bench.manifest_dir
    for path, skill in zip(_SAME_BASENAME, ("alpha", "beta"), strict=True):
        root = project / path / ".apm" / "skills" / skill
        root.mkdir(parents=True)
        (project / path / "apm.yml").write_text(
            f"name: {skill}\nversion: 1.0.0\n", encoding="ascii"
        )
        (root / "SKILL.md").write_text(skill_text(skill, f"Use {skill}."), encoding="ascii")
    data = bench.manifest()
    data["targets"] = ["copilot"]
    data["dependencies"] = {"apm": list(_SAME_BASENAME)}
    bench.write_manifest(data)
    before = _project_bytes(project)
    for op in ("install", "update", "lock"):
        result = bench.run((op,))
        out = result.stdout + result.stderr
        assert result.returncode == 1, f"{op} exit {result.returncode}: {out}"
        assert all(path.removeprefix("./") in out for path in _SAME_BASENAME), f"{op}: {out}"
        assert "set 'alias:' on one" in out, f"{op}: {out}"
        assert _project_bytes(project) == before, f"{op} wrote before refusing"

    data["dependencies"] = {"apm": [_SAME_BASENAME[0], {"path": _SAME_BASENAME[1], "alias": "b"}]}
    bench.write_manifest(data)
    for op in ("install", "update", "lock"):
        result = bench.run((op,))
        assert result.returncode == 0, f"aliased {op}: {result.stdout}\n{result.stderr}"
        for skill in ("alpha", "beta"):
            assert (project / ".agents" / "skills" / skill / "SKILL.md").is_file(), (op, skill)


def test_source_generated_sequences_keep_cross_cutting_laws(
    lifecycle_template, tmp_path: Path
) -> None:
    """Generate and shrink form x op sequences, one fresh world per example."""
    pool = WorldPool(lifecycle_template, tmp_path)
    run_state_machine_as_test(
        lambda: SourceMachine(Bench(pool.fresh(), "project")),
        settings=machine_settings(pr_examples=4, nightly_examples=25, steps=8),
    )


# T3/T5/X cells whose oracle fails on main -> their known failure (tracking issue and
# failure signature); the generator marks the obligations they imply known-failing.
KNOWN_CELLS_BY_ID: dict[str, KnownFailure] = {}
