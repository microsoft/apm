"""The released-source record outlives a command and fails closed (#6553, #6571)."""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.core.released_sources import (
    _record_path,
    is_released,
    load_released,
    record_released,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-ownership.preserve_unowned")]


def test_a_recorded_source_is_released_with_everything_below_it(tmp_path: Path) -> None:
    root = tmp_path / "project"
    source = root / ".github" / "skills" / "bundle" / "inner"
    source.mkdir(parents=True)
    (root / "sibling").mkdir()

    record_released(root, [source], user_scope=False)
    released = load_released(root, user_scope=False)

    assert released == frozenset({source.resolve().as_posix()})
    assert is_released(released, source)
    assert is_released(released, source / "SKILL.md")
    assert not is_released(released, source.parent / "SKILL.md")
    assert not is_released(released, root / "sibling")


def test_records_accumulate_and_scopes_stay_apart(tmp_path: Path) -> None:
    root = tmp_path / "project"
    first, second = root / "a", root / "b"

    record_released(root, [first], user_scope=False)
    record_released(root, [second, first], user_scope=False)

    assert load_released(root, user_scope=False) == frozenset(
        {first.resolve().as_posix(), second.resolve().as_posix()}
    )
    assert load_released(root, user_scope=True) == frozenset()


def test_no_record_releases_nothing(tmp_path: Path) -> None:
    released = load_released(tmp_path / "project", user_scope=False)

    assert released == frozenset()
    assert not is_released(released, tmp_path / "project" / "anything")


@pytest.mark.parametrize(
    "text",
    ["{not json", '{"version": 2, "released": []}', '{"version": 1, "released": [1]}', "[]"],
    ids=["corrupt", "future-version", "non-string", "not-an-object"],
)
def test_an_unreadable_record_fails_closed(tmp_path: Path, text: str) -> None:
    root = tmp_path / "project"
    path = _record_path(root, False)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")

    released = load_released(root, user_scope=False)

    assert released is None
    assert is_released(released, root / "any" / "path")


def test_routine_cleanups_record_no_absent_or_ordinary_path(tmp_path: Path) -> None:
    """Only released local sources are recorded: three routine cleanups of an already
    absent stale path and an APM file leave no record (is_released stays bounded)."""
    from apm_cli.integration.cleanup import remove_stale_deployed_files
    from apm_cli.utils.diagnostics import DiagnosticCollector
    from tests.utils.deployment_evidence import receipted_evidence

    root = tmp_path / "project"
    (root / ".claude" / "skills").mkdir(parents=True)
    (root / "apm.yml").write_text("name: c\nversion: 1.0.0\n", encoding="utf-8")
    for round_ in range(3):
        skill = root / ".claude" / "skills" / f"s{round_}" / "SKILL.md"
        skill.parent.mkdir()
        skill.write_text("apm\n", encoding="utf-8")
        claims = [f".claude/skills/gone{round_}/SKILL.md", f".claude/skills/s{round_}/SKILL.md"]
        result = remove_stale_deployed_files(
            claims,
            root,
            dep_key="pkg",
            targets=None,
            diagnostics=DiagnosticCollector(verbose=False),
            evidence=receipted_evidence(skill),
        )
        assert not skill.exists(), result

    assert not _record_path(root, False).exists()
    assert load_released(root, user_scope=False) == frozenset()


def test_a_record_of_invalid_utf8_is_unreadable_not_a_crash(tmp_path: Path) -> None:
    root = tmp_path / "project"
    path = _record_path(root, False)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'{"version": 1, "released": ["\xff\xfe"]}')

    released = load_released(root, user_scope=False)

    assert released is None
    assert is_released(released, root / "any")


def test_an_unreadable_record_is_rebuilt_before_a_new_release_is_added(tmp_path: Path) -> None:
    """Writing a partial set over an unreadable record would drop every tombstone in it:
    record_released rebuilds it fail-closed first (every legacy-folder file no receipt
    proves), then adds the new release."""
    root = tmp_path / "project"
    former = root / ".github" / "skills" / "bundle" / "inner" / "SKILL.md"
    former.parent.mkdir(parents=True)
    former.write_text("a former source no receipt proves\n", encoding="utf-8")
    path = _record_path(root, False)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")

    record_released(root, [root / "new-source"], user_scope=False)
    released = load_released(root, user_scope=False)

    assert released is not None
    assert is_released(released, former)
    assert is_released(released, root / "new-source")


def test_a_released_source_matches_any_case_spelling_of_its_path(tmp_path: Path) -> None:
    """On a case-insensitive volume .github/skills/Review and .../review are one folder;
    the match is caseless, so a render never proves a released source APM's through
    another spelling (on a case-sensitive volume this only over-protects)."""
    root = tmp_path / "project"
    record_released(root, [root / ".github" / "skills" / "Review"], user_scope=False)
    released = load_released(root, user_scope=False)

    assert is_released(released, root / ".github" / "skills" / "review" / "SKILL.md")
    assert is_released(released, root / ".GITHUB" / "Skills" / "REVIEW")
    assert not is_released(released, root / ".github" / "skills" / "reviewer")


def test_a_linked_record_path_fails_closed_and_is_named(tmp_path: Path) -> None:
    """A link on <git-dir>/apm/released-sources is never followed: the record reads as
    unreadable (every path stays released, so no render deletes anything) and the one
    warning names the record's path, as for any unreadable record."""
    from apm_cli.core.released_sources import warn_unreadable

    project = tmp_path / "project"
    (project / ".git" / "apm").mkdir(parents=True)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    try:
        (project / ".git" / "apm" / "released-sources").symlink_to(elsewhere, True)
    except OSError:
        pytest.skip("this platform cannot create a folder link")
    warned: list[str] = []

    released = load_released(project, user_scope=False)
    warn_unreadable(project, False, type("D", (), {"warn": lambda self, m: warned.append(m)})())

    assert released is None
    assert is_released(released, project / ".github" / "skills" / "x" / "SKILL.md")
    assert not list(elsewhere.iterdir())
    record = _record_path(project, False, refuse_links=False)
    assert len(warned) == 1 and str(record) in warned[0], warned
