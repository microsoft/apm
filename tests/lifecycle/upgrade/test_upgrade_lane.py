"""Upgrade lane cells: state a previous release wrote is accepted (#5515 O17).

Law ``upgrade.previous_release_state_accepted``; design: "Lane 2: upgrade from
last tag" in ``docs/src/content/docs/contributing/release-proof-design.md``.

- PR tier (``-m "upgrade_cell and not slow"`` in upgrade-lane.yml): N-1
  writes the ``home`` world, run from ``HOME`` with no git on ``PATH``; the
  candidate runs the frozen sequence on it, a fresh control is compared, and
  N-1 runs ``install --frozen`` and ``audit --ci`` on the candidate's state.
  A seeded candidate that needs git from ``HOME`` (the 0.38 -> 0.39 escape)
  must turn that cell red.
- Nightly (``slow``): every producer x world on Linux, macOS and Windows, plus the kept
  expected-red pair (0.40.1 -> 0.40.2 on ``skills-repo``) and its fix (0.40.3).
- Recreated root (``slow``, every OS): a CRLF skill on a root the lane recreates must
  install with the candidate. On Windows every released producer refuses its own
  receipt once the lane recreates the root (#6332, known gap
  ``windows-recreated-root-refused``), so those cells are strict known cells there.
"""

from __future__ import annotations

import sys
from dataclasses import replace
from pathlib import Path

import pytest

from tests.lifecycle.known import KnownFailure
from tests.lifecycle.upgrade import producers
from tests.lifecycle.upgrade.lane import (
    Engine,
    candidate_engine,
    findings,
    producer_engine,
    run_command,
    run_upgrade_cell,
    saved,
    serve,
)
from tests.lifecycle.upgrade.worlds import BUILDERS, PR_WORLDS
from tests.utils.skill_selection_world import SkillSelectionWorld

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.upgrade_cell,
    pytest.mark.promise("P-LAW-upgrade.previous_release_state_accepted"),
]

CANDIDATE = producers.candidate_version()
N_1 = producers.previous_release(CANDIDATE)

# The 0.38 -> 0.39 escape, seeded into the candidate: from HOME, a missing git
# executable stops the command before it reads any state.
GIT_FROM_HOME_FAULT = """
import os, shutil, sys
from pathlib import Path
if Path.cwd().resolve() == Path.home().resolve() and shutil.which("git") is None:
    sys.stderr.write("[x] git executable not found on PATH\\n")
    sys.stderr.flush()
    os._exit(1)
"""
# Load the next sitecustomize (the isolated environment's network guard).
_CHAIN = """
def _apm_upgrade_chain():
    import importlib.machinery, importlib.util, os, sys
    here = os.path.dirname(os.path.realpath(__file__))
    rest = [p for p in sys.path if os.path.realpath(p or os.curdir) != here]
    spec = importlib.machinery.PathFinder.find_spec("sitecustomize", rest)
    if spec is not None and spec.loader is not None:
        spec.loader.exec_module(importlib.util.module_from_spec(spec))


_apm_upgrade_chain()
"""


def seeded(engine: Engine, fault: str, directory: Path) -> Engine:
    """*engine* with *fault* run at interpreter start, before APM.

    Until #6346 lands this writes the ``sitecustomize`` itself; then it becomes
    ``apm_launcher.preloaded_env`` with ``apm_command(instrumented=True)``.
    """
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "sitecustomize.py").write_text(fault + _CHAIN, encoding="utf-8")
    return Engine(f"{engine.label}+fault", engine.command, {"PYTHONPATH": str(directory)})


# Cells that fail on a filed product bug: strict, so a fix turns them green and
# the entry must go.
# Matrix cells that fail on a filed product bug. The 0.39.4 primitives cell
# (#6377) left with 0.39.x at 0.41.0; its dedicated cell below keeps the evidence.
KNOWN_RED: dict[tuple[str, str], KnownFailure] = {}
# #6332: on Windows, released producers never rebind a recreated root (the
# proof-by-files sat behind the win32 device flag); the lane recreates the root
# before each command, so every cell where a producer runs again is red there.
_REFUSAL = "appears to have been recreated"
WINDOWS_RECREATED_ROOT = KnownFailure(
    "#6332",
    "on Windows a released producer refuses its own receipt on a recreated root",
    r"appears to have been recreated",
)


def _producer_reruns() -> list[pytest.MarkDecorator]:
    return [WINDOWS_RECREATED_ROOT.mark()] if sys.platform == "win32" else []


_ON_WINDOWS_PRODUCER_RERUNS = (
    WINDOWS_RECREATED_ROOT.mark() if sys.platform == "win32" else (lambda test: test)
)
# The seeded-fault control on Windows: the 0.40.3 baseline refuses too (#6332), so
# exit parity hides U3 and the fault shows only as the control's U2 finding.
_ON_WINDOWS_FAULT_AS_U2 = (
    KnownFailure(
        "#6332",
        "on Windows the producer baseline refuses on a recreated root, so the fault is U2 not U3",
        r"U2 control 'install' by candidate\+fault exit 1",
    ).mark()
    if sys.platform == "win32"
    else (lambda test: test)
)


def _matrix() -> list:
    cells = []
    for producer in producers.producers(CANDIDATE):
        for world in sorted(BUILDERS):
            known = KNOWN_RED.get((producer, world))
            marks = [known.mark()] if known else _producer_reruns()
            cells.append(pytest.param(producer, world, marks=marks, id=f"{producer}-{world}"))
    return cells


def _without_producer_refusals(cell):
    """*cell* minus each producer step that hit the #6332 refusal (the producer's defect).

    A refused baseline step takes the candidate's own step (no parity or
    post-state finding can come from it) and a refused downgrade probe is not
    evaluated; every candidate, control and state check is kept.
    """
    baseline = {
        args: cell.upgraded.steps.get(args, step) if _REFUSAL in step.output else step
        for args, step in cell.baseline.steps.items()
    }
    back = {args: step for args, step in cell.back.items() if _REFUSAL not in step.output}
    return replace(cell, baseline=replace(cell.baseline, steps=baseline), back=back)


def _assert_accepted(cell) -> None:
    """The producer and the candidate both install, and no U1 to U4 finding remains.

    The candidate, the fresh control and every U1 to U4 finding not caused by a
    producer refusal are checked first, so the refusal known on Windows (#6332)
    never hides a candidate failure or a state change behind its xfail.
    """
    upgraded = cell.upgraded.step("install")
    assert upgraded.returncode == 0, upgraded.output
    control = cell.control.step("install")
    assert control.returncode == 0, f"the fresh-install control failed:\n{control.output}"
    candidate_refused = [
        " ".join(args) for args, step in cell.upgraded.steps.items() if _REFUSAL in step.output
    ]
    assert not candidate_refused, f"the candidate refused a recreated root: {candidate_refused}"
    _assert_no_findings(_without_producer_refusals(cell))
    assert cell.baseline.step("install").returncode == 0, cell.baseline.step("install").output
    _assert_no_findings(cell)


def _assert_no_findings(cell) -> None:
    """Report every U1 to U4 finding on its own line (the lifecycle oracle format)."""
    problems = [problem.replace("\n", " | ") for problem in findings(cell)]
    if problems:  # raised, not asserted: pytest would indent the evidence line
        raise AssertionError(
            f"upgrade {cell.producer.label} -> {cell.candidate.label}, world {cell.world}:\n"
            + "\n".join(problems)
            + f"\nargs={[' '.join(args) for args in cell.upgraded.steps]}"
        )


@_ON_WINDOWS_PRODUCER_RERUNS
@pytest.mark.parametrize("world", PR_WORLDS)
def test_previous_release_state_is_accepted_on_the_pr_tier(tmp_path: Path, world: str) -> None:
    _assert_accepted(run_upgrade_cell(tmp_path, world, producer_engine(N_1), candidate_engine()))


@_ON_WINDOWS_FAULT_AS_U2
def test_a_candidate_that_needs_git_from_home_turns_the_home_cell_red(tmp_path: Path) -> None:
    """Negative control: the seeded 0.38 -> 0.39 escape must not pass the PR tier."""
    # A Python candidate even when APM_BINARY_PATH names a packaged binary.
    candidate = seeded(candidate_engine(instrumented=True), GIT_FROM_HOME_FAULT, tmp_path / "fault")
    cell = run_upgrade_cell(tmp_path / "cell", "home", producer_engine(N_1), candidate)
    upgraded = cell.upgraded.step("install")
    assert upgraded.returncode == 1
    assert "git executable not found" in upgraded.stderr
    problems = findings(cell)
    assert any(problem.startswith("U3 'install' exit 1") for problem in problems), problems


@pytest.mark.slow
@pytest.mark.parametrize(("producer", "world"), _matrix())
def test_every_producer_and_world_is_accepted(tmp_path: Path, producer: str, world: str) -> None:
    _assert_accepted(
        run_upgrade_cell(tmp_path, world, producer_engine(producer), candidate_engine())
    )


@pytest.mark.slow
@_ON_WINDOWS_PRODUCER_RERUNS
def test_the_0_40_2_skills_change_is_red_and_its_fix_is_green(tmp_path: Path) -> None:
    """Kept expected-red pair: 0.40.2 diverges from a fresh install; 0.40.3 does not."""
    producer = producer_engine("0.40.1")
    red = run_upgrade_cell(tmp_path / "red", "skills-repo", producer, producer_engine("0.40.2"))
    assert red.upgraded.step("install").returncode == 0, red.upgraded.step("install").output
    assert red.control.step("install").returncode == 0
    problems = findings(red)
    assert any(problem.startswith("U2 ") for problem in problems), problems
    _assert_accepted(
        run_upgrade_cell(tmp_path / "green", "skills-repo", producer, producer_engine("0.40.3"))
    )


@pytest.mark.slow
def test_a_0_39_copilot_hook_upgrade_prints_one_command_and_keeps_edits_guided(
    tmp_path: Path,
) -> None:
    """#6377 (#6384): the re-render hint names `apm install`; edited files keep their guidance."""
    producer, candidate = producer_engine("0.39.4"), candidate_engine()
    sel = SkillSelectionWorld.create(tmp_path / "w", producer.command)
    world = BUILDERS["primitives"](sel)
    hook = world.cwd / ".github" / "hooks" / "prims-check.json"
    with serve(world) as env:
        assert run_command(world, producer, ("install",), env).returncode == 0
        stale = run_command(world, candidate, ("audit", "--ci"), env)
        # #6382: the file 0.39.4 rendered is stale, not drift; the outcome of #6504's
        # red-first cell test_a_retired_copilot_hook_render_is_stale_not_drift.
        stale_line = (
            f"{hook.relative_to(world.cwd).as_posix()}: rendered by an older apm; "
            "run 'apm install' to render it in the current shape"
        )
        assert stale.returncode == 0, stale.output
        assert stale.output.count(stale_line) == 1, stale.output
        assert "aside" not in stale.output, stale.output
        assert run_command(world, candidate, ("install",), env).returncode == 0
        assert run_command(world, candidate, ("audit", "--ci"), env).returncode == 0
        # Documented reverse break (reference/compatibility/#upgrade-order): after the
        # re-render 0.39.x refuses install --frozen; it must reproduce, never pass silently.
        frozen = run_command(world, producer, ("install", "--frozen"), env)
        assert frozen.returncode == 1, frozen.output
        assert "deployed files do not match the hashes recorded in apm.lock.yaml" in frozen.output
        hook.write_text(hook.read_text(encoding="utf-8").replace("echo ok", "echo edited"))
        edited = run_command(world, candidate, ("audit", "--ci"), env)
    assert edited.returncode == 1, edited.output
    assert "Move the edited files aside, then run 'apm install' to restore" in edited.output


def _crlf_skill_on_a_recreated_root(tmp_path: Path, producer: Engine):
    """*producer* installs a CRLF skill; the root is recreated; the candidate installs.

    Returns the candidate's install, the bytes *producer* deployed and the deployed path.
    """
    candidate = candidate_engine()
    sel = SkillSelectionWorld.create(tmp_path / "w", producer.command)
    world = BUILDERS["home"](sel)
    source = world.cwd / "pkgs" / "pkg" / "skills" / "alpha" / "SKILL.md"
    source.write_bytes(source.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    deployed = world.cwd / ".claude" / "skills" / "alpha" / "SKILL.md"
    with serve(world) as env:
        first = run_command(world, producer, ("install",), env)
        assert first.returncode == 0, first.output
        written = deployed.read_bytes()
        with saved(world.restore_roots) as restore:
            restore()  # a fresh clone, CI checkout or restored backup: a recreated root
        again = run_command(world, candidate, ("install",), env)
    return again, written, deployed


@pytest.mark.slow
def test_a_crlf_skill_the_previous_release_installed_is_accepted_on_a_recreated_root(
    tmp_path: Path,
) -> None:
    """The candidate accepts state 0.40.3 wrote with a CRLF skill, after the root is recreated."""
    again, written, deployed = _crlf_skill_on_a_recreated_root(tmp_path, producer_engine("0.40.3"))
    assert b"\r\n" in written, "the deployed skill keeps the CRLF it was given"
    assert again.returncode == 0, again.output
    assert "Invalid local materialization evidence" not in again.output, again.output
    assert deployed.read_bytes() == written


@pytest.mark.slow
def test_a_crlf_skill_the_candidate_installed_is_accepted_on_a_recreated_root(
    tmp_path: Path,
) -> None:
    """The candidate accepts its own CRLF skill state after the root is recreated."""
    again, written, deployed = _crlf_skill_on_a_recreated_root(tmp_path, candidate_engine())
    assert b"\r\n" in written, "the deployed skill keeps the CRLF it was given"
    assert again.returncode == 0, again.output
    assert "Invalid local materialization evidence" not in again.output, again.output
    assert deployed.read_bytes() == written


# A candidate that leaves apm.yml rewritten after every command, exit 0 (#6594 review).
APM_YML_REWRITE_FAULT = """
import atexit
from pathlib import Path


def _rewrite():
    manifest = Path.cwd() / "apm.yml"
    if manifest.is_file():
        manifest.write_bytes(manifest.read_bytes() + b"# rewritten by the candidate\\n")


atexit.register(_rewrite)
"""


def test_a_candidate_that_rewrites_apm_yml_is_red_despite_a_producer_refusal(
    tmp_path: Path,
) -> None:
    """Negative control: the #6332 projection never hides a candidate's state change."""
    candidate = seeded(
        candidate_engine(instrumented=True), APM_YML_REWRITE_FAULT, tmp_path / "fault"
    )
    cell = run_upgrade_cell(tmp_path / "cell", "home", producer_engine(N_1), candidate)
    assert cell.upgraded.step("install").returncode == 0
    problems = findings(_without_producer_refusals(cell))
    assert any(problem.startswith("U1 ") and "apm.yml" in problem for problem in problems), problems
