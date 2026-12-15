"""Strict-mode real-harness cells (#5750): naming, verdicts and the managed-file guard."""

from __future__ import annotations

import json
import re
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
    # Claude: 3 policies + 4 allowlist policies; Copilot: 3 (its allowlist is unverified).
    assert len(strict_cells("claude")) == 7 * 2 * 2 * 2
    assert len(strict_cells("copilot")) == 3 * 2 * 2 * 2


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
    monkeypatch.setattr(strict, "host_refusal", lambda: None)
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


def test_a_world_of_errors_fails_the_lane_and_never_passes_vacuously(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    leaked = tmp_path / "managed-settings.json"
    leaked.write_text("{}", encoding="utf-8")
    monkeypatch.setitem(strict.MANAGED, "claude", leaked)
    monkeypatch.setattr(strict, "host_refusal", lambda: None)
    monkeypatch.setenv("PATH", str(tmp_path))
    out = tmp_path / "out"
    results = StrictRun(out, "claude", "permissive", "user").execute()
    expected = tmp_path / "expected.json"
    rows = {row["cell"]: EXPECTED[row["cell"]] for row in results}
    expected.write_text(json.dumps({"cells": rows}), encoding="utf-8")
    problems = probe.check(out, expected)
    assert len(problems) == len(results) == 4
    assert all("got ERROR" in problem for problem in problems)


@pytest.mark.parametrize(
    ("env", "allowed"),
    [
        ({}, False),
        ({"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "self-hosted"}, False),
        ({"GITHUB_ACTIONS": "true"}, False),
        ({"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted"}, True),
        ({strict.DEV_OVERLAY_ENV: "1"}, False),
    ],
    ids=["local", "self-hosted", "unknown-runner", "github-hosted", "dev-without-overlay"],
)
def test_root_owned_policies_are_written_only_on_an_ephemeral_runner(
    env: dict[str, str], allowed: bool
) -> None:
    assert (
        strict.host_refusal(env, mountinfo="22 1 0:1 / / rw - ext4 /dev/vdb rw") is None
    ) == allowed


def test_the_dev_overlay_opt_in_needs_an_etc_overlay_in_this_namespace() -> None:
    overlay = "40 22 0:50 / /etc rw,relatime - overlay overlay rw,lowerdir=/etc"
    assert strict._etc_is_private_overlay(overlay)
    assert not strict._etc_is_private_overlay("22 1 0:1 / / rw - ext4 /dev/vdb rw")


def test_off_an_ephemeral_runner_every_cell_skips_and_sudo_never_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.delenv(strict.DEV_OVERLAY_ENV, raising=False)

    def no_process(*args: object, **kwargs: object) -> None:
        raise AssertionError(f"a process ran on a refused host: {args}")

    monkeypatch.setattr(strict.subprocess, "run", no_process)
    out = tmp_path / "out"
    results = StrictRun(out, "claude", "remote-only", "project").execute()
    assert {row["verdict"] for row in results} == {"SKIPPED"}
    assert "ephemeral GitHub-hosted runner" in results[0]["reason"]
    expected = tmp_path / "expected.json"
    rows = {row["cell"]: EXPECTED[row["cell"]] for row in results}
    expected.write_text(json.dumps({"cells": rows}), encoding="utf-8")
    assert len(probe.check(out, expected)) == 4


def test_a_hypothesis_row_is_never_credited(tmp_path: Path) -> None:
    cell = "copilot-strict-permissive-apm-project-cold"
    assert EXPECTED[cell]["basis"] == "plugin-list"
    expected = tmp_path / "expected.json"
    expected.write_text(json.dumps({"cells": {cell: EXPECTED[cell]}}), encoding="utf-8")
    for verdict, bucket in (("LOADS", "unobserved"), ("BLOCKED", "blocked")):
        out = tmp_path / verdict
        (out / cell).mkdir(parents=True)
        payload = {"cell": cell, "verdict": verdict, "reason": "fixture"}
        (out / cell / "cell.json").write_text(json.dumps(payload), encoding="utf-8")
        assert probe.check(out, expected) == []
        counts = json.loads((out / "cells.json").read_text(encoding="utf-8"))
        assert (counts["passed"], counts["known_red"], counts[bucket]) == (0, 0, 1)
    assert not probe.creditable(EXPECTED[cell])


def test_every_copilot_strict_row_is_a_hypothesis_and_every_claude_row_is_observed() -> None:
    rows = {cell: row for cell, row in EXPECTED.items() if "-strict-" in cell}
    assert {row.get("basis") for cell, row in rows.items() if cell.startswith("copilot-")} == {
        "plugin-list"
    }
    assert all(probe.creditable(row) for cell, row in rows.items() if cell.startswith("claude-"))


def test_remote_only_is_known_red_and_managed_disabled_is_the_expected_verdict() -> None:
    for cell, row in EXPECTED.items():
        if "-strict-remote-only-apm-" in cell:
            assert (row["verdict"], row.get("issue")) == ("DOES NOT LOAD", 6411)
        if "-strict-managed-disabled-apm-" in cell:
            assert row["verdict"] == "DOES NOT LOAD"
            assert "issue" not in row


def test_the_known_red_list_is_exactly_the_tracked_expectations_and_only_shrinks() -> None:
    listed = json.loads(probe.KNOWN_RED.read_text(encoding="utf-8"))["cells"]
    assert listed == {cell: row["issue"] for cell, row in EXPECTED.items() if row.get("issue")}
    assert probe.known_red_growth(listed, None) == []
    smaller = dict(list(listed.items())[1:])
    assert probe.known_red_growth(smaller, listed) == []
    (added,) = probe.known_red_growth(listed, smaller)
    assert added.startswith(f"{next(iter(listed))}: known-red cell added")


@pytest.mark.parametrize(
    ("policy", "scope", "entry"),
    [
        ("allow-dir-exact", "project", "directory-abs"),
        ("allow-dir-exact", "user", "directory-abs"),
        ("allow-dir-pattern", "project", "pattern-abs"),
        ("allow-as-written", "project", "as-written"),
        ("allow-pattern-miss", "user", "miss"),
    ],
)
def test_an_allowlist_policy_adds_one_entry_for_apms_directory(
    tmp_path: Path, policy: str, scope: str, entry: str
) -> None:
    world = StrictRun(tmp_path, "claude", policy, scope)
    folder = world.apm_marketplace_dir()
    settings = world.settings_path()
    settings.parent.mkdir(parents=True, exist_ok=True)
    written = {"source": "directory", "path": "./.agents/plugins"}
    settings.write_text(
        json.dumps({"extraKnownMarketplaces": {"apm-p-1": {"source": written}}}), encoding="utf-8"
    )
    url = "http://127.0.0.1:1/rh-vendor.git"
    vendor, extra = world.policy_payload(url)["strictKnownMarketplaces"]
    assert vendor == {"source": "git", "url": url}
    if entry == "directory-abs":
        assert extra == {"source": "directory", "path": str(folder)}
    elif entry == "pattern-abs":
        assert re.fullmatch(extra["pathPattern"], str(folder))
    elif entry == "as-written":
        assert extra == written
    else:
        assert not re.search(extra["pathPattern"], str(folder))


def test_allowlist_expectations_load_except_the_relative_path_and_the_negative_control() -> None:
    for cell, row in EXPECTED.items():
        if "-strict-allow-" not in cell or "-apm-" not in cell:
            continue
        refused = "-allow-pattern-miss-" in cell or "-allow-as-written-apm-project-" in cell
        assert row["verdict"] == ("DOES NOT LOAD" if refused else "LOADS"), cell
        assert "issue" not in row and probe.creditable(row)


def test_an_allowlist_cell_names_the_running_claude_version(tmp_path: Path) -> None:
    world = StrictRun(tmp_path, "claude", "allow-dir-pattern", "project")
    session = _claude_session(apm=False, vendor=True)
    world.records["sessions"]["cold"] = {**session, "claude_version": "2.1.323"}
    row = world.finish_cell("apm", "cold", "2.1.323 (Claude Code)")
    assert row["verdict"] == "DOES NOT LOAD"
    assert row["reason"].endswith("(claude 2.1.323)")
