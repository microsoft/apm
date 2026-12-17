"""The team transcript compacts only what its rows report (S7, #5955).

A locked replay prints the short transcript only when every path the
install's deploy journal saw change is a harness row's output and nothing was
removed; any other change, cleanup or retirement prints the full detail, and
a held warning is never dropped.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from apm_cli.core.command_logger import InstallLogger
from apm_cli.install.transcript_rows import record_rows
from apm_cli.utils.console import _rich_info, _rich_warning

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-LAW-outcome.status_matches_state", "P-INV-I7"),
]

RULE = ".cursor/rules/a.mdc"


def _unit(path: Path, kind: str, copy: Path | None = None) -> SimpleNamespace:
    return SimpleNamespace(path=path, kind=kind, copy=copy, link=None)


def _prior(tmp_path: Path, path: Path) -> Path:
    """Keep *path*'s current bytes the way the journal does, before a write."""
    copy = tmp_path / "journal" / path.name
    copy.parent.mkdir(exist_ok=True)
    shutil.copyfile(path, copy)
    return copy


def _record_rows(project: Path, units: list) -> InstallLogger:
    logger = InstallLogger()
    record = SimpleNamespace(locator=SimpleNamespace(target="cursor", value=RULE), content_hash="h")
    ctx = SimpleNamespace(
        logger=logger,
        personal_targets=("cursor",),
        targets=[],
        project_root=project,
        transaction=SimpleNamespace(_deploy_journal=SimpleNamespace(units=units)),
    )
    record_rows(ctx, {"k": record}, None)
    return logger


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    (root / ".cursor" / "rules").mkdir(parents=True)
    (root / RULE).write_text("rule\n", encoding="utf-8")
    (root / ".cursor" / "settings.json").write_text("{}\n", encoding="utf-8")
    return root


def test_a_deploy_the_rows_report_compacts(project: Path) -> None:
    logger = _record_rows(project, [_unit(project / RULE, "absent")])
    assert logger._writes_reported is True
    assert [row.text() for row in logger._harness_rows] == [
        "cursor  1 rule -> .cursor/rules/  yours, not committed"
    ]


def test_an_unreported_write_prints_the_full_detail(tmp_path: Path, project: Path) -> None:
    settings = project / ".cursor" / "settings.json"
    copy = _prior(tmp_path, settings)
    settings.write_text('{"edited": true}\n', encoding="utf-8")
    logger = _record_rows(project, [_unit(project / RULE, "absent"), _unit(settings, "file", copy)])
    assert logger._writes_reported is False


def test_a_removed_path_prints_the_full_detail(project: Path) -> None:
    gone = project / ".cursor" / "rules" / "old.mdc"
    logger = _record_rows(project, [_unit(project / RULE, "absent"), _unit(gone, "file")])
    assert logger._writes_reported is False


def test_a_same_bytes_rewrite_is_no_change(tmp_path: Path, project: Path) -> None:
    """Negative control: the journal's prior copy proves the bytes are equal."""
    settings = project / ".cursor" / "settings.json"
    logger = _record_rows(project, [_unit(settings, "file", _prior(tmp_path, settings))])
    assert logger._writes_reported is True
    assert [row.text() for row in logger._harness_rows] == [
        "cursor  yours, not committed, up to date"
    ]


def _held_replay(capsys, *, reported: bool, retire: bool = False) -> tuple[bool, str]:
    logger = InstallLogger()
    logger.begin_locked_replay()
    _rich_info("detail line")
    _rich_warning("policy: the org denies one MCP server")
    if retire:
        logger.hook_entries_retired("pkg", [("claude", "PreToolUse", "cmd")])
    row = SimpleNamespace(written=(("instructions", 1, ".cursor/rules/"),), personal=True)
    row.harness = "cursor"
    row.text = lambda: "cursor  1 rule -> .cursor/rules/  yours, not committed"
    logger.record_harness_rows([row], reported_only=reported)
    logger.record_lock_unchanged({"pkg": object()})
    compact = logger.settle_transcript(succeeded=True, diagnostics=None, elapsed_seconds=0.2)
    return compact, capsys.readouterr().out


def test_a_reported_locked_replay_keeps_its_held_warning(capsys) -> None:
    compact, out = _held_replay(capsys, reported=True)
    assert compact is True
    assert "detail line" not in out
    assert "policy: the org denies one MCP server" in out
    assert "[+] 1 package from apm.lock.yaml (lockfile unchanged)" in out
    assert "Done in 0.2s" in out


@pytest.mark.parametrize(
    ("reported", "retire"), [(False, False), (True, True)], ids=["unreported", "hook-retired"]
)
def test_a_change_outside_the_rows_replays_every_held_line(capsys, reported, retire) -> None:
    compact, out = _held_replay(capsys, reported=reported, retire=retire)
    assert compact is False
    assert "detail line" in out
    assert "policy: the org denies one MCP server" in out
    assert "lockfile unchanged" not in out


def test_a_user_scope_up_to_date_line_never_says_team(capsys, tmp_path: Path) -> None:
    """-g has no team: its converged line names the harness as the user's."""
    from apm_cli.core.scope import InstallScope

    logger = InstallLogger()
    record = SimpleNamespace(
        locator=SimpleNamespace(target="claude", value=".claude/skills/s"), content_hash="h"
    )
    ctx = SimpleNamespace(
        logger=logger,
        personal_targets=(),
        targets=[SimpleNamespace(name="claude")],
        project_root=tmp_path,
        scope=InstallScope.USER,
        transaction=SimpleNamespace(_deploy_journal=SimpleNamespace(units=[])),
    )
    record_rows(ctx, {"k": record}, None)
    logger.record_lock_unchanged({"pkg": object()})
    logger.install_summary(apm_count=0, mcp_count=0, elapsed_seconds=0.4)
    out = capsys.readouterr().out
    assert "[+] Up to date: 1 package -> claude (user)  0.4s" in out
    assert "team" not in out


@pytest.mark.parametrize("held", [True, False], ids=["compact", "full"])
def test_a_recorded_hint_prints_exactly_once(capsys, held: bool) -> None:
    """A harness found later is named once, whether the transcript compacts or not."""
    hint = "Found gemini (~/.gemini); to deploy to it too, run: apm targets add gemini --local"
    logger = InstallLogger()
    if held:
        logger.begin_locked_replay()
    logger.record_hint(hint)
    logger.record_hint(hint)
    logger.record_harness_rows([], reported_only=True)
    logger.record_lock_unchanged({"pkg": object()})
    logger.settle_transcript(succeeded=True, diagnostics=None, elapsed_seconds=0.1)
    out = capsys.readouterr().out
    assert out.count(hint) == 1
    assert "Up to date" not in out


_DOCUMENTED = (
    "[+] 6 packages from apm.lock.yaml (lockfile unchanged)",
    "[+] 1 package from apm.lock.yaml (lockfile unchanged)",
    "[+] Up to date: 6 packages -> claude (team), cursor (yours)  0.1s",
    "[+] Up to date: 1 package -> claude (user)  0.4s",
    "[+] Up to date: 3 packages  12.5s",
    "[+] Up to date",
)
_UNDOCUMENTED = (
    "[+] 6 packages from apm.lock.yaml (lockfile updated)",
    "[+] Up to date: 6 packages -> claude (team), cursor (mine)  0.1s",
    "[+] Up to date: six packages",
    "[+] Up to date: 6 packages -> claude (team)  0.1s and more",
    "[+] Up to date: 6 packages -> claude (team) 0.1s",
    "[*] Installed 2 APM dependencies in 0.5s.",
)


@pytest.mark.parametrize("line", _DOCUMENTED)
def test_a_documented_summary_line_fullmatches_one_form(line: str) -> None:
    from apm_cli.core.command_logger import DOCUMENTED_SUMMARY_FORMS

    assert any(form.fullmatch(line) for form in DOCUMENTED_SUMMARY_FORMS), line


@pytest.mark.parametrize("line", _UNDOCUMENTED)
def test_an_undocumented_summary_line_matches_no_form(line: str) -> None:
    """Negative literals: a loosened pattern goes red here, in the owner's PR."""
    from apm_cli.core.command_logger import DOCUMENTED_SUMMARY_FORMS

    assert not any(form.fullmatch(line) for form in DOCUMENTED_SUMMARY_FORMS), line


def test_the_renderer_prints_only_documented_forms() -> None:
    from apm_cli.core.command_logger import DOCUMENTED_SUMMARY_FORMS, up_to_date_line

    row = SimpleNamespace(harness="cursor", personal=True, user=False)
    for line in (
        up_to_date_line(6, [("claude", False), row], 0.1),
        up_to_date_line(None, [], None),
        up_to_date_line(1, [SimpleNamespace(harness="claude", personal=False, user=True)], 2.0),
    ):
        assert any(form.fullmatch(f"[+] {line}") for form in DOCUMENTED_SUMMARY_FORMS), line


@pytest.mark.parametrize(
    ("source", "label", "flagged"),
    [
        pytest.param("--target flag", "flag: claude", True, id="reworded-flag-label"),
        pytest.param("apm.yml", "--target flag", False, id="flag-like-label-from-apm-yml"),
    ],
)
def test_the_fast_path_decides_flag_selection_by_the_decision_not_its_label(
    source: str, label: str, flagged: bool
) -> None:
    from apm_cli.core.target_detection import EffectiveTargetDecision
    from apm_cli.install.fast_output import record_harness_rows

    logger = MagicMock()
    resolved = SimpleNamespace(targets=["claude"], source=label)

    record_harness_rows(
        logger, EffectiveTargetDecision(["claude"], source), resolved, reported_only=True
    )

    assert logger.release_transcript.called is flagged
    rows = logger.record_harness_rows.call_args.args[0]
    assert [row.harness for row in rows] == ([] if flagged else ["claude"])


def test_a_logger_without_the_transcript_prints_the_withhold_line_itself(capsys) -> None:
    """S4's fallback (no ``record_withheld``): one [!] line ending in the runnable remedy."""
    from apm_cli.core.command_logger import CommandLogger
    from apm_cli.install.overlay_withhold import _record_withheld

    ctx = SimpleNamespace(logger=CommandLogger("install"), apm_package=None)

    _record_withheld(ctx, "cursor", ".cursor/mcp.json", "mcp")

    printed = " ".join(capsys.readouterr().out.split())
    assert (
        "Not writing your cursor MCP servers: git tracks .cursor/mcp.json, and APM never "
        "writes your entries into a shared file. To share cursor with the team, run: "
        "apm targets add cursor"
    ) in printed


def test_the_transcript_withhold_fix_ends_in_the_runnable_share_remedy(capsys) -> None:
    logger = InstallLogger(verbose=False, dry_run=False, partial=False)
    logger.record_withheld("cursor", ".cursor/mcp.json", "mcp", 1)

    logger._render_notices()

    lines = [line.strip() for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert "[!] .cursor/mcp.json is committed by the team; 1 MCP server not added for you" in lines
    assert lines[-1] == (
        "Fix: use Cursor's user MCP settings, or to share cursor with the team, "
        "run: apm targets add cursor"
    )
