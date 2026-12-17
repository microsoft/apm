"""The team set inferred for a shared project without apm.yml ``targets:`` (#5955).

The team is what the committed lock records plus the harnesses whose root
marker git tracks; every other detected harness is a personal overlay. The
function is pure: callers pass the lock records and ``git ls-files`` paths.
"""

from __future__ import annotations

import pytest

from apm_cli.core.deployment_state import DeploymentLocator, DeploymentRecord, LocatorKind
from apm_cli.core.team_inference import (
    INFERRED_FROM_LOCK,
    INFERRED_FROM_LOCK_AND_MARKERS,
    InferredTeam,
    infer_team_set,
)

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-OWN-inferred-team-harness-set", "P-LAW-team.upgrade_is_silent"),
]


def _record(target: str, *, scope: str = "project", value: str = "x.md") -> DeploymentRecord:
    locator = DeploymentLocator(
        kind=LocatorKind.PROJECT_RELATIVE,
        target=target,
        value=f"{target}/{value}",
        runtime=None,
        scope=scope,
    )
    return DeploymentRecord(locator=locator, owners=("pkg",), active_owner="pkg", content_hash=None)


def _ledger(*records: DeploymentRecord) -> dict[str, DeploymentRecord]:
    return {record.locator.key: record for record in records}


def test_no_lock_keeps_todays_behaviour() -> None:
    assert infer_team_set(None, [".claude/settings.json"]) is None


def test_outside_git_keeps_todays_behaviour() -> None:
    assert infer_team_set(_ledger(_record("claude")), None) is None


def test_empty_lock_and_no_tracked_markers_is_an_empty_team_not_none() -> None:
    assert infer_team_set({}, []) == InferredTeam(frozenset(), INFERRED_FROM_LOCK)


def test_a_lock_recorded_harness_is_team_even_when_its_folder_is_untracked() -> None:
    inferred = infer_team_set(_ledger(_record("claude")), ["README.md"])

    assert inferred == InferredTeam(frozenset({"claude"}), INFERRED_FROM_LOCK)


@pytest.mark.parametrize(
    ("tracked", "harness"),
    [
        (".cursor/rules/style.mdc", "cursor"),
        (".cursorrules", "cursor"),
        ("CLAUDE.md", "claude"),
        (".claude/", "claude"),
        (".github/copilot-instructions.md", "copilot"),
        (".github/instructions/py.instructions.md", "copilot"),
        ("./.gemini/settings.json", "gemini"),
    ],
)
def test_a_harness_with_a_tracked_root_marker_is_team(tracked: str, harness: str) -> None:
    inferred = infer_team_set({}, [tracked])

    assert inferred == InferredTeam(frozenset({harness}), INFERRED_FROM_LOCK_AND_MARKERS)


def test_team_is_the_union_of_lock_records_and_tracked_markers() -> None:
    inferred = infer_team_set(
        _ledger(_record("claude"), _record("copilot")), [".cursor/rules/a.mdc", "src/app.py"]
    )

    assert inferred is not None
    assert inferred.team == frozenset({"claude", "copilot", "cursor"})
    assert inferred.source == INFERRED_FROM_LOCK_AND_MARKERS


def test_a_tracked_marker_of_a_lock_recorded_harness_keeps_the_lock_source() -> None:
    inferred = infer_team_set(_ledger(_record("claude")), [".claude/settings.json"])

    assert inferred == InferredTeam(frozenset({"claude"}), INFERRED_FROM_LOCK)


@pytest.mark.parametrize(
    "tracked",
    [
        ".github/workflows/ci.yml",
        ".cursorrules.bak",
        ".claude-old/x.md",
        "docs/.cursor/rules/a.mdc",
        "CLAUDE.md/nested",
        "~/.cursor/rules/a.mdc",
        "/home/dev/.cursor/rules/a.mdc",
        "../.cursor/rules/a.mdc",
    ],
)
def test_a_path_that_only_resembles_a_marker_or_leaves_the_repo_is_not_team(
    tracked: str,
) -> None:
    """A look-alike path, or a home or out-of-repo cursor, never joins the team."""
    assert infer_team_set({}, [tracked]) == InferredTeam(frozenset(), INFERRED_FROM_LOCK)


def test_untracked_cursor_on_disk_and_in_home_is_never_team(tmp_path, monkeypatch) -> None:
    project = tmp_path / "project"
    (project / ".cursor" / "rules").mkdir(parents=True)
    home = tmp_path / "home"
    (home / ".cursor").mkdir(parents=True)
    monkeypatch.chdir(project)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))

    inferred = infer_team_set(_ledger(_record("claude")), ["CLAUDE.md"])

    assert inferred == InferredTeam(frozenset({"claude"}), INFERRED_FROM_LOCK)
    assert (project / ".cursor" / "rules").is_dir()
    assert (home / ".cursor").is_dir()


def test_a_user_scope_lock_row_is_never_team() -> None:
    inferred = infer_team_set(_ledger(_record("cursor", scope="user")), [])

    assert inferred == InferredTeam(frozenset(), INFERRED_FROM_LOCK)


def _row(target: str, value: str, scope: str) -> DeploymentRecord:
    locator = DeploymentLocator(
        kind=LocatorKind.PROJECT_RELATIVE, target=target, value=value, runtime=None, scope=scope
    )
    return DeploymentRecord(locator=locator, owners=("pkg",), active_owner="pkg", content_hash=None)


@pytest.mark.parametrize(
    ("scope", "value", "team"),
    [
        ("user", ".copilot/skills/review/SKILL.md", frozenset()),
        ("project", ".github/skills/review/SKILL.md", frozenset({"copilot"})),
        ("project", ".copilot/rules/a.md", frozenset({"copilot"})),
    ],
    ids=["user-row-never-team", "project-row-is-team", "project-row-at-a-user-path-is-team"],
)
def test_a_copilot_row_is_team_only_at_its_persisted_project_scope(
    scope: str, value: str, team: frozenset[str]
) -> None:
    """#6616 (Copilot team_inference:66): a user-scope Copilot row at its real path
    (.copilot/skills/...) never makes Copilot a team harness, though that path's legacy
    scope is user too; a project row (the negative control) still does, even at a path
    whose legacy scope is user: the persisted scope decides, never the path."""

    inferred = infer_team_set(_ledger(_row("copilot", value, scope)), [])

    assert inferred is not None
    assert inferred.team == team


@pytest.mark.parametrize("service", ["mcp", "lsp", "legacy"])
def test_non_harness_lock_rows_are_not_team(service: str) -> None:
    inferred = infer_team_set(_ledger(_record(service), _record("claude")), [])

    assert inferred is not None
    assert inferred.team == frozenset({"claude"})


def test_a_recorded_deprecated_alias_names_the_harness_it_selects() -> None:
    inferred = infer_team_set(_ledger(_record("vscode")), [])

    assert inferred is not None
    assert inferred.team == frozenset({"copilot"})


def test_an_unknown_recorded_harness_is_kept_not_demoted() -> None:
    inferred = infer_team_set(_ledger(_record("x-acme-agent")), [])

    assert inferred is not None
    assert inferred.team == frozenset({"x-acme-agent"})


def test_lock_records_may_be_an_iterable_of_records() -> None:
    inferred = infer_team_set([_record("claude"), _record("cursor")], [])

    assert inferred is not None
    assert inferred.team == frozenset({"claude", "cursor"})


def test_inputs_are_not_mutated() -> None:
    records = _ledger(_record("claude"))
    tracked = [".cursor/rules/a.mdc"]
    snapshot = (dict(records), list(tracked))

    infer_team_set(records, tracked)

    assert (records, tracked) == snapshot
