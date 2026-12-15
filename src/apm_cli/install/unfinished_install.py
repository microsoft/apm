"""Whether a killed install left the project half-applied for this command (#6383).

Install and update entries replay what a killed install left (#4863, #5454)
before they read the project. Every other command that reads project state
asks :func:`unfinished_install_advice` first and stops on it: it changes
nothing and names the ``apm install`` whose one rerun converges.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any


def unfinished_install_advice(scope: Any) -> str | None:
    """The reason to stop and the command to run, or ``None`` when nothing is left."""
    from apm_cli.core.remediation import INTERRUPTED_ADD_ORPHANED
    from apm_cli.core.scope import get_apm_home, get_modules_dir
    from apm_cli.install.deploy_replay_state import unfinished_deploy
    from apm_cli.install.manifest_journal import unfinished_manifest_advice
    from apm_cli.install.transaction import _committed_lockfile, _deploy_root_of, _ledger_hashes

    modules = get_modules_dir(scope)
    workspace = Path(os.path.abspath(modules)).parent
    advice = unfinished_manifest_advice(workspace)
    if advice is not None:
        return advice
    if unfinished_deploy(
        get_apm_home() / "install-snapshots",
        _deploy_root_of(modules),
        workspace,
        lambda: _ledger_hashes(workspace),
        lambda: _committed_lockfile(workspace),
    ):
        return (
            "An interrupted install left deployed files its lockfile does not record, so this "
            f"command stopped without reading them. {INTERRUPTED_ADD_ORPHANED.sentence()}"
        )
    return None
