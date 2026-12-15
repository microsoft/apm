"""The apm list cross-check oracle of the real-harness lane (#5751)."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from scripts.real_harness import crosscheck, probe
from scripts.real_harness.crosscheck import Report

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-ci-validation-topology")]

BODY = b"---\nname: s\n---\n"


def _world(tmp_path: Path, *, content: str = "matches", version: str | None = "1.0.0"):
    root = tmp_path / "project"
    skill = root / ".agents" / "skills" / "s"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_bytes(BODY)
    recorded = {".agents/skills/s/SKILL.md": hashlib.sha256(BODY).hexdigest()}
    listing = {
        "items": [
            {
                "kind": "skill",
                "name": "s",
                "scope": "project",
                "source": {"locked": {"version": version}} if version else {},
                "locations": [
                    {
                        "path": str(skill),
                        "targets": ["copilot", "claude"],
                        "evidence": {"present": "yes", "content": content, "content_check": "walk"},
                    }
                ],
            }
        ]
    }
    return root, skill, recorded, listing


def _run(listing, report, root, recorded, harness="copilot"):
    return crosscheck.crosscheck(listing, harness, [report], root, recorded)


def test_agreeing_world_compares_path_and_digest_and_every_control_goes_red(
    tmp_path: Path,
) -> None:
    root, skill, recorded, listing = _world(tmp_path)
    result = _run(listing, Report("skill", "s", "configured", str(skill)), root, recorded)
    assert crosscheck.problems(result, "w") == []
    assert result["compared"] == 2
    assert result["abstained"]["version"] == ["skill s (project): the harness states none"]
    assert {c["field"]: c["red"] for c in result["controls"]} == {"path": True, "digest": True}


@pytest.mark.parametrize("field", ["path", "version", "digest"])
def test_a_seeded_disagreement_fails_naming_the_item_and_both_values(
    tmp_path: Path, field: str
) -> None:
    root, skill, recorded, listing = _world(tmp_path)
    report = Report("plugin" if field == "version" else "skill", "s", "loaded", str(skill), "1.0.0")
    if field == "path":
        report = Report("skill", "s", "loaded", str(root / ".claude" / "skills" / "s"))
    elif field == "version":
        listing["items"][0]["kind"] = "plugin"
        report = Report("plugin", "s", "loaded", str(skill), "2.0.0")
    else:
        (skill / "SKILL.md").write_bytes(BODY + b"edited after install\n")
    (problem,) = crosscheck.problems(_run(listing, report, root, recorded, "claude"), "w")
    assert problem.startswith(
        f"w: {('plugin' if field == 'version' else 'skill')} s (project) {field}"
    )
    if field == "path":
        assert str(skill) in problem and str(root / ".claude" / "skills" / "s") in problem
    elif field == "version":
        assert "apm list says 1.0.0" in problem and "says 2.0.0" in problem
    else:
        actual = crosscheck.disk_digest(skill)
        locked = crosscheck.lock_digest(skill, root, recorded)
        assert f"matches (lock {locked})" in problem and actual in problem


@pytest.mark.parametrize("content", ["unverifiable", "not-checked"])
def test_unknown_or_unverifiable_is_never_a_mismatch_and_proves_nothing(
    tmp_path: Path, content: str
) -> None:
    root, _skill, recorded, listing = _world(tmp_path, content=content)
    report = Report("skill", "s", "configured", str(root / "elsewhere"), "9.9.9")
    result = _run(listing, report, root, recorded)
    assert result["mismatches"] == []
    assert crosscheck.problems(result, "w") == [
        "w: no field was comparable, so the cross-check proved nothing"
    ]


def test_a_harness_path_outside_the_deploy_root_fails_instead_of_abstaining(
    tmp_path: Path,
) -> None:
    root, skill, recorded, listing = _world(tmp_path)
    outside = tmp_path / "outside" / "s"
    outside.mkdir(parents=True)
    (outside / "SKILL.md").write_bytes(BODY)
    skill.rename(tmp_path / "moved")
    os.symlink(outside, skill)
    result = _run(listing, Report("skill", "s", "configured", str(skill)), root, recorded)
    (row,) = result["mismatches"]
    assert row["field"] == "digest"
    assert "resolves outside the deploy root" in row["reason"]


def test_a_symlink_inside_the_root_fails_instead_of_abstaining(tmp_path: Path) -> None:
    root, skill, recorded, listing = _world(tmp_path)
    (skill / "SKILL.md").rename(root / "real.md")
    os.symlink(root / "real.md", skill / "SKILL.md")
    result = _run(listing, Report("skill", "s", "configured", str(skill)), root, recorded)
    (row,) = result["mismatches"]
    assert "symlink the lock does not record" in row["reason"]


def test_a_configured_only_world_is_never_credited_as_loaded(tmp_path: Path) -> None:
    root, skill, recorded, listing = _world(tmp_path)
    configured = _run(listing, Report("skill", "s", "configured", str(skill)), root, recorded)
    assert configured["compared"] == 2
    assert crosscheck.loaded_items(configured) == set()
    loaded = _run(listing, Report("skill", "s", "loaded", str(skill)), root, recorded, "claude")
    assert crosscheck.loaded_items(loaded) == {"skill s (project)"}


def test_a_seeded_control_that_stays_green_fails_the_world() -> None:
    result = {
        "compared": 1,
        "mismatches": [],
        "controls": [{"field": "path", "item": "x", "red": False, "detail": "no change"}],
    }
    assert crosscheck.problems(result, "w") == [
        "w: seeded path disagreement stayed green (no change)"
    ]


def test_items_one_side_does_not_report_are_not_compared(tmp_path: Path) -> None:
    root, _skill, recorded, listing = _world(tmp_path)
    reports = [Report("skill", "builtin-only", "loaded", "/opt/x"), Report("skill", "s", "loaded")]
    result = crosscheck.crosscheck(listing, "claude", reports, root, recorded)
    assert result["mismatches"] == []
    assert result["compared"] == 0


def test_harness_reports_keep_their_basis(tmp_path: Path) -> None:
    init = {
        "plugins": [
            {"name": "p", "path": "/x/p", "version": "1.0.0"},
            {"name": "b", "path": "builtin"},
        ],
        "mcp_servers": [
            {"name": "m", "status": "connected", "source": "project"},
            {"name": "n", "status": "failed", "source": "user"},
        ],
        "skills": ["s"],
    }
    claude = crosscheck.claude_reports(init, tmp_path / "p", tmp_path / "h")
    assert {(r.kind, r.name, r.basis, r.path) for r in claude} == {
        ("plugin", "p", "loaded", "/x/p"),
        ("mcp", "m", "loaded", str(tmp_path / "p" / ".mcp.json")),
        ("skill", "s", "loaded", None),
    }
    lists = {
        "skill": [{"name": "s", "path": "/w/s"}],
        "mcp": {"mcpServers": {"m": {"sourcePath": "/w/.mcp.json"}}},
        "instruction": [
            {"label": "r.instructions.md", "sourcePath": ".github/instructions/r.instructions.md"}
        ],
        "plugin": [{"name": "p", "version": "0.1.0"}],
    }
    copilot = crosscheck.copilot_reports(lists, tmp_path)
    assert {r.basis for r in copilot} == {"configured"}
    assert ("instruction", "r", str(tmp_path / ".github/instructions/r.instructions.md")) in {
        (r.kind, r.name, r.path) for r in copilot
    }


def _deploy_run(out: Path, cells: list[str]) -> Path:
    expected = out.parent / "expected.json"
    expected.write_text(
        json.dumps({"cells": {cell: {"verdict": "LOADS"} for cell in cells}}), encoding="utf-8"
    )
    for cell in cells:
        (out / cell).mkdir(parents=True)
        (out / cell / "cell.json").write_text(
            json.dumps({"cell": cell, "verdict": "LOADS", "reason": "fixture"}), encoding="utf-8"
        )
    return expected


def test_check_fails_when_an_expected_world_ran_no_cross_check(tmp_path: Path) -> None:
    out = tmp_path / "out"
    expected = _deploy_run(out, ["claude-deploy-mcp-project", "pi-deploy-mcp-project"])
    assert probe.check(out, expected) == [
        "claude-deploy-project: no apm list cross-check ran (missing crosscheck.json)"
    ]


def test_check_fails_on_a_cross_check_mismatch_naming_both_values(tmp_path: Path) -> None:
    out = tmp_path / "out"
    expected = _deploy_run(out, ["copilot-deploy-skill-user"])
    row = {
        "item": "skill s (user)",
        "field": "path",
        "basis": "configured",
        "verdict": "mismatch",
        "apm_list": "/h/.agents/skills/s",
        "harness": "/h/.copilot/skills/s",
        "reason": "",
    }
    result = {"compared": 1, "mismatches": [row], "controls": []}
    (out / "copilot-deploy-user").mkdir()
    (out / "copilot-deploy-user" / "crosscheck.json").write_text(
        json.dumps(result), encoding="utf-8"
    )
    assert probe.check(out, expected) == [
        "copilot-deploy-user: skill s (user) path: apm list says /h/.agents/skills/s, "
        "the harness (configured) says /h/.copilot/skills/s"
    ]
