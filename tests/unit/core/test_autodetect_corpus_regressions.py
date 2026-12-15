"""#5955 corpus regression cells that need no option-A record (QL S2, green on main).

MATCH rows: a project whose root carries one harness's markers (or explicit
apm.yml targets) selects exactly that harness, and resolving writes nothing
in the project or HOME (every path and its bytes).
CONTROL rows: workflow files and prose about harnesses are not markers.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from apm_cli.core.errors import NoHarnessError
from apm_cli.core.target_detection import resolve_targets
from tests.lifecycle.scenarios._autodetect_corpus import CORPUS, load_corpus, materialize

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-OWN-effective-install-target-selection"),
]

_BY_ID = {entry.id: entry for entry in load_corpus()}
_MATCH = [_BY_ID[i] for i in ("C02", "C06", "C07", "C08", "C09", "C10", "C12", "C17")]
_CONTROL = [_BY_ID[i] for i in ("C03", "C19")]


def _declared_targets(project: Path) -> list[str] | None:
    manifest = project / "apm.yml"
    if not manifest.is_file():
        return None
    return (yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}).get("targets")


@pytest.mark.parametrize("entry", _MATCH, ids=[e.id for e in _MATCH])
def test_a_single_harness_project_selects_exactly_that_harness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entry
) -> None:
    project, home = tmp_path / "project", tmp_path / "home"
    materialize(entry, project, home)
    monkeypatch.setenv("HOME", str(home))  # a HOME write lands inside the snapshot
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    assert Path.home() == home
    # Every file and directory of the world (project and HOME), with its bytes.
    before = {
        p.relative_to(tmp_path).as_posix(): p.read_bytes() if p.is_file() else None
        for p in sorted(tmp_path.rglob("*"))
    }

    resolved = resolve_targets(project, yaml_targets=_declared_targets(project))

    assert resolved.targets == list(entry.expected.targets)
    assert {
        p.relative_to(tmp_path).as_posix(): p.read_bytes() if p.is_file() else None
        for p in sorted(tmp_path.rglob("*"))
    } == before


@pytest.mark.parametrize("entry", _CONTROL, ids=[e.id for e in _CONTROL])
def test_workflows_and_prose_are_never_harness_markers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entry
) -> None:
    project, home = tmp_path / "project", tmp_path / "home"
    materialize(entry, project, home)
    monkeypatch.setenv("HOME", str(home))  # a HOME write lands inside the snapshot
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    assert Path.home() == home
    # Every file and directory of the world (project and HOME), with its bytes.
    before = {
        p.relative_to(tmp_path).as_posix(): p.read_bytes() if p.is_file() else None
        for p in sorted(tmp_path.rglob("*"))
    }

    with pytest.raises(NoHarnessError):
        resolve_targets(project, yaml_targets=_declared_targets(project))

    assert {
        p.relative_to(tmp_path).as_posix(): p.read_bytes() if p.is_file() else None
        for p in sorted(tmp_path.rglob("*"))
    } == before


def test_every_class_is_checked_here_or_pending_the_record() -> None:
    """No row passes silently: a class is a MATCH or CONTROL cell, or waits for the record."""
    data = yaml.safe_load(CORPUS.read_text(encoding="utf-8"))
    pending = {row["id"] for row in data["classes"] if row["expected"].get("pending_record")}
    checked = {entry.id for entry in (*_MATCH, *_CONTROL)}

    assert checked.isdisjoint(pending)
    assert checked | pending == {row["id"] for row in data["classes"]}


def test_the_world_snapshot_catches_an_in_place_byte_change(tmp_path: Path) -> None:
    """Negative control: a same-name rewrite in the project or HOME changes the snapshot."""
    entry = _BY_ID["C10"]
    materialize(entry, tmp_path / "project", tmp_path / "home")
    before = {
        p.relative_to(tmp_path).as_posix(): p.read_bytes() if p.is_file() else None
        for p in sorted(tmp_path.rglob("*"))
    }
    planted = tmp_path / "project" / "opencode.json"
    planted.write_bytes(b"[]\n")  # same name, same length, different bytes

    after = {
        p.relative_to(tmp_path).as_posix(): p.read_bytes() if p.is_file() else None
        for p in sorted(tmp_path.rglob("*"))
    }

    assert sorted(after) == sorted(before)  # names alone would miss it
    assert after != before
    assert after["project/opencode.json"] == b"[]\n"
