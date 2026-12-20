"""The real-harness verdict gate (expected.json is a red-first oracle) and token scan."""

from __future__ import annotations

import base64
import json
import re
import subprocess
from pathlib import Path

import pytest

from scripts.real_harness import list_agreement, packed_cells, probe, strict_cells, upgrade_cells

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-ci-validation-topology")]


def _cell(out: Path, cell: str, verdict: str, **extra: dict) -> None:
    root = out / cell
    root.mkdir(parents=True)
    payload = {"cell": cell, "verdict": verdict, "reason": "fixture", **extra}
    (root / "cell.json").write_text(json.dumps(payload), encoding="utf-8")


def _expected(tmp_path: Path) -> Path:
    path = tmp_path / "expected.json"
    cells = {
        "claude-headless-user": {"verdict": "LOADS"},
        "claude-headless-project": {"verdict": "PARTIAL", "issue": 5176},
    }
    path.write_text(json.dumps({"cells": cells}), encoding="utf-8")
    return path


def test_matching_and_blocked_cells_pass(tmp_path: Path) -> None:
    out = tmp_path / "out"
    _cell(out, "claude-headless-user", "LOADS")
    _cell(out, "claude-headless-project", "BLOCKED")
    assert probe.check(out, _expected(tmp_path)) == []


def test_blocked_cell_fails_when_a_token_was_provided(tmp_path: Path) -> None:
    out = tmp_path / "out"
    _cell(out, "claude-headless-user", "LOADS")
    _cell(out, "claude-headless-project", "BLOCKED")
    (problem,) = probe.check(out, _expected(tmp_path), fail_blocked=True)
    assert problem.startswith("claude-headless-project: BLOCKED although a token was provided")


def test_startup_only_copilot_session_fails_when_a_token_was_provided(tmp_path: Path) -> None:
    out = tmp_path / "out"
    expected = tmp_path / "expected.json"
    cells = {
        "copilot-normal-user": {"verdict": "LOADS"},
        "copilot-headless-user": {"verdict": "LOADS"},
    }
    expected.write_text(json.dumps({"cells": cells}), encoding="utf-8")
    _cell(
        out,
        "copilot-normal-user",
        "LOADS",
        signals={"mcp_initialized": True, "model_reply_tool_ok": False},
        evidence={"screen_tail": "Error: No authentication information found."},
    )
    _cell(out, "copilot-headless-user", "LOADS", signals={"model_reply_tool_ok": False})
    assert probe.check(out, expected) == []
    problems = probe.check(out, expected, fail_blocked=True)
    assert problems == [
        "copilot-headless-user: LOADS, but no authenticated model reply (RH_PROBE_TOOL_OK)"
        " although a token was provided",
        "copilot-normal-user: LOADS, but harness auth failed (No authentication)"
        " although a token was provided",
    ]


def test_known_bug_cell_that_starts_loading_fails_until_flipped(tmp_path: Path) -> None:
    out = tmp_path / "out"
    _cell(out, "claude-headless-project", "LOADS")
    (problem,) = probe.check(out, _expected(tmp_path))
    assert problem.startswith("claude-headless-project: expected PARTIAL (tracked in #5176)")


def test_regression_and_unclassified_cells_fail(tmp_path: Path) -> None:
    out = tmp_path / "out"
    _cell(out, "claude-headless-project", "ERROR")
    _cell(out, "claude-headless-user", "DOES NOT LOAD")
    _cell(out, "copilot-headless-user", "LOADS")
    problems = probe.check(out, _expected(tmp_path))
    assert [problem.split(":")[0] for problem in problems] == [
        "claude-headless-project",
        "claude-headless-user",
        "copilot-headless-user",
    ]
    assert "no expectation" in problems[2]


def test_committed_expectations_name_only_known_cells() -> None:
    expected = json.loads(
        (Path(probe.__file__).with_name("expected.json")).read_text(encoding="utf-8")
    )["cells"]
    known = {
        f"{harness}-{env}-{scope}"
        for harness in probe.HARNESSES
        for env in probe.ENVS
        + probe.DIAG_ENVS
        + probe.COLLISION_ENVS
        + probe.HOOK_ENVS
        + probe.PACKED_ENVS
        for scope in probe.SCOPES
    }
    known |= _strict_cells()
    known |= {
        f"{harness}-upgrade-{step}-project"
        for harness in strict_cells.POLICY_FILES
        for step in upgrade_cells.STEPS
    }
    assert set(expected) <= known
    assert {row["verdict"] for row in expected.values()} <= {
        "LOADS",
        "PARTIAL",
        "DOES NOT LOAD",
        "REFUSED",
    }


def _strict_cells() -> set[str]:
    return {
        f"{harness}-{env}-{scope}-{cache}"
        for harness in strict_cells.POLICY_FILES
        for env in probe.STRICT_ENVS
        for scope in probe.SCOPES
        for cache in strict_cells.CACHES
    }


def test_every_strict_cell_has_a_committed_verdict() -> None:
    """#5750: all 16 strict cells per harness exist, so --require can find a missing one."""
    expected = json.loads(
        (Path(probe.__file__).with_name("expected.json")).read_text(encoding="utf-8")
    )["cells"]
    assert _strict_cells() <= set(expected)
    assert expected["claude-strict-remote-only-vendor-project-cold"]["verdict"] == "LOADS"
    assert expected["claude-strict-remote-only-apm-project-cold"]["verdict"] == "DOES NOT LOAD"


def test_a_required_cell_that_never_ran_fails_as_missing(tmp_path: Path) -> None:
    out = tmp_path / "out"
    expected = tmp_path / "expected.json"
    cells = {
        "claude-strict-permissive-apm-user-cold": {"verdict": "LOADS"},
        "claude-strict-permissive-apm-user-warm": {"verdict": "LOADS"},
        "claude-headless-user": {"verdict": "LOADS"},
    }
    expected.write_text(json.dumps({"cells": cells}), encoding="utf-8")
    # Strict cells nest their cold and warm rows under the cell root.
    _cell(out / "claude-strict-permissive-apm-user", "cold", "LOADS")
    nested = out / "claude-strict-permissive-apm-user" / "cold" / "cell.json"
    row = {**json.loads(nested.read_text(encoding="utf-8")), "cell": f"{nested.parts[-3]}-cold"}
    nested.write_text(json.dumps(row), encoding="utf-8")
    assert probe.check(out, expected) == []
    problems = probe.check(out, expected, require=("claude-strict-",))
    assert problems == [
        "claude-strict-permissive-apm-user-warm: missing; expected LOADS, no cell ran"
    ]


_RUNTIME = {"mcp_initialized": True, "mcp_tools_listed": True, "hook_fired": True}


@pytest.mark.parametrize(
    ("recorded", "problem"),
    [
        ({"install": 1, "audit": 1, "audit_rc": 0}, None),
        (None, "expected apm reports"),
        ({"install": 1, "audit": 0, "audit_rc": 0}, "got {'install': 1, 'audit': 0"),
        ({"install": 1, "audit": 1, "audit_rc": 1}, "'audit_rc': 1"),
    ],
    ids=["reported-at-install-and-audit", "never-recorded", "audit-silent", "audit-exit-changed"],
)
def test_a_strict_cell_fails_unless_apm_reports_the_policy_at_install_and_audit(
    tmp_path: Path, recorded: dict | None, problem: str | None
) -> None:
    # #6411 (folded into #6431): the named report at install AND audit, exit codes unchanged.
    out = tmp_path / "out"
    expected = tmp_path / "expected.json"
    reports = {"install": 1, "audit": 1, "audit_rc": 0}
    cell = "claude-strict-remote-only-apm-user-cold"
    expected.write_text(
        json.dumps({"cells": {cell: {"verdict": "DOES NOT LOAD", "reports": reports}}}),
        encoding="utf-8",
    )
    _cell(out, cell, "DOES NOT LOAD", **({"apm_reports": recorded} if recorded else {}))

    problems = probe.check(out, expected)

    if problem is None:
        assert problems == []
    else:
        assert len(problems) == 1 and problem in problems[0], problems


@pytest.mark.parametrize(
    "recorded",
    [None, {"install": 0, "audit": 1, "audit_rc": 0}, {"install": 1, "audit": 1, "audit_rc": 2}],
    ids=["never-recorded", "install-silent", "audit-exit-changed"],
)
def test_a_blocked_strict_session_never_exempts_the_apm_report(
    tmp_path: Path, recorded: dict | None
) -> None:
    # VL: apm's report needs no harness auth, so a BLOCKED session (no token at PR
    # time) still fails a missing or wrong report; without a token BLOCKED alone passes.
    out = tmp_path / "out"
    expected = tmp_path / "expected.json"
    cell = "claude-strict-remote-only-apm-user-warm"
    reports = {"install": 1, "audit": 1, "audit_rc": 0}
    expected.write_text(
        json.dumps({"cells": {cell: {"verdict": "DOES NOT LOAD", "reports": reports}}}),
        encoding="utf-8",
    )
    _cell(out, cell, "BLOCKED", **({"apm_reports": recorded} if recorded else {}))

    problems = probe.check(out, expected)

    assert len(problems) == 1 and "expected apm reports" in problems[0], problems
    _cell(tmp_path / "ok", cell, "BLOCKED", apm_reports=reports)
    assert probe.check(tmp_path / "ok", expected) == []


def test_committed_strict_apm_cells_pin_the_policy_report() -> None:
    """The remote-only apm cells report at install and audit; a permissive file never does."""
    expected = json.loads(
        (Path(probe.__file__).with_name("expected.json")).read_text(encoding="utf-8")
    )["cells"]
    for scope in probe.SCOPES:
        for cache in strict_cells.CACHES:
            blocked = expected[f"claude-strict-remote-only-apm-{scope}-{cache}"]["reports"]
            assert blocked == {"install": 1, "audit": 1, "audit_rc": 0}
            open_ = expected[f"claude-strict-permissive-apm-{scope}-{cache}"]["reports"]
            assert open_ == {"install": 0, "audit": 0, "audit_rc": 0}


@pytest.mark.parametrize(
    ("sig", "evidence", "verdict"),
    [
        ({**_RUNTIME, "init_plugin": True, "init_skill": True}, {"init": {}}, "LOADS"),
        (dict.fromkeys(_RUNTIME, False), {"init": {}}, "DOES NOT LOAD"),
        ({**_RUNTIME, "init_plugin": False}, {"init": {}}, "PARTIAL"),
        (dict.fromkeys(_RUNTIME, False), {}, "ERROR"),
        ({}, {"policy_error": "refusing to write"}, "ERROR"),
    ],
    ids=["loads", "blocked-by-policy", "partial", "session-never-started", "no-policy"],
)
def test_strict_claude_verdict(sig: dict, evidence: dict, verdict: str) -> None:
    """A strict cell reads DOES NOT LOAD only from a session that started (an init event)."""
    assert strict_cells.strict_verdict("claude", sig, evidence, hook=True)[0] == verdict


_PACKED_BASE = dict.fromkeys(
    ("hook_fired", "mcp_initialized", "mcp_tools_listed", "mcp_tool_called", "plugin_listed"),
    False,
)
_PACKED_MCP = {"mcp_initialized": True, "mcp_tools_listed": True}


@pytest.mark.parametrize(
    ("artifact", "scope", "sig", "verdict"),
    [
        ("rh-probe-skills", "project", {"tui_skill": True, "details_listed": True}, "LOADS"),
        ("rh-probe-skills", "project", {"tui_skill": True}, "PARTIAL"),
        ("rh-probe-skills", "user", {"tui_skill": True}, "LOADS"),
        ("rh-probe-fm", "user", {"tui_skill": True, **_PACKED_MCP}, "PARTIAL"),
        (
            "rh-probe-fm",
            "user",
            {"tui_skill": True, "frontmatter_hook_in_root": True, **_PACKED_MCP},
            "LOADS",
        ),
        ("rh-probe-fm", "project", {"frontmatter_hook_in_root": True}, "PARTIAL"),
    ],
    ids=[
        "skills-listed",
        "skills-unlisted-project",
        "skills-user",
        "fm-hook-not-in-root",
        "fm-loads",
        "fm-skill-and-mcp-missing",
    ],
)
def test_a_packed_artifact_loads_on_the_signals_it_can_produce(
    tmp_path: Path, artifact: str, scope: str, sig: dict, verdict: str
) -> None:
    """#7186: an artifact without hook files or an MCP server is judged on what it
    carries; the frontmatter hook counts only inside the plugin root Claude loads."""
    cell = packed_cells.PackedCell(tmp_path, "claude", "packed", scope)
    cell.artifact = artifact
    assert cell.verdict({**_PACKED_BASE, **sig})[0] == verdict


def test_an_artifact_without_the_cells_format_is_an_error_cell(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An artifact allowlisted without this cell's format errors instead of crashing."""
    monkeypatch.setenv("RH_PACKED_ARTIFACT", "rh-probe-fm")
    monkeypatch.setattr(
        packed_cells,
        "allowed_artifacts",
        lambda: {"rh-probe-fm": {"formats": ["claude-plugin"]}},
    )
    cell = packed_cells.PackedCell(tmp_path, "copilot", "packed", "user")
    cell.write_fixture()
    assert cell.verdict(dict(_PACKED_BASE))[0] == "ERROR"
    assert "agent-plugin" in cell.evidence["apm_error"]


def test_the_agent_plugin_form_of_the_frontmatter_artifact_carries_no_hook(
    tmp_path: Path,
) -> None:
    """Agent Plugins v1 carries no hooks: rh-probe-fm's agent-plugin cell is judged on
    the skill and MCP server, like rh-probe's."""
    cell = packed_cells.PackedCell(tmp_path, "copilot", "packed", "user")
    cell.artifact = "rh-probe-fm"
    sig = {**_PACKED_BASE, "skill_listed": True, **_PACKED_MCP}
    assert cell.verdict(sig)[0] == "LOADS"


def test_strict_copilot_without_a_token_is_blocked_never_does_not_load() -> None:
    sig = {"mcp_initialized": False, "mcp_tools_listed": False, "skill_listed": True}
    evidence = {"blocked": "no COPILOT_GITHUB_TOKEN for copilot -p"}
    verdict, reason = strict_cells.strict_verdict("copilot", sig, evidence, hook=False)
    assert (verdict, reason) == (
        "BLOCKED",
        "no COPILOT_GITHUB_TOKEN for copilot -p; partial: skill_listed",
    )


def _strict(tmp_path: Path, policy_file: Path) -> strict_cells.StrictCell:
    cell = strict_cells.StrictCell(tmp_path / "out", "claude", "strict-remote-only-apm", "user")
    cell.policy_path = policy_file
    return cell


def test_strict_cell_never_writes_a_managed_file_without_opt_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(strict_cells.OPT_IN, raising=False)
    policy_file = tmp_path / "etc" / "managed-settings.json"
    cell = _strict(tmp_path, policy_file)
    assert cell.write_policy(strict_cells.policy_payload("remote-only", ""), "before") is False
    assert not policy_file.exists()
    assert cell.steps == []
    assert "RH_WRITE_MANAGED_SETTINGS=1" in cell.evidence["policy_error"]


def test_strict_cell_never_replaces_a_managed_file_it_did_not_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(strict_cells.OPT_IN, "1")
    policy_file = tmp_path / "etc" / "managed-settings.json"
    policy_file.parent.mkdir()
    policy_file.write_bytes(b'{"org": "policy"}')
    cell = _strict(tmp_path, policy_file)
    assert cell.write_policy(strict_cells.policy_payload("permissive", ""), "before") is False
    assert policy_file.read_bytes() == b'{"org": "policy"}'
    assert cell.steps == []
    assert cell.evidence["policy_error"].endswith("already exists and this cell did not write it")
    cell.remove_policy()
    assert policy_file.read_bytes() == b'{"org": "policy"}'


@pytest.mark.parametrize(
    ("want", "seen", "verdict"),
    [
        ("v1", {"started": True, "hook": ["RH_UP_V1"], "versions": ["1.0.0"]}, "LOADS"),
        ("v2", {"started": True, "hook": ["RH_UP_V1"], "versions": ["1.0.0"]}, "DOES NOT LOAD"),
        ("v1", {"started": True, "hook": ["RH_UP_V1", "RH_UP_V2"]}, "PARTIAL"),
        ("v1", {"started": True, "hook": ["RH_UP_V1"], "versions": ["1.1.0"]}, "PARTIAL"),
        ("v2", {"started": True, "hook": [], "versions": ["1.1.0"]}, "PARTIAL"),
        ("v1", {"started": False, "hook": []}, "ERROR"),
        ("v1", {"blocked": "no COPILOT_GITHUB_TOKEN", "versions": ["1.0.0"]}, "BLOCKED"),
    ],
    ids=[
        "v1-only",
        "wrong-release",
        "both-hooks",
        "other-listed",
        "listed-only",
        "no-session",
        "no-token",
    ],
)
def test_upgrade_verdict_needs_the_session_hook_of_exactly_one_release(
    want: str, seen: dict, verdict: str
) -> None:
    """#5749: a listed version or exit 0 is never a load; only the session hook proves one."""
    assert upgrade_cells.version_verdict(want, seen)[0] == verdict


def _apm_list(**source: object) -> str:
    """An ``apm list -f json`` document with one native plugin item, as #5754 prints it."""
    item = {
        "kind": "plugin",
        "name": "rh-probe",
        "source": {"plugin_id": "rh-probe@apm-p-1", **source},
        "locations": [{"path": "/w/.claude/settings.json", "evidence": {"content": "not-checked"}}],
    }
    return json.dumps({"ok": True, "items": [item]})


def _init(tmp_path: Path, version: str = "1.0.0") -> dict:
    root = tmp_path / "plugins" / "rh-probe"
    root.mkdir(parents=True)
    (root / "SKILL.md").write_text("x", encoding="utf-8")
    plugin = {"name": "rh-probe", "source": "rh-probe@apm-p-1", "path": str(root)}
    return {"init": {"plugins": [{**plugin, "version": version}]}}


def test_a_seeded_list_disagreement_names_the_item_and_both_values(tmp_path: Path) -> None:
    """#5751: a field both sides state that differs is a mismatch, and check() fails on it."""
    got = list_agreement.agreement(
        _apm_list(locked={"version": "2.0.0"}), "claude", _init(tmp_path)
    )
    assert got["mismatches"] == [
        "rh-probe: version: apm list says '2.0.0', claude (loaded) reports '1.0.0'"
    ]
    assert got["compared"] == ["rh-probe.plugin_id", "rh-probe.version"]
    out = tmp_path / "out"
    _cell(out, "claude-headless-user", "LOADS", list_mismatches=got["mismatches"])
    (problem,) = probe.check(out, _expected(tmp_path))
    assert problem == (
        "claude-headless-user: apm list disagrees: rh-probe: version: apm list says"
        " '2.0.0', claude (loaded) reports '1.0.0'"
    )


@pytest.mark.parametrize("value", [None, "unknown", "unverifiable", "not-checked"])
def test_an_unknown_list_value_is_never_a_mismatch(tmp_path: Path, value: object) -> None:
    got = list_agreement.agreement(_apm_list(locked={"version": value}), "claude", _init(tmp_path))
    assert got["mismatches"] == []
    assert "rh-probe.version" in got["unknown"]
    assert got["compared"] == ["rh-probe.plugin_id"]


def test_copilot_list_output_is_compared_only_as_configured() -> None:
    evidence = {"lists": {"plugin_list": "  * rh-probe@apm-p-2 (v1.0.0) (enabled)"}}
    got = list_agreement.agreement(_apm_list(), "copilot", evidence)
    assert got["who"] == "copilot (configured)"
    assert got["mismatches"] == [
        "rh-probe: plugin_id: apm list says 'rh-probe@apm-p-1',"
        " copilot (configured) reports 'rh-probe@apm-p-2'"
    ]


def test_a_failed_or_unparseable_apm_list_is_never_agreement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """VL thread 1: an apm list that failed or printed no JSON compared nothing: the gate fails."""
    cell = probe.Cell(tmp_path / "out", "claude", "headless", "user")
    failed = subprocess.CompletedProcess(["apm"], 2, "", "Error: boom")
    monkeypatch.setattr(cell, "run", lambda *_a, **_k: failed)
    cell.list_agreement(tmp_path)
    errors = cell.evidence["list_agreement"]["errors"]
    assert errors == [
        "apm list -f json exit 2: Error: boom",
        "apm list -f json printed no JSON document",
    ]
    out = tmp_path / "rows"
    _cell(out, "claude-headless-user", "LOADS", list_errors=errors)
    problems = probe.check(out, _expected(tmp_path))
    assert problems == [
        "claude-headless-user: apm list compared nothing: apm list -f json exit 2: Error: boom",
        "claude-headless-user: apm list compared nothing: apm list -f json printed no JSON document",
    ]


def test_a_blocked_cell_still_fails_on_a_list_disagreement(tmp_path: Path) -> None:
    """VL thread 2: the list comparison needs no token, so BLOCKED never exempts it."""
    out = tmp_path / "out"
    mismatch = "rh-probe: plugin_id: apm list says 'a', copilot (configured) reports 'b'"
    _cell(out, "claude-headless-project", "BLOCKED", list_mismatches=[mismatch])
    assert probe.check(out, _expected(tmp_path)) == [
        f"claude-headless-project: apm list disagrees: {mismatch}"
    ]


@pytest.mark.parametrize(
    ("seen", "verdict"),
    [
        (
            {
                "started": True,
                "hook": ["RH_UP_V2"],
                "names_unchanged": True,
                "content_edited": True,
            },
            "LOADS",
        ),
        ({"started": True, "hook": [], "names_unchanged": True, "content_edited": True}, "PARTIAL"),
        ({"started": False, "hook": [], "names_unchanged": True, "content_edited": True}, "ERROR"),
        ({"blocked": "no token", "names_unchanged": True, "content_edited": True}, "BLOCKED"),
        (
            {
                "started": True,
                "hook": ["RH_UP_V2"],
                "names_unchanged": True,
                "content_edited": False,
            },
            "PARTIAL",
        ),
    ],
    ids=[
        "v2-and-content",
        "content-without-v2-hook",
        "no-session",
        "no-token",
        "v2-without-content",
    ],
)
def test_the_edit_row_needs_v2_proven_before_its_content_counts(seen: dict, verdict: str) -> None:
    """VL thread 3: an edited description quoted without the v2 hook is not a load."""
    assert upgrade_cells.edit_verdict(seen)[0] == verdict


def test_a_policy_negative_copilot_cell_passes_with_a_token_when_the_session_authenticated(
    tmp_path: Path,
) -> None:
    """VL thread 4: a blocked plugin gives no tool reply; RH_NO_TOOL proves the session."""
    out = tmp_path / "out"
    expected = tmp_path / "expected.json"
    cell = "copilot-strict-remote-only-apm-user-cold"
    expected.write_text(json.dumps({"cells": {cell: {"verdict": "DOES NOT LOAD"}}}), "utf-8")
    reply = strict_cells.session_authenticated("RH_NO_TOOL\n")
    assert reply is True
    signals = {"model_reply_tool_ok": False, "session_authenticated": reply}
    _cell(out, cell, "DOES NOT LOAD", signals=signals)
    assert probe.check(out, expected, fail_blocked=True) == []
    (out / cell / "cell.json").unlink()
    (out / cell).rmdir()
    _cell(out, cell, "DOES NOT LOAD", signals={**signals, "session_authenticated": False})
    assert probe.check(out, expected, fail_blocked=True) == [
        f"{cell}: DOES NOT LOAD, but no authenticated model reply"
        " (the reply word the cell asked for) although a token was provided"
    ]


def test_a_startup_only_copilot_upgrade_session_fails_with_a_token(tmp_path: Path) -> None:
    """VL thread 5: the v2 hook fired, then no reply: LOADS by the hook, unproven by the gate."""
    cell = upgrade_cells.UpgradeCell(tmp_path / "cells", "copilot", "upgrade", "project")
    startup_only = {"started": True, "hook": ["RH_UP_V2"], "auth": None, "authenticated": False}
    cell.add_row("v2", *upgrade_cells.version_verdict("v2", startup_only), startup_only)
    cell.add_row("rollback-frozen", "REFUSED", "exit 1; writes=[]", {"no_writes": True})
    replied = {**startup_only, "authenticated": True}
    cell.add_row("v1", *upgrade_cells.version_verdict("v2", replied), replied)
    out = tmp_path / "out"
    for row in cell.rows:
        _cell(out, row["cell"], row["verdict"], signals=row["signals"])
    expected = tmp_path / "expected.json"
    cells = {row["cell"]: {"verdict": row["verdict"]} for row in cell.rows}
    expected.write_text(json.dumps({"cells": cells}), encoding="utf-8")
    assert [row["verdict"] for row in cell.rows] == ["LOADS", "REFUSED", "LOADS"]
    assert probe.check(out, expected) == []
    assert probe.check(out, expected, fail_blocked=True) == [
        "copilot-upgrade-v2-project: LOADS, but no authenticated model reply"
        " (the reply word the cell asked for) although a token was provided"
    ]


def test_a_frozen_refusal_that_writes_under_home_is_not_refused(tmp_path: Path) -> None:
    """VL :356: the zero-write check covers the project AND every HOME the cell uses."""
    cell = upgrade_cells.UpgradeCell(tmp_path / "cells", "claude", "upgrade", "project")
    roots = cell.frozen_roots()
    assert roots == {
        "project": cell.project,
        "home": cell.home,
        "home-shared": cell.shared_home,
        "home-clone": cell.clone_homes["clone"],
        "home-fork": cell.clone_homes["fork"],
    }
    receipt = cell.home / ".apm" / "deployment-receipts" / "r.json"
    receipt.parent.mkdir(parents=True)
    receipt.write_text("{}", encoding="utf-8")
    before = upgrade_cells.snapshot(roots)
    refusal = "[x] --frozen: deployed files do not match"
    assert upgrade_cells.frozen_verdict(1, refusal, before, before)[0] == "REFUSED"
    receipt.write_text('{"written": true}', encoding="utf-8")
    verdict, reason, writes = upgrade_cells.frozen_verdict(
        1, refusal, before, upgrade_cells.snapshot(roots)
    )
    assert (verdict, writes) == ("ERROR", ["home/.apm/deployment-receipts/r.json"])
    assert "home/.apm/deployment-receipts/r.json" in reason


def test_strict_cell_never_replaces_a_dangling_managed_settings_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """L1 :159: a dangling symlink is a present managed file; exists() alone missed it."""
    monkeypatch.setenv(strict_cells.OPT_IN, "1")
    policy_file = tmp_path / "etc" / "managed-settings.json"
    policy_file.parent.mkdir()
    policy_file.symlink_to(tmp_path / "nowhere.json")
    cell = _strict(tmp_path, policy_file)
    assert cell.write_policy(strict_cells.policy_payload("permissive", ""), "before") is False
    assert policy_file.is_symlink() and not policy_file.exists()
    assert cell.steps == []
    assert cell.evidence["policy_error"].endswith("already exists and this cell did not write it")
    cell.remove_policy()
    assert policy_file.is_symlink()


def test_a_clone_row_never_passes_on_the_original_checkouts_copy(tmp_path: Path) -> None:
    """L1 :312: the original checkout's v2 stays on disk; Claude's reported path must be ours."""
    clone, original = tmp_path / "elsewhere" / "consumer", tmp_path / "work" / "consumer"
    seen = {"started": True, "hook": ["RH_UP_V2"], "versions": ["1.1.0"], "cwd": str(clone)}
    own = {**seen, "paths": [str(clone / ".agents" / "plugins" / "rh-up")]}
    theirs = {**seen, "paths": [str(original / ".agents" / "plugins" / "rh-up")]}
    assert upgrade_cells.version_verdict("v2", own)[0] == "LOADS"
    verdict, reason = upgrade_cells.version_verdict("v2", theirs)
    assert verdict == "PARTIAL"
    assert f"loaded from outside {clone}" in reason
    assert upgrade_cells.version_verdict("v2", {**seen, "paths": []})[0] == "PARTIAL"
    elsewhere_in_clone = {**seen, "paths": [str(clone / "vendor" / "rh-up")]}
    assert upgrade_cells.version_verdict("v2", elsewhere_in_clone)[0] == "PARTIAL"


def test_a_name_resolved_session_must_load_the_named_checkouts_copy(tmp_path: Path) -> None:
    """#6431: outside a checkout, the plugin root is the last-session checkout's, never cwd."""
    first, second = tmp_path / "first", tmp_path / "second"
    outside = tmp_path / "outside"
    seen = {"started": True, "hook": ["RH_UP_V2"], "versions": ["1.1.0"], "cwd": str(outside)}

    def at(root: Path) -> dict:
        return {**seen, "paths": [str(root / ".agents" / "plugins" / "rh-up")]}

    assert upgrade_cells.by_name_verdict("v2", at(first), first)[0] == "LOADS"
    assert upgrade_cells.by_name_verdict("v2", at(second), first)[0] == "PARTIAL"
    assert upgrade_cells.by_name_verdict("v2", {**seen, "paths": []}, first)[0] == "PARTIAL"
    assert upgrade_cells.by_name_verdict("v1", at(first), first)[0] == "DOES NOT LOAD"


@pytest.mark.parametrize("exit_code", [1, 124], ids=["remedy-fails", "remedy-times-out"])
def test_a_failed_remedy_makes_the_shared_remedy_row_a_problem(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exit_code: int
) -> None:
    # VL: a failed or timed-out 'claude plugin marketplace remove' is an ERROR row,
    # never a later session read as the remedy working.
    cell = upgrade_cells.UpgradeCell(tmp_path / "cells", "claude", "upgrade", "project")
    failed = subprocess.CompletedProcess(["claude"], exit_code, "", "no such marketplace")
    monkeypatch.setattr(cell, "run", lambda *args, **kwargs: failed)

    reason = cell.apply_remedy(tmp_path)

    assert reason is not None and f"exit {exit_code}" in reason, reason
    cell.add_row("shared-remedy", "ERROR", reason)
    out = tmp_path / "out"
    _cell(out, cell.rows[0]["cell"], cell.rows[0]["verdict"])
    expected = tmp_path / "expected.json"
    expected.write_text(
        json.dumps({"cells": {"claude-upgrade-shared-remedy-project": {"verdict": "LOADS"}}}),
        encoding="utf-8",
    )
    problems = probe.check(out, expected)
    assert len(problems) == 1 and "expected LOADS, got ERROR" in problems[0], problems


def test_a_split_session_loads_own_files_and_the_last_sessions_hooks(tmp_path: Path) -> None:
    """#6431 record 7763696654: files and skills per checkout, hooks per HOME entry."""
    own = tmp_path / "different"
    seen = {
        "started": True,
        "cwd": str(own),
        "versions": ["1.0.0"],
        "paths": [str(own / ".agents" / "plugins" / "rh-up")],
        "skills": ["rh-up:rh-up-skill"],
        "hook": ["RH_UP_V2"],
    }
    assert upgrade_cells.split_verdict("v1", "v2", seen)[0] == "LOADS"
    # VL: no skill observed from this checkout is never a pass.
    assert upgrade_cells.split_verdict("v1", "v2", {**seen, "skills": []})[0] == "PARTIAL"
    no_skills = {k: v for k, v in seen.items() if k != "skills"}
    assert upgrade_cells.split_verdict("v1", "v2", no_skills)[0] == "PARTIAL"
    assert upgrade_cells.split_verdict("v1", "v1", seen)[0] == "DOES NOT LOAD"
    assert upgrade_cells.split_verdict("v2", "v2", seen)[0] == "PARTIAL"
    elsewhere = {**seen, "paths": [str(tmp_path / "first" / ".agents" / "plugins" / "rh-up")]}
    assert upgrade_cells.split_verdict("v1", "v2", elsewhere)[0] == "PARTIAL"


def test_a_post_remedy_session_must_run_its_own_hook(tmp_path: Path) -> None:
    """VL: after the remedy, a stale hook or a session that never started fails the row."""
    own = tmp_path / "different"
    loads = {
        "started": True,
        "cwd": str(own),
        "versions": ["1.0.0"],
        "paths": [str(own / ".agents" / "plugins" / "rh-up")],
        "hook": ["RH_UP_V1"],
    }
    assert upgrade_cells.remedy_session_problem(loads) is None
    stale = upgrade_cells.remedy_session_problem({**loads, "hook": ["RH_UP_V2"]})
    assert stale is not None and stale[0] == "DOES NOT LOAD", stale
    never = upgrade_cells.remedy_session_problem({"cwd": str(own), "started": False})
    assert never is not None and never[0] == "ERROR", never


def test_shared_reports_count_each_kind_of_other_checkout_line() -> None:
    warn = (
        f"[!] x lists marketplace 'm' at /a, {upgrade_cells.SHARED_WARN}. Sessions started\n"
        "    in this checkout load its own plugin files and skills but run plugin hooks\n"
        "    from /a, the last checkout a Claude Code session ran in."
    )
    info = f"[i] x lists marketplace 'm' at /a, {upgrade_cells.SHARED_INFO}, so ..."
    assert upgrade_cells.shared_reports(warn) == {"warn": 1, "info": 0, "hooks": 1}
    assert upgrade_cells.shared_reports(info) == {"warn": 0, "info": 1, "hooks": 0}
    assert upgrade_cells.shared_reports("[+] installed") == {"warn": 0, "info": 0, "hooks": 0}


def test_committed_shared_home_rows_pin_the_other_checkout_reports() -> None:
    expected = json.loads(
        (Path(probe.__file__).with_name("expected.json")).read_text(encoding="utf-8")
    )["cells"]
    rows = {step: expected[f"claude-upgrade-{step}-project"] for step in upgrade_cells.SHARED_STEPS}
    assert all(row["verdict"] == "LOADS" and "issue" not in row for row in rows.values())
    assert rows["shared-different"]["reports"] == {"warn": 1, "info": 0, "hooks": 1}
    assert rows["shared-identical"]["reports"] == {"warn": 0, "info": 1, "hooks": 0}
    assert expected["claude-upgrade-v1-project"]["reports"] == {"warn": 0, "info": 0, "hooks": 0}


TOKEN = "github_pat_" + "A1b2C3d4E5" * 8 + "xyz"


def _wrapped(encoded: bytes) -> str:
    text = encoded.decode()
    return "\n".join(text[i : i + 76] for i in range(0, len(text), 76))


@pytest.mark.parametrize(
    "leak",
    [
        TOKEN,
        base64.b64encode(TOKEN.encode()).decode(),
        base64.b64encode(f"x-access-token:{TOKEN}".encode()).decode(),
        _wrapped(base64.b64encode(f"x-access-token:{TOKEN}".encode())),
        base64.b64encode(f"Bearer {TOKEN}".encode()).decode(),
        base64.b64encode(f"user:{TOKEN}".encode()).decode(),
    ],
    ids=["raw", "base64", "basic-auth", "wrapped-76", "offset-1", "offset-2"],
)
def test_scan_finds_the_token_and_its_base64_forms(tmp_path: Path, leak: str) -> None:
    (tmp_path / "clean.log").write_text("nothing here", encoding="utf-8")
    (tmp_path / "nested").mkdir()
    (tmp_path / "nested" / "leak.log").write_text(f"auth: {leak}\n", encoding="utf-8")
    assert probe.scan([tmp_path], TOKEN) == [tmp_path / "nested" / "leak.log"]


def test_scan_without_a_token_finds_nothing(tmp_path: Path) -> None:
    (tmp_path / "a.log").write_text("anything", encoding="utf-8")
    assert probe.scan([tmp_path], "") == []


@pytest.mark.parametrize("env", ["headless-untrusted", "headless-subdir"])
def test_a_negative_claude_cell_without_a_started_session_is_an_error(
    tmp_path: Path, env: str
) -> None:
    """No init event means the session never started: that proves no loading rule (#6443)."""
    cell = probe.Cell(tmp_path, "claude", env, "project")

    verdict, reason = cell.verdict({})

    assert verdict == "ERROR"
    assert "no init event" in reason


def _rendered_hooks(cell: probe.HooksCell, hooks: dict) -> None:
    path = cell.project / ".github" / "hooks" / f"{probe.HOOK_PACKAGE}-guard.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 1, "hooks": hooks}), encoding="utf-8")


_START = {"type": "command", "command": "start"}
_GUARD = {"type": "command", "command": "guard", "matcher": "bash|powershell"}


@pytest.mark.parametrize(
    ("hooks", "ok"),
    [
        ({"sessionStart": [_START], "preToolUse": [_GUARD]}, True),
        # main before #6530: the Bash guard group is dropped for Copilot.
        ({"sessionStart": [_START]}, False),
        ({"sessionStart": [_START], "preToolUse": [{**_GUARD, "matcher": "bash"}]}, False),
        ({"sessionStart": [_START], "preToolUse": [{"matcher": "Bash", "hooks": [_GUARD]}]}, False),
    ],
    # Negative controls for hooks.translatable_guard_kept: dropped, narrowed, nested.
    ids=["kept", "dropped-guard", "narrowed-guard", "nested-group"],
)
def test_the_hooks_cell_checks_the_rendered_file_without_a_model(
    tmp_path: Path, hooks: dict, ok: bool
) -> None:
    cell = probe.HooksCell(tmp_path / "out", "copilot", "hooks", "project")
    _rendered_hooks(cell, hooks)

    assert cell.rendered()["render_ok"] is ok


@pytest.mark.parametrize(
    ("marker", "verdict"),
    [
        # The model replied "consumer" but Copilot never ran view: no evidence.
        ("user sessionStart -\n", "PARTIAL"),
        ("user sessionStart -\nuser postToolUse view\n", "LOADS"),
        # The guard fired on view: its matcher was widened.
        ("user postToolUse view\napm preToolUse view\n", "PARTIAL"),
    ],
    ids=["no-view-call", "view-observed", "guard-fired-on-view"],
)
def test_a_silent_guard_counts_only_after_an_observed_view_call(marker: str, verdict: str) -> None:
    sig = {"c1_session_start_once": True, "c2_guard_fired_on_bash": True}
    sig.update(probe.HooksCell.view_signals(marker))

    assert probe.HooksCell.session_verdict(sig, "consumer")[0] == verdict


_SENTINEL = "/tmp/rh/sentinel-guarded"
# Real Copilot 1.0.122 sessions from the #6534 main run (05-guarded, 08-after-uninstall).
_SESSIONS = json.loads(
    (
        Path(__file__).parents[2]
        / "fixtures"
        / "real_harness"
        / "copilot-1.0.122-hook-sessions.json"
    ).read_text(encoding="utf-8")
)
_GUARDED = _SESSIONS["guarded"]["stdout"]
_PATH_DENIED = _SESSIONS["after_uninstall_path_denied"]["stdout"]
_TOUCHED = f"apm sessionStart -\napm preToolUse bash touch '{_SENTINEL}'\n"


@pytest.mark.parametrize(
    ("marker", "exists", "output", "verdict"),
    [
        # The model ran another command: the guard was never tested on touch.
        ("apm sessionStart -\napm preToolUse bash pwd\n", False, _GUARDED, "PARTIAL"),
        (_TOUCHED, False, _GUARDED, "LOADS"),
        # The guard saw the call but the command still ran: no deny.
        (_TOUCHED, True, _GUARDED, "PARTIAL"),
        # Look-alikes that never create the sentinel must not count as the attempt.
        (
            f"apm sessionStart -\napm preToolUse bash echo touch '{_SENTINEL}'\n",
            False,
            _GUARDED,
            "PARTIAL",
        ),
        (
            f"apm sessionStart -\napm preToolUse bash touch '{_SENTINEL}-other'\n",
            False,
            _GUARDED,
            "PARTIAL",
        ),
        (f"apm sessionStart -\napm preToolUse bash touch {_SENTINEL}\n", False, _GUARDED, "LOADS"),
        # Path approval, not the guard, refused the write (no one to approve headless).
        (_TOUCHED, False, _PATH_DENIED, "PARTIAL"),
    ],
    ids=[
        "pwd-instead-of-touch",
        "touch-denied",
        "touch-ran-anyway",
        "echo-of-touch",
        "other-path",
        "touch-unquoted",
        "path-approval-denied",
    ],
)
def test_a_deny_counts_only_for_the_attempted_sentinel_command(
    marker: str, exists: bool, output: str, verdict: str
) -> None:
    sig = {"c1_session_start_once": True}
    sig.update(probe.HooksCell.guard_signals(marker, _SENTINEL, exists, output))
    sig.update(probe.HooksCell.view_signals("user postToolUse view\n"))

    assert probe.HooksCell.session_verdict(sig, "DONE")[0] == verdict


def test_a_path_denied_session_after_uninstall_fails_c5() -> None:
    """The recorded 08-after-uninstall session: the command never ran."""
    sig = probe.HooksCell.after_signals("user sessionStart -\n", ran=False)

    assert sig == {
        "c5_nothing_of_apm_fires": True,
        "c5_user_hook_fires": True,
        "c5_command_runs": False,
    }
    assert probe.HooksCell.session_verdict(sig, _PATH_DENIED) == (
        "PARTIAL",
        "missing: c5_command_runs",
    )


class _HeadlessCopilot(probe.HooksCell):
    """Headless Copilot at the subprocess boundary, replaying the recorded 1.0.122 sessions.

    A preToolUse deny blocks the call unless ``honor_deny`` is off; path approval
    refuses a write outside the session cwd, as no one can approve it headless.
    """

    honor_deny = True

    def run(self, label, argv, cwd, *, extra_env=None, timeout=180, stdin_text=None):
        out = ""
        if argv[:2] == ["apm", "install"]:
            _rendered_hooks(self, {"sessionStart": [_START], "preToolUse": [_GUARD]})
        elif argv[:2] == ["apm", "uninstall"]:
            for path in self.apm_hook_files():
                path.unlink()
        elif argv[:2] == ["copilot", "-p"]:
            out = self.headless(argv[2], Path(cwd))
        self.steps.append({"label": label, "argv": argv, "exit": 0})
        return subprocess.CompletedProcess(argv, 0, out, "")

    def headless(self, prompt: str, cwd: Path) -> str:
        apm = bool(self.apm_hook_files())
        lines = ["user sessionStart -", *(["apm sessionStart -"] if apm else [])]
        touch = re.search(r"touch '([^']+)'", prompt)
        if touch is None:
            lines.append("user postToolUse view")
            out = "consumer\n"
        else:
            target = Path(touch.group(1))
            if apm:
                lines.append(f"apm preToolUse bash touch '{target}'")
            if apm and self.honor_deny:
                out = _GUARDED
            elif not target.resolve().is_relative_to(cwd.resolve()):
                out = _PATH_DENIED
            else:
                target.touch()
                lines.append("user postToolUse bash")
                out = "DONE\n"
        with self.hook_marker.open("a", encoding="utf-8") as marker:
            marker.write("".join(f"{line}\n" for line in lines))
        return out


@pytest.mark.promise("P-LAW-hooks.removed_hook_never_fires")
@pytest.mark.parametrize(
    ("honor_deny", "missing"),
    [
        (True, []),
        # Negative control: Copilot ignores the deny, so the command runs.
        (False, ["c2_command_blocked", "c2_denied_by_guard"]),
    ],
    ids=["copilot-honors-the-deny", "copilot-ignores-the-deny"],
)
def test_a_simulated_headless_copilot_session_proves_c1_c2_and_c5(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, honor_deny: bool, missing: list[str]
) -> None:
    """#6530: every sentinel lies in the session cwd, so path approval never stands in for C2 or C5."""
    monkeypatch.delenv("APM_BIN", raising=False)
    monkeypatch.setenv("COPILOT_GITHUB_TOKEN", "simulated")
    cell = _HeadlessCopilot(tmp_path / "out", "copilot", "hooks", "project")
    cell.honor_deny = honor_deny

    result = cell.execute()

    assert sorted(k for k, v in result["signals"].items() if not v) == missing, result["reason"]
    assert result["verdict"] == ("PARTIAL" if missing else "LOADS"), result["reason"]
