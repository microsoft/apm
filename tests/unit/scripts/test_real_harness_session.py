"""J29's harness session helper and lane cell (#5749): a listing is never a load."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.real_harness import probe, session

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-ci-validation-topology")]

LISTED = "[i] listed rh-upgrade 1.0.0"
SKILL = "[i] skill rh-upgrade:rh-upgrade-skill"
MARKER = "[i] marker RH_J29_V1"


@pytest.mark.parametrize(
    ("lines", "expected"),
    [
        ([LISTED, SKILL, MARKER], "[i] loaded rh-upgrade 1.0.0"),
        ([LISTED], "[!] rh-upgrade not loaded"),
        ([LISTED, SKILL], "[!] rh-upgrade not loaded"),
        ([LISTED, MARKER], "[!] rh-upgrade not loaded"),
        ([SKILL, MARKER], "[!] rh-upgrade not loaded"),
    ],
    ids=["all-signals", "listed-only", "no-hook", "no-skill", "not-listed"],
)
def test_claude_loads_only_when_listed_with_its_skill_and_its_hook(
    lines: list[str], expected: str
) -> None:
    assert session._verdict(lines, "rh-upgrade", "claude") == [expected]


def test_copilot_loads_only_when_the_plugin_hook_fired() -> None:
    assert session._verdict([MARKER], "rh-upgrade", "copilot") == ["[i] loaded rh-upgrade"]
    assert session._verdict([], "rh-upgrade", "copilot") == ["[!] rh-upgrade not loaded"]


def test_copilot_without_a_token_is_blocked_and_never_exits_zero(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("COPILOT_GITHUB_TOKEN", raising=False)
    monkeypatch.delenv(session.TOKEN_ENV, raising=False)
    monkeypatch.chdir(tmp_path)
    code = session.main(["--harness", "copilot", "--plugin", "rh-upgrade"])
    assert code == session.BLOCKED_EXIT != 0
    assert capsys.readouterr().out.startswith("[!] BLOCKED")


def test_the_harness_is_never_found_on_path(tmp_path: Path) -> None:
    with pytest.raises(SystemExit, match="RH_HARNESS_BIN is not set"):
        session.harness_binary("claude", {"PATH": str(tmp_path)})
    with pytest.raises(SystemExit, match="no pinned claude CLI"):
        session.harness_binary("claude", {session.BIN_ENV: str(tmp_path)})


def test_the_copilot_token_alias_never_reaches_a_harness_or_apm_child(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(session.TOKEN_ENV, "secret-value")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
    env = session._env(tmp_path / "marker.txt")
    assert session.TOKEN_ENV not in env
    assert "HTTPS_PROXY" not in env
    assert env[session.MARKER_ENV] == str(tmp_path / "marker.txt")


def test_the_j29_cell_is_blocked_without_a_copilot_token_and_runs_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("COPILOT_GITHUB_TOKEN", raising=False)
    monkeypatch.setattr(probe.shutil, "which", lambda name: f"/pins/{name}")

    def no_run(*args: object, **kwargs: object) -> None:
        raise AssertionError("the journey ran without a token")

    monkeypatch.setattr(probe.subprocess, "run", no_run)
    row = probe.run_j29("copilot", tmp_path)
    assert (row["cell"], row["verdict"]) == ("copilot-j29-upgrade-rollback-project", "BLOCKED")
    written = json.loads((tmp_path / row["cell"] / "cell.json").read_text(encoding="utf-8"))
    assert written["verdict"] == "BLOCKED"


def test_a_missing_pinned_cli_fails_the_j29_cell(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(probe.shutil, "which", lambda name: None)
    row = probe.run_j29("claude", tmp_path)
    assert row["verdict"] == "ERROR"
    assert row["reason"] == "pinned claude CLI not found on PATH"


def test_expected_json_holds_the_j29_cell_of_each_harness() -> None:
    expected = json.loads(
        (Path(probe.__file__).with_name("expected.json")).read_text(encoding="utf-8")
    )["cells"]
    for harness in probe.J29_NODES:
        assert expected[probe.j29_cell(harness)]["verdict"] == "LOADS"
