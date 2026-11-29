"""Clean-checkout fallback to the targets recorded in apm.lock.yaml (#5549 E)."""

from __future__ import annotations

from pathlib import Path

import click
import pytest

from apm_cli.core import target_detection
from apm_cli.core.deployment_state import (
    DeploymentLedger,
    DeploymentLocator,
    DeploymentRecord,
    LocatorKind,
)
from apm_cli.core.errors import AmbiguousHarnessError, NoHarnessError, UnknownTargetError
from apm_cli.core.target_detection import RECORDED_TARGETS_SOURCE, resolve_targets
from apm_cli.deps.lockfile import LockFile

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-effective-install-target-selection")]

NOTICE = "[i] No harness detected; using targets recorded in apm.lock.yaml: claude, copilot."


@pytest.fixture(autouse=True)
def _fresh_notice(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(target_detection, "_recorded_fallback_announced", False)


def _write_lock(root: Path, rows: list[tuple[str, str]]) -> None:
    lock = LockFile(_deployments_present=True)
    records = {}
    for index, (target, scope) in enumerate(rows):
        locator = DeploymentLocator(
            kind=LocatorKind.PROJECT_RELATIVE,
            target=target,
            value=f".deployed/{index}.md",
            runtime=None,
            scope=scope,
        )
        records[locator.key] = DeploymentRecord(
            locator=locator, owners=("pkg",), active_owner="pkg", content_hash=None
        )
    lock.deployment_ledger = DeploymentLedger(records=records)
    (root / "apm.lock.yaml").write_text(lock.to_yaml(), encoding="utf-8")


RECORDED = [
    ("copilot", "project"),
    ("claude", "project"),
    ("claude", "project"),
    ("mcp", "project"),
    ("lsp", "project"),
    ("legacy", "project"),
    ("cursor", "user"),
]


def test_no_harness_uses_recorded_targets_and_says_so_once(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write_lock(tmp_path, RECORDED)

    first = resolve_targets(tmp_path)
    second = resolve_targets(tmp_path, yaml_targets=[])

    for resolved in (first, second):
        assert resolved.targets == ["claude", "copilot"]
        assert resolved.source == RECORDED_TARGETS_SOURCE
        assert resolved.auto_create is True
    captured = capsys.readouterr()
    assert captured.err.count(NOTICE) == 1
    assert "No harness detected" not in captured.out


@pytest.mark.parametrize(
    ("kwargs", "marker", "expected", "source"),
    [
        ({"flag": "cursor"}, None, ["cursor"], "--target flag"),
        ({"yaml_targets": ["gemini"]}, None, ["gemini"], "apm.yml"),
        ({}, "CLAUDE.md", ["claude"], "auto-detect from CLAUDE.md"),
    ],
)
def test_everything_that_works_today_wins_first(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    kwargs: dict,
    marker: str | None,
    expected: list[str],
    source: str,
) -> None:
    _write_lock(tmp_path, [("copilot", "project")])
    if marker:
        (tmp_path / marker).write_text("", encoding="utf-8")

    resolved = resolve_targets(tmp_path, **kwargs)

    assert (resolved.targets, resolved.source) == (expected, source)
    assert "recorded in apm.lock.yaml" not in capsys.readouterr().err


def test_ambiguous_harness_keeps_exit_2(tmp_path: Path) -> None:
    _write_lock(tmp_path, [("copilot", "project")])
    (tmp_path / "CLAUDE.md").write_text("", encoding="utf-8")
    (tmp_path / ".cursor").mkdir()

    with pytest.raises(AmbiguousHarnessError) as excinfo:
        resolve_targets(tmp_path)
    assert excinfo.value.exit_code == 2


@pytest.mark.parametrize("with_known", [True, False])
@pytest.mark.parametrize("unknown", ["zed", "copilot-cowork"])
def test_recorded_name_rejected_like_target_flag_keeps_exit_2(
    tmp_path: Path, unknown: str, with_known: bool
) -> None:
    _write_lock(tmp_path, [("claude", "project")] * with_known + [(unknown, "project")])

    with pytest.raises(UnknownTargetError) as excinfo:
        resolve_targets(tmp_path)
    assert excinfo.value.exit_code == 2
    assert unknown in str(excinfo.value)


@pytest.mark.parametrize(
    "lock_text",
    [
        None,
        "lockfile_version: '1'\ndependencies: []\n",
        "lockfile_version: '1'\nlocal_deployed_files:\n  - .claude/skills/x/SKILL.md\n",
        "lockfile_version: '99'\ndependencies: []\n",
        "not: [valid\n",
    ],
    ids=["no-lockfile", "no-rows", "legacy-only", "unsupported-format", "unparseable"],
)
def test_without_usable_recorded_targets_keeps_no_harness(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], lock_text: str | None
) -> None:
    if lock_text is not None:
        (tmp_path / "apm.lock.yaml").write_text(lock_text, encoding="utf-8")

    with pytest.raises(NoHarnessError) as excinfo:
        resolve_targets(tmp_path)
    assert isinstance(excinfo.value, click.UsageError)
    assert excinfo.value.exit_code == 2
    assert "recorded in apm.lock.yaml" not in capsys.readouterr().err


def test_service_and_user_scope_rows_alone_keep_no_harness(tmp_path: Path) -> None:
    _write_lock(tmp_path, [("mcp", "project"), ("legacy", "project"), ("claude", "user")])

    with pytest.raises(NoHarnessError):
        resolve_targets(tmp_path)
