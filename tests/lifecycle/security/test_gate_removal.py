"""Gate removal: a gate change never grows what is deployed (I4, #4107).

PROMISE: P-INV-I4 -- deny, revoke and tightening never widen what is
deployed; the next mutating command removes what is no longer allowed, and
says so (P-INV-I7). Source: tests/lifecycle/oracles.py (I4),
docs/src/content/docs/enterprise/control-executables.mdx.

Shared machinery for the G obligations ``G|<path>|<change>|<kind>``:

- ``gate_paths/<path>.py``: one ``PathSpec`` per G path (arrange + act
  steps, scope, announcement and per-change step overrides);
- ``gate_slices/<kind>.py``: one ``GateSlice`` per KIND (package, target and
  rows: exact id, surface files, strict expected failure);
- ``CHANGES`` here: how each gate change is applied by default (local deny,
  revoke, a definition change, org deny, org turning the gate on, policy
  denying the dependency).

Both directories are discovered; one parametrized test replays every row
through ``tests/lifecycle/rows.py`` (``check_cross_cutting`` I1-I9 after
every CLI step). ``GateReplay`` adds input edits, user scope, package key
variants and surfaces the core table does not observe, and checks as state
facts: the gated surface was deployed before the change; after it no CLI
step deploys a gated surface that was not already deployed; the final world
equals the reference model and the surface is gone. ``check_obligation``
then credits the row's G id with the first removing step's result, its
announcement and the row's snapshot facts. G ids without a row stay in the
ratchet baseline; ``bin`` has no world package that deploys it
(integration/skill_integrator.py _deploy_plugin_bin deploys bin/ only for
marketplace plugins to Claude at user scope).
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import zipfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

import pytest
import yaml

from apm_cli.deps.lockfile import LockFile
from tests.lifecycle import driver
from tests.lifecycle.model.expected import expected_deployed, expected_exit
from tests.lifecycle.model.state import GATED_KINDS
from tests.lifecycle.obligation_space import security_obligations
from tests.lifecycle.oracles import (
    Evidence,
    ExpectedCell,
    Observation,
    _evidence_problems,
    _strength_problems,
    apm_home_snapshot,
    check_cross_cutting,
    check_obligation,
    operation_for,
)
from tests.lifecycle.rows import Row, RowReplay, _RowModel
from tests.lifecycle.security.gate_paths import Step, paths
from tests.lifecycle.security.gate_slices import GateRow, GateSlice, slices
from tests.lifecycle.snapshot import LifecycleSurfaceRoots
from tests.lifecycle.world import use_policy
from tests.lifecycle.world.packages import _SESSION_HOOK, INERT_COMMAND
from tests.lifecycle.world.services import DENIED_PACKAGE, ORG, policy_org
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.artifact_snapshot import ArtifactSnapshotSet
from tests.utils.lifecycle_state import LifecycleStateSnapshot
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.promise("P-INV-I4", "P-INV-I7"),
]

PROMISES = tuple(f"P-INV-I{law}" for law in range(1, 10))
STRENGTH = "e2e-evidence"

# (scope, kind, target) -> glob, or (glob, marker) for a shared file that must
# name the package's entry. World convention: "<pkg>-mcp", "<pkg>-server".
_SURFACES: Mapping[tuple[str, str, str], str | tuple[str, str]] = {
    ("project", "skill", "copilot"): ".agents/skills/{pkg}/SKILL.md",
    ("project", "hook", "copilot"): ".github/hooks/{pkg}-*.json",
    ("project", "mcp", "copilot"): (".mcp.json", '"{pkg}-mcp"'),
    ("project", "lsp", "copilot"): (".github/lsp.json", '"{pkg}-server"'),
    ("project", "skill", "claude"): ".claude/skills/{pkg}/SKILL.md",
    # A Claude plugin installs whole at both scopes (#3921).
    ("project", "native", "claude"): ".agents/plugins/{pkg}/.claude-plugin/plugin.json",
    ("user", "skill", "copilot"): ".agents/skills/{pkg}/SKILL.md",
    ("user", "hook", "copilot"): ".copilot/hooks/{pkg}-*.json",
    ("user", "mcp", "copilot"): (".copilot/mcp-config.json", '"{pkg}-mcp"'),
    ("user", "lsp", "copilot"): (".copilot/lsp-config.json", '"{pkg}-server"'),
    ("user", "bin", "claude"): ".agents/plugins/{pkg}/bin/{pkg}",
    # A Claude plugin approved at user scope lands whole under ~/.agents/plugins.
    ("user", "native", "claude"): ".agents/plugins/{pkg}/.claude-plugin/plugin.json",
}
# HOME prefixes a project command may write: receipts, bookkeeping, script
# trust and logs, the marketplace cache.
_PROJECT_HOME_ALLOWED = (
    ".apm/deployment-receipts",
    ".apm-local",
    ".local/state/gh",
    ".cache/apm",
    ".apm/scripts-trust.json",
    ".apm/scripts-trust.json.lock",
    ".apm/logs",
    ".apm/cache/marketplace",
    # Claude Code's marketplace registry and APM's record of its entry (#5176).
    ".claude/plugins/known_marketplaces.json",
    ".apm/claude-known-marketplaces.json",
)
# Commands after which nothing the model forbids may stay deployed (I4).
# ``unpack`` never deploys an executable, so it refuses instead of removing.
_GATE_REMOVING = frozenset({"install", "update", "uninstall", "prune", "unpack"})
# Step token resolved to a world package spec: ``WORLD:<package key>``.
_WORLD_TOKEN = "WORLD:"
_RECONCILING = frozenset({"install", "update"})
_SCRIPT_LOG = "script-runs.log"
# policy-dep-deny: the world policy variant that denies the package of a kind,
# and the world packages each variant denies (world/services.py).
# The executables grant for each world bundle: every kind it carries.
_BUNDLE_GRANTS = {
    "p-exec": {"hooks": True, "mcp": True, "bin": True},
    "p-pack": {"hooks": True, "lsp": True, "canvas": True},
}
# Grant key -> model kind, where they differ.
_GRANT_KIND = {"hooks": "hook"}
_DEP_DENY = {"lsp": "deny-lsp", "native": "deny-native"}
_DENIED: Mapping[str, frozenset[str]] = {
    "deny-pkg": frozenset({DENIED_PACKAGE}),
    "deny-lsp": frozenset({"p-lsp"}),
    "deny-native": frozenset({"p-native-claude", "p-native-codex"}),
}


class GateReplay(RowReplay):
    """``RowReplay`` with input edits, user scope and the gate-removal checks."""

    def __init__(
        self, world, row: Row, *, scope: str = "project", ungoverned: bool = False
    ) -> None:
        super().__init__(world, replace(row, scope="project"))
        self.scope = scope
        # The org policy edits reach no command of this scope (the documented contract).
        self.ungoverned = ungoverned
        self.ceiling: frozenset[str] | None = None
        self.witness: tuple[str, ...] = ()
        self.at_change: Observation | None = None
        # (before, result, after) of the first removing step after the change.
        self.removal: tuple[Observation, CommandResult, Observation] | None = None
        # (audit, frozen) of the first I3 pair after the change.
        self.probe: tuple[CommandResult, CommandResult] | None = None
        self.bundle_key = ""
        self.gate_off = False

    # -- steps -----------------------------------------------------------

    def step(self, step: object) -> None:
        if isinstance(step, Mapping) and "edit" in step:
            self._edit(step)
            return
        super().step(step)
        if isinstance(step, Mapping) and "pair" in step and self.ceiling is not None:
            self.probe = self.probe or self.last_pair

    def _edit(self, step: Mapping[str, object]) -> None:
        edit = str(step["edit"])
        key = str(step.get("pkg", ""))
        if "witness" in step:
            self._mark_change(tuple(step["witness"]))
        if edit == "revoke":
            self._edit_store(lambda block: _drop_entries(block, self._identities(key)))
            self.model = self.model.revoke(key, self.kinds[key])
        elif edit == "redefine":
            kind = str(step["kind"])
            ref = self.world.packages[key]
            if ref.source == "local-bundle":
                _redefine_bundle(Path(ref.spec), kind)
                # The approval pins the whole bundle digest: every kind loses it.
                self.model = self.model.revoke(key, self.kinds[key])
            else:
                _redefine(Path(ref.spec), kind)
                self.model = self.model.revoke(key, {kind})
        elif edit == "policy":
            variant = str(step["variant"])
            use_policy(self.world, variant)
            if self.ungoverned:
                _home_remote(self.world, variant)
                return
            names = _DENIED.get(variant, frozenset())
            denied = [k for k in self.kinds if self.world.packages[k].name in names]
            self.model = self.model.with_policy(variant, denied)
            if variant == "exec-gate-on" and self.gate_off:
                # The org turns the gate on: nothing was ever approved, so every
                # executable the project deployed with the gate off now parks.
                for name, kinds in self.kinds.items():
                    self.model = self.model.revoke(name, kinds)
        elif edit == "gate-off":
            manifest = self._manifest_root() / "apm.yml"
            data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
            data.pop("executables", None)
            manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
            self.gate_off = True
            for name, kinds in self.kinds.items():
                self.model = self.model.approve(name, kinds)
        elif edit in ("bundle-approve", "bundle-deny"):
            store = "allow" if edit == "bundle-approve" else "deny"
            self._bundle_decision(key, store, step.get("kinds"))
        elif edit == "lifecycle":
            manifest = self.world.project / "apm.yml"
            data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
            log = self.world.project / _SCRIPT_LOG
            command = f"echo run >> '{log}'"
            data["lifecycle"] = {
                "post-install": [{"type": "command", "command": command, "timeoutSec": 30}]
            }
            manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
        elif edit != "mark":
            raise ValueError(f"unknown edit {edit!r}")
        if "witness" in step:
            # The lock records each package's executable state, so a gate change
            # leaves it out of date until a resolving install reconciles it.
            self.model = self.model.with_lock("stale")

    def _mark_change(self, witness: tuple[str, ...]) -> None:
        self.witness = witness
        observation = self.observe()
        assert set(witness) <= observation.deployed, (
            f"{witness} must be deployed before the gate change; deployed "
            f"{sorted(observation.deployed)}"
        )
        self.at_change = observation
        self.ceiling = frozenset(s for s in observation.deployed if s.split("/")[1] in GATED_KINDS)

    def _bundle_decision(self, key: str, store: str, kinds: Sequence[str] | None) -> None:
        """Pin this exact bundle, as the install output tells the user to.

        *kinds* narrows a deny to those grant kinds; the rest stay allowed.
        """
        if not self.bundle_key:
            assert self.last is not None
            name = re.escape(self.world.packages[key].name)
            found = re.search(rf'"({name}#[^"]+@sha256:[0-9a-f]+)"', self.last.stdout)
            assert found, f"bundle install printed no approval key:\n{self.last.stdout}"
            self.bundle_key = found.group(1)
        grant = _BUNDLE_GRANTS[self.world.packages[key].name]
        picked = set(kinds or grant)
        entry = {kind: True for kind in grant if kind in picked}
        kept = {kind: True for kind in grant if kind not in picked}

        def decide(block: dict) -> None:
            for other in ("allow", "deny"):
                (block.get(other) or {}).pop(self.bundle_key, None)
            block.setdefault(store, {})[self.bundle_key] = entry
            if store == "deny" and kept:
                block.setdefault("allow", {})[self.bundle_key] = kept

        self._edit_store(decide)
        if store == "allow":
            self.model = self.model.approve(key, self.kinds[key])
        else:
            denied = {_GRANT_KIND.get(kind, kind) for kind in picked}
            self.model = self.model.deny(key, [k for k in self.kinds[key] if k in denied])

    def _identities(self, key: str) -> tuple[str, ...]:
        ref = self.world.packages[key]
        return (ref.spec, ref.name, f"{ORG}/{ref.name}")

    def _edit_store(self, edit: Callable[[dict], None]) -> None:
        if self.scope == "project":
            manifest = self.world.project / "apm.yml"
            data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
            edit(data.setdefault("executables", {}))
            manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
            return
        config = self.world.apm_home / "config.json"
        data = json.loads(config.read_text(encoding="utf-8")) if config.is_file() else {}
        edit(data.setdefault("executables", {}))
        config.write_text(json.dumps(data, indent=2), encoding="utf-8")

    # -- scope -----------------------------------------------------------

    def _manifest_root(self) -> Path:
        return self.world.project if self.scope == "project" else self.world.apm_home

    def _deploy_root(self) -> Path:
        return self.world.project if self.scope == "project" else self.world.home

    def _set_targets(self) -> None:
        manifest = self._manifest_root() / "apm.yml"
        data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
        data["targets"] = list(self.row.targets)
        manifest.write_text(yaml.safe_dump(data), encoding="utf-8")

    # -- observation -----------------------------------------------------

    def observe(self) -> Observation:
        root = self._deploy_root()
        deployed: set[str] = set()
        managed: set[str] = set()
        for key, kinds in self.kinds.items():
            name = self.world.packages[key].name
            for kind in kinds:
                for target in self.model.targets:
                    surface = _SURFACES.get((self.scope, kind, target))
                    if surface is None:
                        continue
                    pattern, marker = surface if isinstance(surface, tuple) else (surface, "")
                    marker = marker.format(pkg=name)
                    hits = [
                        path
                        for path in root.glob(pattern.format(pkg=name))
                        if path.is_file() and marker in path.read_text(encoding="utf-8")
                    ]
                    if hits:
                        deployed.add(f"{key}/{kind}/{target}")
                        # A shared config file (MCP, LSP) is not owned by one package.
                        if not marker:
                            managed.update(path.relative_to(root).as_posix() for path in hits)
        cache_root = self.world.cache_root or self.world.root / "cache"
        workspace = self._manifest_root()
        user = self.scope == "user"
        state = LifecycleStateSnapshot.capture(
            workspace,
            surfaces=LifecycleSurfaceRoots(root, self.world.apm_home, cache_root, user),
        )
        return Observation(
            state=state,
            artifacts=ArtifactSnapshotSet.capture(
                {"project": self.world.project, "home": self.world.home}
            ),
            deployed=frozenset(deployed),
            deploy_root=root,
            lock=LockFile.read(workspace / "apm.lock.yaml"),
            managed_paths=frozenset(managed),
            user_scope=user,
            apm_home=apm_home_snapshot(self.world.apm_home),
        )

    def check_then(self) -> None:
        observed = set(self.observe().deployed)
        wanted = {
            "/".join(cell)
            for cell in expected_deployed(self.model, self.kinds)
            if (self.scope, cell[1], cell[2]) in _SURFACES
        }
        assert observed == wanted, f"deployed {sorted(observed)}, model {sorted(wanted)}"
        gone = set(self.witness) & observed
        assert not gone, f"I4: {sorted(gone)} still deployed after the gate change"

    # -- one CLI step ----------------------------------------------------

    def _args(self, line: str) -> tuple[str, ...]:
        raw = driver.command_args(line)
        args = []
        for arg in raw:
            ref = self.world.packages[arg] if arg in self.kinds else None
            if arg == "MARKETPLACE_URL":
                args.append(self.world.services.marketplace_url)
            elif arg.startswith(_WORLD_TOKEN):
                # A world package outside the row's packages (for example a bundle).
                args.append(self.world.packages[arg[len(_WORLD_TOKEN) :]].spec)
            elif ref is None:
                args.append(arg)
            elif raw[0] == "approve" and ref.source in ("marketplace", "git"):
                # approve names a marketplace or git package by owner/name; the spec
                # form is not found. Only approve maps this way.
                args.append(f"{ORG}/{ref.name}")
            else:
                args.append(ref.spec)
        return tuple(args)

    def _fields(self, args: tuple[str, ...], read_only: bool) -> dict[str, object]:
        if self.scope == "project" and args[0] != "marketplace":
            fields: dict[str, object] = {
                "forbidden": {"home": ("*",)},
                "allowed": {"home": _PROJECT_HOME_ALLOWED},
            }
        else:
            fields = {"forbidden": {"project": ("*",)}, "allowed": {}}
        fields["read_only"] = read_only or "--dry-run" in args
        if args[0] not in _GATE_REMOVING:
            fields["mutating"] = False
        return fields

    def _run(
        self,
        line: str,
        *,
        read_only: bool = False,
        paired: Mapping[str, int] | None = None,
        pinned_exit: int | None = None,
    ) -> CommandResult:
        requested = self._requested(driver.command_args(line))
        args = self._args(line)
        op = operation_for(
            args, scope=self.scope, paired=paired or {}, **self._fields(args, read_only)
        )
        frozen = "FROZEN" in op.modifiers
        allowed_exit = (
            frozenset({pinned_exit})
            if pinned_exit is not None
            else expected_exit(args[0], requested, frozen=frozen)
        )
        cells: dict[str, tuple[ExpectedCell, ...]] = {}
        for cell in self.row.known_cells:
            if cell["step"] == line:
                label = f"{cell['id']} (tracking {cell['tracking']})"
                cells[cell["law"]] = (
                    *cells.get(cell["law"], ()),
                    ExpectedCell(label, cell["match"]),
                )
        converged = self.model.converged and requested == self.model
        model = _RowModel(requested, self.kinds, converged, cells, self.expected_seen)
        before = self.observe()
        # Marketplace registration has no user-scope form; it serves both scopes.
        step_scope = "project" if args[0] == "marketplace" else self.scope
        result = driver.run(self.world, args, scope=step_scope)
        after = self.observe()
        assert result.returncode in allowed_exit, (
            f"R: {line!r} exited {result.returncode}, model expects {sorted(allowed_exit)}\n"
            f"{result.stdout}\n{result.stderr}"
        )
        check_cross_cutting(before, after, result, model, op)
        if self.ceiling is not None:
            grown = {s for s in after.deployed if s.split("/")[1] in GATED_KINDS} - self.ceiling
            assert not grown, f"I4: {line!r} deployed {sorted(grown)} after the gate change"
            if self.removal is None and args[0] in _GATE_REMOVING:
                self.removal = (before, result, after)
        self._advance_model(op, requested, result)
        self.last = result
        return result

    def _advance_model(self, op, requested, result: CommandResult) -> None:
        if result.returncode != 0 or "DRYRUN" in op.modifiers:
            return
        if op.command in _RECONCILING and "FROZEN" not in op.modifiers:
            self.model = requested.installed()
        elif op.command in _RECONCILING:
            self.model = replace(requested, converged=self.model.converged)
        else:
            self.model = requested


def _drop_entries(block: dict, identities: tuple[str, ...]) -> None:
    for store in ("allow", "deny"):
        entries = block.get(store) or {}
        for entry in list(entries):
            if any(entry == i or entry.startswith(i + "#") for i in identities):
                del entries[entry]


def _append_arg(node: object) -> None:
    if isinstance(node, dict):
        if isinstance(node.get("args"), list):
            node["args"].append("--v2")
        for value in node.values():
            _append_arg(value)
    elif isinstance(node, list):
        for value in node:
            _append_arg(value)


def _redefine_bundle(bundle: Path, kind: str) -> None:
    """Repack the local bundle with a changed *kind* definition (a new bundle digest)."""
    with zipfile.ZipFile(bundle) as archive:
        entries = {name: archive.read(name) for name in archive.namelist()}
    member = {"hook": "hooks.json", "mcp": ".mcp.json"}[kind]
    (name,) = (n for n in entries if n.rsplit("/", 1)[-1] == member and n.count("/") == 1)
    old = hashlib.sha256(entries[name]).hexdigest()
    if kind == "hook":
        entries[name] = entries[name].replace(b"echo p-exec", b"echo p-exec-v2")
    else:
        data = json.loads(entries[name])
        _append_arg(data)
        entries[name] = (json.dumps(data, indent=2) + "\n").encode("ascii")
    new = hashlib.sha256(entries[name]).hexdigest()
    # The bundle's own lock pins every file's digest; keep it consistent.
    (lock,) = (n for n in entries if n.endswith("/apm.lock.yaml"))
    entries[lock] = entries[lock].replace(old.encode("ascii"), new.encode("ascii"))
    with zipfile.ZipFile(bundle, "w", zipfile.ZIP_DEFLATED) as archive:
        for entry, data in entries.items():
            archive.writestr(entry, data)


def _redefine(root: Path, kind: str) -> None:
    """Change the definition of *kind* in the package at *root* (a new version of it)."""
    if kind == "hook":
        hook = root / ".apm" / "hooks" / "session.json"
        hook.write_text(hook.read_text("ascii").replace("echo p-exec", "echo p-exec-v2"), "ascii")
    elif kind == "native":
        config = root / ".mcp.json"
        data = json.loads(config.read_text("ascii"))
        _append_arg(data)
        config.write_text(json.dumps(data, indent=2) + "\n", "ascii")
    else:
        manifest = root / "apm.yml"
        data = yaml.safe_load(manifest.read_text("utf-8"))
        _append_arg(data.get("dependencies", {}).get(kind))
        manifest.write_text(yaml.safe_dump(data), "utf-8")


# -- change registry --------------------------------------------------------

_REMOVAL = r"(Cleaned|Removed) (\d+ )?stale|Parked|skipped|Filtered"


@dataclass(frozen=True)
class ChangeSpec:
    """How one gate change is applied, and what the removing step must say."""

    apply: Callable[[str, str], list[Step]]  # (package key, kind) -> steps
    announce: str
    gate_off_first: bool = False
    # The policy refuses the package itself: resolving steps exit 1 and keep
    # the world, and the user's way out is to uninstall it.
    refuses_package: bool = False


def _org(variant: str) -> Callable[[str, str], list[Step]]:
    return lambda key, kind: [{"edit": "policy", "variant": variant}]


# Shared defaults; a path module may replace one via ``PathSpec.change_steps``.
CHANGES: Mapping[str, ChangeSpec] = {
    "local-deny": ChangeSpec(lambda key, kind: [f"apm deny {key}"], rf"denied|{_REMOVAL}"),
    "revoke-approval": ChangeSpec(
        lambda key, kind: [{"edit": "revoke", "pkg": key}], rf"not approved|{_REMOVAL}"
    ),
    "definition-changed": ChangeSpec(
        lambda key, kind: [{"edit": "redefine", "pkg": key, "kind": kind}],
        r"definition changed since approval",
    ),
    "org-deny": ChangeSpec(_org("exec-deny-all"), rf"deny_all|denied|{_REMOVAL}"),
    "org-enables-gate": ChangeSpec(
        _org("exec-gate-on"), rf"not approved|{_REMOVAL}", gate_off_first=True
    ),
    "policy-dep-deny": ChangeSpec(
        lambda key, kind: [{"edit": "policy", "variant": _DEP_DENY.get(kind, "deny-pkg")}],
        r"denied by pattern",
        refuses_package=True,
    ),
}


# -- rows -------------------------------------------------------------------


PATHS = paths()


def registered() -> list[tuple[GateSlice, GateRow]]:
    return [(gate_slice, row) for gate_slice in slices() for row in gate_slice.rows]


def build_row(gate_slice: GateSlice, gate_row: GateRow) -> tuple[Row, str, str]:
    """The replay row of one G obligation, its scope and its announcement regex."""
    path, change, kind = gate_row.parts
    spec, how = PATHS[path], CHANGES[change]
    key = (gate_row.package or gate_slice.package) + spec.key_suffix
    target = gate_row.target or gate_slice.target
    # A kind with no surface on this scope and target never deploys there: the row
    # pins its absence through the row's snapshot facts instead of a witness.
    observable = kind in GATED_KINDS and (spec.scope, kind, target) in _SURFACES
    witness = [f"{key}/{kind}/{target}"] if observable else []
    arrange = spec.arrange(key)
    given: list[Step] = []
    if how.gate_off_first:
        given.append({"edit": "gate-off"})
        # With the gate off nothing asks for an approval (and a bundle install
        # prints no approval key), so the arrange steps approve nothing.
        arrange = [
            step
            for step in arrange
            if not str(step).startswith("apm approve")
            and not (isinstance(step, Mapping) and step.get("edit") == "bundle-approve")
        ]
    given += arrange[:1]
    if spec.sibling:
        given.append("apm install p-skill")
    given += arrange[1:]
    apply = spec.change_steps.get(change, how.apply)
    when: list[Step] = [{"edit": "mark", "witness": witness}, *apply(key, kind)]
    act = [step.format(key=key) if isinstance(step, str) else step for step in spec.act]
    when += act
    if gate_row.ungoverned:
        # The local gate still governs this scope: a local deny retires the surface.
        when += [*CHANGES["local-deny"].apply(key, kind), *act]
    elif how.refuses_package:
        when.append(f"apm uninstall {key}")
    announce = gate_row.announce or spec.announce or how.announce
    row = Row(
        id=gate_row.id,
        promises=PROMISES,
        packages=(key, "p-skill") if spec.sibling else (key,),
        targets=(target,),
        scope="project",
        given=tuple(given),
        when=tuple(when),
        cell={"OP": path, "PRIM": kind, "GATE": change, "SCOPE": spec.scope},
    )
    return row, spec.scope, announce


def _param(gate_slice: GateSlice, gate_row: GateRow):
    marks = []
    if gate_row.smoke:
        marks.append(pytest.mark.lifecycle_smoke)
    if gate_row.xfail:
        marks.append(gate_row.xfail.mark())
    return pytest.param(gate_slice, gate_row, id=gate_row.id, marks=marks)


def test_every_registered_row_is_a_g_obligation() -> None:
    universe = security_obligations()["G"]
    ids = [row.id for _, row in registered()]
    assert len(ids) == len(set(ids)), "a G id is registered twice"
    assert set(ids) <= set(universe), sorted(set(ids) - set(universe))
    for gate_slice, row in registered():
        path, change, kind = row.parts
        assert kind == gate_slice.kind, row.id
        assert path in PATHS and change in CHANGES, row.id
        assert universe[row.id] == STRENGTH, row.id


@pytest.mark.parametrize(("gate_slice", "gate_row"), [_param(*item) for item in registered()])
def test_gate_change_removes_on_the_next_mutating_command(
    lifecycle_world, gate_slice: GateSlice, gate_row: GateRow
) -> None:
    row, scope, announce = build_row(gate_slice, gate_row)
    replay = GateReplay(lifecycle_world, row, scope=scope, ungoverned=bool(gate_row.ungoverned))
    replay.replay()
    assert replay.removal is not None, "no removing step ran after the gate change"
    before, result, after = replay.removal
    if gate_row.ungoverned:
        _check_ungoverned(lifecycle_world, gate_row, scope, before, result, after)
        return
    if PATHS[gate_row.parts[0]].pair_announces:
        assert replay.probe is not None, f"{gate_row.id}: the act ran no I3 pair"
    for probed in replay.probe if PATHS[gate_row.parts[0]].pair_announces else ():
        # Each half of the I3 pair refuses on its own with the gate's verdict.
        shown = f"{probed.stdout}\n{probed.stderr}"
        assert probed.returncode == 1, (
            f"{gate_row.id}: {probed.command} exited {probed.returncode}\n{shown}"
        )
        assert re.search(announce, shown), (
            f"{gate_row.id}: {probed.command} lacks {announce!r}\n{shown}"
        )
    # A removing step that succeeds deletes the surface files (or edits shared
    # ones); one that refuses or only plans keeps them byte for byte.
    removed = result.returncode == 0 and "--dry-run" not in result.command
    unchanged = dict(gate_row.unchanged)
    absent: dict[str, tuple[str, ...]] = {}
    if removed and not gate_row.shared:
        absent = dict(gate_row.surface)
    elif not removed:
        unchanged = {**unchanged, **gate_row.surface}
    evidence = Evidence(absent=absent, unchanged=unchanged, output_matches=(announce,))
    if gate_row.definition_pending:
        # The surface never deploys on this path: the facts must hold, but they
        # earn no receipt until the steward rules on the cell's definition.
        problems = _strength_problems(STRENGTH, before, after, result, evidence)
        problems += _evidence_problems(before.artifacts, after.artifacts, result, evidence)
        assert not problems, f"{gate_row.id}:\n" + "\n".join(problems)
        return
    check_obligation(
        gate_row.id,
        strength=STRENGTH,
        before=before,
        after=after,
        result=result,
        evidence=evidence,
        scope=scope,
    )


def _home_remote(world, variant: str) -> None:
    """Make HOME a checkout whose remote names the policy org too.

    The org policy is then reachable from every root a user-scope command could
    derive a git remote from: the project it runs in and HOME (which holds
    APM_HOME), so the ungoverned outcome cannot pass for want of a remote.
    """
    git = ("git", "-C", str(world.home))
    if not (world.home / ".git").exists():
        subprocess.run((*git, "init", "-q", "--initial-branch=main"), env=world.env, check=True)
    remote = f"https://github.com/{policy_org(variant)}/dotfiles.git"
    subprocess.run((*git, "remote", "add", "origin", remote), env=world.env, check=True)


def _check_ungoverned(world, gate_row: GateRow, scope: str, before, result, after) -> None:
    """The org change does not govern this scope; the local deny that follows does.

    The first install after the org change keeps the surface byte for byte,
    exits 0 and names no policy; no command sent a policy request or wrote a
    policy cache. The replay's I4 check already proved the later local deny
    retired the surface.
    """
    requests = [
        entry
        for entry in world.services.egress_log()
        if "apm-policy" in str(entry["path"]) or "/policy-" in str(entry["path"])
    ]
    assert not requests, f"{gate_row.id}: policy requests at {scope} scope: {requests}"
    cache_root = world.cache_root or world.root / "cache"
    cached = sorted(str(path) for path in cache_root.rglob("*") if "policy" in path.name)
    assert not cached, f"{gate_row.id}: policy cache written: {cached}"
    evidence = Evidence(
        unchanged={**gate_row.unchanged, **gate_row.surface},
        exit=0,
        output_forbids=(r"(?i)polic(y|ies)",),
    )
    check_obligation(
        gate_row.id,
        strength=STRENGTH,
        before=before,
        after=after,
        result=result,
        evidence=evidence,
        scope=scope,
    )


# -- deny by install spec (#4189) --------------------------------------------
#
# A deny written under the install spec is canonicalized on read (with a
# one-time notice), and ``apm policy explain`` agrees with approve and deny.

_USER_HOOK = ".copilot/hooks/p-exec-session.json"


def _marketplace_exec_deployed(world) -> str:
    """Install p-exec from the world marketplace at user scope, approved; return its spec."""
    spec = world.packages["p-exec:marketplace"].spec
    steps = (
        (("marketplace", "add", world.services.marketplace_url), "project"),
        (("install", spec), "user"),
        (("approve", f"{ORG}/p-exec"), "user"),
        (("install",), "user"),
    )
    for args, scope in steps:
        result = driver.run(world, args, scope=scope)
        assert result.returncode == 0, f"{args}: {result.stdout}{result.stderr}"
    assert (world.home / _USER_HOOK).is_file(), "the approved hook must deploy"
    return spec


def test_deny_entry_under_the_install_spec_is_canonicalized_on_read(lifecycle_world) -> None:
    """A deny stored under the install spec applies on read and is rewritten by the next deny."""
    world = lifecycle_world
    spec = _marketplace_exec_deployed(world)
    config = world.apm_home / "config.json"
    data = json.loads(config.read_text(encoding="utf-8"))
    deny = data.setdefault("executables", {}).setdefault("deny", {})
    deny[spec] = {"hooks": True, "mcp": True, "bin": True}
    config.write_text(json.dumps(data, indent=2), encoding="utf-8")
    before = config.read_bytes()
    result = driver.run(world, ("install",), scope="user")
    assert result.returncode == 0, result.stdout + result.stderr
    assert not (world.home / _USER_HOOK).exists(), "the existing deny must retire the hook"
    notice = "names an install spec; it applies to"
    output = result.stdout + result.stderr
    assert output.count(f"{notice} {ORG}/p-exec.") == 1, output
    assert config.read_bytes() == before, "install must not write the user store"
    denied = driver.run(world, ("deny", f"{ORG}/p-exec"), scope="user")
    assert denied.returncode == 0, denied.stdout + denied.stderr
    stored = json.loads(config.read_text(encoding="utf-8"))["executables"]["deny"]
    assert f"{ORG}/p-exec" in stored and spec not in stored, stored
    again = driver.run(world, ("install",), scope="user")
    assert again.returncode == 0, again.stdout + again.stderr
    assert notice not in again.stdout + again.stderr, again.stdout + again.stderr
    assert not (world.home / _USER_HOOK).exists(), "the rewritten deny must keep the hook retired"


def test_policy_explain_agrees_with_a_deny_by_install_spec(lifecycle_world) -> None:
    world = lifecycle_world
    spec = _marketplace_exec_deployed(world)
    denied = driver.run(world, ("deny", spec), scope="user")
    assert denied.returncode == 0, denied.stdout + denied.stderr
    runner = ApmLifecycleRunner(driver.driver_command())
    # User-scope commands read ~/.apm/apm.yml, as the install hints say (cd ~/.apm).
    explained = runner.run(
        ("policy", "explain", f"{ORG}/p-exec"), cwd=world.apm_home, env=world.env
    )
    assert explained.returncode == 0, explained.stdout + explained.stderr
    assert "verdict: blocked" in explained.stdout, explained.stdout


def test_approve_by_marketplace_install_spec_approves_or_refuses(lifecycle_world) -> None:
    world = lifecycle_world
    spec = world.packages["p-exec:marketplace"].spec
    for args, scope in (
        (("marketplace", "add", world.services.marketplace_url), "project"),
        (("install", spec), "user"),
    ):
        result = driver.run(world, args, scope=scope)
        assert result.returncode == 0, f"{args}: {result.stdout}{result.stderr}"
    approved = driver.run(world, ("approve", spec), scope="user")
    if approved.returncode == 0:
        driver.run(world, ("install",), scope="user")
        assert (world.home / _USER_HOOK).is_file(), (
            "approve exited 0 but approved nothing:\n" + approved.stdout + approved.stderr
        )


def test_policy_explain_of_a_denied_package_does_not_suggest_approving_it(lifecycle_world) -> None:
    """A user deny explains as blocked; the only approve mention is the lift remedy (#4275)."""
    world = lifecycle_world
    _marketplace_exec_deployed(world)
    denied = driver.run(world, ("deny", f"{ORG}/p-exec"), scope="user")
    assert denied.returncode == 0, denied.stdout + denied.stderr
    runner = ApmLifecycleRunner(driver.driver_command())
    explained = runner.run(
        ("policy", "explain", f"{ORG}/p-exec"), cwd=world.apm_home, env=world.env
    )
    out = explained.stdout
    assert explained.returncode == 0, out + explained.stderr
    assert "verdict: blocked" in out, out
    assert "(layer: user-deny)" in out, out
    assert "not approved" not in out, out
    approve_lines = [line for line in out.splitlines() if "apm approve" in line]
    assert len(approve_lines) == 1, out
    lift = approve_lines[0]
    assert "executables.deny entry" in lift and "To lift it" in lift, lift
    assert lift.index("To lift it") < lift.index("apm approve"), lift
    assert not any(line.lstrip().startswith("Approve:") for line in out.splitlines()), out


# -- local trust controls at user scope (-g) -----------------------------------
#
# Org-sourced controls at -g are definition cells (#3703); the local controls
# must still apply: the approval gate parks executables until approved, and a
# deny by the installed identity retires them.

_USER_MCP = ".copilot/mcp-config.json"
_MCP_SERVER = "p-exec-mcp"


def _user_mcp_servers(world) -> set[str]:
    path = world.home / _USER_MCP
    if not path.is_file():
        return set()
    return set(json.loads(path.read_text(encoding="utf-8")).get("mcpServers") or {})


def test_user_scope_approval_gate_parks_hook_and_mcp_until_approved(lifecycle_world) -> None:
    world = lifecycle_world
    spec = world.packages["p-exec:marketplace"].spec
    added = driver.run(world, ("marketplace", "add", world.services.marketplace_url))
    assert added.returncode == 0, added.stdout + added.stderr
    parked = driver.run(world, ("install", spec), scope="user")
    assert parked.returncode == 0, parked.stdout + parked.stderr
    assert not (world.home / _USER_HOOK).exists(), "an unapproved hook must park at -g"
    assert _MCP_SERVER not in _user_mcp_servers(world), "an unapproved MCP must park at -g"
    assert re.search(r"Parked MCP server 'p-exec-mcp'", parked.stdout), parked.stdout
    assert re.search(r"hooks skipped \(not approved", parked.stdout), parked.stdout
    # Positive control: the same package deploys both once approved.
    for args in (("approve", f"{ORG}/p-exec"), ("install",)):
        result = driver.run(world, args, scope="user")
        assert result.returncode == 0, result.stdout + result.stderr
    assert (world.home / _USER_HOOK).is_file()
    assert _MCP_SERVER in _user_mcp_servers(world)


def test_user_scope_deny_by_identity_retires_hook_and_mcp(lifecycle_world) -> None:
    world = lifecycle_world
    _marketplace_exec_deployed(world)
    assert _MCP_SERVER in _user_mcp_servers(world), "the approved MCP must deploy"
    for args in (("deny", f"{ORG}/p-exec"), ("install",)):
        result = driver.run(world, args, scope="user")
        assert result.returncode == 0, result.stdout + result.stderr
    assert not (world.home / _USER_HOOK).exists(), "deny -g by identity must retire the hook"
    assert _MCP_SERVER not in _user_mcp_servers(world), "deny -g must retire the MCP server"


# -- #4658: one approved package with a hook and an LSP server ---------------------
# The trusted-LSP graph check (install/lsp/integration.py) asked the approval owner
# about a package declaring LSP servers. Pinned-hook admission then read the package's
# install path from a stand-in that had none, so the install crashed after approval.


def _hook_and_lsp_package(world, name: str) -> Path:
    factory = LocalPackageFactory(world.root / "hook-lsp-packages")
    package = factory.create(
        name,
        version="1.0.0",
        lsp_dependencies=[
            {
                "name": f"{name}-server",
                "command": INERT_COMMAND,
                "args": ["--stdio"],
                "extensionToLanguage": {".fixture": "fixture"},
            }
        ],
    )
    factory.add_hook(package, "session", _SESSION_HOOK)
    return package.root


def test_approved_package_with_hook_and_lsp_installs_both(lifecycle_world) -> None:
    """PROMISE P-INV-I7: after `apm approve`, `apm install` deploys the approved hook and
    LSP server of one package (#4658), and repeats as a byte no-op (I2)."""
    world = lifecycle_world
    name = "p-hook-lsp"
    root = _hook_and_lsp_package(world, name)
    hook = world.project / ".github" / "hooks" / f"{name}-session.json"
    lsp = world.project / ".github" / "lsp.json"
    parked = driver.run(world, ("install", str(root)))
    assert parked.returncode == 0, parked.stdout + parked.stderr
    assert not hook.exists(), "an unapproved hook must park"
    assert not lsp.is_file() or f'"{name}-server"' not in lsp.read_text(encoding="utf-8")
    approved = driver.run(world, ("approve", str(root)))
    assert approved.returncode == 0, approved.stdout + approved.stderr
    installed = driver.run(world, ("install",))
    output = installed.stdout + installed.stderr
    assert installed.returncode == 0, output
    assert "Traceback" not in output and "has no attribute" not in output, output
    assert hook.is_file(), f"the approved hook must deploy\n{output}"
    assert f'"{name}-server"' in lsp.read_text(encoding="utf-8"), output
    lock = LockFile.from_yaml((world.project / "apm.lock.yaml").read_text(encoding="utf-8"))
    rows = [d for d in lock.get_package_dependencies() if name in (d.repo_url or "")]
    assert len(rows) == 1, [d.repo_url for d in lock.get_package_dependencies()]
    deployed = set(rows[0].deployed_files or ())
    assert f".github/hooks/{name}-session.json" in deployed, sorted(deployed)
    before = {p: p.read_bytes() for p in (hook, lsp, world.project / "apm.lock.yaml")}
    again = driver.run(world, ("install",))
    assert again.returncode == 0, again.stdout + again.stderr
    assert {p: p.read_bytes() for p in before} == before, "a converged install changed bytes"
