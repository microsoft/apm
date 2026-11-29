"""History: upgrade from every supported prior lock generator (#4100).

PROMISE: P-OWN-lockfile-generator-compatibility -- the running CLI replays and
rewrites a lockfile an older (or unstamped) APM generated, and one a newer APM
generated in a format it reads, warning once on stderr for the newer one
(#5549; source: deps/lockfile_generator.py).
PROMISE: P-OWN-legacy-mcp-ownership-key-migration -- the first install after an
upgrade moves APM-written copilot MCP entries out of the retired
``.github/mcp.json`` into ``.mcp.json``; a retired file APM wrote that the
move leaves empty is deleted while Copilot stays selected (#4524) (source:
install/mcp/retired_destinations.py, install/mcp/ownership.py).

Prior generators come from ``tests/fixtures/upgrade_0361/t2``: the consumer
``plural`` (targets claude and copilot, one ``path: ../pkg`` dependency, one
self-defined HTTP MCP server) exactly as APM 0.35.1 and 0.36.0 wrote it,
lockfile_version 1. Two more rows derive from the 0.35.1 lock: no
``apm_version`` (generators before the stamp) and ``apm_version: unknown``
(the sentinel a CLI writes when it cannot read its own version). A newer
generator upgrades the same way, with one warning.

Each row runs through ``driver.run`` with org policy on, applies I1-I9 after
every step, pins the exact changed set of the upgrade and replays it with
the I3 pair and a converged rerun (I2).

Target history (T-6a, #4100): a project changes its declared targets between
two commands. TGT follows ruling #3 (the ``TARGET_CHANGES`` comment in
``tests/lifecycle/generator/factors.py``): the shape is the declared set
BEFORE the step; widened adds at least one target and drops none; narrowed
drops at least one previously declared target and may add others (a switch
counts as narrowed). Each history row deploys at the old targets, changes
``targets:`` in apm.yml, runs one command and credits the scenario-lane pairs
its factor assignment implies (``CREDITS``) through a real-CLI receipt.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest
import yaml

from tests.lifecycle.generator.rules import FROZEN_TARGET_CHANGE, FROZEN_TARGET_CHANGE_MESSAGES
from tests.lifecycle.oracles import Evidence, check_obligation, newer_writer_problems
from tests.lifecycle.scenarios._kit import Scenario, assert_changes, credits
from tests.lifecycle.world import use_policy

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise(
        "P-INV-I1",
        "P-INV-I2",
        "P-INV-I3",
        "P-INV-I5",
        "P-INV-I7",
        "P-OWN-lockfile-generator-compatibility",
        "P-OWN-legacy-mcp-ownership-key-migration",
    ),
]

FIXTURES = Path(__file__).parents[2] / "fixtures" / "upgrade_0361" / "t2"
TARGETS = ("claude", "copilot")
DEPLOYED = (
    ".agents/skills/pkg-skill/SKILL.md",
    ".claude/skills/pkg-skill/SKILL.md",
    ".github/instructions/style.instructions.md",
)
# Generator label -> (fixture release, apm_version line rewrite or None to keep).
PRIOR = {
    "0.35.1": ("v0.35.1", None),
    "0.36.0": ("v0.36.0", None),
    "unstamped": ("v0.35.1", ""),
    "unknown": ("v0.35.1", "apm_version: unknown\n"),
}
# An always-on rule older generators deployed; with no compiled AGENTS.md carrying
# it, install keeps it byte-for-byte in the 0.37 layout (#5343).
ROUTED_RULE = ".claude/rules/style.md"
# What the first install after the upgrade writes.
UPGRADE_WRITES = (
    "project:apm.lock.yaml",
    "project:.github/mcp.json",
    "project:.apm-local*",
    "project:apm_modules*",
)


def _check_out(world, release: str, generator_line: str | None) -> None:
    """Replace the world project with the fixture consumer and its sibling package."""
    source = FIXTURES / release
    shutil.rmtree(world.project)
    shutil.copytree(source / "plural", world.project)
    shutil.copytree(source / "pkg", world.project.parent / "pkg")
    if generator_line is not None:
        lock = world.project / "apm.lock.yaml"
        text = lock.read_text(encoding="utf-8")
        text, count = re.subn(r"^apm_version: .*\n", generator_line, text, flags=re.M)
        assert count == 1, "the fixture lock records its generator once"
        lock.write_text(text, encoding="utf-8")


def _servers(path: Path) -> set[str]:
    return set(json.loads(path.read_text(encoding="utf-8")).get("mcpServers", {}))


def _start(world, release: str, generator_line: str | None) -> Scenario:
    _check_out(world, release, generator_line)
    use_policy(world, "allow")
    scenario = Scenario(
        world, {"pkg": "../pkg"}, kinds={"pkg": ("other-file",)}, targets=TARGETS, policy="allow"
    )
    scenario.adopt("pkg")
    return scenario


@pytest.mark.parametrize("generator", sorted(PRIOR))
def test_upgrade_from_prior_generator(lifecycle_world, generator) -> None:
    scenario = _start(lifecycle_world, *PRIOR[generator])
    project = lifecycle_world.project
    deployed = {path: (project / path).read_bytes() for path in DEPLOYED}
    assert "srv" in _servers(project / ".github/mcp.json")
    rule = (project / ROUTED_RULE).read_bytes()

    step = scenario.run("install")
    _assert_upgraded(scenario, step, generator, deployed, rule)


def test_newer_generator_warns_and_upgrades_without_healing(lifecycle_world) -> None:
    """#5549: lockfile_version 1 is readable, so APM 99.0.0's stamp only warns.

    The stamp is the only record of what a ``copilot`` claim means (#4169):
    from 0.37 it names ``.mcp.json``, so nothing proves the retired
    ``.github/mcp.json`` is APM's and the install leaves it byte-identical.
    This is semantic dating of the claims, not compatibility: promise 1 only
    says the stamp never decides whether APM may use the lockfile. The same
    fixture with a pre-0.37 stamp still heals (``test_upgrade_from_prior_generator``).
    """
    scenario = _start(lifecycle_world, "v0.36.0", "apm_version: 99.0.0\n")
    project = lifecycle_world.project
    deployed = {path: (project / path).read_bytes() for path in DEPLOYED}
    rule = (project / ROUTED_RULE).read_bytes()
    retired = (project / ".github/mcp.json").read_bytes()

    step = scenario.run("install")
    problems = newer_writer_problems(step.result, "99.0.0")
    assert not problems, f"{problems}\n{step.output}"
    writes = tuple(path for path in UPGRADE_WRITES if path != "project:.github/mcp.json")
    _assert_upgraded(scenario, step, "99.0.0", deployed, rule, writes=writes, healed=False)
    assert (project / ".github/mcp.json").read_bytes() == retired, "an unproven owner is kept"


def _assert_upgraded(
    scenario: Scenario,
    step,
    generator: str,
    deployed,
    rule: bytes,
    *,
    writes: tuple[str, ...] = UPGRADE_WRITES,
    healed: bool = True,
) -> None:
    """The first install after an upgrade, then the I3 pair and a converged rerun (I2)."""
    project = scenario.world.project
    assert_changes(step.changed, writes, label=f"upgrade from {generator}")
    data = yaml.safe_load((project / "apm.lock.yaml").read_text(encoding="utf-8"))
    assert data["apm_version"] == _running_version(scenario)
    assert {path: (project / path).read_bytes() for path in DEPLOYED} == deployed
    assert (project / ROUTED_RULE).read_bytes() == rule, "no compile, so the rule stays"
    assert "srv" in _servers(project / ".mcp.json")
    if healed:
        # The fixture's retired file holds only APM's entry and Copilot stays
        # declared, so the healed, emptied file is deleted (#4524).
        assert not (project / ".github/mcp.json").exists(), "the emptied retired file is deleted"

    scenario.pair()
    rerun = scenario.run("install")
    assert_changes(rerun.changed, (), label="converged install after upgrade")
    scenario.finish()


def _running_version(scenario: Scenario) -> str:
    result = scenario.run("--version").result
    match = re.search(r"\d+\.\d+\.\d+\S*", result.stdout)
    assert match, result.stdout
    return match.group(0)


# -- target history (T-6a) ----------------------------------------------------------

# TGT value -> (declared targets before the step, after it); ruling #3.
TARGET_HISTORIES = {
    "single-narrowed": (("copilot",), ("claude",)),
    "single-widened": (("copilot",), ("copilot", "claude")),
    "multi-narrowed": (("copilot", "claude"), ("copilot",)),
    # Not cursor: Cursor-native hooks next to Claude's are a designed refusal.
    "multi-widened": (("copilot", "claude"), ("copilot", "claude", "gemini")),
}
# The world context every history row holds: project scope, served sources online,
# files deployed by the previous command and left untouched.
_CONTEXT = {"SCOPE": "project", "NET": "online", "DEPLOYED": "clean"}
# Package -> the units it proves: (SRC, PRIM, GATE) once its executables are approved.
_UNITS = {
    "p-skill:git": (("git", "skill", "none"),),
    "p-child": (("local-path", "skill", "none"),),
    # p-exec's loose bin/ never deploys at project scope (U-BIN), so no row proves a bin unit.
    "p-exec": (
        ("local-path", "hook", "allowed"),
        ("local-path", "mcp", "allowed"),
    ),
}
_PACKAGES = tuple(_UNITS)


def _assignments(op: str, tgt: str, packages, **modifiers: str) -> list[dict[str, str]]:
    return [
        {"OP": op, "TGT": tgt, "SRC": src, "PRIM": prim, "GATE": gate, **_CONTEXT, **modifiers}
        for name in packages
        for src, prim, gate in _UNITS[name]
    ]


def _history(world, tgt: str, packages=_PACKAGES) -> Scenario:
    """Deploy *packages* (executables approved) at the old targets, then declare the new ones."""
    before, after = TARGET_HISTORIES[tgt]
    use_policy(world, "allow")
    scenario = Scenario(world, packages, targets=before, policy="allow")
    scenario.run(f"install {' '.join(packages)}")
    if "p-exec" in packages:
        scenario.run("approve p-exec")
        scenario.run("install")
    scenario.assert_deployed()
    scenario.set_targets(*after)
    return scenario


@pytest.mark.parametrize("tgt", sorted(TARGET_HISTORIES))
def test_install_after_a_target_change(lifecycle_world, tgt) -> None:
    scenario = _history(lifecycle_world, tgt)
    scenario.run("install", credit=_assignments("install", tgt, _PACKAGES))
    scenario.assert_deployed()
    scenario.pair()
    rerun = scenario.run("install")
    assert_changes(rerun.changed, (), label=f"converged install after {tgt}")
    scenario.finish()


# pack writes its bundle here, so the row reads exactly what this pack produced.
_PACK_DIR = "build/history-pack"
# Row -> (command after the target change, OP, packages whose units it proves,
# factor overrides). Every row must exit 0: scenario-lane pairs are success pairs.
HISTORY_ROWS = {
    "update": ("update --yes", "update", _PACKAGES, {}),
    "uninstall": ("uninstall p-child", "uninstall", ("p-child",), {}),
    "prune": ("prune", "prune", _PACKAGES, {}),
    "compile": ("compile", "compile", _PACKAGES, {}),
    "lock": ("lock", "lock", _PACKAGES, {}),
    # audit --ci reports a target change as drift (exit 1, by design); plain audit
    # scans the deployed content and succeeds.
    "audit": ("audit", "audit", _PACKAGES, {}),
    # pack refuses local-path dependencies (development only), so its history holds
    # only the git dependency.
    "pack": (f"pack -o {_PACK_DIR}", "pack", ("p-skill:git",), {}),
    "deny": ("deny p-exec", "approve-deny", ("p-exec",), {"GATE": "denied-executable"}),
    "install-dry-run": ("install --dry-run", "install", _PACKAGES, {"DRYRUN": "on"}),
    "install-force": ("install --force", "install", _PACKAGES, {"FORCE": "on"}),
    "install-select": ("install p-child", "install", ("p-child",), {"SELECT": "on"}),
    "install-update": ("install --update", "install", _PACKAGES, {"UPDATE": "on"}),
}


def _row_assignments(row: str, tgt: str) -> list[dict[str, str]]:
    _, op, packages, overrides = HISTORY_ROWS[row]
    return [{**item, **overrides} for item in _assignments(op, tgt, packages)]


@pytest.mark.parametrize("tgt", sorted(TARGET_HISTORIES))
@pytest.mark.parametrize("row", sorted(HISTORY_ROWS))
def test_command_after_a_target_change(lifecycle_world, row, tgt) -> None:
    line, _, packages, _ = HISTORY_ROWS[row]
    scenario = _history(lifecycle_world, tgt, packages if row == "pack" else _PACKAGES)
    step = scenario.run(line, credit=_row_assignments(row, tgt))
    # Every row must succeed to earn its receipts (scenario-lane pairs are success pairs).
    assert step.result.returncode == 0, step.output
    if row == "pack":
        packed = sorted((lifecycle_world.project / _PACK_DIR).rglob("skills/p-skill/SKILL.md"))
        assert len(packed) == 1, f"{packed}\n{step.output}"
        assert "Use p-skill." in packed[0].read_text(encoding="utf-8"), step.output
    scenario.finish()


# --frozen refuses any declared-target change before it changes anything (U11): a
# dropped target (#4517) and an added one. This row witnesses the refusal cell U11
# maps every changed-TGT x FROZEN pair to, and is the detecting gate of that
# designed refusal (H5): if frozen ever accepts a target change, the cell fails.


@pytest.mark.parametrize("tgt", sorted(TARGET_HISTORIES))
def test_frozen_refuses_a_target_change(lifecycle_world, tgt) -> None:
    scenario = _history(lifecycle_world, tgt)
    narrowed, widened = FROZEN_TARGET_CHANGE_MESSAGES
    if tgt.endswith("widened"):
        step = scenario.run("install --frozen", exit=1)
        assert re.search(widened, " ".join(step.output.split())), step.output
        assert_changes(step.changed, (), label=f"frozen after {tgt}")
        scenario.finish()
        return
    step = scenario.run("install --frozen", exit=1)
    assert_changes(step.changed, (), label=f"frozen after {tgt}")
    check_obligation(
        FROZEN_TARGET_CHANGE,
        strength="e2e-evidence",
        before=step.before,
        after=step.after,
        result=step.result,
        evidence=Evidence(
            exit=1,
            output_matches=(narrowed,),
            unchanged={root: ("*",) for root in scenario.snapshot_roots()},
        ),
    )
    scenario.finish()


CREDITS = credits(
    __file__,
    {
        **{
            f"test_install_after_a_target_change[{tgt}]": _assignments("install", tgt, _PACKAGES)
            for tgt in TARGET_HISTORIES
        },
        **{
            f"test_command_after_a_target_change[{row}-{tgt}]": _row_assignments(row, tgt)
            for row in HISTORY_ROWS
            for tgt in TARGET_HISTORIES
        },
    },
)
