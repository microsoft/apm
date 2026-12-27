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

import logging
import os
import stat
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from apm_cli.core.remediation import RECEIPT_ROOT_RECREATED
from apm_cli.utils.user_link_policy import strict_user_links

INVALID_RECEIPT_REMEDY = (
    "Preserve local skill edits, then remove the invalid receipt file and retry."
)


_RECEIPT_SLOT = "<receipt-file>"


class RecreatedRootError(ValueError):
    """A receipt of this root path, scope and installation whose root inode changed."""

    file_mismatch: tuple[Path, str] | None = None

    def __init__(self, message: str, remedy: str) -> None:
        super().__init__(message)
        self.remedy = remedy


def rebinds(session: Any, data: Mapping[str, Any]) -> bool:
    """Whether receipt *data* still binds after its root identity changed.

    The caller has matched version, path, scope and installation identity. A
    device-only change rebinds (#3421, where the platform reports one); an inode
    change rebinds, on every OS, only when every recorded file proves the root
    is APM's (#5611, #6332). Bound and device-only receipts hash nothing; the
    pass costs one ``lstat`` per record and at most one read each.
    """
    if session._root_device_changed_only(data):
        return True
    return memoized_proof(session, data, "files", lambda: _recorded_files_hold(session, data))


def inode_changed(session: Any, data: Mapping[str, Any]) -> bool:
    """Whether the already-matched receipt *data* records another integer root inode."""
    identity = data["root_identity"]
    return (
        isinstance(identity, list)
        and len(identity) == 2
        and all(type(value) is int for value in identity)
        and identity[1] != session._root_stat().st_ino
    )


def memoized_proof(
    session: Any, data: Mapping[str, Any], kind: str, prove: Callable[[], bool | tuple[Path, str]]
) -> bool:
    """*prove* (a *kind* of proof) once per command for the same receipt bytes and root inode.

    The single recreated-root gate for every receipt kind: it runs only on an
    inode change, on every OS (Windows included, #6332), whatever the platform
    reports about device numbers or birth times.

    Several sessions of one command bind the same receipt; outside a command
    there is no memo and the proof runs each time. Any error proves nothing.
    """
    import hashlib
    import json

    from apm_cli.core.invocation_memo import invocation_memo

    if not inode_changed(session, data):
        return False
    memo = invocation_memo("recreated-root-proofs")
    digest = hashlib.sha256(json.dumps(data, sort_keys=True).encode("utf-8")).hexdigest()
    key = (kind, session.root.as_posix(), session.scope.value, digest, session._root_stat().st_ino)
    if memo is not None and key in memo:
        result = memo[key]
    else:
        try:
            result = prove()
        except (OSError, ValueError, KeyError, TypeError, UnicodeError):
            result = False
        if memo is not None:
            memo[key] = result
    # Keep the first mismatch for diagnostics on cache hits too. Only a
    # positive proof can authorize rebinding, never the diagnostic itself.
    if isinstance(result, tuple):
        session._file_mismatch = result
    return result is True


def proof_file_ok(root: Path, path: Path) -> bool:
    """Whether *path* is a regular, singly linked file under *root* with no linked component."""
    from apm_cli.utils.path_security import ensure_path_within, has_symlink_component

    if not path.is_absolute():
        return False
    ensure_path_within(path, root)
    if has_symlink_component(root, path):
        return False
    metadata = os.lstat(path)
    return stat.S_ISREG(metadata.st_mode) and metadata.st_nlink == 1


def root_remainder(path: Path, *roots: Path) -> Path | None:
    """*path* below the first of *roots* it lexically starts with, or ``None`` (#5611).

    Root-anchored: only the root was resolved (once, by the session). The
    remainder is read as written and never resolved, so a link inside the
    managed tree stays visible to the link check.
    """
    if not path.is_absolute():
        return None
    for root in roots:
        try:
            return path.relative_to(root)
        except ValueError:
            continue
    return None


def config_spelling(root: Path, lexical_root: Path, path: str | None) -> str | None:
    """The one spelling MCP write evidence records for a config *path* (#5611).

    A path under either spelling of the root (its lexical form, or *root*
    resolved) is written under the lexical root, for every runtime alike; any
    other path is kept exactly as given.
    """
    if not path:
        return None
    lexical = Path(os.path.abspath(lexical_root))
    rest = root_remainder(Path(path), lexical, root)
    return path if rest is None else (lexical / rest).as_posix()


@strict_user_links
def anchored_proof_file_ok(root: Path, lexical_root: Path, path: Path) -> bool:
    """:func:`proof_file_ok` for a path recorded under either spelling of *root* (#5611).

    The link check runs on *root* (resolved) joined with the lexical
    remainder: a link below the root is refused whichever spelling recorded it.
    """
    from apm_cli.utils.path_security import has_symlink_component

    rest = root_remainder(path, Path(os.path.abspath(lexical_root)), root)
    if rest is None:
        return False
    anchored = root / rest
    # strict_user_links: a proof follows no link, not even one a -g command writes
    # through, so a root configured through the resolved HOME launders none.
    if has_symlink_component(root, anchored):
        return False
    metadata = os.lstat(anchored)
    return stat.S_ISREG(metadata.st_mode) and metadata.st_nlink == 1


def _recorded_files_hold(session: Any, data: Mapping[str, Any]) -> bool | tuple[Path, str]:
    """Return True for a full proof, the first content mismatch, or False for invalid evidence."""
    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
    from apm_cli.core.deployment_state import LocatorKind
    from apm_cli.core.receipt_history import is_canonical_bundle_hash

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
            or not proof_file_ok(root, Path(physical))
        ):
            return False
        checked.append((Path(physical), record.content_hash))
    for path, expected in checked:
        if recorded_bytes_hash(path) != expected:
            return path, expected
    return True


_CHUNK = 1024 * 1024


class _ProfileConfig:
    """A parsed config of another profile, shaped as its adapter reads it (#5633)."""

    def __init__(self, data: Any, key: str) -> None:
        self.data, self.mcp_servers_key = data, key

    def get_current_config(self) -> Any:
        return self.data


def profile_mcp_entries(client: Any, config: Path) -> dict[str, Any] | None:
    """The native MCP entries of another profile's *config* (#5633); None when unreadable.

    Read like a recorded file: one non-following, non-blocking open of a singly
    linked regular file, then parsed and extracted by the harness's own adapter
    (#5649): its ``config_from_text`` for a non-JSON format or layout, else the
    user-config JSON owner its own read uses (BOM-aware, object required).
    Any read, parse or shape failure (a server table that is not an object,
    by the detector's ``server_table`` rule) fails the proof closed.
    """
    from apm_cli.core.conflict_detector import MCPConflictDetector
    from apm_cli.integration.user_config_reader import parse_user_json

    key = getattr(client, "mcp_servers_key", None) if client is not None else None
    if not key:
        return None
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        with os.fdopen(os.open(config, flags), "rb") as handle:
            metadata = os.fstat(handle.fileno())
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
                return None
            text = handle.read().decode("utf-8")
    except (OSError, ValueError):
        return None
    parse = getattr(client, "config_from_text", None)
    try:
        data = parse(text, config) if parse else parse_user_json(text, config, require_object=True)
        if not isinstance(data, dict):
            return None
        # The detector's one "object server table" rule, shared with the cleanup proof.
        return MCPConflictDetector(_ProfileConfig(data, key)).server_table()
    except Exception as exc:  # any adapter parse failure is an unproven profile (#5649)
        # Type and position only: a config's content may hold a secret.
        position = getattr(exc, "position", "")
        logging.getLogger(__name__).debug(
            "Unproven MCP profile %s: %s %s", config, type(exc).__name__, position
        )
        return None


def recorded_bytes_hash(path: Path) -> str:
    """The content hash of the regular file at *path*, read without following a link.

    Equal to :func:`apm_cli.utils.content_hash.compute_file_hash`, computed in
    1 MiB chunks: text (valid UTF-8 without NUL) hashes with CRLF as LF,
    anything else hashes raw.
    """
    import codecs
    import hashlib

    # Non-blocking: a FIFO swapped in after the lstat check is refused, never waited on.
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    descriptor = os.open(path, flags)
    with os.fdopen(descriptor, "rb") as handle:
        metadata = os.fstat(handle.fileno())
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
            raise ValueError("not a singly linked regular file")
        raw, text = hashlib.sha256(), hashlib.sha256()
        decoder = codecs.getincrementaldecoder("utf-8")()
        is_text, carry = True, b""
        while chunk := handle.read(_CHUNK):
            raw.update(chunk)
            if not is_text:
                continue
            if b"\x00" in chunk:
                is_text = False
                continue
            try:
                decoder.decode(chunk)
            except UnicodeDecodeError:
                is_text = False
                continue
            pending = carry + chunk
            carry = b"\r" if pending.endswith(b"\r") else b""
            text.update((pending[:-1] if carry else pending).replace(b"\r\n", b"\n"))
        if is_text:
            try:
                decoder.decode(b"", final=True)
            except UnicodeDecodeError:
                is_text = False
        if is_text:
            text.update(carry)
        return f"sha256:{(text if is_text else raw).hexdigest()}"


def unbound_receipt_error(
    session: Any, data: Mapping[str, Any], receipt: Path | None = None
) -> ValueError:
    """The error for receipt *data* (at *receipt*, default the session's) that did not bind."""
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
    # The path is spliced in after rendering: a path may hold "{" or "}".
    remedy = RECEIPT_ROOT_RECREATED.bind(receipt=_RECEIPT_SLOT)
    if scope == "user":
        remedy = remedy.with_command(f"{remedy.command} -g")
    error = RecreatedRootError(
        f"the {where} {root} appears to have been recreated (for example a container "
        "started from a rebuilt image): its inode or creation time changed while its "
        "path, scope and installation identity still match, and not every file it "
        "records still holds the bytes APM wrote there, so this receipt no longer binds",
        remedy.sentence().replace(_RECEIPT_SLOT, str(receipt or session.state_path)),
    )
    if receipt is None:
        error.file_mismatch = session._file_mismatch
    return error


def _birth_changed(session: Any, data: Mapping[str, Any]) -> bool:
    """A reused inode with another creation time (macOS): the root was recreated."""
    current = session._root_birth_time()
    return current is not None and data.get("root_birth_time") not in (None, current)


def receipt_remedy(error: BaseException) -> str:
    """The remedy sentence for an invalid receipt *error*."""
    if isinstance(error, RecreatedRootError):
        return error.remedy
    return INVALID_RECEIPT_REMEDY


# Naming a linked evidence path (#7284): only a refused write walks the components.
def _link_target(link: Path) -> str:
    """*link*'s target as the user wrote it: Windows reports it in the ``\\\\?\\``
    extended form, which no user typed (#7284)."""
    target = os.readlink(link)
    if target.startswith("\\\\?\\UNC\\"):
        return "\\\\" + target[len("\\\\?\\UNC\\") :]
    return target.removeprefix("\\\\?\\")


def linked_evidence_refusal(base: Path, path: Path) -> str | None:
    """The refusal naming the link below *base* on evidence *path*, or ``None`` (#7284)."""
    from apm_cli.utils.diagnostics import printable_ascii_text
    from apm_cli.utils.path_security import first_symlink_component

    try:
        link = first_symlink_component(base, path)
        shown = f"{link.relative_to(base).as_posix()} -> {_link_target(link)}" if link else None
    except (OSError, ValueError):
        return None  # containment and the link check below refuse it
    if shown is None:
        return None
    kind = "file" if link == path else "directory"
    return (
        f"Refusing symlinked materialization evidence at {path}: {printable_ascii_text(shown)} "
        f"is a link. Replace it with a regular {kind}, then retry."
    )


def evidence_link_refusal(base: Path, path: Path) -> str:
    """The refusal for evidence *path* with a linked component below *base*."""
    return linked_evidence_refusal(base, path) or (
        f"Refusing symlinked materialization evidence at {path}. "
        "Restore a regular local state path before installing."
    )
