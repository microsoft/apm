"""Project audit receipts: the one writer and reader of ``.apm-local/audit-receipts.jsonl``.

Owned by the deployment provenance row (core/deployment_ledger.py keeps
``LOCAL_STATE_DIR``). A receipt records a decision a person took for one
install that ``apm audit`` must be able to show later: an ``override`` of an
OCI status outcome (#6989) or a ``mirror-fetch`` that served an OCI artifact
from a mirror. Each receipt is one JSON line, appended and fsync'd before the
caller activates anything; a required receipt that cannot be written raises,
so the caller fails closed.

Receipts are evidence, not deployment state: they are never journaled, so a
rolled-back install keeps the receipt of what it was allowed to try, and a dry
run (nothing activates) writes none.
"""

from __future__ import annotations

import errno
import json
import os
import stat
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

AUDIT_RECEIPTS_FILE = "audit-receipts.jsonl"
RECEIPT_KINDS = frozenset({"override", "mirror-fetch"})
_MAX_READ_BYTES = 4 * 1024 * 1024
_lock = threading.Lock()


def audit_receipts_path(project_root: Path) -> Path:
    from apm_cli.core.deployment_ledger import LOCAL_STATE_DIR

    return Path(project_root) / LOCAL_STATE_DIR / AUDIT_RECEIPTS_FILE


def _fsync_dir(folder: Path) -> None:
    if os.name == "nt":
        return
    fd = os.open(folder, os.O_RDONLY)  # sealed-source-exempt: directory fsync, no read
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _state_dir(project_root: Path, path: Path) -> None:
    """Create ``.apm-local`` (ignored by Git) without following a link anywhere below the root."""
    from apm_cli.utils.path_security import has_symlink_component

    folder = path.parent
    if has_symlink_component(Path(project_root), path):
        raise OSError(errno.ELOOP, "an audit receipt is never written through a link", str(path))
    if not folder.is_dir():
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        _fsync_dir(folder.parent)
    ignore = folder / ".gitignore"
    if not ignore.exists():
        try:
            fd = os.open(ignore, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            return
        try:
            os.write(fd, b"*\n")
        finally:
            os.close(fd)


def self_reported_actor(project_root: Path) -> tuple[str, str]:
    """``(who, source)`` for a receipt: git ``user.name``, else the OS login, else ``unknown``.

    Self-reported, never verified: the receipt says so (``identity: self-reported``).
    """
    import contextlib
    import getpass
    import subprocess

    from apm_cli.utils.git_env import get_git_executable, git_subprocess_env

    with contextlib.suppress(OSError, subprocess.SubprocessError, ValueError):
        result = subprocess.run(
            [get_git_executable(), "config", "user.name"],
            cwd=project_root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=5,
            env=git_subprocess_env(),
            check=False,
        )
        name = " ".join(result.stdout.split()) if result.returncode == 0 else ""
        if name:
            return name[:128], "git-user"
    with contextlib.suppress(Exception):  # getpass raises OSError, KeyError or ImportError
        login = getpass.getuser()
        if login:
            return login[:128], "os-user"
    return "unknown", "unknown"


def record_audit_receipt(project_root: Path, record: Mapping[str, Any]) -> Path:
    """Append *record* to the project's audit receipts and fsync it; raise ``OSError`` on failure."""
    from apm_cli.integration.write_seam import is_previewing

    if record.get("kind") not in RECEIPT_KINDS:
        raise ValueError(f"unknown audit receipt kind {record.get('kind')!r}")
    path = audit_receipts_path(project_root)
    if is_previewing():
        return path
    line = (json.dumps(dict(record), sort_keys=True, ensure_ascii=True) + "\n").encode("ascii")
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
    with _lock:
        _state_dir(project_root, path)
        created = not path.exists()
        receipt_fd = os.open(path, flags, 0o600)  # sealed-source-exempt: appends the receipt
        try:
            opened = os.fstat(receipt_fd)
            if not stat.S_ISREG(opened.st_mode) or opened.st_nlink > 1:
                raise OSError(errno.EINVAL, "audit receipts must be one regular file", str(path))
            view = memoryview(line)
            while view:
                view = view[os.write(receipt_fd, view) :]
            os.fsync(receipt_fd)
        finally:
            os.close(receipt_fd)
        if created:
            _fsync_dir(path.parent)
    return path


def read_audit_receipts(project_root: Path) -> tuple[list[dict[str, Any]], int]:
    """``(receipts, unreadable_lines)`` from the project's audit receipts; ``([], 0)`` if none."""
    path = audit_receipts_path(project_root)
    if path.is_symlink() or not path.is_file():
        return [], 0
    with open(path, "rb") as fh:  # sealed-source-exempt: APM's own audit receipts
        raw = fh.read(_MAX_READ_BYTES + 1)
    receipts: list[dict[str, Any]] = []
    skipped = int(len(raw) > _MAX_READ_BYTES)
    for line in raw[:_MAX_READ_BYTES].splitlines():
        try:
            item = json.loads(line.decode("ascii"))
        except (UnicodeDecodeError, ValueError):
            skipped += 1
            continue
        if isinstance(item, dict) and item.get("kind") in RECEIPT_KINDS:
            receipts.append(item)
        else:
            skipped += 1
    return receipts, skipped


def _describe(receipt: Mapping[str, Any]) -> str:
    def text(key: str) -> str:
        return " ".join(str(receipt.get(key) or "?").split())

    digest, when = text("digest"), text("when")
    if receipt.get("kind") == "override":
        return (
            f"override {text('code')} {digest} by {text('who')} at {when}: {text('why')} "
            f"({text('ref')})"
        )
    return f"mirror-fetch {digest} from {text('served_by')} for {text('origin')} at {when}"


def render_audit_receipts(project_root: Path, logger: Any) -> None:
    """``apm audit``: list the project's audit receipts (overrides, mirror fetches)."""
    from apm_cli.utils.console import ascii_safe

    receipts, skipped = read_audit_receipts(project_root)
    if receipts:
        logger.info(f"{len(receipts)} audit receipt(s) in .apm-local/{AUDIT_RECEIPTS_FILE}:")
        for receipt in receipts:
            logger.info("  " + ascii_safe(_describe(receipt)), symbol="info")
    if skipped:
        logger.warning(f"{skipped} unreadable line(s) in .apm-local/{AUDIT_RECEIPTS_FILE}")
