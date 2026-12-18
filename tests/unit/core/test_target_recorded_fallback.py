"""Clean-checkout fallback to the targets recorded in apm.lock.yaml (#5549 E)."""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path

import click
import pytest

from apm_cli.core.deployment_state import (
    DeploymentLedger,
    DeploymentLocator,
    DeploymentRecord,
    LocatorKind,
)
from apm_cli.core.errors import NoHarnessError, UnknownTargetError
from apm_cli.core.target_detection import RECORDED_TARGETS_SOURCE, resolve_targets
from apm_cli.deps.lockfile import LockFile

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise(
        "P-OWN-effective-install-target-selection",
        "P-COMPAT-audit-text-escapes-lockfile-keys",
        "P-COMPAT-recorded-target-fallback",
    ),
]

NOTICE = "[i] No harness detected; using targets recorded in apm.lock.yaml: claude, copilot."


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


def test_recorded_alias_resolves_to_its_canonical_target(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write_lock(tmp_path, [("vscode", "project"), ("copilot", "project"), ("claude", "project")])

    resolved = resolve_targets(tmp_path)

    assert resolved.targets == ["claude", "copilot"]
    assert capsys.readouterr().err.count(NOTICE) == 1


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


def test_several_root_harnesses_win_over_the_recorded_targets(tmp_path: Path) -> None:
    """#5955 T3: markers select their union; the lock is read only with no markers."""
    _write_lock(tmp_path, [("copilot", "project")])
    (tmp_path / "CLAUDE.md").write_text("", encoding="utf-8")
    (tmp_path / ".cursor").mkdir()

    resolved = resolve_targets(tmp_path)

    assert resolved.targets == ["claude", "cursor"]
    assert resolved.source == "auto-detect from claude (CLAUDE.md), cursor (.cursor/)"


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
    ],
    ids=["no-lockfile", "no-rows", "legacy-only"],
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


_ROW = (
    "deployments:\n- kind: {kind}\n  target: claude\n  value: .claude/x.md\n"
    "  runtime: null\n  scope: project\n  owners: [a]\n  active_owner: a\n"
    "  content_hash: null\n"
)


@pytest.mark.parametrize(
    ("lock_text", "phrase"),
    [
        ("lockfile_version: '99'\ndependencies: []\n", "Unsupported lockfile version '99'"),
        ("lockfile_version: '4'\ndependencies: []\n" + _ROW.format(kind="future"), "locator"),
        (
            "lockfile_version: '4'\nlockfile_version: '4'\ndependencies: []\n"
            + _ROW.format(kind="project-relative"),
            "lockfile_version more than once",
        ),
        ("not: [valid\n", "Invalid lockfile YAML"),
    ],
    ids=["unsupported-format", "unknown-kind", "duplicate-key", "unparseable"],
)
def test_refused_lockfile_keeps_gate_exit_1_not_no_harness(
    tmp_path: Path, lock_text: str, phrase: str
) -> None:
    (tmp_path / "apm.lock.yaml").write_text(lock_text, encoding="utf-8")
    before = (tmp_path / "apm.lock.yaml").read_bytes()

    with pytest.raises(click.ClickException) as excinfo:
        resolve_targets(tmp_path)

    assert not isinstance(excinfo.value, click.UsageError)
    assert excinfo.value.exit_code == 1
    assert phrase in excinfo.value.message
    if "YAML" not in phrase:  # format refusals never advise moving the lockfile aside
        assert "aside" not in excinfo.value.message
    assert (tmp_path / "apm.lock.yaml").read_bytes() == before


def _count_reads(action: Callable[[], object]) -> int:
    """Count ``LockFile.read`` calls while *action* runs, observing without patching."""
    code = LockFile.read.__func__.__code__
    calls = 0

    def profiler(frame, event, _arg):
        nonlocal calls
        if event == "call" and frame.f_code is code:
            calls += 1

    previous = sys.getprofile()
    sys.setprofile(profiler)
    try:
        action()
    finally:
        sys.setprofile(previous)
    return calls


def test_lockfile_is_parsed_once_per_state(tmp_path: Path) -> None:
    _write_lock(tmp_path, [("claude", "project")])

    def resolve_three_times() -> None:
        for _ in range(3):
            assert resolve_targets(tmp_path).targets == ["claude"]

    assert _count_reads(resolve_three_times) == 1

    _write_lock(tmp_path, [("claude", "project"), ("copilot", "project")])
    assert _count_reads(lambda: resolve_targets(tmp_path)) == 1
    assert resolve_targets(tmp_path).targets == ["claude", "copilot"]


def test_targets_listing_reports_refused_lockfile_and_keeps_exit_0(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from click.testing import CliRunner

    from apm_cli.commands.targets import targets

    (tmp_path / "apm.lock.yaml").write_text("lockfile_version: '99'\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    result = CliRunner().invoke(targets, [])

    assert result.exit_code == 0, result.output
    assert "Unsupported lockfile version '99'" in result.output


def test_hostile_recorded_name_is_escaped_in_the_error(tmp_path: Path) -> None:
    hostile = "zed\n::error file=x::owned\x1b[31m"
    _write_lock(tmp_path, [("claude", "project"), (hostile, "project")])

    with pytest.raises(UnknownTargetError) as excinfo:
        resolve_targets(tmp_path)

    message = str(excinfo.value)
    assert excinfo.value.exit_code == 2
    assert "zed?::error file=x::owned?[31m" in message
    assert "\x1b" not in message
    assert not any(line.startswith("::") for line in message.splitlines())
