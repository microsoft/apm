"""In-process layer of the #6467 + #6649 pair durability matrix (#6383).

The binary layers and the full coverage rule live in
``tests/integration/test_pair_reader_durability_matrix.py``. This layer is the
full product of interrupt point {before-stage, after-stage, after-rename,
edit-after-rename, after-lock-commit} x encoding {LF, CRLF, BOM} x apm.yml
shape {plain, edited, symlinked, relinked} x recovery {replay, rollback,
update} x process {fresh, reused} (360 cells). A "reused" cell runs a second
invocation on the same module globals of ``manifest_journal`` and
``lockfile_write_authority``: an unrelated lockfile commit, then an install of
the same ``apm.yml`` whose lockfile write fails. A "fresh" cell resets those
globals first, as a new process starts with them.

Invariants: the user's bytes survive exactly; ``apm.yml`` is the old or the new
declaration, never a mix; no staged overlay outlives its install. Red cells are
strict xfails naming their class; the pair's owner removes each mark in the
commit that fixes it.
"""

from __future__ import annotations

import contextlib
import os
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from apm_cli.install import manifest_journal as mj
from apm_cli.install.errors import InstallFailureAlreadyRendered
from apm_cli.utils.yaml_io import sealed_bytes

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-LAW-transaction.failed_command_preserves_state"),
]

_BOM = b"\xef\xbb\xbf"
_BASE = b"name: proj\nversion: 1.0.0\n"
_ADDED = b"dependencies:\n  apm: [./x]\n"
_USER_LINE = b"# the user's own line\n"


def _encode(data: bytes, encoding: str) -> bytes:
    """*data* (LF, ASCII) in *encoding*'s bytes."""
    if encoding == "crlf":
        return data.replace(b"\n", b"\r\n")
    if encoding == "bom":
        return _BOM + data
    return data


# ---------------------------------------------------------------------------
# In-process layer: interrupt point x encoding x shape x recovery x process
# ---------------------------------------------------------------------------

_POINTS = ("before-stage", "after-stage", "after-rename", "edit-after-rename", "after-lock-commit")
_ENCODINGS = ("lf", "crlf", "bom")
_SHAPES = ("plain", "edited", "symlinked", "relinked")
_RECOVERIES = ("replay", "rollback", "update")
_PROCESSES = ("fresh", "reused")

_KEPT_LEAK = (
    "process-global state leak (#6467 _KEPT_FOR_USER): a later invocation of the same "
    "process skips its own apm.yml rollback because an earlier one kept a user edit"
)


def _in_process_cells() -> list:
    cells = []
    for point in _POINTS:
        for encoding in _ENCODINGS:
            for shape in _SHAPES:
                for recovery in _RECOVERIES:
                    for process in _PROCESSES:
                        marks = []
                        if (
                            process == "reused"
                            and point == "after-rename"
                            and shape in ("edited", "relinked")
                        ):
                            marks.append(pytest.mark.xfail(strict=True, reason=_KEPT_LEAK))
                        cells.append(
                            pytest.param(
                                point,
                                encoding,
                                shape,
                                recovery,
                                process,
                                marks=marks,
                                id=f"{point}-{encoding}-{shape}-{recovery}-{process}",
                            )
                        )
    return cells


def _fresh_process(monkeypatch: pytest.MonkeyPatch) -> None:
    """The journal's process globals as a new ``apm`` process starts with them."""
    from apm_cli.deps import lockfile_write_authority as authority

    monkeypatch.setattr(mj, "_KEPT_FOR_USER", set())
    monkeypatch.setattr(mj, "_JOURNALED", set())
    monkeypatch.setattr(mj, "_WRITTEN", set())
    monkeypatch.setattr(mj, "_STAGED", {})
    monkeypatch.setattr(mj, "_ACTIVE", None)
    monkeypatch.setattr(authority, "_companions", [])


def _first_invocation(
    workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
    point: str,
    encoding: str,
    shape: str,
    recovery: str,
) -> tuple[bytes, bytes, bytes, bool]:
    """Run one install of ``./x`` until *point*, the user acting on apm.yml (*shape*), then
    recover. Returns the prior, the new and the user's bytes, and whether it committed."""
    manifest = workspace / "apm.yml"
    prior, new = _encode(_BASE, encoding), _encode(_BASE + _ADDED, encoding)
    users = _encode(_BASE + _USER_LINE, encoding)
    manifest.write_bytes(prior)
    if shape in ("symlinked", "relinked"):
        (workspace / "shared.yml").write_bytes(prior)
        manifest.unlink()
        manifest.symlink_to("shared.yml")
    link = mj.manifest_link_identity(manifest)
    journal = mj.ManifestJournal(manifest, workspace, prior, ["./x"])

    def user_acts() -> None:
        if shape == "edited":
            manifest.write_bytes(users)
        elif shape == "relinked":
            (workspace / "other.yml").write_bytes(users)
            manifest.unlink()
            manifest.symlink_to("other.yml")

    replace = os.replace

    def renamed_then(action):
        def patched(source, destination):
            replace(source, destination)
            if Path(destination).name in ("apm.yml", "shared.yml"):
                action()

        return patched

    def interrupt() -> None:
        raise KeyboardInterrupt

    if point != "before-stage":
        journal.publish(new.decode("utf-8"), exact=True)
    if point in ("before-stage", "after-stage"):
        user_acts()
    elif point == "edit-after-rename":
        monkeypatch.setattr(os, "replace", renamed_then(user_acts))
        mj.publish_staged_manifest(journal)
        monkeypatch.setattr(os, "replace", replace)
    elif point == "after-rename":
        user_acts()
        monkeypatch.setattr(os, "replace", renamed_then(interrupt))
        with pytest.raises((KeyboardInterrupt, InstallFailureAlreadyRendered)):
            mj.publish_staged_manifest(journal)
        monkeypatch.setattr(os, "replace", replace)
    else:  # after-lock-commit: apm.yml, then its lockfile
        mj.publish_staged_manifest(journal)
        (workspace / "apm.lock.yaml").write_bytes(b"lockfile_version: '1'\n")
        user_acts()
    committed = point == "after-lock-commit"
    if committed:
        journal.discard()
    elif recovery == "replay":
        with contextlib.suppress(InstallFailureAlreadyRendered):
            mj.replay_abandoned_manifest(workspace, MagicMock(), manifest)
    else:
        mj.rollback_manifest(manifest, prior, None, True, link=link, journal=journal)
        if recovery == "update":  # the update's own restore of its pre-migration apm.yml
            from apm_cli.marketplace.subdir_migration import restore_manifest

            restore_manifest(
                manifest,
                prior.decode("utf-8"),
                lock_path=workspace / "apm.lock.yaml",
                lock_before=None,
                new_keys=[],
            )
    return prior, new, users, committed


def _resolved_bytes(manifest: Path) -> tuple[str | None, bytes]:
    link = os.readlink(manifest) if manifest.is_symlink() else None
    return link, manifest.read_bytes()


@pytest.mark.parametrize(("point", "encoding", "shape", "recovery", "process"), _in_process_cells())
def test_the_users_apm_yml_survives_every_interruption_in_one_process(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    point: str,
    encoding: str,
    shape: str,
    recovery: str,
    process: str,
) -> None:
    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    _fresh_process(monkeypatch)
    workspace = tmp_path / "project"
    workspace.mkdir()
    manifest = workspace / "apm.yml"

    prior, new, users, committed = _first_invocation(
        workspace, monkeypatch, point, encoding, shape, recovery
    )

    # I1 and I2 after the first invocation and its recovery.
    assert sealed_bytes(manifest) is None, "a staged overlay outlived its install"
    if shape == "edited":
        assert manifest.read_bytes() == users
    elif shape == "relinked":
        assert os.readlink(manifest) == "other.yml"
        assert (workspace / "other.yml").read_bytes() == users
        assert (workspace / "shared.yml").read_bytes() in (prior, new)
    else:
        assert manifest.read_bytes() == (new if committed else prior)
    if shape == "symlinked":
        assert os.readlink(manifest) == "shared.yml"

    if process == "fresh":
        _fresh_process(monkeypatch)
    before_second = _resolved_bytes(manifest)

    # Second invocation, step 1: another workspace commits its lockfile. Nothing the
    # first invocation staged may publish with it.
    from apm_cli.deps.lockfile_write_authority import (
        LockfileWriter,
        lockfile_write_scope,
        stage_lockfile,
    )

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    with lockfile_write_scope(LockfileWriter.INSTALL):
        stage_lockfile(elsewhere / "apm.lock.yaml", "lockfile_version: '1'\n")
    assert (elsewhere / "apm.lock.yaml").is_file()
    assert _resolved_bytes(manifest) == before_second, "an earlier invocation published late"
    assert sealed_bytes(manifest) is None

    # Step 2: an install of the same apm.yml publishes it, then its lockfile write
    # fails; its rollback must put back exactly the bytes it read (I2).
    current = manifest.read_bytes()
    link = mj.manifest_link_identity(manifest)
    second = mj.ManifestJournal(manifest, workspace, current, ["./y"])
    second.publish(current.decode("utf-8") + "# second install\n", exact=True)
    mj.publish_staged_manifest(second)
    mj.rollback_manifest(manifest, current, None, True, link=link, journal=second)
    second.discard()

    assert _resolved_bytes(manifest) == before_second
