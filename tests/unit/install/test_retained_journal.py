"""A kept journal store: one decision, one named line, no APM-home read in CI (#6470)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from apm_cli.install import retained_journal
from apm_cli.install.retained_journal import NOTICE, name_retained, retained_stores

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-LAW-outcome.diagnostics_once", "P-LAW-list.ci_isolation"),
]


@pytest.fixture(autouse=True)
def _fresh_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Each test is one command: APM home is its own and nothing was named yet."""
    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    retained_journal._process.clear()
    yield
    retained_journal._process.clear()


def _store(parent: Path, name: str, *, marked: bool) -> Path:
    store = parent / name
    store.mkdir(parents=True)
    if marked:
        (store / "RETAINED").write_text("kept\n", encoding="ascii")
    (store / "copy").write_bytes(b"the only copy\n")
    return store


def _flat(text: str) -> str:
    return " ".join(text.split())


def test_a_renamed_store_and_a_marked_one_are_kept_an_ordinary_journal_is_not(
    tmp_path: Path,
) -> None:
    """Both forms a failed recovery leaves are kept, and left byte for byte as they were."""
    renamed = _store(tmp_path, "retained-aa", marked=True)
    unrenamed = _store(tmp_path, "deploy-bb", marked=True)
    _store(tmp_path, "deploy-cc", marked=False)
    (tmp_path / "deploy-cc.owner").write_bytes(b"")
    (tmp_path / "retained-link").symlink_to(renamed, target_is_directory=True)

    assert retained_stores(tmp_path) == (unrenamed, renamed)
    assert retained_stores(tmp_path / "missing") == ()
    for store in (renamed, unrenamed):
        assert (store / "copy").read_bytes() == b"the only copy\n"
        assert (store / "RETAINED").read_text(encoding="ascii") == "kept\n"


def test_the_line_names_three_stores_and_counts_beyond_them(tmp_path: Path, capsys) -> None:
    """One line on stderr: up to three paths, then the first and a count; the next step."""
    snapshots = tmp_path / "home" / "install-snapshots"
    stores = [_store(snapshots, f"retained-{n}", marked=True) for n in "abcd"]

    name_retained()
    four = _flat(capsys.readouterr().err)

    assert four.count(NOTICE) == 1, four
    assert f"{stores[0]} and 3 more beside it" in four and str(stores[1]) not in four, four
    assert "restore any file you still need from it, then delete the directory" in four, four
    assert "An interrupted" not in four


def test_a_command_without_a_click_context_names_it_once_and_only_once_it_exists(
    tmp_path: Path, capsys
) -> None:
    """A watch recheck has no Click context: one line per process, and an empty scan
    (the store appears while the command waits for its lock) does not use it up."""
    name_retained()
    assert capsys.readouterr().err == ""
    store = _store(tmp_path / "home" / "install-snapshots", "retained-aa", marked=True)

    for _ in range(3):
        name_retained()

    err = _flat(capsys.readouterr().err)
    assert err.count(NOTICE) == 1 and str(store) in err, err


def test_a_run_that_sets_a_torn_journal_aside_prints_only_its_kept_note(
    tmp_path: Path, capsys
) -> None:
    """#6649's kept-note is that command's one line, and the next command's replay names
    both kept stores in one line (#6470)."""
    from apm_cli.install.deploy_snapshot import DeployJournal
    from apm_cli.install.transaction import replay_abandoned_deploys

    snapshots = tmp_path / "home" / "install-snapshots"
    earlier = _store(snapshots, "retained-aa", marked=True)
    project = tmp_path / "project"
    (project / "apm_modules").mkdir(parents=True)
    journal = DeployJournal(snapshots, root=project)
    journal.record(project / "a.md")
    assert journal.store is not None
    (journal.store / "journal.jsonl").write_bytes(b"")  # killed before its header
    lines: list[tuple[str, str]] = []

    class _Logger:
        def __getattr__(self, name: str):
            return lambda *args, **_kw: lines.append((name, str(args[0]) if args else ""))

    replay_abandoned_deploys(project / "apm_modules", _Logger(), project / "apm.yml")

    warnings = [text for name, text in lines if name == "warning"]
    assert len(warnings) == 1 and "retained-" in warnings[0], lines
    assert NOTICE not in capsys.readouterr().err
    assert (earlier / "copy").read_bytes() == b"the only copy\n"

    retained_journal._process.clear()  # the next command
    replay_abandoned_deploys(project / "apm_modules", _Logger(), project / "apm.yml")
    err = _flat(capsys.readouterr().err)
    assert err.count(NOTICE) == 1 and "These 2 stores" in err and str(earlier) in err, err


def test_an_unmarked_reader_in_ci_reads_no_apm_home_path(tmp_path, monkeypatch, capsys) -> None:
    """list.ci_isolation: with a kept store in APM home, an unmarked reader never looks."""
    from apm_cli.cli import _Invocation, _unfinished_advice

    home = tmp_path / "home"
    _store(home / "install-snapshots", "retained-aa", marked=True)
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setenv("CI", "true")
    monkeypatch.chdir(project)
    scanned: list[str] = []
    real_scandir = os.scandir

    def spy(path=".", *args, **kwargs):
        scanned.append(os.fspath(path))
        return real_scandir(path, *args, **kwargs)

    monkeypatch.setattr(os, "scandir", spy)

    advice = _unfinished_advice(_Invocation(("list",), {}), str(project), stops=True)

    assert advice is None
    assert not [path for path in scanned if path.startswith(str(home))], scanned
    assert NOTICE not in capsys.readouterr().err
