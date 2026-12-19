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

import json
import os
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.lifecycle.known import KnownFailure, signature_mismatch
from tests.lifecycle.upgrade import producers
from tests.lifecycle.upgrade.lane import (
    FAULT_FIRED,
    Cell,
    Engine,
    Run,
    Step,
    candidate_engine,
    candidate_findings,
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
GIT_FROM_HOME_FAULT = f"""
import os, shutil, sys
from pathlib import Path
if Path.cwd().resolve() == Path.home().resolve() and shutil.which("git") is None:
    sys.stderr.write("[x] git executable not found on PATH\\n" + {FAULT_FIRED!r} + "\\n")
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
    return Engine(
        f"{engine.label}+fault", engine.command, {"PYTHONPATH": str(directory)}, seeded=True
    )


# Cells that fail on a filed product bug: strict, so a fix turns them green and
# the entry must go.
# Matrix cells that fail on a filed product bug. The 0.39.4 primitives cell
# (#6377) left with 0.39.x at 0.41.0; its dedicated cell below keeps the evidence.
KNOWN_RED: dict[tuple[str, str], KnownFailure] = {}
# #6332: on Windows, released producers never rebind a recreated root (the
# proof-by-files sat behind the win32 device flag); the lane recreates the root
# before each command, so every cell where a producer runs again is red there.
# The signature names the producer's baseline phase: a candidate (or control) that
# refuses the recreated root must turn the cell red, never match this xfail.
WINDOWS_RECREATED_ROOT = KnownFailure(
    "#6332",
    "on Windows a released producer refuses its own receipt on a recreated root",
    r"(?s)\Aproducer baseline 'install' by \S+ exit \d+:.*appears to have been recreated",
)


# 0.42.0 shipped the Windows recreated-root fix (#6594): its producers rerun clean.
_FIXED_6332 = producers.version_key("0.42.0")


def _refuses_recreated_root(producer: str) -> bool:
    """Whether *producer* is a release that refuses its recreated root on Windows."""
    return sys.platform == "win32" and producers.version_key(producer) < _FIXED_6332


def _producer_reruns(producer: str) -> list[pytest.MarkDecorator]:
    return [WINDOWS_RECREATED_ROOT.mark()] if _refuses_recreated_root(producer) else []


_ON_WINDOWS_PRODUCER_RERUNS = (
    WINDOWS_RECREATED_ROOT.mark() if _refuses_recreated_root(N_1) else (lambda test: test)
)
# The kept 0.40.x pair runs released builds in every phase, candidates included; on
# Windows each refuses the recreated root (#6332). Pinned to those versions, so the
# current candidate (labelled "candidate") refusing it is never this xfail.
WINDOWS_RELEASED_0_40 = KnownFailure(
    "#6332",
    "on Windows the released 0.40.x builds refuse their own receipt on a recreated root",
    r"(?s)\A(?:producer baseline|candidate|control) 'install' by 0\.40\.[1-3] exit \d+:"
    r".*appears to have been recreated",
)
_ON_WINDOWS_RELEASED_0_40 = (
    WINDOWS_RELEASED_0_40.mark() if sys.platform == "win32" else (lambda test: test)
)
# The seeded-fault control on Windows: the producer baseline refuses its recreated
# root too (#6332), so exit parity hides the fault's U3 'install' finding. Keyed on
# the baseline's own exit, which the assertion names, not on a later finding.
WINDOWS_FAULT_BASELINE = KnownFailure(
    "#6332",
    "on Windows the producer baseline refuses on a recreated root, so exit parity hides U3",
    r"(?s)producer baseline 'install' by \S+ exit 1:.*appears to have been recreated",
)
_ON_WINDOWS_FAULT_AS_U2 = (
    WINDOWS_FAULT_BASELINE.mark() if _refuses_recreated_root(N_1) else (lambda test: test)
)


def _matrix() -> list:
    cells = []
    for producer in producers.producers(CANDIDATE):
        for world in sorted(BUILDERS):
            known = KNOWN_RED.get((producer, world))
            marks = [known.mark()] if known else _producer_reruns(producer)
            cells.append(pytest.param(producer, world, marks=marks, id=f"{producer}-{world}"))
    return cells


def _assert_accepted(cell) -> None:
    """The producer and the candidate both install, and no U1 to U4 finding remains.

    Each phase fails with its own message. The candidate and the fresh control come
    first, and a producer baseline refusal (known on Windows, #6332) is reported only
    once every candidate-side finding is clear, so its xfail never hides one.
    """
    _assert_installs(cell.upgraded, "candidate")
    _assert_installs(cell.control, "control")
    baseline = cell.baseline.step("install")
    if baseline.returncode != 0:
        _assert_no_findings(cell, candidate_findings(cell))
        raise AssertionError(
            f"producer baseline 'install' by {cell.producer.label} exit {baseline.returncode}:\n"
            f"{baseline.output}"
        )
    _assert_no_findings(cell, findings(cell))


def _assert_installs(run, phase: str) -> None:
    """*run*'s ``apm install`` succeeded; a failure names its phase and engine."""
    step = run.step("install")
    assert step.returncode == 0, (
        f"{phase} 'install' by {run.engine.label} exit {step.returncode}:\n{step.output}"
    )


def _assert_no_findings(cell, found: list[str]) -> None:
    """Report every U1 to U4 finding on its own line (the lifecycle oracle format)."""
    problems = [problem.replace("\n", " | ") for problem in found]
    if problems:  # raised, not asserted: pytest would indent the evidence line
        raise AssertionError(
            f"upgrade {cell.producer.label} -> {cell.candidate.label}, world {cell.world}:\n"
            + "\n".join(problems)
            + f"\nargs={[' '.join(args) for args in cell.upgraded.steps]}"
        )


_RECREATED = "[x] the project root appears to have been recreated since its receipt was written\n"


def _phases(
    *,
    producer: int = 0,
    candidate: int = 0,
    control_state: bytes = b"same",
    audit: int = 0,
    oracle_error: str | None = None,
    candidate_label: str = "candidate",
    later: tuple[tuple[str, ...], int, str, bytes] | None = None,
) -> Cell:
    """A cell whose phases exit as given (a refusal prints the #6332 line), run in memory.

    *later* is one more candidate step (args, exit, output, apm.yml after it); the
    producer's own run of it refuses whenever its baseline install does."""
    state = {"project/apm.yml": b"same"}
    old, new = Engine("0.41.0", ("apm",)), Engine(candidate_label, ("apm",))

    def install(engine: Engine, code: int, after: dict, error: str | None = None) -> Run:
        out = _RECREATED if code else ""
        return Run(engine, state, {("install",): Step(("install",), code, out, "", after, error)})

    upgraded = install(new, candidate, state, oracle_error)
    upgraded.steps[("audit", "--ci")] = Step(("audit", "--ci"), audit, "", "", state)
    baseline = install(old, producer, state)
    if later is not None:
        args, code, out, manifest = later
        upgraded.steps[args] = Step(args, code, out, "", {"project/apm.yml": manifest})
        refused = _RECREATED if producer else ""
        baseline.steps[args] = Step(args, producer, refused, "", state)
    return Cell(
        "home",
        old,
        new,
        baseline=baseline,
        upgraded=upgraded,
        control=install(new, 0, {"project/apm.yml": control_state}),
        roots=("/w/upgraded", "/w/control"),
        producer_state=state,
        prep=Step(("install",), 0, "", "", state),
    )


@pytest.mark.parametrize(
    ("cell", "counts"),
    [
        (_phases(producer=1), True),
        (_phases(producer=1, candidate=1), False),
        (_phases(producer=1, control_state=b"other"), False),
        (_phases(producer=1, audit=1), False),
        (_phases(producer=1, oracle_error="non-ASCII output"), False),
        (_phases(producer=1, later=(("install", "--frozen"), 0, "", b"same")), True),
        (_phases(producer=1, later=(("install", "--frozen"), 0, "", b"rewritten")), False),
        (_phases(producer=1, later=(("install", "--frozen"), 1, "[x] boom\n", b"same")), False),
        (_phases(producer=1, later=(("list", "--format", "json"), 1, _RECREATED, b"same")), False),
        (_phases(producer=1, later=(("update", "--yes"), 0, "", b"pinned")), True),
    ],
    ids=[
        "producer-refusal-only",
        "candidate-refuses-too",
        "candidate-finding-behind-it",
        "candidate-audit-fails",
        "upgraded-oracle-error",
        "frozen-clean-behind-producer-refusal",
        "frozen-rewrites-apm-yml",
        "frozen-fails-unrelated",
        "later-step-refuses",
        "update-rewrites-its-pins",
    ],
)
def test_only_the_producer_baseline_refusal_matches_the_windows_xfail(
    cell: Cell, counts: bool
) -> None:
    """Negative control (#6332): a candidate-side failure turns the cell red, never xfail."""
    item = SimpleNamespace(get_closest_marker=lambda name: WINDOWS_RECREATED_ROOT.mark().mark)
    with pytest.raises(AssertionError) as failed:
        _assert_accepted(cell)
    assert (signature_mismatch(item, failed.value) is None) is counts, str(failed.value)


@pytest.mark.parametrize(
    ("label", "counts"), [("0.40.2", True), ("candidate", False)], ids=["released", "current"]
)
def test_the_released_0_40_xfail_never_matches_the_current_candidate(
    label: str, counts: bool
) -> None:
    """Negative control (#6332): the kept pair's xfail covers its released 0.40.x builds only."""
    item = SimpleNamespace(get_closest_marker=lambda name: WINDOWS_RELEASED_0_40.mark().mark)
    with pytest.raises(AssertionError) as failed:
        _assert_accepted(_phases(producer=1, candidate=1, candidate_label=label))
    assert (signature_mismatch(item, failed.value) is None) is counts, str(failed.value)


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
    assert any(problem.startswith("U3 'install' exit 1") for problem in problems), (
        _fault_control_message(cell, problems)
    )


def _fault_control_message(cell: Cell, problems: list[str]) -> str:
    """Why the fault's U3 'install' finding is missing. The producer baseline is named,
    with its output, only when it refused its recreated root (#6332) and the output
    oracle passed it; any other exit leaves the #6332 cell unmatched, so it turns red."""
    baseline = cell.baseline.step("install")
    if (
        baseline.returncode != 0
        and baseline.oracle_error is None
        and "appears to have been recreated" in baseline.output
    ):
        head = (
            f"producer baseline 'install' by {cell.producer.label} exit {baseline.returncode}:"
            f" {baseline.output}"
        )
    else:
        head = f"no #6332 baseline refusal (baseline 'install' exit {baseline.returncode})"
    return "\n".join([head, *problems])


@pytest.mark.parametrize(
    ("refusal", "oracle_error", "counts"),
    [(True, None, True), (False, None, False), (True, "I6: invalid JSON", False)],
    ids=["recreated-root-refusal", "other-exit-1", "baseline-oracle-error"],
)
def test_only_a_recreated_root_refusal_matches_the_windows_fault_cell(
    refusal: bool, oracle_error: str | None, counts: bool
) -> None:
    """Negative control (#6332, VL on #6881): the Windows fault cell matches only the
    baseline's recreated-root refusal; any other baseline exit 1, or a baseline step
    the output oracle refused, turns the cell red."""
    cell = _phases(producer=1)
    step = cell.baseline.step("install")
    stdout = step.stdout if refusal else "[x] another refusal\n"
    cell.baseline.steps[("install",)] = replace(step, stdout=stdout, oracle_error=oracle_error)
    item = SimpleNamespace(get_closest_marker=lambda name: WINDOWS_FAULT_BASELINE.mark().mark)
    failed = AssertionError(_fault_control_message(cell, ["U2 added: home/x"]))

    assert (signature_mismatch(item, failed) is None) is counts, str(failed)


@pytest.mark.parametrize("marked", [True, False], ids=["fault-fired", "unmarked-crash"])
def test_a_command_the_seeded_fault_ends_is_the_faults_finding_never_i6(
    tmp_path: Path, marked: bool
) -> None:
    """A seeded fault that ends the interpreter before APM prints leaves no JSON to
    check: no I6 finding (the 06:00 Windows lane red, #6332). A crash without the
    fault's line is still held to I6."""
    line = FAULT_FIRED if marked else "[x] an unmarked crash"
    fault = f"import os, sys\nsys.stderr.write({line!r} + '\\n')\nos._exit(1)\n"
    engine = seeded(candidate_engine(instrumented=True), fault, tmp_path / "fault")
    world = SimpleNamespace(
        name="fault", cwd=tmp_path, scope_args=(), state_roots={"home": tmp_path / "h"}
    )

    step = run_command(world, engine, ("list", "--format", "json"), dict(os.environ))

    assert step.returncode == 1 and step.stdout == "", step
    if marked:
        assert step.oracle_error is None, step.oracle_error
    else:
        assert (step.oracle_error or "").startswith("I6: JSON mode printed invalid JSON"), step


@pytest.mark.slow
@pytest.mark.parametrize(("producer", "world"), _matrix())
def test_every_producer_and_world_is_accepted(tmp_path: Path, producer: str, world: str) -> None:
    _assert_accepted(
        run_upgrade_cell(tmp_path, world, producer_engine(producer), candidate_engine())
    )


@pytest.mark.slow
@_ON_WINDOWS_RELEASED_0_40
def test_the_0_40_2_skills_change_is_red_and_its_fix_is_green(tmp_path: Path) -> None:
    """Kept expected-red pair: 0.40.2 diverges from a fresh install; 0.40.3 does not."""
    producer = producer_engine("0.40.1")
    red = run_upgrade_cell(tmp_path / "red", "skills-repo", producer, producer_engine("0.40.2"))
    _assert_installs(red.upgraded, "candidate")
    _assert_installs(red.control, "control")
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


def test_n_1_windsurf_hooks_are_retired_on_upgrade_and_the_users_entry_stays(
    tmp_path: Path,
) -> None:
    """#6694: Windsurf never read the .windsurf/hooks.json N-1 wrote. The candidate's
    first install removes APM's entries, keeps the user's, and says so in one [!].

    Pinned to 0.40.3, a release that wrote Windsurf hooks; N_1 stops writing them
    once it includes #6694."""
    producer, candidate = producer_engine("0.40.3"), candidate_engine()
    sel = SkillSelectionWorld.create(tmp_path / "w", producer.command)
    world = BUILDERS["primitives"](sel)
    manifest = load_yaml(world.cwd / "apm.yml")
    (prims,) = manifest["dependencies"]["apm"]
    manifest.update(targets=["windsurf"], executables={"allow": {prims: {"hooks": True}}})
    manifest["dependencies"].pop("mcp", None)
    dump_yaml(manifest, world.cwd / "apm.yml")
    config = world.cwd / ".windsurf" / "hooks.json"
    with serve(world) as env:
        produced = run_command(world, producer, ("install",), env)
        assert produced.returncode == 0, produced.output
        written = json.loads(config.read_text(encoding="utf-8"))["hooks"]
        assert written, f"N-1 must write the Windsurf hooks this cell retires: {written}"
        (event,) = written
        mine = {"hooks": [{"type": "command", "command": "echo mine"}]}
        written[event].append(mine)
        config.write_text(json.dumps({"hooks": written}), encoding="utf-8")
        upgraded = run_command(world, candidate, ("install",), env)
    assert upgraded.returncode == 0, upgraded.output
    assert json.loads(config.read_text(encoding="utf-8"))["hooks"] == {event: [mine]}
    assert not (world.cwd / ".windsurf" / "apm-hooks.json").exists()
    notices = [
        line
        for line in upgraded.output.splitlines()
        if "windsurf target never reads the hooks file APM wrote" in line
    ]
    assert len(notices) == 1 and prims in notices[0], upgraded.output
