"""Law C: a refusal writes nothing, at any exit code (1.0 tag hold, rock R9).

I7 judges only commands that exit non-zero, compares against the pre-command
snapshot and exempts failure bookkeeping (receipts, logs, .apm-local). Law C
is a separate law: any refusal (a non-zero exit, or an ``[x]`` line at exit 0)
leaves every observed root byte-identical, APM_HOME and the overlay state
under .git included. These cells plant one write per shape and keep the law
red on it, and silent on the per-process files and git internals it exempts.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.lifecycle import oracles
from tests.utils.apm_lifecycle_runner import CommandResult
from tests.utils.artifact_snapshot import ArtifactSnapshotSet
from tests.utils.lifecycle_state import LifecycleStateSnapshot

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I7")]


class _World:
    def __init__(self, tmp_path: Path) -> None:
        self.project = tmp_path / "project"
        self.home = tmp_path / "home"
        self.apm_home = tmp_path / "apm-home"  # outside HOME (#6635)
        for folder in (self.project / ".git" / "apm", self.home, self.apm_home):
            folder.mkdir(parents=True)
        (self.project / "apm.yml").write_text("name: p\nversion: 1.0.0\n", encoding="utf-8")
        (self.project / ".git" / "index").write_bytes(b"index")
        (self.apm_home / "approvals.json").write_text("{}", encoding="utf-8")
        (self.apm_home / "verdicts").mkdir()
        (self.apm_home / "verdicts" / "old.json").write_text("{}", encoding="utf-8")

    def observe(self) -> oracles.Observation:
        return oracles.Observation(
            state=LifecycleStateSnapshot.capture(self.project),
            artifacts=ArtifactSnapshotSet.capture({"project": self.project, "home": self.home}),
            deployed=frozenset(),
            deploy_root=self.project,
            lock=None,
            apm_home=oracles.apm_home_snapshot(self.apm_home),
        )


def _law_c(world: _World, write, returncode: int, stdout: str = "") -> list[str] | None:
    before = world.observe()
    write(world)
    after = world.observe()
    result = CommandResult(("apm", "install"), returncode, stdout, "", world.project)
    op = oracles.Operation(name="install", command="install")
    found = oracles._CHECKS["C"](before, after, result, None, op)
    return None if found is None else [violation.message for violation in found]


def _receipt(world: _World) -> None:
    receipts = world.home / ".apm" / "deployment-receipts"
    receipts.mkdir(parents=True)
    (receipts / "r.json").write_text("{}", encoding="utf-8")


def _overlay(world: _World) -> None:
    (world.project / ".git" / "apm" / "harness-overlay.json").write_text("{}", encoding="utf-8")


def _consent(world: _World) -> None:
    (world.apm_home / "approvals.json").write_text('{"p": "allow"}', encoding="utf-8")


@pytest.mark.parametrize(
    ("write", "returncode", "stdout", "hit"),
    [
        (_receipt, 1, "[x] refused", "home:.apm/deployment-receipts/r.json"),
        (_overlay, 1, "[x] refused", "project:.git/apm/harness-overlay.json"),
        (_consent, 2, "[x] refused", "apm_home:approvals.json"),
        (_overlay, 0, "[x] could not save the record", "project:.git/apm/harness-overlay.json"),
    ],
    ids=["failure-bookkeeping", "overlay-state", "apm-home-consent", "refusal-at-exit-0"],
)
def test_a_refusal_that_writes_is_red(
    tmp_path: Path, write, returncode: int, stdout: str, hit: str
) -> None:
    """Each planted write is red: I7's failure-bookkeeping exemption does not apply, the
    APM_HOME capture sees consent outside HOME, and an [x] line at exit 0 is a refusal."""
    found = _law_c(_World(tmp_path), write, returncode, stdout)

    assert found is not None and len(found) == 1, found
    assert hit in found[0], found


def _git_and_process_files(world: _World) -> None:
    (world.project / ".git" / "index").write_bytes(b"refreshed")
    (world.home / ".apm-lifecycle.lock").write_text("", encoding="utf-8")


def test_a_refusal_may_touch_only_git_internals_and_per_process_files(tmp_path: Path) -> None:
    assert _law_c(_World(tmp_path), _git_and_process_files, 1, "[x] refused") == []


def test_a_success_is_not_judged(tmp_path: Path) -> None:
    """Negative control: exit 0 without an [x] line is no refusal; Law C stays silent."""
    assert _law_c(_World(tmp_path), _overlay, 0, "[+] installed") is None


def test_a_generated_step_that_refuses_and_writes_fails_its_obligation(tmp_path: Path) -> None:
    """check_obligation (the generator's credit path) runs Law C too."""
    world = _World(tmp_path)
    before = world.observe()
    _overlay(world)
    after = world.observe()
    result = CommandResult(("apm", "install"), 1, "[x] refused", "", world.project)

    with pytest.raises(AssertionError, match=r"C: refused T3\|install"):
        oracles.check_obligation(
            "T3|install|plain|skill",
            strength="e2e",
            before=before,
            after=after,
            result=result,
            evidence=oracles.Evidence(exit=1, ascii_output=True),
        )

    assert (world.project / ".git" / "apm" / "harness-overlay.json").is_file()


def _new_verdict(world: _World) -> None:
    (world.apm_home / "verdicts" / "new.json").write_text('{"ok": true}', encoding="utf-8")


def _changed_verdict(world: _World) -> None:
    (world.apm_home / "verdicts" / "old.json").write_text('{"ok": true}', encoding="utf-8")


def _dropped_verdict(world: _World) -> None:
    (world.apm_home / "verdicts" / "old.json").unlink()


@pytest.mark.parametrize(
    ("write", "hit"),
    [
        (_new_verdict, "apm_home:verdicts/new.json"),
        (_changed_verdict, "apm_home:verdicts/old.json"),
    ],
    ids=["verdict-added", "verdict-changed"],
)
def test_a_refusal_that_records_a_replayable_verdict_is_red(
    tmp_path: Path, write, hit: str
) -> None:
    """QL: the entrypoint verdict store is judged, not exempt. A refusal that adds or
    changes an entry a later run could replay as success writes durable state."""
    found = _law_c(_World(tmp_path), write, 1, "[x] refused")

    assert found is not None and len(found) == 1 and hit in found[0], found


def test_a_refusal_may_drop_a_verdict(tmp_path: Path) -> None:
    """Negative control: removing or invalidating a verdict entry is fail-safe."""
    assert _law_c(_World(tmp_path), _dropped_verdict, 1, "[x] refused") == []
