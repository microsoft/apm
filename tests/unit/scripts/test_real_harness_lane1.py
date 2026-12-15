"""Lane 1 of the real-harness lane (#6277): deploy cells, the pin owner and the candidate input."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from urllib.parse import urlparse

import pytest

from apm_cli.codex_plugins.client import MINIMUM_CODEX_VERSION
from apm_cli.core.target_catalog import TARGET_CAPABILITIES
from scripts.real_harness import candidate, probe
from scripts.real_harness.deploy import SUPPORTED, DeployRun, deploy_cells

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-ci-validation-topology")]

HERE = Path(probe.__file__).parent
TARGETS = json.loads((HERE / "targets.json").read_text(encoding="utf-8"))


def _version_key(version: str) -> tuple:
    release, _, pre = version.partition("-")
    return (*map(int, release.split(".")), 0 if pre else 1, pre)


# -- deploy cell verdicts ------------------------------------------------------


@pytest.fixture
def no_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("COPILOT_GITHUB_TOKEN", raising=False)


@pytest.mark.usefixtures("no_token")
@pytest.mark.parametrize(
    ("apm_hook", "control", "verdict"),
    [
        (False, True, "DOES NOT LOAD"),
        (True, True, "LOADS"),
        (True, False, "ERROR"),
    ],
    ids=["6061-apm-hook-skipped", "both-fire", "no-session-hooks"],
)
def test_hook_cell_needs_the_apm_hook_next_to_a_firing_vendor_control(
    tmp_path: Path, apm_hook: bool, control: bool, verdict: str
) -> None:
    world = DeployRun(tmp_path, "claude", "project")
    if apm_hook:
        world.hook_marker.write_text(world.mark("HOOK") + "\n", encoding="utf-8")
    if control:
        world.control_marker.write_text("CONTROL\n", encoding="utf-8")
    assert world.primitive_verdict("hook")[0] == verdict


@pytest.mark.usefixtures("no_token")
def test_copilot_configured_listings_alone_never_credit_a_load(tmp_path: Path) -> None:
    world = DeployRun(tmp_path, "copilot", "project")
    world.evidence["blocked"] = "no COPILOT_GITHUB_TOKEN for a Copilot session"
    world.evidence["skill_list"] = f"rh-deploy-skill - {world.mark('SKILL')} marker skill"
    world.evidence["instruction_list"] = (
        f"from .github/instructions/rh-deploy.instructions.md {world.mark('INSTR')}"
    )
    verdicts = {p: world.primitive_verdict(p)[0] for p in ("skill", "hook", "mcp", "instructions")}
    assert verdicts == dict.fromkeys(("skill", "hook", "mcp", "instructions"), "BLOCKED")
    del world.evidence["blocked"]
    assert world.primitive_verdict("skill")[0] == "DOES NOT LOAD"
    assert world.primitive_verdict("instructions")[0] == "DOES NOT LOAD"
    world.evidence["session_tail"] = f"{world.mark('INSTR')}\n{world.mark('SKILL')} marker skill"
    assert world.primitive_verdict("skill")[0] == "LOADS"
    assert world.primitive_verdict("instructions")[0] == "LOADS"


def test_a_stale_nonce_from_another_run_does_not_load(tmp_path: Path) -> None:
    world = DeployRun(tmp_path, "codex", "project")
    world.requests.write_text("RH_DEPLOY_INSTR_00000000 RH_DEPLOY_SKILL_00000000", encoding="utf-8")
    assert world.primitive_verdict("instructions")[0] == "DOES NOT LOAD"
    assert world.primitive_verdict("skill")[0] == "DOES NOT LOAD"


def test_a_missing_pinned_cli_fails_every_cell(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty = tmp_path / "empty-path"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    out = tmp_path / "out"
    results = DeployRun(out, "codex", "project").execute()
    assert [row["cell"] for row in results] == [
        cell for cell in deploy_cells("codex") if cell.endswith("-project")
    ]
    assert {row["verdict"] for row in results} == {"ERROR"}
    assert results[0]["reason"] == "pinned codex CLI not found on PATH"
    expected = tmp_path / "expected.json"
    cells = {cell: {"verdict": "LOADS"} for cell in deploy_cells("codex")}
    expected.write_text(json.dumps({"cells": cells}), encoding="utf-8")
    problems = probe.check(out, expected, harnesses=("codex",))
    assert len(problems) == len(cells)


def test_expected_json_holds_every_deploy_cell_the_lane_runs() -> None:
    expected = json.loads((HERE / "expected.json").read_text(encoding="utf-8"))["cells"]
    committed = {cell for cell in expected if "-deploy-" in cell}
    assert committed == {cell for harness in SUPPORTED for cell in deploy_cells(harness)}


# -- targets.json: the one owner of pins and load-tested floors ---------------


@pytest.mark.parametrize("harness", sorted(TARGETS["targets"]))
def test_every_pin_is_a_locked_npm_directory_and_the_floor_is_the_oldest(harness: str) -> None:
    target = TARGETS["targets"][harness]
    pins = target["pins"]
    assert target["floor"] == min(pins, key=_version_key)
    assert target["latest"] == max(pins, key=_version_key)
    for version in pins:
        pin = HERE / "npm" / f"{harness}-{version}"
        package = json.loads((pin / "package.json").read_text(encoding="utf-8"))
        lock = json.loads((pin / "package-lock.json").read_text(encoding="utf-8"))
        assert package["dependencies"] == {target["package"]: version}
        assert lock["packages"][""]["dependencies"] == {target["package"]: version}
        locked = lock["packages"][f"node_modules/{target['package']}"]
        assert locked["version"] == version
        assert locked["integrity"].startswith("sha512-")


def test_install_scripts_run_only_for_the_allowlisted_pins_own_package() -> None:
    """npm ci keeps scripts for claude and opencode only; no other package in their tree has one."""
    workflow = (HERE.parents[1] / ".github/workflows/real-harness.yml").read_text(encoding="utf-8")
    assert 'case "$HARNESS" in claude|opencode) IGNORE= ;; *) IGNORE=--ignore-scripts ;; esac' in (
        workflow
    )
    for harness in ("claude", "opencode"):
        target = TARGETS["targets"][harness]
        for version in target["pins"]:
            lock = json.loads(
                (HERE / "npm" / f"{harness}-{version}" / "package-lock.json").read_text(
                    encoding="utf-8"
                )
            )
            scripted = [k for k, v in lock["packages"].items() if v.get("hasInstallScript")]
            assert scripted == [f"node_modules/{target['package']}"]


def test_codex_floor_is_its_code_declared_minimum() -> None:
    assert TARGETS["targets"]["codex"]["floor"] == MINIMUM_CODEX_VERSION


def test_every_stable_target_is_load_tested_or_named_as_a_limit() -> None:
    stable = {name for name, cap in TARGET_CAPABILITIES.items() if cap.experimental_flag is None}
    tested, limits = set(TARGETS["targets"]), set(TARGETS["limits"])
    assert not tested & limits
    assert tested | limits == stable


def test_the_workflow_matrix_is_every_pin_once_with_copilot_only_in_its_own_jobs() -> None:
    jobs = probe.matrix()
    rows = [(row["harness"], row["version"]) for job in jobs.values() for row in job]
    pins = [(h, v) for h, t in TARGETS["targets"].items() for v in t["pins"]]
    assert sorted(rows) == sorted(pins)
    assert {row["harness"] for row in jobs["copilot"]} == {"copilot"}
    assert "copilot" not in {row["harness"] for row in jobs["probe"]}


def test_the_targets_matrix_page_states_each_tested_at_version_and_each_limit() -> None:
    page = (HERE.parents[1] / "docs/src/content/docs/reference/targets-matrix.md").read_text(
        encoding="utf-8"
    )
    section = page.split("## Load-tested versions", 1)[1].split("\n## ", 1)[0]
    rows = {
        line.split("|")[1].strip(): line for line in section.splitlines() if line.startswith("| ")
    }
    for harness, target in TARGETS["targets"].items():
        cells = [cell.strip() for cell in rows[harness].split("|")]
        assert cells[3:5] == [target["floor"], target["latest"]]
    for limit in TARGETS["limits"]:
        assert f"`{limit}`" in section


# -- candidate input: main or a release tag, verified before it runs ----------


@pytest.mark.parametrize(
    "value",
    [
        "",
        "v0.40",
        "v0.40.1-rc1",
        "0.40.1",
        "v00.40.1",
        "v0.40.1 ",
        "../v0.40.1",
        "https://github.com/someone/apm/releases/download/v0.40.1/apm",
        "someone/apm@v0.40.1",
        "74cc2be",
        "refs/heads/main",
        "main\n",
    ],
)
def test_candidate_refuses_anything_but_main_or_a_release_tag_before_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    def no_network(url: str) -> bytes:
        raise AssertionError(f"downloaded {url} for a refused candidate")

    monkeypatch.setattr(candidate, "_fetch", no_network)
    with pytest.raises(candidate.CandidateError, match="refused"):
        candidate.resolve(value, tmp_path / "dest")
    assert not (tmp_path / "dest").exists()


def test_candidate_main_downloads_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(candidate, "_fetch", lambda url: pytest.fail(f"fetched {url}"))
    assert candidate.resolve("main", tmp_path) is None


def test_candidate_tag_fetches_only_this_repository_and_refuses_a_bad_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fetched: list[str] = []
    payload = b"not the published archive"

    def fake(url: str) -> bytes:
        fetched.append(url)
        if url.endswith(".sha256"):
            return f"{hashlib.sha256(b'published').hexdigest()}  apm.tar.gz\n".encode()
        return payload

    monkeypatch.setattr(candidate, "_fetch", fake)
    with pytest.raises(candidate.CandidateError, match="does not match"):
        candidate.resolve("v0.40.1", tmp_path / "dest")
    assert not (tmp_path / "dest").exists()
    parts = [urlparse(url) for url in fetched]
    assert {(part.scheme, part.netloc) for part in parts} == {("https", "github.com")}
    assert [part.path for part in parts] == [
        "/microsoft/apm/releases/download/v0.40.1/apm-linux-x86_64.tar.gz",
        "/microsoft/apm/releases/download/v0.40.1/apm-linux-x86_64.tar.gz.sha256",
    ]
