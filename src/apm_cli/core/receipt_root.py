"""Guidance for a deployment receipt its root no longer binds (#5611).

The binding rule is unchanged (``DeploymentLedgerSession.binds``): a receipt
whose root inode differs is rejected. This module only names the likely cause
and the remedy when path, scope and installation identity still match.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from apm_cli.core.remediation import RECEIPT_ROOT_RECREATED

INVALID_RECEIPT_REMEDY = (
    "Preserve local skill edits, then remove the invalid receipt file and retry."
)


class RecreatedRootError(ValueError):
    """A receipt of this root path, scope and installation whose root inode changed."""

    def __init__(self, message: str, remedy: str) -> None:
        super().__init__(message)
        self.remedy = remedy


def unbound_receipt_error(session: Any, data: Mapping[str, Any]) -> ValueError:
    """The error for receipt *data* that :meth:`binds` rejected in *session*."""
    identity = data.get("root_identity")
    root, scope = session.root, session.scope.value
    recreated = (
        [data.get("version"), data.get("root"), data.get("scope")] == [1, root.as_posix(), scope]
        and data.get("installation") == session._installation
        and isinstance(identity, list)
        and len(identity) == 2
        and identity[1] != session._root_stat().st_ino
    )
    if not recreated:
        return ValueError("installation binding does not match")
    where = "home directory" if scope == "user" else "project root"
    remedy = RECEIPT_ROOT_RECREATED.bind(receipt=session.state_path)
    if scope == "user":
        remedy = remedy.with_command(f"{remedy.command} -g")
    return RecreatedRootError(
        f"the {where} {root} appears to have been recreated (for example a container "
        "started from a rebuilt image): its inode changed while its path, scope and "
        "installation identity still match, so this receipt no longer binds",
        remedy.sentence(),
    )


def receipt_remedy(error: BaseException) -> str:
    """The remedy sentence for an invalid receipt *error*."""
    if isinstance(error, RecreatedRootError):
        return error.remedy
    return INVALID_RECEIPT_REMEDY
