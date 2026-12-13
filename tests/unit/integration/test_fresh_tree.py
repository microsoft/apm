"""A new skill directory is built in one pass from verified bytes (#5838 L1 car 2)."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from apm_cli.core.invocation_memo import invocation_scope
from apm_cli.install.deploy_snapshot import DeployJournal
from apm_cli.install.deploy_state import path_state
from apm_cli.integration import write_seam
from apm_cli.integration.fresh_tree import build_fresh_directory, served_members
from apm_cli.utils import sealed_files
from apm_cli.utils.content_hash import exact_hash_of_bytes

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-LAW-transaction.failed_command_preserves_state"),
    pytest.mark.skipif(os.name == "nt", reason="Windows keeps the per-file path"),
]

_FILES = {"SKILL.md": b"---\nname: s0\n---\nbody\n", "references/ref0.md": b"# ref \xe2\x80\x94\n"}


def _sealed_skill(tmp_path: Path) -> Path:
    image = tmp_path / "image"
    skill = image / "skills" / "s0"
    for rel, data in _FILES.items():
        (skill / rel).parent.mkdir(parents=True, exist_ok=True)
        (skill / rel).write_bytes(data)
    (skill / "SKILL.md").chmod(0o640)
    served = {f"skills/s0/{rel}": data for rel, data in _FILES.items()}
    digests = {rel: exact_hash_of_bytes(data)[7:] for rel, data in served.items()}
    sealed_files.seal_image(image, served, digests)
    return skill


def _listing(skill: Path):
    for directory, _dirs, files in os.walk(skill):
        yield directory, sorted(files)


def _journal(tmp_path: Path, root: Path) -> tuple[DeployJournal, object]:
    journal = DeployJournal(tmp_path / "snapshots", root=root)

    def record(path, contents, expected=None, size=None):
        journal.record(path, contents=contents, expected=expected, size=size)

    write_seam.listen(record, journal.after_write)
    return journal, record


def _members(skill: Path, destination: Path):
    return served_members(_listing(skill), skill, lambda p: p.name, destination, None)


def test_a_new_directory_is_built_and_sealed_as_reading_it_back_would(tmp_path: Path) -> None:
    root = tmp_path / "home" / "skills"
    root.mkdir(parents=True)
    destination = root / "s0"
    with invocation_scope():
        skill = _sealed_skill(tmp_path)
        journal, record = _journal(tmp_path, root.parent)
        try:
            written = build_fresh_directory(destination, _members(skill, destination))
        finally:
            write_seam.stop_listening(record)

    assert journal.store is not None
    lines = (journal.store / "journal.jsonl").read_text(encoding="utf-8").splitlines()
    sealed = [json.loads(line)["state"] for line in lines if "sealed" in json.loads(line)]
    assert sealed == [path_state(destination)]
    assert sorted(p.relative_to(destination).as_posix() for p in written) == sorted(_FILES)
    assert stat.S_IMODE((destination / "SKILL.md").stat().st_mode) == 0o640
    assert sorted(os.listdir(root)) == ["s0"]


def test_an_unserved_member_keeps_the_per_file_path(tmp_path: Path) -> None:
    destination = tmp_path / "out" / "s0"
    with invocation_scope():
        skill = _sealed_skill(tmp_path)
        (skill / "extra.md").write_bytes(b"not sealed\n")
        members = _members(skill, destination)

    assert members is None


def test_a_crash_at_a_file_leaves_no_final_name_and_no_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "skills"
    root.mkdir()
    destination = root / "s0"
    real_open = os.open
    calls = {"n": 0}

    def killed_at_second_file(path, flags, *args, **kwargs):
        if flags & os.O_EXCL:
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError("simulated kill at file 2")
        return real_open(path, flags, *args, **kwargs)

    with invocation_scope():
        skill = _sealed_skill(tmp_path)
        members = _members(skill, destination)
        monkeypatch.setattr(os, "open", killed_at_second_file)
        with pytest.raises(OSError, match="file 2"):
            build_fresh_directory(destination, members)

    assert os.listdir(root) == []


def test_a_writer_racing_into_the_destination_is_refused_and_never_followed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "skills"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    destination = root / "s0"
    real_mkdir = os.mkdir

    def plant_after_temp(path, *args, **kwargs):
        real_mkdir(path, *args, **kwargs)
        if Path(path).parent == root and not os.path.lexists(destination):
            destination.symlink_to(outside, target_is_directory=True)

    with invocation_scope():
        skill = _sealed_skill(tmp_path)
        members = _members(skill, destination)
        monkeypatch.setattr(os, "mkdir", plant_after_temp)
        with pytest.raises(FileExistsError):
            build_fresh_directory(destination, members)

    assert os.listdir(outside) == []
    assert sorted(os.listdir(root)) == ["s0"] and destination.is_symlink()


def test_an_occupied_or_linked_parent_destination_is_not_built(tmp_path: Path) -> None:
    root = tmp_path / "skills"
    root.mkdir()
    occupied = root / "s0"
    occupied.mkdir()
    linked_parent = tmp_path / "linked"
    linked_parent.symlink_to(root, target_is_directory=True)
    with invocation_scope():
        skill = _sealed_skill(tmp_path)
        members = _members(skill, occupied)
        results = (
            build_fresh_directory(occupied, members),
            build_fresh_directory(linked_parent / "s1", members),
        )

    assert results == (None, None)
    assert os.listdir(occupied) == [] and sorted(os.listdir(root)) == ["s0"]
