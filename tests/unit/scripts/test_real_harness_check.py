"""The real-harness verdict gate (expected.json is a red-first oracle and the
expected cell set), its launcher, and the token scan."""

from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest

from scripts.real_harness import probe
from scripts.real_harness.deploy import deploy_cells
from scripts.real_harness.strict import strict_cells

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


def _counts(out: Path) -> dict:
    return json.loads((out / "cells.json").read_text(encoding="utf-8"))


def test_matching_and_blocked_cells_pass(tmp_path: Path) -> None:
    out = tmp_path / "out"
    _cell(out, "claude-headless-user", "LOADS")
    _cell(out, "claude-headless-project", "BLOCKED")
    assert probe.check(out, _expected(tmp_path)) == []
    counts = _counts(out)
    assert (counts["executed"], counts["passed"], counts["blocked"]) == (2, 1, 1)
    assert probe.cells_line(out) == (
        "[i] cells: expected 2, executed 2, passed 1, known-red 0, blocked 1"
    )


def test_missing_expected_cell_fails_and_never_counts_as_passed(tmp_path: Path) -> None:
    out = tmp_path / "out"
    _cell(out, "claude-headless-user", "LOADS")
    assert probe.check(out, _expected(tmp_path)) == [
        "claude-headless-project: expected PARTIAL, but the run has no cell.json for it"
    ]
    counts = _counts(out)
    assert counts["missing"] == ["claude-headless-project"]
    assert (counts["expected"], counts["executed"], counts["passed"]) == (2, 1, 1)
    assert counts["ok"] is False


def test_run_that_produced_no_cells_fails(tmp_path: Path) -> None:
    out = tmp_path / "never-written"
    problems = probe.check(out, _expected(tmp_path))
    assert problems[0] == "no expected cell ran (2 expected)"
    assert len(problems) == 3
    assert _counts(out)["executed"] == 0


def test_expected_cell_set_is_scoped_to_the_checked_harness(tmp_path: Path) -> None:
    out = tmp_path / "out"
    expected = tmp_path / "expected.json"
    cells = {"claude-headless-user": {"verdict": "LOADS"}, "pi-normal-user": {"verdict": "LOADS"}}
    expected.write_text(json.dumps({"cells": cells}), encoding="utf-8")
    _cell(out, "pi-normal-user", "LOADS")
    assert probe.check(out, expected, harnesses=("pi",)) == []
    assert _counts(out)["expected"] == 1
    (problem,) = probe.check(out, expected)
    assert problem.startswith("claude-headless-user: expected LOADS, but the run has no")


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
    _cell(out, "claude-headless-user", "LOADS")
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
        for env in probe.ENVS + probe.DIAG_ENVS + probe.COLLISION_ENVS
        for scope in probe.SCOPES
    }
    known |= {cell for harness in probe.HARNESSES for cell in deploy_cells(harness)}
    known |= {cell for harness in probe.HARNESSES for cell in strict_cells(harness)}
    known |= {probe.j29_cell(harness) for harness in probe.J29_NODES}
    assert set(expected) <= known
    assert {row["verdict"] for row in expected.values()} <= {
        "LOADS",
        "PARTIAL",
        "DOES NOT LOAD",
        "REFUSED",
    }


def test_cells_start_apm_through_the_launcher_not_apm_bin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    binary = tmp_path / "apm"
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    binary.chmod(0o755)
    monkeypatch.delenv("APM_TEST_VENV", raising=False)
    monkeypatch.setenv("APM_BIN", str(tmp_path / "ignored"))
    monkeypatch.setenv("APM_BINARY_PATH", str(binary))
    probe.apm_argv.cache_clear()
    try:
        assert probe.apm_argv() == (str(binary.resolve()),)
    finally:
        probe.apm_argv.cache_clear()


def test_run_fails_closed_before_any_cell_without_a_shipped_apm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "out"
    monkeypatch.delenv("APM_TEST_VENV", raising=False)
    monkeypatch.setenv("APM_BINARY_PATH", str(tmp_path / "missing-apm"))
    argv = ["probe.py", "run", "--harness", "pi", "--out", str(out)]
    monkeypatch.setattr("sys.argv", argv)
    probe.apm_argv.cache_clear()
    try:
        assert probe.main() == 1
    finally:
        probe.apm_argv.cache_clear()
    assert "[x] cannot start the shipped apm command" in capsys.readouterr().out
    assert not out.exists()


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
