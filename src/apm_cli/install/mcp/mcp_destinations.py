"""Where an active MCP claim sits: its resolved config file and native key (#6655).

Two claims are one native entry when they resolve to the same file and key,
whichever runtime wrote it and whatever name declares it. A pending retirement
at such a destination is settled, never removed.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# A caller with no run decision at all (not "every runtime", which is None).
UNKNOWN_RUNTIMES: Any = object()
# The run's target decision cannot be made: that install refuses before any cleanup.
UNRESOLVED_RUNTIMES: Any = object()


class _NoMcpRuntime(tuple):
    """No selected target takes MCP config: an empty selection, which a run that declares
    MCP refuses before any cleanup (#7092). Outside this module it reads as ``()``."""


NO_MCP_RUNTIME: Any = _NoMcpRuntime()


def mcp_destination_file(path: str) -> str:
    """The canonical form of an MCP config file path: resolved, normcased (#6655)."""
    return os.path.normcase(os.path.realpath(path))


def active_mcp_destinations(
    target_servers: Mapping[str, Iterable[str]],
    configs: Mapping[str, Any],
    project_root: Path,
    *,
    user_scope: bool,
    declared_on: Iterable[str] = (),
    selected_runtimes: Any = UNKNOWN_RUNTIMES,
    manifest_targets: Iterable[str] | None = None,
    declared_configs: Mapping[str, Any] | None = None,
) -> set[tuple[str, str]]:
    """``(config file, native key)`` of every active MCP claim, on every runtime.

    Two claims are the same native entry when they resolve to one file and one
    key, whichever runtime wrote it and whatever name declares it: a pending
    retirement there is settled, never removed (#6655). A declaration that
    selects a runtime in *declared_on* counts as a claim there too, before the
    install records it (an identical entry it found is up to date, not new). A
    declaration without ``targets:`` selects the runtimes this run resolved
    (*selected_runtimes*: install's target decision, audit's resolved targets),
    else apm.yml's listed targets (*manifest_targets*), else every runtime: after
    a harness switch it no longer selects the runtime its pending row was written
    for, and an auto-detected or user-scope run never loses a declared entry.
    """
    selected = target_less_selection(selected_runtimes, manifest_targets)
    claims = {runtime: set(names) for runtime, names in target_servers.items()}
    # The declarations this run deploys (audit: apm.yml's, before install records them).
    current = configs if declared_configs is None else declared_configs
    declared: dict[str, set[str]] = {}
    for runtime in _with_peer_runtimes(declared_on):
        declared.setdefault(runtime, set()).update(
            name
            for name, declaration in current.items()
            if _selects(declaration, runtime, selected)
        )
    return _destinations(claims, configs, project_root, user_scope=user_scope) | _destinations(
        declared, current, project_root, user_scope=user_scope
    )


def held_destinations(
    target_servers: Mapping[str, Iterable[str]],
    configs: Mapping[str, Any],
    project_root: Path,
    runtimes: Iterable[str],
    *,
    user_scope: bool,
    selected_runtimes: Any = UNKNOWN_RUNTIMES,
    manifest_targets: Iterable[str] | None = None,
    declared_configs: Mapping[str, Any] | None = None,
) -> set[tuple[str, str]]:
    """:func:`active_mcp_destinations` judged on *runtimes* (the ones a caller's
    entries sit on), so "every runtime" covers each of them (#6655)."""
    return active_mcp_destinations(
        target_servers,
        configs,
        project_root,
        user_scope=user_scope,
        declared_on=set(runtimes),
        selected_runtimes=selected_runtimes,
        manifest_targets=manifest_targets,
        declared_configs=declared_configs,
    )


class _Everywhere:
    """Every destination: no entry is promised away where install cannot decide.

    Membership only; it is no set, so a set operation on it fails loudly.
    """

    def __contains__(self, _destination: object) -> bool:
        return True


def held_everywhere(_runtimes: Iterable[str]) -> _Everywhere:
    """What an undecided run (:data:`UNRESOLVED_RUNTIMES`) holds: every destination."""
    return _Everywhere()


_WRITE_SET = "mcp-write-set"
# Set while the held check resolves read only: the gate's notices stay unsaid.
_QUIET: ContextVar[bool] = ContextVar("apm_mcp_quiet_resolution", default=False)


def resolving_quietly() -> bool:
    """Whether MCP target resolution runs for a read-only judgment (announce nothing)."""
    return _QUIET.get()


@contextmanager
def quiet_resolution() -> Iterator[None]:
    """Resolve MCP targets for a read-only judgment: the gate announces nothing."""
    token = _QUIET.set(True)
    try:
        yield
    finally:
        _QUIET.reset(token)


@dataclass(frozen=True)
class McpWriteInputs:
    """What install resolves its MCP write set from: one builder for install and audit."""

    decision: Any
    apm_config: dict
    project_root: Path
    user_scope: bool


def mcp_write_inputs(
    manifest: Any, decision: Any, project_root: Path, user_scope: bool, *, record: bool = False
) -> McpWriteInputs:
    """Build the MCP stage's inputs: scripts and the manifest's canonical targets.

    Raises ``TargetResolutionError`` for an invalid target declaration (install
    refuses it). *record* keeps them for this command's held check, on every
    install path, so it never re-reads a manifest from another root (#6655).
    """
    from apm_cli.models.apm_package import canonical_package_target_config

    config: dict = {"scripts": getattr(manifest, "scripts", None) or {}}
    config.update(canonical_package_target_config(manifest))
    inputs = McpWriteInputs(decision, config, Path(project_root), user_scope)
    if record:
        from apm_cli.core.invocation_memo import invocation_memo

        memo = invocation_memo(_WRITE_SET)
        if memo is not None:
            memo["inputs"] = inputs
    return inputs


def audit_mcp_write_inputs(
    manifest: Any, project_root: Path, user_scope: bool
) -> McpWriteInputs | None:
    """The inputs install would build at *project_root* without a ``--target`` flag.

    The same decision chain (apm.yml's targets, then ``apm config target``, then
    project auto-detection) and the same team-set filter, through
    :func:`mcp_write_inputs`. None when the chain cannot decide (install stops).
    """
    from types import SimpleNamespace

    from apm_cli.core.errors import TargetResolutionError
    from apm_cli.core.scope import InstallScope
    from apm_cli.core.target_detection import resolve_effective_target_decision
    from apm_cli.install.overlay_services import team_service_decision
    from apm_cli.models.apm_package import package_target_selection

    try:
        decision = resolve_effective_target_decision(
            project_root,
            explicit_target=None,
            manifest_target=None if manifest is None else package_target_selection(manifest),
            user_scope=user_scope,
            create_config=False,
        )
        scope = InstallScope.USER if user_scope else InstallScope.PROJECT
        ctx = SimpleNamespace(project_root=project_root, scope=scope, target_decision=decision)
        decision = team_service_decision(ctx, decision, manifest)
        return mcp_write_inputs(manifest, decision, project_root, user_scope)
    except TargetResolutionError:
        return None


def record_mcp_write_set(runtimes: Iterable[str] | None) -> None:
    """Record the runtimes this command's MCP install writes to (its one resolution)."""
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo(_WRITE_SET)
    if memo is not None:
        memo["runtimes"] = tuple(runtimes or ())


def recorded_mcp_write_set() -> tuple[str, ...] | None:
    """The runtimes this command's MCP install wrote to, or None when it resolved none.

    Only the write set :func:`record_mcp_write_set` recorded: never re-resolved.
    """
    from apm_cli.core.invocation_memo import invocation_memo

    return (invocation_memo(_WRITE_SET) or {}).get("runtimes")


def mcp_runtime_selection(
    project_root: Path,
    *,
    user_scope: bool,
    manifest: Any = None,
    exclude: str | None = None,
    recorded: bool = False,
    declares_mcp: bool = False,
) -> Any:
    """The runtimes a run writes MCP config to: the one source install and audit read (#6655).

    A target-less declaration holds its entry only where the run writes it. Install
    (*recorded*) reads the write set its MCP install resolved once this command,
    else resolves from the inputs its MCP stage recorded (a run that wrote nothing).
    Audit resolves from :func:`audit_mcp_write_inputs` of *manifest* at the
    deployment root. Resolution here is read only and quiet. When the chain cannot
    decide, that install stops before any cleanup: :data:`UNRESOLVED_RUNTIMES`,
    which holds on every runtime and earns no removal promise. So does a run that
    *declares_mcp* while no selected target takes MCP config (#7092).
    """
    inputs = None
    if recorded:
        from apm_cli.core.invocation_memo import invocation_memo

        written = recorded_mcp_write_set()
        if written is not None:
            return written
        inputs = (invocation_memo(_WRITE_SET) or {}).get("inputs")
    if inputs is None:
        inputs = audit_mcp_write_inputs(manifest, project_root, user_scope)
    runtimes = None if inputs is None else _resolve_quietly(inputs, exclude)
    if runtimes is None or (runtimes is NO_MCP_RUNTIME and declares_mcp):
        return UNRESOLVED_RUNTIMES
    return runtimes


class _Silent:
    """A logger that says nothing: the read-only resolve must not announce targets."""

    def __getattr__(self, _name: str) -> Any:
        return lambda *args, **kwargs: None


def _resolve_quietly(inputs: McpWriteInputs, exclude: str | None) -> tuple[str, ...] | None:
    from apm_cli.core.scope import InstallScope
    from apm_cli.integration.mcp_integrator_install import (
        refuses_without_mcp_runtime,
        resolve_mcp_targets,
    )

    try:
        with quiet_resolution():
            targets = resolve_mcp_targets(
                runtime=None,
                exclude=exclude,
                apm_config=inputs.apm_config,
                project_root=inputs.project_root,
                user_scope=inputs.user_scope,
                explicit_target=None if inputs.decision is None else inputs.decision.value,
                target_decision=inputs.decision,
                scope=InstallScope.USER if inputs.user_scope else InstallScope.PROJECT,
                logger=_Silent(),
                verbose=False,
                console=None,
                materialize=False,
            )
    except Exception:  # an unloadable configuration: that install stops too
        return None
    if targets.runtimes is None and refuses_without_mcp_runtime(inputs.decision):
        return NO_MCP_RUNTIME
    return tuple(targets.runtimes or ())


def target_less_selection(selected_runtimes: Any, manifest_targets: Any) -> set[str] | None:
    """The runtimes a declaration without ``targets:`` selects; None means every runtime.

    The one rule install and audit share (#6655): the run's runtime selection
    (:func:`mcp_runtime_selection`; its None is every runtime, as at user scope with
    no targets). Only a caller with no run decision (:data:`UNKNOWN_RUNTIMES`) falls
    back to apm.yml's recorded targets, else every runtime.
    """
    if selected_runtimes is UNRESOLVED_RUNTIMES or selected_runtimes is None:
        return None
    if selected_runtimes is not UNKNOWN_RUNTIMES:
        return set(selected_runtimes)
    listed = set(manifest_targets or ())
    return listed or None


def _with_peer_runtimes(runtimes: Iterable[str]) -> set[str]:
    """*runtimes* plus every runtime APM supports, when any is asked for (#6655).

    A peer can share a runtime's config file (project claude and copilot both write
    ``.mcp.json``): a declaration selecting the peer holds the same entry, so it is
    judged there too. Destinations, not runtime names, decide what is held.
    """
    asked = set(runtimes)
    if not asked:
        return asked
    from apm_cli.factory import ClientFactory

    return asked | ClientFactory.supported_clients()


def _selects(declaration: Any, runtime: str, selected: set[str] | None) -> bool:
    """Whether *declaration* deploys to *runtime*: its ``targets:``, else *selected*."""
    if not isinstance(declaration, Mapping):
        return False
    targets = declaration.get("targets")  # architecture-authority-exempt: dependency-target-subset
    if isinstance(targets, list):
        return runtime in targets
    return selected is None or runtime in selected


def _destinations(
    claims: Mapping[str, Iterable[str]],
    configs: Mapping[str, Any],
    project_root: Path,
    *,
    user_scope: bool,
) -> set[tuple[str, str]]:
    from apm_cli.factory import ClientFactory
    from apm_cli.install.mcp.ownership import _native_config_key as native_config_key

    destinations: set[tuple[str, str]] = set()
    for runtime, names in sorted(claims.items()):
        try:
            client = ClientFactory.create_client(
                runtime, project_root=project_root, user_scope=user_scope
            )
            path = client.peek_config_path()
        except (ValueError, OSError):
            continue
        if not path:
            continue
        config = mcp_destination_file(path)
        for name in names:
            stored = configs.get(name) if isinstance(configs, Mapping) else None
            destinations.add((config, native_config_key(client, name, stored_config=stored)))
    return destinations
