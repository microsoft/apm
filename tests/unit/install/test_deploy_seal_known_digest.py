"""The deploy journal seals a write from memory with the digest of the bytes written (#5838 L1)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from apm_cli.core.invocation_memo import invocation_scope
from apm_cli.install.deploy_snapshot import DeployJournal
from apm_cli.install.deploy_state import entry_state, path_state
from apm_cli.integration import write_seam
from apm_cli.utils import sealed_files
from apm_cli.utils.content_hash import exact_hash_of_bytes

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-LAW-transaction.failed_command_preserves_state"),
]


def _seals(journal: DeployJournal) -> list[dict]:
    assert journal.store is not None
    lines = (journal.store / "journal.jsonl").read_text(encoding="utf-8").splitlines()
    return [entry for entry in map(json.loads, lines) if "sealed" in entry]


def _listen(journal: DeployJournal):
    def record(
        path: Path, contents: bool, expected: str | None = None, size: int | None = None
    ) -> None:
        journal.record(path, contents=contents, expected=expected, size=size)

    write_seam.listen(record, journal.after_write)
    return record


def test_a_sealed_member_copy_seals_the_state_reading_it_back_would(
    tmp_path: Path,
) -> None:
    image = tmp_path / "image"
    member = image / "skills" / "s0" / "SKILL.md"
    member.parent.mkdir(parents=True)
    data = b"---\nname: s0\n---\nbody \xe2\x80\x94\r\n"
    member.write_bytes(data)
    project = tmp_path / "project"
    project.mkdir()
    journal = DeployJournal(tmp_path / "snapshots", root=project)
    skill = project / "skills" / "s0"
    with invocation_scope():
        sealed_files.seal_image(
            image, {}, {"skills/s0/SKILL.md": exact_hash_of_bytes(data)[len("sha256:") :]}
        )
        record = _listen(journal)
        try:
            write_seam.mkdir(skill, parents=True)
            write_seam.copy2(member, skill / "SKILL.md")
        finally:
            write_seam.stop_listening(record)

    file_seals = [entry["state"] for entry in _seals(journal) if entry["sub"]]
    assert file_seals == [entry_state(skill / "SKILL.md")]


def test_a_seal_takes_the_written_digest_for_a_regular_file_only(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    journal = DeployJournal(tmp_path / "snapshots", root=project)
    target = project / "a.md"
    folder = project / "d"
    journal.record(target, contents=True, expected=None)
    journal.record(folder, contents=False, expected=None)
    target.write_bytes(b"on disk\n")
    folder.mkdir()
    claimed = "sha256:" + "0" * 64

    journal.after_write(target, claimed)
    journal.after_write(folder, claimed)

    file_state, dir_state = (entry["state"] for entry in _seals(journal))
    assert file_state == {"file": claimed, "mode": path_state(target)["mode"]}
    assert dir_state == path_state(folder)
    assert os.path.isdir(folder)


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_a_file_written_from_memory_is_staged_without_reading_it_back(tmp_path: Path) -> None:
    from apm_cli.install.phases.lockfile_deploy_records import stage_deployed_path
    from apm_cli.utils.content_hash import compute_file_hash

    target = tmp_path / "SKILL.md"
    with invocation_scope():
        write_seam.write_text_lf(target, "line\r\n\u2014 dash\n")
        expected = compute_file_hash(target)
        target.chmod(0)  # unreadable: a read-back would fail
        try:
            staged = stage_deployed_path(target)
        finally:
            target.chmod(0o644)
        write_seam.copyfile(tmp_path / "SKILL.md", tmp_path / "copy.md")
        write_seam.copyfile(tmp_path / "copy.md", target)  # a write without bytes in hand
        forgotten = write_seam.written_digests(target)

    assert f"sha256:{staged}" == expected
    assert forgotten is None


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_the_deploy_store_commits_a_memory_write_without_reading_it_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apm_cli.cache.deploy_store import DeployStore, commit_staged
    from apm_cli.install.phases.lockfile_deploy_records import stage_deployed_path

    monkeypatch.setenv("APM_CACHE_DIR", str(tmp_path / "cache"))
    target = tmp_path / "ref.md"
    with invocation_scope():
        write_seam.write_text_lf(target, "# Ref\n\u2014 body\n")
        digest = stage_deployed_path(target)
        target.chmod(0)  # unreadable: a read-back would store nothing
        try:
            stored = commit_staged()
        finally:
            target.chmod(0o644)

    store = DeployStore.open_default()
    assert stored == 1
    assert store is not None and store.get(digest) == target.read_bytes()
