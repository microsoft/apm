"""The project-local marker of an unsettled install journal (#6383).

A reader stats it before it reads APM home. The install creates it before its
first journal reaches APM home and removes it only once none of the workspace's
journals is left.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.install.deploy_snapshot import DeployJournal
from apm_cli.install.manifest_journal import ManifestJournal, manifest_record_path
from apm_cli.install.unfinished_marker import MARKER

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-LAW-transaction.failed_command_preserves_state"),
]

_PRIOR = b"name: proj\nversion: 1.0.0\n"


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    root = tmp_path / "project"
    root.mkdir()
    (root / "apm.yml").write_bytes(_PRIOR)
    return root


def _marker(workspace: Path) -> Path:
    return workspace / "apm_modules" / MARKER


def _deploy(workspace: Path, home: Path) -> DeployJournal:
    journal = DeployJournal(home / "install-snapshots", root=workspace)
    target = workspace / ".github" / "prompts" / "p.prompt.md"
    journal.record(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"new\n")
    journal.after_write(target)
    assert journal.store is not None
    return journal


def test_the_marker_reaches_disk_before_the_install_record(workspace: Path, tmp_path: Path):
    """A crash between the two writes leaves a marker and no record, never the reverse."""
    snapshots = tmp_path / "home" / "install-snapshots"
    snapshots.parent.mkdir(parents=True)
    snapshots.write_bytes(b"")  # the record cannot be written: the crash window

    with pytest.raises(OSError):
        ManifestJournal(workspace / "apm.yml", workspace, _PRIOR, ["./x"])

    assert _marker(workspace).is_file()
    assert not manifest_record_path(workspace).exists()


def test_the_marker_reaches_disk_before_the_deploy_store(workspace: Path, tmp_path: Path):
    home = tmp_path / "home"
    journal = _deploy(workspace, home)

    assert _marker(workspace).is_file()
    assert journal.store is not None and journal.store.is_dir()


def test_a_settled_install_leaves_no_marker(workspace: Path, tmp_path: Path):
    record = ManifestJournal(workspace / "apm.yml", workspace, _PRIOR, ["./x"])
    deploy = _deploy(workspace, tmp_path / "home")

    deploy.discard()
    record.discard()

    assert not _marker(workspace).exists()
    assert not manifest_record_path(workspace).exists()


@pytest.mark.parametrize("first", ["record", "deploy"])
def test_the_first_journal_to_settle_leaves_the_marker_for_the_other(
    workspace: Path, tmp_path: Path, first: str
):
    record = ManifestJournal(workspace / "apm.yml", workspace, _PRIOR, ["./x"])
    deploy = _deploy(workspace, tmp_path / "home")
    settle = [record.discard, deploy.discard]
    if first == "deploy":
        settle.reverse()

    settle[0]()
    kept = _marker(workspace).is_file()
    settle[1]()

    assert kept, f"the {first} journal settled first and removed the marker"
    assert not _marker(workspace).exists()


def test_the_next_install_clears_a_marker_a_crash_left(workspace: Path):
    """Killed after its journals settled and before the marker went: the next install,
    once its own journal settles, leaves none."""
    _marker(workspace).parent.mkdir(parents=True)
    _marker(workspace).write_bytes(b"")

    ManifestJournal(workspace / "apm.yml", workspace, _PRIOR, ["./x"]).discard()

    assert not _marker(workspace).exists()


@pytest.mark.parametrize("existed", [False, True], ids=["created-by-the-marker", "pre-existing"])
def test_a_settled_install_leaves_apm_modules_as_it_found_it(workspace: Path, existed: bool):
    """A project with no apm_modules (zero dependencies) keeps none; an existing empty
    folder is kept."""
    if existed:
        (workspace / "apm_modules").mkdir()

    ManifestJournal(workspace / "apm.yml", workspace, _PRIOR, ["./x"]).discard()

    assert (workspace / "apm_modules").is_dir() is existed
    assert not _marker(workspace).exists()


def test_apm_modules_the_install_filled_is_kept(workspace: Path):
    record = ManifestJournal(workspace / "apm.yml", workspace, _PRIOR, ["./x"])
    (workspace / "apm_modules" / "pkg").mkdir()

    record.discard()

    assert (workspace / "apm_modules" / "pkg").is_dir()
    assert not _marker(workspace).exists()
