"""Per-package admission verdicts the deployment plan reads (moved from exec_gate.py).

The native-plugin verdict, the per-hook-file admission predicate, the org
``bin_deploy`` denial, the ``--trust-bin`` posture and the declared executable
types the gate scans come from the trust owners; ``exec_gate`` re-exports them.
"""

from __future__ import annotations

import builtins
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable

    from apm_cli.install.context import InstallContext


def _is_transitive(package_info: Any, ctx: InstallContext | None) -> bool:
    """Whether the resolved graph places this package below a direct dependency."""
    dep_ref = getattr(package_info, "dependency_ref", None)
    graph = getattr(ctx, "dependency_graph", None)
    tree = getattr(graph, "dependency_tree", None)
    if dep_ref is None or tree is None:
        return False
    depth = getattr(tree.get_node(dep_ref.get_unique_key()), "depth", 1)
    return isinstance(depth, int) and depth > 1


def plugin_admission(
    package_name: str,
    package_info: Any,
    allow_executables: builtins.dict[str, builtins.dict[str, bool]] | None,
    *,
    ctx: InstallContext | None = None,
):
    """The trust owner's verdict for a native install, else ``None`` (gate off)."""
    from apm_cli.install.exec_gate import native_install
    from apm_cli.security.executables import exec_map_authorizes_all

    if not native_install(package_info) or exec_map_authorizes_all(allow_executables):
        return None
    return native_plugin_verdict(package_name, package_info, allow_executables, ctx=ctx)


def native_plugin_verdict(
    package_name: str,
    package_info: Any,
    allow_executables: builtins.dict[str, builtins.dict[str, bool]] | None,
    *,
    ctx: InstallContext | None = None,
):
    """Whole-plugin verdict on the ``apm_modules`` source, else ``None`` (local).

    Claude's user-scope route (#3290) asks this directly: whether that route
    applies depends on targets and scope, which :func:`native_install` cannot see.
    With the gate off the trust owner still refuses a transitive plugin with
    MCP servers unless ``--trust-transitive-mcp`` is set, as it refuses a
    loose transitive server.
    """
    from apm_cli.security.executables import (
        AUTHORIZED_GATE_DISABLED,
        FIRST_PARTY_PACKAGE,
        closed_exec_map,
        exec_map_authorizes_all,
    )

    if package_name == FIRST_PARTY_PACKAGE:
        return None
    from apm_cli.security.trust import admit_native_plugin

    # A gate-off map still asks the owner (transitive MCP needs trust); replay
    # of already-authorized content has no context; a missing map admits nothing.
    if exec_map_authorizes_all(allow_executables):
        source = (
            getattr(ctx, "exec_trust_ctx", None)
            if getattr(allow_executables, "authorized_by", None) == AUTHORIZED_GATE_DISABLED
            else None
        )
    else:
        source = closed_exec_map(allow_executables)

    keys = package_trust_keys(package_info, package_name, getattr(ctx, "project_root", None))
    return admit_native_plugin(
        source,
        keys,
        Path(package_info.install_path),
        transitive=_is_transitive(package_info, ctx),
        one_off=bool(getattr(ctx, "trust_transitive_mcp", False)),
    )


def hook_file_admission(
    package_name: str,
    package_info: Any,
    allow_executables: builtins.dict[str, builtins.dict[str, bool]] | None,
):
    """Return the per-hook-file admission predicate for pinned hook grants.

    ``None`` means every hook file follows the package-level decision.
    """
    from apm_cli.security.executables import FIRST_PARTY_PACKAGE, exec_map_authorizes_all

    if package_name == FIRST_PARTY_PACKAGE or exec_map_authorizes_all(allow_executables):
        return None
    from apm_cli.install.exec_gate import resolve_package_key
    from apm_cli.security.trust import hook_file_filter

    pkg_key = resolve_package_key(package_info, package_name)
    keys = tuple(dict.fromkeys((pkg_key, pkg_key.split("#", 1)[0])))
    return hook_file_filter(allow_executables, keys, Path(package_info.install_path))


def bin_deploy_denial(package_info: Any, policy: Any) -> str | None:
    """Name the org ``bin_deploy`` rule that blocks this package's bin/, else ``None``."""
    from apm_cli.security.executables import normalize_bin_deploy_deny_key

    bin_policy = getattr(policy, "bin_deploy", None)
    if bin_policy is None:
        return None
    if bin_policy.deny_all:
        return "bin_deploy.deny_all"
    package_key = normalize_bin_deploy_deny_key(package_info.get_canonical_dependency_string())
    denied = {normalize_bin_deploy_deny_key(item) for item in bin_policy.deny}
    return "bin_deploy.deny" if package_key in denied else None


def _declared_exec_types(
    package_info: Any,
    package_name: str,
    *,
    whole: bool = False,
    skill_hooks: Callable[[], Any] | None = None,
    lock: Any = None,
) -> tuple[str, Path, bool, tuple[str, ...]]:
    """Scan one materialized package as the install gate does (native union included).

    *whole* is the routing owner's answer (``loads_whole``); never re-derived here.
    *skill_hooks* provides the trust context: a package declaring no hooks is
    scanned again for skills whose frontmatter declares them when the gate is on
    now, whatever the lock recorded (a row locked with the gate off records none).
    With *lock*, its row, only a row that can hold a hooked skill asks.
    """
    from apm_cli.install.exec_gate import native_install, resolve_package_key
    from apm_cli.security.executables import scan_package_executables
    from apm_cli.security.trust import native_plugin_exec_types

    pkg_key = resolve_package_key(package_info, package_name)
    install = Path(package_info.install_path)
    native = whole or native_install(package_info)
    if native:
        # A skill frontmatter hook is asked for whenever the gate is on now: a native row
        # records no per-file SKILL.md, and one locked with the gate off no exec status.
        asks = skill_hooks is None or _gate_on_now(skill_hooks)
        exec_types = native_plugin_exec_types(install, skill_hooks=asks)
    else:
        exec_types = scan_package_executables(
            install, package_name, "", approval_identity=pkg_key
        ).exec_types
        if (
            skill_hooks is not None
            and (lock is None or lock_row_may_hold_hooked_skill(lock))
            and "hooks" not in exec_types
            and _gate_on_now(skill_hooks)
        ):
            exec_types = scan_package_executables(
                install, package_name, "", approval_identity=pkg_key, skill_hooks=True
            ).exec_types
    return pkg_key, install, native, tuple(exec_types)


def _gate_on_now(trust_ctx_provider: Callable[[], Any]) -> bool:
    """Whether the executables gate is on, answered once per command.

    Every replay check asks the same question; the first builds the trust
    context and the rest reuse its answer, never across commands.
    """
    from apm_cli.core.invocation_memo import fill_per_invocation

    return fill_per_invocation(
        "skill-hooks-gate-on",
        None,
        lambda: bool(getattr(trust_ctx_provider(), "gate_enabled", False)),
    )


def lock_row_may_hold_hooked_skill(row: Any) -> bool:
    """Whether a lock row can hold a skill whose frontmatter declares hooks.

    It deployed a ``SKILL.md``, or it was locked with the gate on (it records an
    exec status). Only such a row asks the trust context whether the gate is on
    now, so a row locked with the gate off is judged again when it turns on, and
    every other row reads nothing.
    """
    deployed = getattr(row, "deployed_files", None) or ()
    return getattr(row, "exec_status", None) is not None or any(
        path.endswith("/SKILL.md") for path in deployed
    )


def _recorded_deployed_types(dep: Any, exec_types: tuple[str, ...]) -> tuple[str, ...]:
    """The declared types the lock records as deployed: all, or a partial approval's (#3991)."""
    from apm_cli.security.executables import TRUST_DEPLOYED

    if dep.exec_status in (None, TRUST_DEPLOYED):
        return exec_types
    return tuple(exec_type for exec_type in exec_types if exec_type in dep.exec_allowed_types)


def locked_exec_decision(
    trust_ctx: Any, package_info: Any, dep: Any, targets: Any
) -> tuple[str | None, tuple[str, ...]]:
    """The gate's decision now for one locked row, routed whole or split by the one
    routing owner (``replays_whole`` -> ``loads_whole``, #6825 review): every
    re-judgement of a recorded exec status (replay, drift, retirement) asks this.

    A whole plugin parked only for its ``bin/`` keeps its recorded gated status
    (#6825 review): its pin admits it, but a replay writes no ``bin/`` without
    ``--trust-bin`` (OpenAPM req-sc-014), so install would park it again.
    """
    from apm_cli.install.exec_gate import current_exec_decision
    from apm_cli.native_plugins.scopes import replays_whole
    from apm_cli.security.executables import TRUST_DEPLOYED, TRUST_GATED

    key = dep.get_unique_key()
    whole = replays_whole(dep, package_info, targets, key)
    decision = current_exec_decision(
        trust_ctx, package_info, key, whole=whole, transitive=dep.depth > 1, lock=dep
    )
    if (
        whole
        and decision[0] == TRUST_DEPLOYED
        and dep.exec_status == TRUST_GATED
        and getattr(dep, "native_plugin", None) is None
        and (Path(package_info.install_path) / "bin").is_dir()
    ):
        return TRUST_GATED, tuple(dep.exec_allowed_types or ())
    return decision


def manifest_targets(apm_package: Any, project_root: Path, *, user_scope: bool) -> list | None:
    """The targets install deploys this manifest to, for a path without install's
    target phase (update, uninstall); ``None`` when they cannot be resolved."""
    from apm_cli.integration.targets import resolve_targets
    from apm_cli.models.apm_package import package_target_declaration

    try:
        declared = package_target_declaration(apm_package).restriction()
    except ValueError as exc:  # one target vocabulary: install's refusal (#6825 review)
        from apm_cli.core.errors import TargetResolutionError, UnknownTargetError
        from apm_cli.core.errors import render_unknown_target_error as render
        from apm_cli.core.target_catalog import target_error_values
        from apm_cli.core.target_detection import UnknownTargetValueError

        if isinstance(exc, UnknownTargetValueError):
            valid = list(target_error_values("install"))
            raise UnknownTargetError(render(exc.token, valid)) from None
        raise TargetResolutionError(str(exc)) from None
    explicit = sorted(declared) if declared else None
    try:
        return resolve_targets(
            project_root, user_scope=user_scope, explicit_target=explicit, create_config=False
        )
    except Exception:
        return None


def _retired_kinds(
    dep: Any,
    package_info: Any,
    allowed: tuple[str, ...],
    withheld: tuple[str, ...],
    targets: Any = None,
) -> tuple[str, ...]:
    """Kinds a gate retirement's rebuild removes (#4567).

    The types the lock records as deployed that the gate no longer allows,
    plus *withheld* (``hooks`` for a pin mismatch), filtered by
    :func:`~apm_cli.security.exec_kinds.rebuild_retired_kinds`; empty when
    none is a kind the rebuild removes.
    """
    from apm_cli.native_plugins.scopes import replays_whole
    from apm_cli.security.exec_kinds import rebuild_retired_kinds

    key = dep.get_unique_key()
    whole = replays_whole(dep, package_info, targets, key)
    declared = _declared_exec_types(package_info, key, whole=whole)[3]
    deployed = _recorded_deployed_types(dep, declared)
    retired = set(withheld) | {kind for kind in deployed if kind not in allowed}
    return rebuild_retired_kinds(deployed, retired, dep.deployed_files)


def resolve_bin_skip(
    bin_approved: bool,
    trust_bin: bool | None,
    *,
    non_interactive: bool,
) -> tuple[bool, str | None]:
    """Combine executable approval with the ``--trust-bin`` posture (trust owner)."""
    from apm_cli.security.executables import compose_trust_bin

    return compose_trust_bin(bin_approved, trust_bin, non_interactive=non_interactive)


def package_trust_keys(
    package_info: Any, package_name: str, project_root: Path | None
) -> tuple[str, ...]:
    """Every key an approval of *package_info* may sit under, most specific first.

    The dependency's own key and its version-blind form; for a declared local
    ``apm pack`` bundle also the exact-content key the local-bundle route records
    and ``apm approve --pending`` prints, so one approval holds whichever route
    installs the same bytes. Each type still needs its own grant.
    """
    from apm_cli.install.exec_gate import resolve_package_key

    pkg_key = resolve_package_key(package_info, package_name)
    keys = (pkg_key, pkg_key.split("#", 1)[0], *_local_bundle_keys(package_info, project_root))
    return tuple(dict.fromkeys(keys))


def _local_bundle_keys(package_info: Any, project_root: Path | None) -> tuple[str, ...]:
    """The exact-content key of a declared local packed bundle, else ``()``."""
    from apm_cli.claude_plugins.admission import is_local_source

    reference = getattr(package_info, "dependency_ref", None)
    if reference is None or not is_local_source(package_info):
        return ()
    if project_root is None:  # a replay: the manifest root the lock was read from
        project_root = getattr(package_info, "replay_manifest_root", None)
    # A declared ~ path is the user's, as the source loader reads it, never root-relative.
    local = str(Path(reference.local_path).expanduser()) if reference.local_path else None
    if project_root is None and local and Path(local).is_absolute():
        project_root = Path(local).anchor  # an absolute declared path needs no root
    if not local or project_root is None:
        return ()
    from apm_cli.bundle.local_bundle import declared_bundle_shape

    # A path not shaped as a packed bundle (one memoized stat) never loads the reader.
    if not declared_bundle_shape(Path(project_root) / local):
        return ()
    from apm_cli.install.bundle_trust_keys import declared_bundle_content_keys

    return declared_bundle_content_keys(local, project_root)
