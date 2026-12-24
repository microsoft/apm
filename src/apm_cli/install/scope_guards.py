"""Protect the user workspace before either install entry point can write."""

from functools import wraps
from pathlib import Path

import click


def refuse_project_install_in_apm_home(run):
    """Check the source and redirected destination before locking or staging."""

    @wraps(run)
    def guarded(*args, **kwargs):
        from apm_cli.core.remediation import UNINSTALL_LOCK_UNSAVED_GLOBAL
        from apm_cli.core.scope import is_user_workspace

        root = kwargs.get("root")
        if not kwargs.get("global_") and (
            is_user_workspace(Path.cwd()) or (root and is_user_workspace(Path(root)))
        ):
            remedy = UNINSTALL_LOCK_UNSAVED_GLOBAL
            raise click.UsageError(f"APM_HOME holds the user installation. {remedy.sentence()}")
        return run(*args, **kwargs)

    return guarded
