"""Pin local skill folders in apm.lock.yaml through the lockfile write authority (#6550).

``apm init --discover --apply`` decides which consented skill folders to pin
(``adopt/lock_pin.py``); this module is where those rows reach the lockfile. It
is not a second writer: the rows go through ``LockFile.write``, which stages
under the command's ``LockfileWriter.INIT`` scope, and the early commit is the
authority's ``flush_lockfile_writes``. Each row uses the existing ``local_path``
field and the skill folder's content hash (init's fingerprint), and carries no
``package_type`` or ``deployed_files``: :func:`is_init_pin` reads exactly that.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.deps.lockfile_write_authority import flush_lockfile_writes
from apm_cli.models.dependency import DependencyReference


def is_pinnable_skill_folder(directory: Path) -> bool:
    """A folder holding SKILL.md and no package manifest: the only kind init pins (#6550).

    A lock row pointing anywhere else was written by an install, in this release
    or an earlier one, never by a pin.
    """
    from apm_cli.core.scope import manifest_file

    return (directory / "SKILL.md").is_file() and not manifest_file(directory).exists()


def is_init_pin(row: object, lock: object) -> bool:
    """A row init pinned in place that no install has recorded yet (#6550).

    The pin carries init's fingerprint of the skill folder (``content_hash``, from
    install's own hasher) and is written only into a format-4 lock; an install stamps
    its package type and deployed files beside its hash, and a bare declared row
    carries none of them. A legacy-stream lock (v0.8.6-v0.31) holds no pin, so its
    hash-only rows replay exactly as before.
    """
    return bool(
        getattr(lock, "framed_content_hashes", False)
        and getattr(row, "local_path", None)
        and getattr(row, "content_hash", None)
        and not getattr(row, "package_type", None)
        and not getattr(row, "deployed_files", None)
    )


def holds_only_pins(lock: object) -> bool:
    """A lock with init pins and nothing an install recorded: no installed row, MCP, LSP,
    local deployment or staging, or deployment record (#6550). Such a lock has had no
    install. Staging counts as installed state (QL): an instructions-only local bundle
    for codex, gemini or opencode records only its staged files."""
    rows = list(getattr(lock, "dependencies", {}).values())
    installed = (
        getattr(lock, name, None)
        for name in (
            "mcp_servers", "mcp_configs", "mcp_target_servers", "lsp_servers", "lsp_configs",
            "lsp_target_servers", "local_deployed_files", "local_staged_files",
            "local_staged_file_hashes",
        )
    )  # fmt: skip
    records = getattr(getattr(lock, "deployment_ledger", None), "records", None)
    return (
        bool(rows)
        and all(is_init_pin(row, lock) for row in rows)
        and not any(installed)
        and not records
    )


class LegacyLockfileRefusal(RuntimeError):
    """apm.lock.yaml records legacy-stream hashes; a pin is written only in format 4."""


def _fingerprint(directory: Path) -> str:
    """The pin-time content hash: install's own hasher, in the format-4 stream."""
    from apm_cli.utils.content_hash import compute_package_digests

    return compute_package_digests(directory, legacy=False).select(framed=True)


class FrozenLockfileRefusal(RuntimeError):
    """CI selects frozen and apm.lock.yaml exists, so a pin would change it."""


def pin_local_skills(
    lock_path: Path,
    references: Iterable[DependencyReference],
    manifest: Any,
    *,
    source: Path | None = None,
) -> bool:
    """Commit one ``local_path`` row per new reference; return whether the lock changed.

    Under a truthy ``CI`` an existing lockfile is frozen (req-lk-018, decided in
    ``install/ci_frozen.py`` as for ``apm install``): a pin that would change it
    raises before anything is staged, so neither apm.lock.yaml nor the apm.yml
    written after it changes. *source* is the lock to start from when it is not
    *lock_path*: a legacy ``apm.lock`` keeps every row it recorded.
    """
    origin = source if source is not None else lock_path
    existing = LockFile.read(origin) if origin.exists() else None
    lock = existing or LockFile()
    new: dict[str, DependencyReference] = {}
    for reference in references:
        key = reference.get_unique_key()
        if key not in new and not lock.has_dependency(key):
            new[key] = reference
    if not new:
        return False
    from apm_cli.install.ci_frozen import ci_freezes_lockfile

    # First: under CI a plain `apm install` is frozen too and keeps a legacy stream, so
    # the format remedy below could never converge there (#6917 review).
    if ci_freezes_lockfile(lock_path.parent):
        raise FrozenLockfileRefusal(
            "CI is set and apm.lock.yaml exists, so discovery leaves it unchanged. "
            "Apply discovery outside CI, then commit apm.yml and apm.lock.yaml."
        )
    if existing is not None and not existing.framed_content_hashes:
        # A legacy stream holds no pin: upgrade it first (apm install promotes it), unless
        # it records no hash at all, which the pin moves to format 4 by itself.
        if any(dep.content_hash for dep in existing.dependencies.values()):
            from apm_cli.core.remediation import LOCKFILE_PIN_FORMAT_UPGRADE

            raise LegacyLockfileRefusal(
                "apm.lock.yaml predates the format a pin needs. "
                f"{LOCKFILE_PIN_FORMAT_UPGRADE.sentence()}"
            )
        lock.set_content_hash_stream(framed=True)
    for reference in new.values():
        row = LockedDependency.from_dependency_ref(
            reference, resolved_commit=None, depth=1, resolved_by=None
        )
        row.content_hash = _fingerprint(lock_path.parent / reference.local_path)
        lock.add_dependency(row)
    # A legacy apm.lock is this write's baseline, as for install: its carried pre-0.37
    # MCP claims keep the stamp that records their meaning.
    legacy = existing is not None and origin != lock_path
    baseline = {"existing_lockfile": LockFile.read(origin)} if legacy else {}
    if not lock.write(lock_path, pending_manifest=manifest, **baseline):
        return False
    flush_lockfile_writes()
    return True
