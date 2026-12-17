"""Where an active MCP claim sits: its resolved config file and native key (#6655).

Two claims are one native entry when they resolve to the same file and key,
whichever runtime wrote it and whatever name declares it. A pending retirement
at such a destination is settled, never removed.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

# A caller with no run decision at all (not "every runtime", which is None).
UNKNOWN_RUNTIMES: Any = object()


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
    for runtime in declared_on:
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


_WRITE_SET = "mcp-write-set"


def record_mcp_write_set(runtimes: Iterable[str] | None) -> None:
    """Record the runtimes this command's MCP install writes to (its one resolution)."""
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo(_WRITE_SET)
    if memo is not None:
        memo["runtimes"] = tuple(runtimes or ())


def mcp_write_config(manifest: Any) -> dict | None:
    """The config install resolves its MCP runtimes from: scripts and canonical targets."""
    if manifest is None:
        return None
    from apm_cli.core.errors import TargetResolutionError
    from apm_cli.models.apm_package import canonical_package_target_config

    config: dict = {"scripts": getattr(manifest, "scripts", None) or {}}
    try:
        config.update(canonical_package_target_config(manifest))
    except TargetResolutionError:
        return None
    return config


def mcp_runtime_selection(
    project_root: Path,
    *,
    user_scope: bool,
    decision: Any = None,
    manifest: Any = None,
    exclude: str | None = None,
    recorded: bool = False,
) -> tuple[str, ...] | None:
    """The runtimes a run writes MCP config to: the one source install and audit read (#6655).

    A target-less declaration holds its entry only where the run writes it. Install
    reads (*recorded*) the write set its MCP install resolved once this command
    (:func:`record_mcp_write_set`). Audit resolves the same set read only and
    silently, from install's inputs: the decision install's chain makes without a
    ``--target`` flag (apm.yml's targets, then ``apm config target``, then project
    auto-detection), its value as the explicit target, the canonical config of
    *manifest*, and the deployment root as *project_root*. None (the chain cannot
    decide, so that install stops before any cleanup) reads as every runtime: no
    entry is ever promised away.
    """
    if recorded:
        from apm_cli.core.invocation_memo import invocation_memo

        memo = invocation_memo(_WRITE_SET)
        if memo and "runtimes" in memo:
            return memo["runtimes"]
    if decision is None:
        from apm_cli.core.errors import TargetResolutionError
        from apm_cli.core.target_detection import resolve_effective_target_decision
        from apm_cli.models.apm_package import package_target_selection

        try:
            decision = resolve_effective_target_decision(
                project_root,
                explicit_target=None,
                manifest_target=None if manifest is None else package_target_selection(manifest),
                user_scope=user_scope,
                create_config=False,
            )
        except TargetResolutionError:
            return None
    return _resolve_silently(project_root, decision, manifest, user_scope, exclude)


class _Silent:
    """A logger that says nothing: the read-only resolve must not announce targets."""

    def __getattr__(self, _name: str) -> Any:
        return lambda *args, **kwargs: None


def _resolve_silently(
    project_root: Path, decision: Any, manifest: Any, user_scope: bool, exclude: str | None
) -> tuple[str, ...] | None:
    import contextlib
    import io

    from apm_cli.core.scope import InstallScope
    from apm_cli.integration.mcp_integrator_install import resolve_mcp_targets

    sink = io.StringIO()
    try:
        # The gate prints through the console itself; nothing reaches the user.
        with contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
            targets = resolve_mcp_targets(
                runtime=None,
                exclude=exclude,
                apm_config=mcp_write_config(manifest),
                project_root=project_root,
                user_scope=user_scope,
                explicit_target=decision.value,
                target_decision=decision,
                scope=InstallScope.USER if user_scope else InstallScope.PROJECT,
                logger=_Silent(),
                verbose=False,
                console=None,
                materialize=False,
            )
    except Exception:  # an unloadable manifest: that install stops too
        return None
    return tuple(targets.runtimes or ())


def target_less_selection(selected_runtimes: Any, manifest_targets: Any) -> set[str] | None:
    """The runtimes a declaration without ``targets:`` selects; None means every runtime.

    The one rule install and audit share (#6655): the run's runtime selection
    (:func:`mcp_runtime_selection`; its None is every runtime, as at user scope with
    no targets). Only a caller with no run decision (:data:`UNKNOWN_RUNTIMES`) falls
    back to apm.yml's recorded targets, else every runtime.
    """
    if selected_runtimes is not UNKNOWN_RUNTIMES:
        return None if selected_runtimes is None else set(selected_runtimes)
    listed = set(manifest_targets or ())
    return listed or None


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
