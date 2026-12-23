"""Which keys a printed ``apm approve`` remedy names, and why the others stay out (#7541).

Audit's required-executable check renders through here: each key is judged by
:func:`unliftable_deny`, the one liftability predicate
``apm approve`` and install use, over the trust context of the running command's
scope. A key a deny keeps out is reported with the layer that denies it.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

from .executables import (
    ALL_EXEC_TYPES,
    LAYER_ORG_DENY,
    LAYER_ORG_DENY_ALL,
    LAYER_PROJECT_DENY,
    LAYER_USER_DENY,
    TRUST_DENIED,
    _is_content_bound_key,
    _strip_version,
    canonical_exec_identity,
    resolve_exec_decision,
)

_DENY_CAUSES = {
    LAYER_ORG_DENY: "org policy denies it",
    LAYER_ORG_DENY_ALL: "org policy denies it",
    LAYER_USER_DENY: "your --user executables.deny denies it",
    LAYER_PROJECT_DENY: "the executables.deny in apm.yml denies it",
}


def remedy_user_scope() -> bool:
    """Whether a printed approve remedy takes ``-g``: the running command is bound to
    user scope, or an audit runs in ``$APM_HOME`` (the user installation)."""
    from apm_cli.core.remediation import bound_user_scope
    from apm_cli.core.scope import is_user_workspace

    return bound_user_scope() or is_user_workspace(Path.cwd())


def unliftable_layers(keys: Iterable[str], exec_policy: Any) -> dict[str, str | None]:
    """Each of *keys* mapped to the layer of a deny approving it cannot lift, else ``None``."""
    from types import SimpleNamespace

    from apm_cli.core.scope import scope_manifest_path

    from .executables import exec_trust_context_for_project

    keys = list(keys)
    if not keys:
        return {}
    ctx = exec_trust_context_for_project(
        scope_manifest_path(Path.cwd(), user_scope=remedy_user_scope()),
        policy=SimpleNamespace(executables=exec_policy),
        migrate_user_legacy=False,
    )
    return {key: unliftable_deny(ctx, (key,), ALL_EXEC_TYPES) for key in keys}


def deny_cause(layer: str) -> str:
    """The true cause a deny in *layer* keeps a key out of the remedy."""
    return _DENY_CAUSES.get(layer, f"a deny ({layer}) approving cannot lift denies it")


def unliftable_deny(
    ctx: Any, keys: Iterable[str], exec_types: Iterable[str], *, user_store=False
) -> str | None:
    """The layer of a deny an ``apm approve`` of *keys* cannot lift, else ``None``.

    The one liftability predicate (#7371, #7541): approve's refusal, its printed
    commands, install's pin hint and audit's trust hint read it. Approving clears a
    deny of these keys in the store it writes (``apm.yml``, or ``--user``); a deny
    in any other layer (org, the other store) stays and wins.
    """
    from dataclasses import replace

    keys = list(keys)
    store = "user_deny" if user_store else "project_deny"
    denies = getattr(ctx, store)
    names = {canonical_exec_identity(_strip_version(key)) for key in keys} if denies else set()
    kept = {
        key: value
        for key, value in denies.items()
        if _is_content_bound_key(key) or canonical_exec_identity(_strip_version(key)) not in names
    }
    lifted = replace(ctx, gate_enabled=True, **{store: kept})
    for key in keys:
        for exec_type in exec_types:
            decision = resolve_exec_decision(lifted, key, exec_type)
            if decision.trust_state == TRUST_DENIED:
                return decision.deciding_layer
    return None


def approve_keys_command(keys: Iterable[str], *, user_scope: bool | None = None) -> str | None:
    """The one concrete ``apm approve`` naming *keys*, or ``None`` with none (#7371, #7541).

    Every printed approve remedy whose package keys are known renders through here:
    shell-quoted keys, ``-g`` at user scope (*user_scope*, else the running command's
    bound scope), never a ``<package>`` template. Callers leave out a key approving
    cannot pin (a deny it cannot lift), so the command runs verbatim.
    """
    from apm_cli.core.remediation import scoped_command

    from .trust import _shell_argument, approve_command

    unique = list(dict.fromkeys(keys))
    if not unique:
        return None
    command = approve_command(unique[0]) + "".join(f" {_shell_argument(k)}" for k in unique[1:])
    return scoped_command(command, user_scope=user_scope)


def not_found_message(declarations: Iterable[Any], pkg: str, *, user_scope: bool = False) -> str:
    """Name the ported package a port-less name almost matched (#3967).

    Grants never fall back across ports, so the message points at the exact
    key to use instead of guessing.
    """
    from dataclasses import replace

    from apm_cli.models.dependency.reference import DependencyReference

    try:
        wanted = DependencyReference.parse(pkg).get_unique_key()
    except ValueError:
        return f"{pkg}: not found in installed packages"
    ported = []
    for decl in declarations:
        try:
            ref = DependencyReference.parse(decl.package_key)
        except ValueError:
            continue
        if ref.port is not None and replace(ref, port=None).get_unique_key() == wanted:
            ported.append(decl.package_key)
    if not ported:
        return f"{pkg}: not found in installed packages"
    from .trust import approve_command

    keys = " or ".join(f"'{approve_command(key, user_scope=user_scope)}'" for key in sorted(ported))
    return f"{pkg}: not found in installed packages; it is installed with a port, run {keys}"


def untrusted_remedy(untrusted: list[str], exec_policy: Any) -> tuple[str, dict[str, str]]:
    """The remedy sentence for required executables left untrusted, and each package's reason.

    The concrete command names the keys an approval can pin, through the one
    liftability predicate approve and install use: a deny in any layer it cannot
    lift leaves the key out (#7541).
    """
    layers = unliftable_layers(untrusted, exec_policy)
    liftable = [pkg for pkg in untrusted if layers.get(pkg) is None]
    command = approve_keys_command(liftable, user_scope=remedy_user_scope())
    remedy = (
        f"Trust them to deploy: `{command}`."
        if command
        else "Approving cannot lift their denies: "
        + "; ".join(f"{pkg}: {deny_cause(layers[pkg])}" for pkg in untrusted)
        + "."
    )
    if any(pkg in set(exec_policy.recommend or ()) for pkg in untrusted):
        remedy += " Org-recommended packages can be bulk-trusted with `apm approve --recommended`."
    reasons = {
        pkg: f"trust it with `{approve_keys_command([pkg], user_scope=remedy_user_scope())}`"
        if pkg in liftable
        else deny_cause(layers[pkg])
        for pkg in untrusted
    }
    return remedy, reasons
