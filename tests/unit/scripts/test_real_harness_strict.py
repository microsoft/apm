"""Strict-mode real-harness cells (#5750): naming, verdicts and the managed-file guard."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.real_harness import probe, strict
from scripts.real_harness.strict import StrictRun, strict_cells

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-ci-validation-topology")]

EXPECTED = json.loads(
    (Path(probe.__file__).with_name("expected.json")).read_text(encoding="utf-8")
)["cells"]


def test_expected_json_holds_every_strict_cell_for_claude_and_copilot() -> None:
    committed = {cell for cell in EXPECTED if "-strict-" in cell}
    lane = {cell for harness in probe.HARNESSES for cell in strict_cells(harness)}
    assert committed == lane
    assert len(lane) == 2 * 3 * 2 * 2 * 2


def test_every_vendor_positive_control_is_expected_to_load() -> None:
    controls = {
        cell: row for cell, row in EXPECTED.items() if "-strict-" in cell and "-vendor-" in cell
    }
    assert controls
    assert {row["verdict"] for row in controls.values()} == {"LOADS"}


def _world(tmp_path: Path, harness: str = "claude") -> StrictRun:
    return StrictRun(tmp_path, harness, "remote-only", "project")


def _claude_session(*, apm: bool, vendor: bool) -> dict:
    plugins, skills = [], []
    if apm:
        plugins.append(probe.PLUGIN)
        skills.append(f"{probe.PLUGIN}:{probe.SKILL}")
    if vendor:
        plugins.append(strict.VENDOR_PLUGIN)
        skills.append(f"{strict.VENDOR_PLUGIN}:{strict.VENDOR_SKILL}")
    return {"init_plugins": plugins, "init_skills": skills, "started": True}


@pytest.mark.parametrize(
    ("apm", "vendor", "apm_verdict", "vendor_verdict"),
    [
        (True, True, "LOADS", "LOADS"),
        (False, True, "DOES NOT LOAD", "LOADS"),
        (False, False, "ERROR", "DOES NOT LOAD"),
    ],
    ids=["both-load", "apm-red-with-control", "control-down-proves-nothing"],
)
def test_the_apm_cell_counts_only_next_to_a_loading_vendor_control(
    tmp_path: Path, apm: bool, vendor: bool, apm_verdict: str, vendor_verdict: str
) -> None:
    world = _world(tmp_path)
    world.records["sessions"]["cold"] = _claude_session(apm=apm, vendor=vendor)
    assert world.verdict("apm", "cold")[0] == apm_verdict
    assert world.verdict("vendor", "cold")[0] == vendor_verdict


def test_a_listed_plugin_without_its_skill_is_not_a_load(tmp_path: Path) -> None:
    world = _world(tmp_path)
    session = _claude_session(apm=True, vendor=True)
    session["init_skills"] = [s for s in session["init_skills"] if probe.PLUGIN + ":" not in s]
    world.records["sessions"]["warm"] = session
    assert world.verdict("apm", "warm")[0] == "DOES NOT LOAD"


def test_copilot_without_a_token_is_blocked_never_passed(tmp_path: Path) -> None:
    world = _world(tmp_path, "copilot")
    world.records["sessions"]["cold"] = {"blocked": "no COPILOT_GITHUB_TOKEN for a Copilot session"}
    assert world.verdict("apm", "cold")[0] == "BLOCKED"
    assert world.verdict("vendor", "cold")[0] == "BLOCKED"


def test_remote_only_allows_only_the_vendor_git_marketplace(tmp_path: Path) -> None:
    world = _world(tmp_path)
    url = "http://127.0.0.1:1234/rh-vendor.git"
    assert world.policy_payload(url) == {"strictKnownMarketplaces": [{"source": "git", "url": url}]}


def test_managed_disabled_turns_off_exactly_the_keys_apm_wrote(tmp_path: Path) -> None:
    world = StrictRun(tmp_path, "claude", "managed-disabled", "project")
    enabled = {f"{probe.PLUGIN}@apm-p-1234": True, "other@x": True}
    settings = world.project / ".claude" / "settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text(json.dumps({"enabledPlugins": enabled}), encoding="utf-8")
    assert world.policy_payload("http://unused") == {
        "enabledPlugins": {f"{probe.PLUGIN}@apm-p-1234": False}
    }


def test_a_leaked_managed_file_fails_every_cell_and_is_left_for_the_next_world(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    leaked = tmp_path / "etc" / "managed-settings.json"
    leaked.parent.mkdir()
    leaked.write_text("{}", encoding="utf-8")
    monkeypatch.setitem(strict.MANAGED, "claude", leaked)
    empty = tmp_path / "empty-path"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    results = StrictRun(tmp_path / "out", "claude", "permissive", "user").execute()
    assert [row["cell"] for row in results] == [
        f"claude-strict-permissive-{route}-user-{cache}"
        for route in strict.ROUTES
        for cache in strict.CACHES
    ]
    assert {row["verdict"] for row in results} == {"ERROR"}
    assert "exists before the world starts" in results[0]["reason"]
    assert leaked.exists()
