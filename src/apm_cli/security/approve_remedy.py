"""Which keys a printed ``apm approve`` remedy names, and why the others stay out (#7541).

Audit's required-executable check renders through here: each key is judged by
:func:`~apm_cli.security.trust.unliftable_deny`, the one liftability predicate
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
    from .trust import unliftable_deny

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
