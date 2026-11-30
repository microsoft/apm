"""A deployment receipt whose root was recreated (#5611).

The materialization session's ``binds`` stays the single binding decision.
When the root's inode changed while path, scope and installation identity still
match (for example a container started from a rebuilt image), the receipt binds
only if every file it records is a regular file under the root that still holds
the recorded bytes (:func:`rebinds`). The receipt carries no secret, so its own
content is tamper evidence, not authentication: anyone who can write APM_HOME
could already set ``root_identity``. The proof is the on-disk bytes. Otherwise
the rejection names the likely cause and the remedy (:func:`unbound_receipt_error`).
"""

from __future__ import annotations

import os
import stat
from collections.abc import Mapping
from pathlib import Path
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


def rebinds(session: Any, data: Mapping[str, Any]) -> bool:
    """Whether receipt *data* still binds after its root identity changed.

    The caller has matched version, path, scope and installation identity. A
    device-only change rebinds (#3421); an inode change rebinds only when every
    recorded file proves the root is APM's. Bound and device-only receipts hash
    nothing; the pass costs one ``lstat`` per record and at most one read each.
    """
    if session._root_device_changed_only(data):
        return True
    from apm_cli.core import deployment_ledger

    identity = data["root_identity"]
    if (
        not deployment_ledger._ROOT_DEVICE_REBIND_SUPPORTED
        or not isinstance(identity, list)
        or len(identity) != 2
        or identity[1] == session._root_stat().st_ino
    ):
        return False
    return _memoized_proof(session, data)


def _memoized_proof(session: Any, data: Mapping[str, Any]) -> bool:
    """The file proof once per command for the same receipt bytes and root inode.

    Several sessions of one command bind the same receipt; outside a command
    there is no memo and the proof runs each time.
    """
    import hashlib
    import json

    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo("recreated-root-proofs")
    digest = hashlib.sha256(json.dumps(data, sort_keys=True).encode("utf-8")).hexdigest()
    key = (session.root.as_posix(), session.scope.value, digest, session._root_stat().st_ino)
    if memo is not None and key in memo:
        return memo[key]
    try:
        proven = _recorded_files_hold(session, data)
    except (OSError, ValueError, KeyError, TypeError, UnicodeError):
        proven = False
    if memo is not None:
        memo[key] = proven
    return proven


def _recorded_files_hold(session: Any, data: Mapping[str, Any]) -> bool:
    """Whether every file the receipt records holds its recorded bytes under the root."""
    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
    from apm_cli.core.deployment_state import LocatorKind
    from apm_cli.core.receipt_history import is_canonical_bundle_hash
    from apm_cli.utils.path_security import ensure_path_within, has_symlink_component

    records = DeploymentLedgerCodec.from_rows(data["records"]).records
    destinations = data["destinations"]
    if not records or len(records) != len(data["records"]):
        return False  # nothing recorded proves nothing
    if not isinstance(destinations, dict) or set(destinations) != set(records):
        return False
    root = session.root
    checked: list[tuple[Path, str]] = []
    for key, record in records.items():
        physical = destinations[key]
        if (
            record.locator.kind == LocatorKind.URI
            or not DeploymentLedgerCodec.locator_in_scope(record.locator, session.scope.value)
            or not is_canonical_bundle_hash(record.content_hash)
            or not isinstance(physical, str)
            or not Path(physical).is_absolute()
        ):
            return False
        path = Path(physical)
        ensure_path_within(path, root)
        if has_symlink_component(root, path) or not stat.S_ISREG(os.lstat(path).st_mode):
            return False
        checked.append((path, record.content_hash))
    return all(recorded_bytes_hash(path) == expected for path, expected in checked)


def recorded_bytes_hash(path: Path) -> str:
    """The content hash of the regular file at *path*, read without following a link."""
    from apm_cli.utils.content_hash import content_hash_of_bytes

    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(descriptor, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise ValueError("not a regular file")
        return content_hash_of_bytes(handle.read())


def unbound_receipt_error(session: Any, data: Mapping[str, Any]) -> ValueError:
    """The error for receipt *data* that :meth:`binds` rejected in *session*."""
    identity = data.get("root_identity")
    root, scope = session.root, session.scope.value
    recreated = (
        [data.get("version"), data.get("root"), data.get("scope")] == [1, root.as_posix(), scope]
        and data.get("installation") == session._installation
        and isinstance(identity, list)
        and len(identity) == 2
        and (identity[1] != session._root_stat().st_ino or _birth_changed(session, data))
    )
    if not recreated:
        return ValueError("installation binding does not match")
    where = "home directory" if scope == "user" else "project root"
    remedy = RECEIPT_ROOT_RECREATED.bind(receipt=session.state_path)
    if scope == "user":
        remedy = remedy.with_command(f"{remedy.command} -g")
    return RecreatedRootError(
        f"the {where} {root} appears to have been recreated (for example a container "
        "started from a rebuilt image): its inode or creation time changed while its "
        "path, scope and installation identity still match, and not every file it "
        "records still holds the bytes APM wrote there, so this receipt no longer binds",
        remedy.sentence(),
    )


def _birth_changed(session: Any, data: Mapping[str, Any]) -> bool:
    """A reused inode with another creation time (macOS): the root was recreated."""
    current = session._root_birth_time()
    return current is not None and data.get("root_birth_time") not in (None, current)


def receipt_remedy(error: BaseException) -> str:
    """The remedy sentence for an invalid receipt *error*."""
    if isinstance(error, RecreatedRootError):
        return error.remedy
    return INVALID_RECEIPT_REMEDY
