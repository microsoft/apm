"""Pure argument checks ``apm install`` makes before it does any work (#6736).

They run ahead of the root redirect, the interrupted-install replay and every
entry that writes, so a rejected command prints only Click's usage error:
no elapsed-time line (F5, #1116) for a run that never started.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import click

from apm_cli.install.mcp.conflicts import validate_mcp_conflicts
from apm_cli.install.mcp.registry import validate_registry_url


def check_install_argv(
    *,
    packages: Sequence[str],
    command_argv: Sequence[str] | None,
    mcp_name: str | None,
    skill_names: Sequence[str],
    registry_url: str | None,
    mcp_flags: Mapping[str, Any],
    only: str | None,
    update: bool,
    any_transport_flag: bool,
) -> str | None:
    """Raise ``click.UsageError`` for a rejected argv; return the validated ``--registry``.

    *mcp_flags* holds ``transport``, ``url``, ``env``, ``headers`` and
    ``mcp_version``. ``packages`` from Click already includes the post-``--``
    items; the pre-``--`` portion is what the user typed as positional packages.
    """
    split_idx = max(len(packages) - len(command_argv), 0) if command_argv else len(packages)
    pre_dash_packages = tuple(packages[:split_idx])
    validated_registry_url = validate_registry_url(registry_url)
    validate_mcp_conflicts(
        mcp_name=mcp_name,
        packages=packages,
        pre_dash_packages=pre_dash_packages,
        command_argv=command_argv,
        only=only,
        update=update,
        any_transport_flag=any_transport_flag,
        registry_url=validated_registry_url,
        **mcp_flags,
    )
    if skill_names and mcp_name is not None:
        raise click.UsageError("--skill cannot be combined with --mcp.")
    return validated_registry_url
