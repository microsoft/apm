"""A local bundle's retiring note makes its uninstall record update resumable (#4987)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from apm_cli.install.local_bundle_pending import (
    drop_bundle_exec_type,
    drop_bundle_record,
    mark_bundle_retiring,
    record_bundle_executables,
    retiring_bundle_slugs,
)

pytestmark = [pytest.mark.component, pytest.mark.promise("P-INV-I7")]

_RECORD = Path("apm_modules") / ".local-bundle-pending.json"


def _bundles(root: Path) -> dict:
    path = root / _RECORD
    return json.loads(path.read_text(encoding="utf-8"))["bundles"] if path.is_file() else {}


def test_a_note_marks_only_a_recorded_type_and_the_drop_clears_it(tmp_path: Path) -> None:
    record_bundle_executables(tmp_path, "pkg", "pkg#1@sha256:aa", ["hooks", "mcp"])
    record_bundle_executables(tmp_path, "parked", "parked#1@sha256:bb", ["hooks"])

    mark_bundle_retiring(tmp_path, "pkg", "hooks")
    mark_bundle_retiring(tmp_path, "pkg", "lsp")

    assert retiring_bundle_slugs(tmp_path, "hooks") == {"pkg"}
    assert _bundles(tmp_path)["pkg"]["retiring"] == ["hooks"]

    drop_bundle_exec_type(tmp_path, "pkg", "hooks")

    assert _bundles(tmp_path) == {
        "parked": {"approval_key": "parked#1@sha256:bb", "exec_types": ["hooks"]},
        "pkg": {"approval_key": "pkg#1@sha256:aa", "exec_types": ["mcp"]},
    }
    assert retiring_bundle_slugs(tmp_path, "hooks") == set()
    assert '"retiring"' not in (tmp_path / _RECORD).read_text(encoding="utf-8")


def test_a_native_uninstall_keeps_only_a_type_a_loose_server_still_holds(
    tmp_path: Path,
) -> None:
    """Every parked type goes; a served MCP type stays its server's RA-025 baseline (#6826)."""
    record_bundle_executables(tmp_path, "alias", "pkg#1@sha256:aa", ["hooks", "lsp", "mcp"])
    record_bundle_executables(tmp_path, "gone", "gone#1@sha256:bb", ["hooks", "mcp"])
    mark_bundle_retiring(tmp_path, "alias", "hooks")
    record = tmp_path / _RECORD
    data = json.loads(record.read_text(encoding="utf-8"))
    data["bundles"]["keyless"] = {"exec_types": ["mcp"]}
    record.write_text(json.dumps(data), encoding="utf-8")
    held = {("pkg", "mcp"), ("other", "lsp"), ("", "mcp")}

    def served(owner: str, exec_type: str) -> bool:
        return (owner, exec_type) in held

    drop_bundle_record(tmp_path, "alias", served)
    drop_bundle_record(tmp_path, "gone", served)
    drop_bundle_record(tmp_path, "keyless", served)

    assert json.loads((tmp_path / _RECORD).read_text(encoding="utf-8"))["bundles"] == {
        "alias": {"approval_key": "pkg#1@sha256:aa", "exec_types": ["mcp"]},
    }


def test_a_reinstall_replaces_the_note(tmp_path: Path) -> None:
    record_bundle_executables(tmp_path, "pkg", "pkg#1@sha256:aa", ["hooks"])
    mark_bundle_retiring(tmp_path, "pkg", "hooks")

    record_bundle_executables(tmp_path, "pkg", "pkg#1@sha256:aa", ["hooks"])

    assert retiring_bundle_slugs(tmp_path, "hooks") == set()
    assert '"retiring"' not in (tmp_path / _RECORD).read_text(encoding="utf-8")


def test_a_failed_update_leaves_the_previous_record_intact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A write that fails part-way never truncates the record (#4992 review)."""
    import errno
    import os

    record_bundle_executables(tmp_path, "pkg", "pkg#1@sha256:aa", ["hooks"])
    record_bundle_executables(tmp_path, "other", "other#1@sha256:bb", ["mcp"])
    mark_bundle_retiring(tmp_path, "pkg", "hooks")
    record = tmp_path / _RECORD
    before = record.read_bytes()
    write_text, replace = Path.write_text, os.replace

    def truncating(self, data, *args, **kwargs):
        if self == record:
            write_text(self, "", *args, **kwargs)
            raise OSError(errno.ENOSPC, "injected failed write", str(self))
        return write_text(self, data, *args, **kwargs)

    def refused(src, dst, *args, **kwargs):
        if Path(dst) == record:
            raise OSError(errno.EACCES, "injected locked record", str(dst))
        return replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", truncating)
    monkeypatch.setattr(os, "replace", refused)

    with pytest.raises(OSError, match="injected"):
        drop_bundle_exec_type(tmp_path, "pkg", "hooks")

    assert record.read_bytes() == before
    assert retiring_bundle_slugs(tmp_path, "hooks") == {"pkg"}


@pytest.mark.parametrize("update", ["mark", "drop"])
def test_an_unreadable_record_stops_the_update(tmp_path: Path, update: str) -> None:
    """Unreadable state is reported, never read as empty and skipped (#4992 review)."""
    record = tmp_path / _RECORD
    record.parent.mkdir(parents=True)
    record.write_text("{not json\n", encoding="utf-8")

    with pytest.raises(ValueError, match="cannot be read"):
        if update == "mark":
            mark_bundle_retiring(tmp_path, "pkg", "hooks")
        else:
            drop_bundle_exec_type(tmp_path, "pkg", "hooks")

    assert record.read_text(encoding="utf-8") == "{not json\n"


def test_skipped_bundle_file_lines_read_the_lock_once_per_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#5602 review: naming N differing files reads apm.lock.yaml once per command."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.deps import lockfile as lockfile_module
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.install import local_bundle_paths

    monkeypatch.chdir(tmp_path)
    lock = LockFile()
    lock.local_deployed_files = [f".claude/skills/s{index}/SKILL.md" for index in range(5)]
    lock.local_deployed_file_hashes = {".claude/skills/s0/SKILL.md": "sha256:" + "a" * 64}
    lock.write(tmp_path / "apm.lock.yaml")
    lock_bytes = (tmp_path / "apm.lock.yaml").read_bytes()
    reads = []
    real_read = LockFile.read.__func__
    monkeypatch.setattr(
        lockfile_module.LockFile,
        "read",
        classmethod(lambda cls, path: reads.append(path) or real_read(cls, path)),
    )
    with invocation_scope():
        lines = [
            local_bundle_paths.skipped_bundle_file_message(path, tmp_path, None)
            for path in lock.local_deployed_files
        ]

    assert len(reads) == 1, reads
    assert (tmp_path / "apm.lock.yaml").read_bytes() == lock_bytes  # naming never writes
    # The memo is per command: a later command reads the lock again.
    with invocation_scope():
        local_bundle_paths.skipped_bundle_file_message(lock.local_deployed_files[1], tmp_path, None)
    assert len(reads) == 2, reads
    assert lines[0].startswith("Skipped "), lines
    assert all("APM has no record of the bytes" in line for line in lines[1:]), lines


def test_a_failed_record_rollback_never_masks_the_publication_error(tmp_path: Path) -> None:
    """The publication failure is the error shown; a rollback that also fails is a
    warning naming the record to fix by hand (#6826)."""
    from apm_cli.install.local_bundle_pending import publish_with_record

    class _Refused(RuntimeError):
        pass

    class _Plan:
        name, slug = "pack", "pack"

        @property
        def declared(self) -> bool:  # the real publication reads it first, then fails
            raise _Refused("publication failed")

    class _Record:
        scope_dir, slug = tmp_path, "pack"

        def commit(self) -> None:
            pass

        def rollback(self) -> None:
            raise OSError("record is read-only")

    warnings: list[str] = []

    class _Logger:
        def warning(self, message: str) -> None:
            warnings.append(message)

    with pytest.raises(_Refused, match="publication failed"):
        publish_with_record(_Plan(), object(), _Record(), tmp_path, False, _Logger())

    assert len(warnings) == 1
    assert ".local-bundle-pending.json" in warnings[0]
    assert "restore its 'pack' entry by hand" in warnings[0]
