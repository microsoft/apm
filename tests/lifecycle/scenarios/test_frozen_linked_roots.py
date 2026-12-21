"""``apm install -g --frozen`` judges the bytes on disk under every root spelling (#7480).

PROMISE: P-LAW-audit.lock_integrity_detects_tamper -- a frozen install compares every deployed
file with the hash apm.lock.yaml records, using the bytes on disk, whether the
harness folder (``~/.agents``, ``~/.claude``), APM's home folder or its
``apm_modules`` folder is reached through a link. On a mismatch it exits 1, prints
no "verified" line, writes nothing and prints one tip that converges when run
verbatim (source: docs/src/content/docs/reference/cli/install.md, ``--frozen``).
CELL: OP=install FROZEN SRC=local PRIM=skill SCOPE=user TGT=copilot,claude
OWNER: src/apm_cli/policy/ci_checks.py::verify_deployed_file_hashes

Every cell runs under an org policy with ``enforcement: block``. The skill links
to a file outside its own folder, so its deployed text depends on where the
package's ``apm_modules`` copy lives. Two ways to put a deployed file off the
lock: "move" installs with the harness folder already linked from dotfiles, then
links APM's folder too (the next render differs); "edit" moves both folders into
dotfiles after the install, then appends a note to the deployed file.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
from pathlib import Path

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.known import KnownFailure
from tests.lifecycle.world.contract import World
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise(
        "P-INV-I1",
        "P-INV-I2",
        "P-INV-I3",
        "P-INV-I6",
        "P-INV-I7",
        "P-LAW-audit.lock_integrity_detects_tamper",
    ),
]

_POLICY = (
    'name: org\nversion: "1.0"\nenforcement: block\n'
    "compilation:\n  target:\n    allow:\n      - claude\n      - copilot\n"
)
_SKILL = (
    "---\nname: t-link\ndescription: Links out.\n---\n\nRead [the guide](../../docs/guide.md).\n"
)
_REFUSAL = "--frozen: deployed files do not match the hashes recorded in apm.lock.yaml."
_VERIFIED = "verified against apm.lock.yaml"
_REASON = re.compile(r"^\s+- (\S+): expected sha256:", re.M)
_TIP_COMMAND = re.compile(r"run '(apm [^']+)'", re.I)
_ELAPSED = re.compile(r"\d+\.\d+s\b")
# (target, the harness folder in HOME it deploys skills to)
_HARNESSES = (("copilot", ".agents"), ("claude", ".claude"))

# A refused -g --frozen under a linked ~/.apm leaves its receipt rewritten and a
# retained snapshot behind; the deployed file itself is restored.
_LINKED_HOME_ROLLBACK = KnownFailure(
    tracking="#7473",
    reason="a refused frozen install under a linked APM home folder keeps install bookkeeping",
    match=r"Law C",
)
# Audit's replay renders the linked skill's link text differently from install.
_AUDIT_REPLAY = KnownFailure(
    tracking="#7481",
    reason="audit --ci replay reports a linked root's converged skill as modified",
    match=r"audit --ci after convergence",
)


def _text(result) -> str:
    return f"{result.stdout}\n{result.stderr}"


def _tree(root: Path) -> dict[str, bytes]:
    """Every regular file's bytes under *root*, followed through no link."""
    files = {}
    for dirpath, _dirs, names in os.walk(root):
        for name in names:
            path = Path(dirpath) / name
            if not path.is_symlink():
                files[path.as_posix()] = path.read_bytes()
    return files


def _link_in(world: World, name: str) -> Path:
    """Make ``HOME/<name>`` a link into a dotfiles folder in HOME; return the real folder."""
    real = world.home / "dotfiles" / name.lstrip(".")
    real.parent.mkdir(parents=True, exist_ok=True)
    live = world.home / name
    if live.exists() and not live.is_symlink():
        shutil.move(live, real)
    else:
        real.mkdir()
    os.symlink(real, live)
    return real


def _relink_apm(world: World, layout: str) -> None:
    """Reach APM's folder (``apm-home-link``) or its apm_modules (``modules-link``) by a link."""
    if layout == "apm-home-link":
        _link_in(world, ".apm")
    elif layout == "modules-link":
        modules = world.apm_home / "apm_modules"
        modules.mkdir(exist_ok=True)
        real = world.home / "dotfiles" / "apm_modules"
        real.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(modules, real)
        os.symlink(real, modules)


def _world(
    world: World, target: str, harness: str, layout: str, *, link_harness: bool, link_apm: bool
) -> Path:
    """User manifest + policy, then install, with the harness / APM folders linked first."""
    assert world.apm_home == world.home / ".apm", world.apm_home
    world.env.pop("APM_HOME", None)
    policy = world.root / "org-policy.yml"
    policy.write_text(_POLICY, encoding="utf-8")
    configured = driver.run(world, ["config", "set", "policy-source", str(policy)])
    assert configured.returncode == 0, _text(configured)
    factory = LocalPackageFactory(world.root / "link-packages")
    package = factory.create("t-link", version="1.0.0")
    factory.add_skill(package, "t-link", _SKILL)
    (package.root / "docs").mkdir(exist_ok=True)
    (package.root / "docs" / "guide.md").write_text("# Guide\n", encoding="utf-8")
    world.apm_home.mkdir(parents=True, exist_ok=True)
    manifest = {
        "name": "user",
        "version": "1.0.0",
        "targets": [target],
        "dependencies": {"apm": [package.root.as_posix()]},
    }
    (world.apm_home / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    if link_harness:
        _link_in(world, harness)
    if link_apm:
        _relink_apm(world, layout)
    installed = driver.run(world, ["install"], scope="user")
    output = _text(installed)
    assert installed.returncode == 0, output
    assert "no enforcement applied" not in output, output
    return world.home / harness / "skills" / "t-link" / "SKILL.md"


def _run_verbatim(world: World, line: str):
    """Run a printed command exactly as printed, from the user-scope working directory."""
    args = shlex.split(line)
    assert args[0] == "apm", line
    driver.seed_world_homes(world)
    runner = ApmLifecycleRunner(driver.driver_command(), timeout_seconds=driver.TIMEOUT_SECONDS)
    return runner.run(
        tuple(args[1:]),
        cwd=driver.command_cwd(world, "user"),
        env=driver.driver_env(world.env),
        scenario_id="lifecycle-printed-hint",
    )


def _cells():
    for layout in ("apm-home-link", "modules-link"):
        for target, harness in _HARNESSES:
            for case in ("move", "edit"):
                marks = [_AUDIT_REPLAY.mark()]
                if layout == "apm-home-link" and case == "move":
                    marks = [_LINKED_HOME_ROLLBACK.mark()]
                yield pytest.param(
                    layout, target, harness, case, marks=marks, id=f"{layout}-{harness}-{case}"
                )
    yield pytest.param("plain", "copilot", ".agents", "edit", id="plain-.agents-edit")


@pytest.mark.parametrize(("layout", "target", "harness", "case"), _cells())
def test_a_frozen_install_refuses_deployed_bytes_the_lock_does_not_record(
    lifecycle_world: World, layout: str, target: str, harness: str, case: str
) -> None:
    """Red on main 6f0a7b47 in every linked cell: rc 0, "Deployed files verified against
    apm.lock.yaml", the skill and its deployment receipt rewritten off the lock. The
    plain cell is the control: main already refuses it."""
    world = lifecycle_world
    linked = layout != "plain"
    skill = _world(
        world, target, harness, layout, link_harness=linked and case == "move", link_apm=False
    )
    locked = skill.read_bytes()
    if linked and case == "edit":
        _link_in(world, harness)  # moved into dotfiles with APM's folder, then edited
    _relink_apm(world, layout)
    if case == "edit":
        skill.write_bytes(locked + b"\nMy own note.\n")

    before = _tree(world.home)
    outputs = []
    for _ in range(3):
        # driver.run also judges Law C: a refusal leaves HOME byte-identical.
        refused = driver.run(world, ["install", "--frozen"], scope="user")
        output = _text(refused)
        assert refused.returncode == 1, output
        assert _REFUSAL in output, output
        assert _VERIFIED not in output, output
        assert _tree(world.home) == before, output  # I7, and x3 accumulates nothing
        assert output.isascii(), output  # I6
        outputs.append(_ELAPSED.sub("<t>", output))
    assert outputs[0] == outputs[2], outputs  # the same refusal every time

    tips = [line for line in outputs[0].splitlines() if "Tip:" in line]
    assert len(tips) == 1, outputs[0]
    commands = _TIP_COMMAND.findall(tips[0])
    assert len(commands) == 1, tips[0]
    listed = _REASON.findall(outputs[0])
    # The lock may name the linked folder's real path; either reaches the one file.
    assert [(world.home / path).resolve() for path in listed] == [skill.resolve()], outputs[0]

    # The tip, run verbatim: move the listed files aside, then its one command.
    aside = world.root / "aside"
    aside.mkdir()
    for relative in listed:
        shutil.move(world.home / relative, aside / Path(relative).name)
    converged = _run_verbatim(world, commands[0])
    assert converged.returncode == 0, _text(converged)
    assert skill.is_file(), _text(converged)

    frozen = driver.run(world, ["install", "--frozen"], scope="user")
    output = _text(frozen)
    assert frozen.returncode == 0, output
    assert _VERIFIED in output, output
    settled = _tree(world.home)
    again = driver.run(world, ["install", "--frozen"], scope="user")
    assert again.returncode == 0, _text(again)
    assert _tree(world.home) == settled  # I2
    audit = driver.run(world, ["audit", "--ci"], scope="apm-home")
    assert audit.returncode == 0, "audit --ci after convergence: " + _text(audit)  # I3


@pytest.mark.parametrize(
    ("layout", "target", "harness"),
    [
        pytest.param(layout, target, harness, id=f"{layout}-{harness}")
        for layout in ("apm-home-link", "modules-link")
        for target, harness in _HARNESSES
    ],
)
def test_a_frozen_install_verifies_matching_bytes_under_linked_roots(
    lifecycle_world: World, layout: str, target: str, harness: str
) -> None:
    """Control: with every link in place before the install, the deployed bytes match
    the lock, and --frozen verifies them three times without writing."""
    world = lifecycle_world
    skill = _world(world, target, harness, layout, link_harness=True, link_apm=True)
    locked = skill.read_bytes()
    before = _tree(world.home)
    for _ in range(3):
        frozen = driver.run(world, ["install", "--frozen"], scope="user")
        output = _text(frozen)
        assert frozen.returncode == 0, output
        assert _VERIFIED in output, output
        assert _tree(world.home) == before, output
    assert skill.read_bytes() == locked


@pytest.mark.parametrize("leg", ["frozen", pytest.param("audit", marks=_AUDIT_REPLAY.mark())])
def test_a_shared_skill_folder_two_harnesses_read_verifies(
    lifecycle_world: World, leg: str
) -> None:
    """Control (#2655 shared root): CLAUDE_CONFIG_DIR and COPILOT_HOME name one folder,
    so two lock claims reach one physical SKILL.md. --frozen verifies it three times."""
    world = lifecycle_world
    shared = world.home / "shared"
    shared.mkdir()
    world.env.update({"CLAUDE_CONFIG_DIR": str(shared), "COPILOT_HOME": str(shared)})
    _world(world, "copilot", ".agents", "plain", link_harness=False, link_apm=False)
    manifest_path = world.apm_home / "apm.yml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["targets"] = ["copilot", "claude"]
    manifest_path.write_text(yaml.safe_dump(manifest), encoding="utf-8")
    installed = driver.run(world, ["install"], scope="user")
    assert installed.returncode == 0, _text(installed)
    lock = (world.apm_home / "apm.lock.yaml").read_text(encoding="utf-8")
    assert "shared/skills/t-link/SKILL.md" in lock, lock
    before = _tree(world.home)
    if leg == "frozen":
        for _ in range(3):
            frozen = driver.run(world, ["install", "--frozen"], scope="user")
            output = _text(frozen)
            assert frozen.returncode == 0, output
            assert _VERIFIED in output, output
            assert _tree(world.home) == before, output
        return
    audit = driver.run(world, ["audit", "--ci"], scope="apm-home")
    assert audit.returncode == 0, "audit --ci after convergence: " + _text(audit)
