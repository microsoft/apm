"""release-proof.json (#5752): evidence states, the candidate, expiry and attach-time checks."""

from __future__ import annotations

import base64
import datetime as dt
import json
from pathlib import Path

import pytest

from scripts.real_harness import proof
from scripts.real_harness.probe import Cell

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-ci-validation-topology")]

NOW = dt.datetime(2026, 12, 15, tzinfo=dt.UTC)
ENV = {
    "GITHUB_RUN_ID": "42",
    "GITHUB_RUN_ATTEMPT": "1",
    "GITHUB_SHA": "f" * 40,
    "GITHUB_REF": "refs/tags/v1.2.3",
    "GITHUB_EVENT_NAME": "push",
    "GITHUB_SERVER_URL": "https://github.com",
    "GITHUB_REPOSITORY": "microsoft/apm",
}
CANDIDATE = {
    "selector": "v1.2.3",
    "asset": "apm-linux-x86_64.tar.gz",
    "sha256": "a" * 64,
    "source": "https://github.com/microsoft/apm/releases/tag/v1.2.3",
}


def _cell(root: Path, cell: str, verdict: str, **extra: object) -> None:
    harness, _, rest = cell.partition("-")
    env = rest.rsplit("-", 1)[0]
    payload = {"cell": cell, "harness": harness, "env": env, "verdict": verdict, **extra}
    (root / cell).mkdir(parents=True)
    (root / cell / "cell.json").write_text(json.dumps(payload), encoding="utf-8")


def _record(tmp_path: Path) -> dict:
    root = tmp_path / "evidence"
    _cell(root, "claude-normal-project", "LOADS", fixture="claude-plugin", scope="project")
    _cell(root, "copilot-collision-distinct-project", "LOADS")
    _cell(root, "copilot-normal-project", "BLOCKED")
    _cell(root, "claude-normal-user", "PARTIAL")
    _cell(root, "claude-headless-untrusted-project", "DOES NOT LOAD")
    _cell(root, "copilot-strict-permissive-apm-project-cold", "LOADS")
    _cell(root, "claude-surprise-project", "LOADS")
    (root / "candidate.json").write_text(json.dumps(CANDIDATE), encoding="utf-8")
    expected = {
        "claude-normal-project": {"verdict": "LOADS"},
        "copilot-collision-distinct-project": {"verdict": "LOADS"},
        "copilot-normal-project": {"verdict": "LOADS"},
        "claude-normal-user": {"verdict": "LOADS"},
        "claude-headless-untrusted-project": {"verdict": "DOES NOT LOAD"},
        "copilot-strict-permissive-apm-project-cold": {"verdict": "LOADS", "basis": "plugin-list"},
        "claude-worktree-project": {"verdict": "LOADS"},
        "pi-normal-user": {"verdict": "LOADS"},
    }
    return proof.build(
        [root],
        expected,
        candidate=proof.run_candidate([root], "v1.2.3"),
        harnesses=["claude", "copilot"],
        env=ENV,
        now=NOW,
    )


def test_only_a_session_backed_load_is_a_full_load(tmp_path: Path) -> None:
    states = {cell["cell"]: cell["evidence"] for cell in _record(tmp_path)["cells"]}
    assert states == {
        "claude-normal-project": "full-load",
        "copilot-collision-distinct-project": "listing-only",
        "copilot-normal-project": "blocked",
        "claude-normal-user": "partial",
        "claude-headless-untrusted-project": "not-loaded",
        "copilot-strict-permissive-apm-project-cold": "unobserved",
        "claude-worktree-project": "missing",
        "claude-surprise-project": "error",
    }


def test_the_record_names_the_verified_candidate_and_the_run(tmp_path: Path) -> None:
    record = _record(tmp_path)
    assert set(record) == proof.RECORD_KEYS
    assert record["candidate"] == CANDIDATE
    assert record["run"]["url"] == "https://github.com/microsoft/apm/actions/runs/42"
    assert record["counts"]["full-load"] == 1
    assert record["lanes"] == {"lane2": "missing", "lane3": "missing"}


def test_jobs_that_tested_different_candidates_are_refused(tmp_path: Path) -> None:
    for name, selector in (("a", "v1.2.3"), ("b", "v1.2.4")):
        (tmp_path / name).mkdir()
        payload = {**CANDIDATE, "selector": selector}
        (tmp_path / name / "candidate.json").write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(SystemExit, match="different candidates"):
        proof.run_candidate([tmp_path], "v1.2.3")
    with pytest.raises(SystemExit, match="not 'main'"):
        proof.run_candidate([tmp_path / "a"], "main")


def test_kept_evidence_logs_read_as_expired_after_their_retention(tmp_path: Path) -> None:
    record = _record(tmp_path)
    assert proof.status(record, NOW)["evidence_logs"] == "available"
    later = NOW + dt.timedelta(days=proof.EVIDENCE_RETENTION_DAYS, minutes=1)
    seen = proof.status(record, later)
    assert seen["evidence_logs"] == "expired"
    assert seen["full_load"] == ["claude-normal-project"]
    assert seen["not_full_load"]["claude-worktree-project"] == "missing"


def _raw(record: dict) -> bytes:
    return (json.dumps(record, indent=2) + "\n").encode()


def test_a_sound_record_may_be_attached_to_its_own_tag(tmp_path: Path) -> None:
    assert proof.verify(_raw(_record(tmp_path)), tag="v1.2.3", tokens=["ghs_x" * 8]) == []


TOKEN = "ghs_" + "A1b2C3d4E5" * 4


@pytest.mark.parametrize(
    ("mutate", "problem"),
    [
        (lambda r: r.update(extra=1), "record keys differ"),
        (lambda r: r["cells"][0].update(secret_field=1), "unknown keys"),
        (lambda r: r["cells"][0].update(evidence="loaded"), "evidence 'loaded' is unknown"),
        (lambda r: r["candidate"].update(selector="v9.9.9"), "is not the release tag"),
        (lambda r: r["run"].update(ref="refs/heads/main"), "is not refs/tags/v1.2.3"),
        (lambda r: r.update(lane="caf\u00e9"), "not printable ASCII"),
        (lambda r: r.update(lane=TOKEN), "contains a token"),
        (lambda r: r.update(lane=base64.b64encode(TOKEN.encode()).decode()), "contains a token"),
        (lambda r: r.update(lane="x" * (proof.MAX_BYTES + 1)), "over the"),
    ],
    ids=[
        "unknown-key",
        "unknown-cell-key",
        "unknown-state",
        "other-tag",
        "not-the-tag-run",
        "non-ascii",
        "raw-token",
        "base64-token",
        "size-cap",
    ],
)
def test_attach_refuses_an_unsound_record(tmp_path: Path, mutate, problem: str) -> None:
    record = _record(tmp_path)
    mutate(record)
    raw = (json.dumps(record, indent=2, ensure_ascii=False) + "\n").encode()
    problems = proof.verify(raw, tag="v1.2.3", tokens=[TOKEN])
    assert any(problem in p for p in problems), problems


def test_cells_record_the_digest_of_each_plugin_apm_deployed(tmp_path: Path) -> None:
    cell = Cell(tmp_path, "claude", "normal", "user")
    plugin = cell.home / ".agents" / "plugins" / "rh-probe"
    (plugin / "skills").mkdir(parents=True)
    (plugin / "skills" / "SKILL.md").write_text("x\n", encoding="utf-8")
    digests = cell.packed_plugins()
    assert list(digests) == ["home/.agents/plugins/rh-probe"]
    assert digests["home/.agents/plugins/rh-probe"].startswith("sha256:")
