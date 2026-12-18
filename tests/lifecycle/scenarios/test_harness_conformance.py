"""Harness conformance witnesses, parametrized only from the contract.

PROMISE: HC-DEPLOY-01.skills -- each skill deploys to the target's skills path at
the scope and is recorded in the lock (source: docs/src/content/docs/reference/cli/install.md;
tests/lifecycle/harness_contract.py).

Targets come from ``harness_contract.applicable``, never from a literal list. Only
cells the ratchet (``tests/quality/harness_conformance.json``) lists as
``required`` run here; a ``baseline`` cell joins once it gets a witness, which
moves it to ``required`` and shrinks the baseline. ``HC_DISCOVER=1`` runs every
applicable cell instead, to find the cells a new witness can move to ``required``.

Every witness checks its decisive CLI step through ``check_obligation`` with the
cell id ``<promise>|<target>|<scope>``. Deployed paths come from the registry
profile scoped to the cell or from the lockfile row the install wrote, so one
assertion holds for every layout. Oracles are files, lock rows, exit codes and
CLI output; no harness CLI runs here (that is ``scripts/real_harness``).
"""

from __future__ import annotations

import hashlib
import json
import os
import pty
import re
import select
import shutil
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml

from apm_cli.core import target_detection
from apm_cli.deps.lockfile import LockFile
from apm_cli.install.target_warnings import RETIRED_HOOKS_WARNING, UNSUPPORTED_PRIMITIVES_WARNING
from apm_cli.integration.hook_native_formats import retired_hook_target
from apm_cli.integration.targets import KNOWN_TARGETS, USER_ROOT_VARIABLES
from tests.lifecycle import driver, harness_contract
from tests.lifecycle.harness_contract import PROJECT, USER
from tests.lifecycle.harness_ratchet import load_ratchet
from tests.lifecycle.known import KnownFailure
from tests.lifecycle.oracles import Evidence, check_obligation
from tests.lifecycle.world import World, use_policy
from tests.lifecycle.world.builder import HOME_HARNESSES
from tests.utils.apm_lifecycle_runner import CommandResult
from tests.utils.artifact_snapshot import ArtifactSnapshotSet
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise(
        "P-COMPAT-harness-conformance", "P-INV-I1", "P-INV-I2", "P-INV-I3", "P-INV-I7"
    ),
]

_SKILL = "p-skill"


def _cells(promise_id: str, scope: str) -> list:
    required = load_ratchet().required
    return [
        pytest.param(target, id=target)
        for target, cell_scope in harness_contract.applicable(promise_id, scope=scope)
        if harness_contract.cell_id(promise_id, target, cell_scope) in required
    ]


def _enable_flag(world: World, profile) -> None:
    flag = profile.capability.experimental_flag
    if flag:
        result = driver.run(world, ("experimental", "enable", flag.replace("_", "-")))
        assert result.returncode == 0, result.stdout + result.stderr


def _skill_path(profile) -> str:
    mapping = profile.primitives["skills"]
    return f"{mapping.deploy_root or profile.root_dir}/{mapping.subdir}/{_SKILL}/SKILL.md"


def _receipt(world: World) -> dict:
    """``receipt.files`` of the clone's overlay state (``<git-dir>/apm/harness-overlay.json``)."""
    git_dir = subprocess.run(
        ["git", "-C", str(world.project), "rev-parse", "--absolute-git-dir"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    path = Path(git_dir) / "apm" / "harness-overlay.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    return (data.get("receipt") or {}).get("files") or {}


@pytest.mark.parametrize("target", _cells("HC-DEPLOY-01.skills", harness_contract.PROJECT))
def test_a_skill_deploys_to_the_target_skills_root(lifecycle_world: World, target: str) -> None:
    """Declared world (``targets: [copilot]``, #6608): a harness outside the team deploys
    personally, recorded in the clone's overlay receipt, and never changes the lock."""
    world = lifecycle_world
    team = (yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8")) or {}).get(
        "targets"
    )
    if target in team:  # the team's own harness deploys and locks, as before
        _a_skill_deploys_and_locks(world, target)
        return
    subprocess.run(["git", "init", "-q", str(world.project)], check=True)  # receipt home
    profile = KNOWN_TARGETS[target]
    _enable_flag(world, profile)
    expected = _skill_path(profile)
    spec = world.packages[f"{_SKILL}:git"].spec
    team_install = driver.run(world, ("install", spec))
    assert team_install.returncode == 0, team_install.stdout + team_install.stderr
    lock_before = (world.project / "apm.lock.yaml").read_bytes()
    roots = {"project": world.project}
    before = ArtifactSnapshotSet.capture(roots)

    result = driver.run(world, ("install", spec, "--target", target))

    after = ArtifactSnapshotSet.capture(roots)
    receipt = _receipt(world)
    if expected in lock_before.decode("utf-8"):  # a skills root the team shares: the team's file
        assert expected not in receipt, f"the team's {expected} was recorded as personal"
    else:
        assert (receipt.get(expected) or {}).get("harness") == target, (
            f"{expected} not in the overlay receipt for {target}: {sorted(receipt)}\n"
            f"{result.stdout}{result.stderr}"
        )
    assert (world.project / "apm.lock.yaml").read_bytes() == lock_before, (
        f"a personal {target} install changed apm.lock.yaml\n{result.stdout}{result.stderr}"
    )
    check_obligation(
        harness_contract.cell_id("HC-DEPLOY-01.skills", target, harness_contract.PROJECT),
        strength=harness_contract.STRENGTH,
        before=before,
        after=after,
        result=result,
        evidence=Evidence(present={"project": [expected]}, exit=0),
    )


@pytest.mark.parametrize("target", _cells("HC-DEPLOY-01.skills", harness_contract.PROJECT))
def test_a_skill_deploys_and_locks_with_no_declared_targets(
    lifecycle_world: World, target: str
) -> None:
    """Negative control (#6608, rule (e)): no ``targets:`` key, the old row verbatim."""
    manifest = lifecycle_world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
    data.pop("targets", None)
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")

    _a_skill_deploys_and_locks(lifecycle_world, target)

    lock = (lifecycle_world.project / "apm.lock.yaml").read_text(encoding="utf-8")
    assert _skill_path(KNOWN_TARGETS[target]) in lock


def test_outside_git_a_declared_project_deploys_and_locks_any_target(
    lifecycle_world: World,
) -> None:
    """#6608 item (4) cell (a): outside git a project is legacy, so a --target the
    declared targets do not name deploys and locks as on main, and no personal state
    exists anywhere (cell (b), inside git, is the declared skill row above)."""
    world = lifecycle_world
    declared = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))["targets"]
    target = next(
        param.values[0]
        for param in _cells("HC-DEPLOY-01.skills", harness_contract.PROJECT)
        if param.values[0] not in declared
    )
    profile = KNOWN_TARGETS[target]
    _enable_flag(world, profile)
    expected = _skill_path(profile)

    result = driver.run(
        world, ("install", world.packages[f"{_SKILL}:git"].spec, "--target", target)
    )

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert (world.project / expected).is_file(), output
    lock = (world.project / "apm.lock.yaml").read_text(encoding="utf-8")
    assert expected in lock, f"outside git the lock must record {expected}\n{output}"
    assert not (world.project / ".git").exists()
    assert not list(world.root.rglob("harness-overlay.json")), "personal state outside git"


def _a_skill_deploys_and_locks(lifecycle_world: World, target: str) -> None:
    """The pre-#6608 row: the install deploys the skill and the lock records it."""
    world = lifecycle_world
    profile = KNOWN_TARGETS[target]
    _enable_flag(world, profile)
    expected = _skill_path(profile)
    roots = {"project": world.project}
    before = ArtifactSnapshotSet.capture(roots)

    result = driver.run(
        world, ("install", world.packages[f"{_SKILL}:git"].spec, "--target", target)
    )

    after = ArtifactSnapshotSet.capture(roots)
    lock = (world.project / "apm.lock.yaml").read_text(encoding="utf-8")
    assert expected in lock, (
        f"I1: {expected} not recorded in the lock\n{result.stdout}{result.stderr}"
    )
    check_obligation(
        harness_contract.cell_id("HC-DEPLOY-01.skills", target, harness_contract.PROJECT),
        strength=harness_contract.STRENGTH,
        before=before,
        after=after,
        result=result,
        evidence=Evidence(present={"project": [expected]}, exit=0),
    )


# -- surface witnesses (#3047): one test per promise, cells from the contract ----

PACKAGE = "hc-kit"
SKILL = "hc-kit-skill"
COMMAND = "hc-review"
MARKER = "HC_KIT_INSTRUCTION_MARKER"
AGENT_MARKER = "HC_KIT_AGENT_MARKER"
HOOK_MARKER = "hc-kit-hook-marker"
# compile_family -> context file: "<FAMILY>.md" at the root, except these.
CONTEXT_FILES = {"vscode": ".github/copilot-instructions.md"}


# Required cells whose witness is a strict KnownFailure the ratchet ledger
# (required_known_failing) lists; empty while every required witness earns a receipt.
_KNOWN: dict[str, KnownFailure] = {}


def _hc(promise_id: str, scope: str | None = None, known: tuple[KnownFailure, ...] = ()) -> list:
    """(target, scope) params of *promise_id*: required and known_failing cells (the latter
    marked with the *known* entry citing the issue the ratchet names), or every
    applicable one."""
    ratchet = load_ratchet()
    discover = os.environ.get("HC_DISCOVER") == "1"
    params = []
    for target, cell_scope in harness_contract.applicable(promise_id, scope=scope):
        cell = harness_contract.cell_id(promise_id, target, cell_scope)
        marks: tuple = ()
        if cell in ratchet.known_failing:
            issue = ratchet.known_failing[cell]
            match = [k for k in known if k.tracking == issue]
            assert match, f"{cell}: the witness has no KnownFailure citing {issue}"
            marks = (match[0].mark(),)
        elif discover or cell in ratchet.required:
            ledgered = _KNOWN.get(cell)
            marks = (ledgered.mark(),) if ledgered is not None else ()
        else:
            continue
        params.append(pytest.param(target, cell_scope, id=f"{target}-{cell_scope}", marks=marks))
    return params


def _line(pattern: str) -> str:
    """*pattern* as one whole output line (matched with re.M by the oracle)."""
    return rf"^{pattern}$"


def _has_line(stream: str, pattern: str) -> bool:
    """Whether one line of *stream* (the owner's stream, CRLF-normalized) is *pattern*."""
    return re.search(_line(pattern), stream.replace("\r\n", "\n"), re.M) is not None


def _profile(name: str):
    return KNOWN_TARGETS[name]


# -- world ---------------------------------------------------------------------


@dataclass
class Scene:
    world: World
    target: str
    scope: str
    package: Path
    extra_roots: dict | None = None

    @property
    def manifest_root(self) -> Path:
        return self.world.apm_home if self.scope == "user" else self.world.project

    @property
    def deploy_root(self) -> Path:
        return self.world.home if self.scope == "user" else self.world.project

    @property
    def root_id(self) -> str:
        return "home" if self.scope == "user" else "project"

    @property
    def spec(self) -> str:
        if self.scope == "user":
            return str(self.package)
        return "./" + self.package.relative_to(self.world.project).as_posix()

    def apm(self, *args: str, expect: int | None = 0) -> CommandResult:
        result = driver.run(self.world, args, scope=self.scope)
        if expect is not None:
            assert result.returncode == expect, (
                f"[{self.target}/{self.scope}] apm {' '.join(args)} exited "
                f"{result.returncode}, expected {expect}\n{result.stdout}\n{result.stderr}"
            )
        return result

    def snapshot(self) -> ArtifactSnapshotSet:
        roots = {"project": self.world.project, "home": self.world.home}
        if not self.world.apm_home.resolve().is_relative_to(self.world.home.resolve()):
            roots["apm-home"] = self.world.apm_home
        return ArtifactSnapshotSet.capture({**roots, **(self.extra_roots or {})})

    def witness(self, promise: str, before, result, evidence: Evidence) -> None:
        check_obligation(
            f"{promise}|{self.target}|{self.scope}",
            strength=harness_contract.STRENGTH,
            before=before,
            after=self.snapshot(),
            result=result,
            evidence=evidence,
            scope=self.scope,
        )

    def set_targets(self, *targets: str) -> None:
        manifest = self.manifest_root / "apm.yml"
        data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
        data["targets"] = list(targets)
        manifest.write_text(yaml.safe_dump(data), encoding="utf-8")

    def drop_dependencies(self) -> None:
        manifest = self.manifest_root / "apm.yml"
        data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
        data["dependencies"] = {"apm": []}
        manifest.write_text(yaml.safe_dump(data), encoding="utf-8")

    def lock_row(self):
        lock = LockFile.read(self.manifest_root / "apm.lock.yaml")
        rows = [] if lock is None else lock.get_package_dependencies()
        rows = [r for r in rows if PACKAGE in f"{r.repo_url} {r.local_path or ''}"]
        return rows[0] if rows else None

    def deployed(self) -> list[str]:
        """Deployed files (relative to the deploy root) the lock row records."""
        row = self.lock_row()
        assert row is not None, f"[{self.target}/{self.scope}] no lock row for {PACKAGE}"
        files: list[str] = []
        for rel in row.deployed_files or []:
            path = self.deploy_root / rel
            if path.is_dir():
                files += [p.relative_to(self.deploy_root).as_posix() for p in path.rglob("*")]
            elif path.is_file():
                files.append(rel)
        files = sorted(f for f in files if (self.deploy_root / f).is_file())
        assert files, f"[{self.target}/{self.scope}] the lock row lists no deployed file"
        return files

    def primitive_path(self, primitive: str, name: str) -> str:
        """Where the registry says *primitive* *name* lands at this scope."""
        scoped = _profile(self.target).for_scope(user_scope=self.scope == "user")
        assert scoped is not None, f"[{self.target}] no {self.scope} profile"
        mapping = scoped.primitives[primitive]
        root = mapping.deploy_root or scoped.root_dir
        if self.scope == "user" and Path(root).is_absolute():
            root = Path(root).relative_to(self.world.home).as_posix()
        return f"{root}/{mapping.subdir}/{name}{mapping.extension}"


def _author(root: Path, *, extras: bool = False) -> Path:
    factory = LocalPackageFactory(root)
    package = factory.create(PACKAGE, version="1.0.0")
    factory.add_skill(package, SKILL, f"---\nname: {SKILL}\ndescription: hc\n---\n\nUse hc.\n")
    factory.add_command(package, COMMAND, "---\ndescription: hc\n---\n\nReview hc.\n")
    factory.add_instruction(package, "hc", f"---\ndescription: hc\n---\n\n{MARKER}\n")
    if extras:
        factory.add_agent(
            package, "hc-agent", f"---\nname: hc-agent\ndescription: hc\n---\n\n{AGENT_MARKER}\n"
        )
        hook = {"command": f"echo {HOOK_MARKER}"}
        factory.add_hook(package, "hc", {"hooks": {"SessionStart": [{"hooks": [hook]}]}})
    return package.root


def _scene(
    world: World,
    target: str,
    scope: str = "project",
    *,
    extras: bool = False,
    author: Callable[[Path], Path] | None = None,
) -> Scene:
    use_policy(world, "allow")
    _enable_flag(world, _profile(target))
    base = world.root / "hc-src" if scope == "user" else world.project / "vendor"
    package = author(base) if author is not None else _author(base, extras=extras)
    scene = Scene(world, target, scope, package)
    scene.set_targets(target)
    return scene


def _flat(result: CommandResult) -> str:
    return " ".join(f"{result.stdout}\n{result.stderr}".split())


def _fresh(world: World, target: str, name: str = "fresh") -> Path:
    """A project with only *target*'s detection signal (registry table) and no apm.yml."""
    project = world.root / name
    signal = target_detection.CANONICAL_SIGNAL[target]
    (project / signal.rstrip("/")).parent.mkdir(parents=True, exist_ok=True)
    if signal.endswith("/"):
        (project / signal.rstrip("/")).mkdir()
    else:
        (project / signal).write_text("signal\n", encoding="utf-8")
    return project


class _At:
    """A driver world rooted at another project directory (same hermetic env)."""

    def __init__(self, world: World, project: Path) -> None:
        self.project, self.env, self.user_cwd = project, world.env, None


# -- HC-DETECT-01 / HC-TARGETS-01 / HC-INIT-01 ---------------------------------


@pytest.mark.parametrize(("target", "scope"), _hc("HC-DETECT-01"))
def test_hc_detect_01(lifecycle_world: World, target, scope) -> None:
    project = _fresh(lifecycle_world, target)
    scene = Scene(lifecycle_world, target, scope, project, {"fresh": project})
    before = scene.snapshot()

    result = driver.run(_At(lifecycle_world, project), ("targets", "--json"), scope=scope)

    lines = result.stdout.splitlines()
    start = next((i for i, line in enumerate(lines) if line.strip() == "["), None)
    rows = (
        {r["target"]: r["status"] for r in json.loads("\n".join(lines[start:]))}
        if start is not None
        else {}
    )
    assert rows.get(target) == "active", rows
    scene.witness(
        "HC-DETECT-01",
        before,
        result,
        Evidence(
            exit=0,
            output_matches=[rf'"target": "{re.escape(target)}"'],
            unchanged={"fresh": [target_detection.CANONICAL_SIGNAL[target].rstrip("/")]},
        ),
    )

    # One flagless install in the same project deploys under the detected target's roots.
    use_policy(lifecycle_world, "allow")
    package = _author(project / "vendor")
    spec = "./" + package.relative_to(project).as_posix()
    before = scene.snapshot()
    install = driver.run(_At(lifecycle_world, project), ("install", spec), scope=scope)
    assert install.returncode == 0, _flat(install)
    deployed = _detected_install_files(project)
    roots = _primitive_dirs(target)
    outside = [rel for rel in deployed if not any(rel.startswith(f"{r}/") for r in roots)]
    scene.witness(
        "HC-DETECT-01",
        before,
        install,
        Evidence(
            exit=0,
            present={"fresh": deployed},
            expected={"deployed_any": True, "outside_roots": []},
            observed={"deployed_any": bool(deployed), "outside_roots": outside},
        ),
    )


def _primitive_dirs(target: str) -> list[str]:
    """Project directories the registry profile of *target* deploys primitives into."""
    profile = _profile(target)
    return sorted(
        {f"{m.deploy_root or profile.root_dir}/{m.subdir}" for m in profile.primitives.values()}
    )


def _detected_install_files(project: Path) -> list[str]:
    """Files the lock row of ``PACKAGE`` records under *project* (directories expanded)."""
    lock = LockFile.read(project / "apm.lock.yaml")
    rows = [] if lock is None else lock.get_package_dependencies()
    files: set[str] = set()
    for row in rows:
        if PACKAGE not in f"{row.repo_url} {row.local_path or ''}":
            continue
        for rel in row.deployed_files or []:
            path = project / rel
            if path.is_dir():
                files |= {p.relative_to(project).as_posix() for p in path.rglob("*") if p.is_file()}
            elif path.is_file():
                files.add(rel)
    return sorted(files)


@pytest.mark.parametrize(("target", "scope"), _hc("HC-TARGETS-01"))
def test_hc_targets_01(lifecycle_world: World, target, scope) -> None:
    """``apm targets --json --all`` lists the target with a status and its deploy dir.

    The promise is project-scope (``apm targets`` has no user-scope form), so the
    row is compared with the registry's project root.
    """
    scene = Scene(lifecycle_world, target, scope, lifecycle_world.root)
    before = scene.snapshot()

    result = driver.run(lifecycle_world, ("targets", "--json", "--all"), scope="project")

    lines = result.stdout.splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip() == "[")
    rows = {r["target"]: r for r in json.loads("\n".join(lines[start:]))}
    assert target in rows and rows[target].get("status"), sorted(rows)
    row = rows[target]
    scene.witness(
        "HC-TARGETS-01",
        before,
        result,
        Evidence(
            exit=0,
            output_matches=[rf'"target": "{re.escape(target)}"'],
            unchanged={"home": [".apm"]},
            expected={"status": True, "deploy_dir": f"{_profile(target).root_dir}/"},
            observed={
                "status": row.get("status") in ("active", "inactive"),
                "deploy_dir": row.get("deploy_dir"),
            },
        ),
    )


_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\r")


def _init_with_picker(world: World, project: Path, target: str) -> CommandResult:
    """Run ``apm init`` in a pseudo-terminal, toggle *target* in the picker, accept the rest.

    Every prompt is answered once (Enter accepts its default); at the target
    picker the target's number is sent first when it is not already selected.
    """
    argv = (*driver.driver_command(), "init")
    controller, worker = pty.openpty()
    proc = subprocess.Popen(
        argv,
        cwd=project,
        env=driver.driver_env(world.env),
        stdin=worker,
        stdout=worker,
        stderr=worker,
        close_fds=True,
    )
    os.close(worker)
    raw, answered, toggled = "", 0, False
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline and proc.poll() is None:
        ready, _, _ = select.select([controller], [], [], 0.3)
        if ready:
            try:
                chunk = os.read(controller, 65536).decode("utf-8", "replace")
            except OSError:
                break
            raw += chunk
            continue
        text = _ANSI.sub("", raw)
        if len(text) <= answered or not text.rstrip().endswith((":", "?", "]", ")")):
            continue
        reply = "\n"
        if not toggled and "Select targets for this project" in text:
            toggled = True
            row = re.search(rf"^\s*(\d+)\. \[([ x])\] {re.escape(target)}\b", text, re.M)
            if row and row.group(2) == " ":
                reply = f"{row.group(1)}\n"
        answered = len(text)
        os.write(controller, reply.encode())
    if proc.poll() is None:
        proc.kill()
    try:
        while True:
            ready, _, _ = select.select([controller], [], [], 0.2)
            if not ready:
                break
            chunk = os.read(controller, 65536)
            if not chunk:
                break
            raw += chunk.decode("utf-8", "replace")
    except OSError:
        pass
    os.close(controller)
    return CommandResult(tuple(argv), proc.wait(), _ANSI.sub("", raw), "", project)


@pytest.mark.parametrize(("target", "scope"), _hc("HC-INIT-01"))
def test_hc_init_01(lifecycle_world: World, target, scope) -> None:
    """``apm init`` names the found folder in its picker and records the choice;
    ``-y`` records no targets and names the folder (T11: asks, never guesses)."""
    project = _fresh(lifecycle_world, target, "picker")
    scene = Scene(lifecycle_world, target, scope, project, {"fresh": project})
    before = scene.snapshot()

    result = _init_with_picker(lifecycle_world, project, target)

    # The picker row init renders (commands/init.py _render_choices), whole line.
    signal = re.escape(target_detection.CANONICAL_SIGNAL[target])
    row = rf"\s+\d+\. \[x\] {re.escape(target)}  \(found {signal}\)"
    assert _has_line(result.stdout, row), (
        f"the init picker does not select {target}:\n{result.stdout[-1500:]}"
    )
    assert result.returncode == 0, result.stdout[-1500:]
    declared = yaml.safe_load((project / "apm.yml").read_text(encoding="utf-8")).get("targets")
    scene.witness(
        "HC-INIT-01",
        before,
        result,
        Evidence(
            exit=0,
            present={"fresh": ["apm.yml"]},
            output_matches=[_line(row)],
            expected=[target],
            observed=declared,
        ),
    )

    detected = _fresh(lifecycle_world, target, "detected")
    quiet = driver.run(_At(lifecycle_world, detected), ("init", "-y"), scope="project")
    assert quiet.returncode == 0, _flat(quiet)
    manifest = yaml.safe_load((detected / "apm.yml").read_text(encoding="utf-8"))
    assert "targets" not in manifest, f"init -y guessed the team set: {manifest['targets']}"
    found = (
        rf"\[i\] Found harness folders: {signal}"
        r"\. No team targets recorded; declare them under 'targets:' in apm.yml"
    )
    assert _has_line(quiet.stdout, found), f"init -y did not name the folder:\n{_flat(quiet)}"


# -- HC-ALL-01 / HC-DEPLOY-01 --------------------------------------------------


@pytest.mark.parametrize(("target", "scope"), _hc("HC-ALL-01"))
def test_hc_all_01(lifecycle_world: World, target, scope) -> None:
    """#6608 (rule (e)): at project scope apm.yml declares ``targets: [<target>]`` inside
    use_policy's git checkout, so ``--target all`` keeps the team's rows locked exactly as a
    team install locks them (the lock byte-identical) and every other harness's files are
    personal: in the clone's overlay receipt, never in the lock. User scope as before."""
    scene = _scene(lifecycle_world, target, scope)
    if scope == harness_contract.PROJECT:
        team = scene.apm("install", scene.spec)
        assert team.returncode == 0, _flat(team)
    lock_path = scene.manifest_root / "apm.lock.yaml"
    team_lock = lock_path.read_bytes() if lock_path.is_file() else None
    before = scene.snapshot()

    result = scene.apm("install", scene.spec, "--target", "all")

    assert result.returncode == 0, _flat(result)
    skill = scene.primitive_path("skills", SKILL)
    assert skill in scene.deployed(), f"--target all did not deploy {skill}: {scene.deployed()}"
    if scope == harness_contract.PROJECT:
        assert lock_path.read_bytes() == team_lock, (
            f"--target all changed the lock\n{_flat(result)}"
        )
        receipt = _receipt(lifecycle_world)
        team_files = [p for p, e in receipt.items() if e.get("harness") == target]
        assert not team_files, f"the team's {target} files were recorded as personal: {team_files}"
        locked = [p for p in receipt if p in team_lock.decode("utf-8")]
        assert not locked, f"personal files are in the lock: {locked}"
    scene.witness("HC-ALL-01", before, result, Evidence(exit=0, present={scene.root_id: [skill]}))


@pytest.mark.home_harnesses  # QL (#6608): home detection stays covered beside the default
@pytest.mark.parametrize(("target", "scope"), _hc("HC-ALL-01", scope=harness_contract.PROJECT))
def test_hc_all_01_with_home_harnesses(lifecycle_world: World, target, scope) -> None:
    """The same cell with the developer's harness homes present (personal targets)."""
    homes = [lifecycle_world.home / name for name in HOME_HARNESSES]
    assert all(home.is_dir() for home in homes), "the world keeps its harness homes"
    test_hc_all_01(lifecycle_world, target, scope)


@pytest.mark.parametrize(("target", "scope"), _hc("HC-ALL-01", scope=harness_contract.PROJECT))
def test_hc_all_01_with_no_declared_targets(lifecycle_world: World, target, scope) -> None:
    """Negative control (#6608, rule (e)): no ``targets:`` key, the old row verbatim."""
    scene = _scene(lifecycle_world, target, scope)
    manifest = scene.manifest_root / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
    data.pop("targets", None)
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    before = scene.snapshot()

    result = scene.apm("install", scene.spec, "--target", "all")

    assert result.returncode == 0, _flat(result)
    skill = scene.primitive_path("skills", SKILL)
    assert skill in scene.deployed(), f"--target all did not deploy {skill}: {scene.deployed()}"
    scene.witness("HC-ALL-01", before, result, Evidence(exit=0, present={scene.root_id: [skill]}))


@pytest.mark.parametrize(("target", "scope"), _hc("HC-DEPLOY-01.commands"))
def test_hc_deploy_01_commands(lifecycle_world: World, target, scope) -> None:
    scene = _scene(lifecycle_world, target, scope)
    path = scene.primitive_path("commands", COMMAND)
    before = scene.snapshot()

    installed = scene.apm("install", scene.spec)

    assert installed.returncode == 0, _flat(installed)
    assert path in scene.deployed(), f"{path} not recorded: {scene.deployed()}"
    scene.witness(
        "HC-DEPLOY-01.commands",
        before,
        installed,
        Evidence(exit=0, present={scene.root_id: [path]}),
    )
    mid = scene.snapshot()
    removed = scene.apm("uninstall", scene.spec)
    scene.witness(
        "HC-DEPLOY-01.commands", mid, removed, Evidence(exit=0, absent={scene.root_id: [path]})
    )


@pytest.mark.parametrize(("target", "scope"), _hc("HC-DEPLOY-01.agents"))
def test_hc_deploy_01_agents(lifecycle_world: World, target, scope) -> None:
    """Each agent deploys in the target's native agent format and path."""
    scene = _scene(lifecycle_world, target, scope, extras=True)
    path = scene.primitive_path("agents", "hc-agent")
    before = scene.snapshot()

    installed = scene.apm("install", scene.spec)

    assert path in scene.deployed(), f"{path} not recorded: {scene.deployed()}"
    _, frontmatter, body = (scene.deploy_root / path).read_text(encoding="utf-8").split("---\n", 2)
    assert yaml.safe_load(frontmatter)["name"] == "hc-agent", frontmatter
    assert body.strip() == AGENT_MARKER, body
    scene.witness(
        "HC-DEPLOY-01.agents",
        before,
        installed,
        Evidence(exit=0, present={scene.root_id: [path]}),
    )
    mid = scene.snapshot()
    removed = scene.apm("uninstall", scene.spec)
    scene.witness(
        "HC-DEPLOY-01.agents", mid, removed, Evidence(exit=0, absent={scene.root_id: [path]})
    )


@pytest.mark.parametrize(("target", "scope"), _hc("HC-DEPLOY-01.skills", USER))
def test_hc_deploy_01_skills(lifecycle_world: World, target, scope) -> None:
    scene = _scene(lifecycle_world, target, scope)
    path = scene.primitive_path("skills", SKILL)
    before = scene.snapshot()

    installed = scene.apm("install", scene.spec)

    assert path in scene.deployed(), f"{path} not recorded: {scene.deployed()}"
    assert not any((lifecycle_world.project / p).exists() for p in scene.deployed()), (
        "wrote project"
    )
    scene.witness(
        "HC-DEPLOY-01.skills", before, installed, Evidence(exit=0, present={"home": [path]})
    )
    mid = scene.snapshot()
    removed = scene.apm("uninstall", scene.spec)
    scene.witness("HC-DEPLOY-01.skills", mid, removed, Evidence(exit=0, absent={"home": [path]}))


# -- HC-COMPILE-01 -------------------------------------------------------------


@pytest.mark.parametrize(("target", "scope"), _hc("HC-COMPILE-01"))
@pytest.mark.parametrize("override", [False, True], ids=["default-root", "root-variable"])
def test_hc_compile_01(lifecycle_world: World, target, scope, override) -> None:
    variable = USER_ROOT_VARIABLES.get(target)
    if override and (scope == PROJECT or variable is None):
        pytest.skip("N/A: no user-root variable at this scope (registry)")
    family = _profile(target).capability.compile_family
    scene = _scene(lifecycle_world, target, scope)
    scene.apm("install", scene.spec)
    if scope == PROJECT:
        root, root_id = lifecycle_world.project, "project"
    else:
        scoped = _profile(target).for_scope(user_scope=True)
        root, root_id = lifecycle_world.home / scoped.root_dir, "home"
        if override:
            value = lifecycle_world.home / "profiles" / target
            lifecycle_world.env[variable.env_var] = str(value)
            # An XDG base variable selects <value>/<xdg_subdir> (OpenCode, #5844).
            root = value / variable.xdg_subdir if variable.xdg_subdir else value
    context = root / CONTEXT_FILES.get(family, f"{family.upper()}.md")
    before = scene.snapshot()

    result = scene.apm("compile") if scope == USER else scene.apm("compile", "--target", target)

    assert context.is_file() and MARKER in context.read_text(encoding="utf-8"), (
        f"[{target}/{scope}] {context} lacks the dependency instruction\n{_flat(result)}"
    )
    base = lifecycle_world.home if scope == USER else lifecycle_world.project
    rel = context.relative_to(base).as_posix()
    scene.witness("HC-COMPILE-01", before, result, Evidence(exit=0, present={root_id: [rel]}))


# -- HC-AUDIT-01 / HC-LOCK-01 / HC-PRUNE-01 -------------------------------------


def _skill_file(scene: Scene) -> str:
    """A deployed file to tamper with: the skill when deployed, else the first file."""
    deployed = scene.deployed()
    hits = [p for p in deployed if p.endswith(f"{SKILL}/SKILL.md")]
    return (hits or deployed)[0]


@pytest.mark.parametrize(("target", "scope"), _hc("HC-AUDIT-01"))
def test_hc_audit_01(lifecycle_world: World, target, scope) -> None:
    scene = _scene(lifecycle_world, target, scope)
    scene.apm("install", scene.spec)
    rel = _skill_file(scene)
    skill = scene.deploy_root / rel
    original = skill.read_bytes()

    skill.write_bytes(original + b"\nedited\n")
    before = scene.snapshot()
    edited = scene.apm("audit", "--ci", expect=1)
    scene.witness(
        "HC-AUDIT-01",
        before,
        edited,
        Evidence(exit=1, output_matches=["Drift detected"], unchanged={"project": [rel]}),
    )

    skill.unlink()
    deleted = scene.apm("audit", "--ci", expect=1)
    assert "Drift detected" in _flat(deleted), _flat(deleted)

    restored = scene.apm("install")
    assert skill.read_bytes() == original, (
        f"[{target}] install did not restore {rel}\n{_flat(restored)}"
    )
    before = scene.snapshot()
    clean = scene.apm("audit", "--ci")
    scene.witness(
        "HC-AUDIT-01",
        before,
        clean,
        Evidence(exit=0, output_forbids=["Drift detected"], unchanged={"project": [rel]}),
    )


_FROZEN_HASH_REFUSAL = re.escape(
    "[x] --frozen: deployed files do not match the hashes recorded in apm.lock.yaml."
)


@pytest.mark.parametrize(("target", "scope"), _hc("HC-LOCK-01"))
def test_hc_lock_01(lifecycle_world: World, target, scope) -> None:
    """A fresh clone (manifest + lock, no deployed files, no modules) reproduces the
    locked tree byte for byte; a tampered file is refused and never rewritten."""
    scene = _scene(lifecycle_world, target, scope)
    scene.apm("install", scene.spec)
    deployed = {rel: (scene.deploy_root / rel).read_bytes() for rel in scene.deployed()}
    for rel in deployed:
        (scene.deploy_root / rel).unlink()
    modules = scene.manifest_root / "apm_modules"
    if modules.is_dir():
        shutil.rmtree(modules)
    before = scene.snapshot()

    result = scene.apm("install", "--frozen")

    restored = {
        rel: (scene.deploy_root / rel).read_bytes()
        for rel in deployed
        if (scene.deploy_root / rel).is_file()
    }
    assert restored == deployed, f"[{target}/{scope}] --frozen did not reproduce the locked tree"
    scene.witness(
        "HC-LOCK-01", before, result, Evidence(exit=0, present={scene.root_id: sorted(deployed)})
    )

    rel = _skill_file(scene)
    edited = deployed[rel] + b"\nedited\n"
    (scene.deploy_root / rel).write_bytes(edited)
    before = scene.snapshot()
    refused = scene.apm("install", "--frozen", expect=1)
    # The FrozenInstallError headline and its per-file reason (install/service.py).
    expected, observed = (hashlib.sha256(b).hexdigest() for b in (deployed[rel], edited))
    reason = rf"  - {re.escape(rel)}: expected sha256:{expected}, observed sha256:{observed}"
    assert _has_line(refused.stderr, _FROZEN_HASH_REFUSAL), refused.stderr
    assert _has_line(refused.stdout, reason), refused.stdout
    scene.witness(
        "HC-LOCK-01",
        before,
        refused,
        Evidence(
            exit=1,
            output_matches=[_line(_FROZEN_HASH_REFUSAL), _line(reason)],
            unchanged={scene.root_id: [rel]},
        ),
    )


@pytest.mark.parametrize(("target", "scope"), _hc("HC-PRUNE-01"))
def test_hc_prune_01(lifecycle_world: World, target, scope) -> None:
    scene = _scene(lifecycle_world, target, scope)
    scene.apm("install", scene.spec)
    deployed = scene.deployed()
    scene.drop_dependencies()
    before = scene.snapshot()

    result = scene.apm("prune")

    assert result.returncode == 0, _flat(result)
    assert scene.lock_row() is None, f"[{target}] prune kept the lock row"
    scene.witness("HC-PRUNE-01", before, result, Evidence(exit=0, absent={"project": deployed}))


# -- HC-INVENTORY-01 / HC-TARGETCHANGE-01 ---------------------------------------


def _table_rows(text: str) -> list[dict[str, str]]:
    """The body rows of the first ``|``-bordered table in *text*, keyed by header."""
    cells = [
        [cell.strip() for cell in line.strip().strip("|").split("|")]
        for line in text.splitlines()
        if line.startswith("|") and not line.startswith("|-")
    ]
    if not cells:
        return []
    header, *body = cells
    return [dict(zip(header, row, strict=True)) for row in body]


@pytest.mark.parametrize(("target", "scope"), _hc("HC-INVENTORY-01"))
def test_hc_inventory_01(lifecycle_world: World, target, scope) -> None:
    scene = _scene(lifecycle_world, target, scope)
    scene.apm("install", scene.spec)
    before = scene.snapshot()

    listed = scene.apm("deps", "list")

    rows = _table_rows(listed.stdout.replace("\r\n", "\n"))
    targets = [row["Targets"] for row in rows if row["Package"].endswith(f"/{PACKAGE}")]
    # The package's table row, its Targets cell (the last column) exactly the target.
    row = rf"\| \S*/{PACKAGE} +\|(?:[^|\n]*\|)+ {re.escape(target)} +\|"
    scene.witness(
        "HC-INVENTORY-01",
        before,
        listed,
        Evidence(
            exit=0,
            output_matches=[_line(row)],
            unchanged={scene.root_id: [""]},
            expected=[target],
            observed=targets,
        ),
    )
    if scope == "project":
        for rel in scene.deployed():
            found = scene.apm("find", rel)
            assert PACKAGE in found.stdout, f"[{target}] apm find {rel}: {_flat(found)}"


def _anchor(target: str) -> str:
    """Another skills target with a different skills directory (registry data)."""

    def skills_dir(name: str) -> str:
        mapping = _profile(name).primitives["skills"]
        return f"{mapping.deploy_root or _profile(name).root_dir}/{mapping.subdir}"

    others = [
        n
        for n, _ in harness_contract.applicable("HC-DEPLOY-01.skills", PROJECT)
        if n != target and _profile(n).capability.in_all
    ]
    if "skills" not in _profile(target).primitives:
        return others[0]
    return next(n for n in others if skills_dir(n) != skills_dir(target))


@pytest.mark.parametrize(("target", "scope"), _hc("HC-TARGETCHANGE-01"))
def test_hc_targetchange_01(lifecycle_world: World, target, scope) -> None:
    anchor = _anchor(target)
    scene = _scene(lifecycle_world, anchor)
    scene.apm("install", scene.spec)
    anchor_files = {rel: (scene.deploy_root / rel).read_bytes() for rel in scene.deployed()}

    scene.set_targets(anchor, target)
    scene.apm("install")
    added = sorted(set(scene.deployed()) - set(anchor_files))
    assert added, f"widening {anchor} -> {anchor}+{target} deployed nothing for {target}"

    scene.set_targets(anchor)
    before = scene.snapshot()
    result = scene.apm("install")

    assert {rel: (scene.deploy_root / rel).read_bytes() for rel in anchor_files} == anchor_files
    narrowed = sorted(set(scene.deployed()))
    recorded = list(scene.lock_row().deployed_files or [])
    kept = sorted(
        {rel for rel in added for e in recorded if rel == e or rel.startswith(f"{e.rstrip('/')}/")}
    )
    scene.target = target
    scene.witness(
        "HC-TARGETCHANGE-01",
        before,
        result,
        Evidence(
            exit=0,
            absent={"project": added},
            unchanged={"project": sorted(anchor_files)},
            expected={"lock_deployed": sorted(anchor_files), "added_in_lock": []},
            observed={"lock_deployed": narrowed, "added_in_lock": kept},
        ),
    )


# -- HC-UNSUP-01 ---------------------------------------------------------------


# The kit file each package primitive kind deploys with a marker in its body.
_KIND_MARKERS = {
    "agents": AGENT_MARKER,
    "hooks": HOOK_MARKER,
    "instructions": MARKER,
    "prompts": "Review hc.",
}


def _unsupported_warnings(target: str, package: str, kinds: tuple[str, ...]) -> list[str]:
    """The exact install-summary lines naming *kinds* (DiagnosticCollector._render_warning_group).

    Built from the owner's templates; *package* is the dependency as installed. A
    target APM no longer writes hooks for names them in its one grouped line (#6694).
    """
    lines = []
    if "hooks" in kinds and retired_hook_target(target):
        kinds = tuple(kind for kind in kinds if kind != "hooks")
        lines.append(RETIRED_HOOKS_WARNING.format(target=target, packages=package))
    if kinds:
        lines.insert(
            0,
            UNSUPPORTED_PRIMITIVES_WARNING.format(
                target=target, package=package, types=", ".join(kinds)
            ),
        )
    return [f"  [!] {text}" for text in lines]


def _assert_reported_once(scene: Scene, result: CommandResult, kinds: tuple[str, ...]) -> list[str]:
    """The owner's lines are printed, each message on exactly one line (I9)."""
    warnings = _unsupported_warnings(scene.target, scene.spec, kinds)
    lines = result.stdout.replace("\r\n", "\n").splitlines()
    stripped = [line.strip() for line in lines]
    for warning in warnings:
        context = f"[{scene.target}/{scene.scope}] {warning!r}:\n{result.stdout}{result.stderr}"
        assert warning in lines, f"no unsupported-primitive line {context}"
        assert stripped.count(warning.strip()) == 1, (
            f"repeated unsupported-primitive line {context}"
        )
    return warnings


def _uncarried_written(scene: Scene, kinds: tuple[str, ...]) -> list[str]:
    markers = [_KIND_MARKERS[kind] for kind in kinds]
    return [
        p.relative_to(scene.deploy_root).as_posix()
        for p in scene.deploy_root.rglob("*")
        if p.is_file()
        and not {"apm_modules", "vendor", "hc-src", ".apm"} & set(p.parts)
        and any(m in p.read_text(encoding="utf-8", errors="replace") for m in markers)
    ]


@pytest.mark.parametrize(("target", "scope"), _hc("HC-UNSUP-01"))
def test_hc_unsup_01(lifecycle_world: World, target, scope) -> None:
    """A package primitive the target cannot carry is reported once, never written."""
    scene = _scene(lifecycle_world, target, scope, extras=True)
    kinds = harness_contract.uncarried_kinds(_profile(target), scope)
    assert kinds, f"[{target}/{scope}] HC-UNSUP-01 applies only where a kind is uncarried"
    before = scene.snapshot()

    result = scene.apm("install", scene.spec)

    warnings = _assert_reported_once(scene, result, kinds)
    written = _uncarried_written(scene, kinds)
    assert not written, f"[{target}/{scope}] uncarried primitives were written: {written}"
    scene.witness(
        "HC-UNSUP-01",
        before,
        result,
        Evidence(exit=0, output_matches=[_line(re.escape(warning)) for warning in warnings]),
    )


def _root_layout_kit(root: Path) -> Path:
    """A kit shipping a root ``*.agent.md`` and Claude-native ``hooks/*.json`` only."""
    factory = LocalPackageFactory(root)
    package = factory.create(PACKAGE, version="1.0.0")
    factory.add_skill(package, SKILL, f"---\nname: {SKILL}\ndescription: hc\n---\n\nUse hc.\n")
    (package.root / "reviewer.agent.md").write_text(
        f"---\nname: reviewer\ndescription: hc\n---\n\n{AGENT_MARKER}\n", encoding="utf-8"
    )
    (package.root / "hooks").mkdir()
    hook = {"hooks": {"SessionStart": [{"hooks": [{"command": f"echo {HOOK_MARKER}"}]}]}}
    (package.root / "hooks" / "session.json").write_text(json.dumps(hook), encoding="utf-8")
    return package.root


# A target that carries neither agents nor hooks at either scope (registry-derived).
_ROOT_LAYOUT_TARGET = next(
    name
    for name in sorted(KNOWN_TARGETS)
    if all(
        {"agents", "hooks"} <= set(harness_contract.uncarried_kinds(KNOWN_TARGETS[name], scope))
        for scope in (PROJECT, USER)
    )
)


@pytest.mark.parametrize("scope", [PROJECT, USER])
def test_hc_unsup_01_sees_root_agents_and_native_hooks(lifecycle_world: World, scope) -> None:
    """The warning finds primitives where install deploys them from: a root
    ``reviewer.agent.md`` and ``hooks/session.json``, not only ``.apm/<kind>/``."""
    scene = _scene(lifecycle_world, _ROOT_LAYOUT_TARGET, scope, author=_root_layout_kit)

    result = scene.apm("install", scene.spec)

    _assert_reported_once(scene, result, ("agents", "hooks"))
    written = _uncarried_written(scene, ("agents", "hooks"))
    assert not written, f"[{scene.target}/{scope}] uncarried primitives were written: {written}"


# -- HC-MCP-02 -----------------------------------------------------------------

MCP_SERVER = "hc-kit-mcp"


def _no_mcp_client(name, scope):
    from apm_cli.factory import ClientFactory

    return name not in ClientFactory.supported_clients()


def _mcp_anchor() -> str:
    """An in-all target the contract says has an MCP adapter."""
    return next(
        n
        for n, _ in harness_contract.applicable("HC-MCP-01", PROJECT)
        if _profile(n).capability.in_all
    )


def _with_mcp(scene: Scene) -> None:
    manifest = scene.package / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    server = {"name": MCP_SERVER, "registry": False, "transport": "stdio", "command": "hc-inert"}
    data.setdefault("dependencies", {})["mcp"] = [server]
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _install_approved(scene: Scene) -> CommandResult:
    result = scene.apm("install", scene.spec, expect=None)
    if "Parked" in _flat(result):
        scene.apm("approve", scene.spec)
        result = scene.apm("install", expect=None)
    return result


def _install_approved_window(scene: Scene):
    """``_install_approved``, plus the snapshot right before the command whose result it
    returns: a Parked install and its approve are earlier steps (Law C's one window)."""
    before = scene.snapshot()
    result = scene.apm("install", scene.spec, expect=None)
    if "Parked" in _flat(result):
        scene.apm("approve", scene.spec)
        before = scene.snapshot()
        result = scene.apm("install", expect=None)
    return before, result


def _mcp_files(scene: Scene, target: str) -> list[str]:
    root = scene.deploy_root / _profile(target).root_dir if target in KNOWN_TARGETS else None
    if root is None or not root.is_dir():
        return []
    return sorted(
        p.relative_to(scene.deploy_root).as_posix() for p in root.rglob("*mcp*") if p.is_file()
    )


@pytest.mark.parametrize(("target", "scope"), _hc("HC-MCP-02"))
@pytest.mark.parametrize("beside", [True, False], ids=["with-mcp-target", "alone"])
def test_hc_mcp_02(lifecycle_world: World, target, scope, beside) -> None:
    """A target with no MCP support names the skipped target and writes no MCP file;
    alone, the install fails closed naming it."""
    scene = _scene(lifecycle_world, target, scope)
    _with_mcp(scene)
    anchor = _mcp_anchor()
    root = KNOWN_TARGETS[target].root_dir if target in KNOWN_TARGETS else f".{target}"
    mcp_json = f"{root}/mcp.json"
    if beside:
        scene.set_targets(anchor, target)

    before, result = _install_approved_window(scene)

    output = _flat(result)
    assert "Unknown target" not in output and "Parked" not in output, output
    assert not _mcp_files(scene, target), f"[{target}] an MCP file was written for it"
    # The MCP installer's lines (integration/mcp_integrator_install.py), whole lines.
    # Stream -> lines; stdout carries progress and warnings, stderr the error.
    lines = {"stdout": [rf"\[i\] Skipped targets without MCP support: {re.escape(target)}"]}
    if beside:
        assert result.returncode == 0, output
    else:
        assert result.returncode == 1, output
        lines["stdout"].append(
            re.escape("[!] No selected target supports MCP -- skipping MCP configuration. ")
            + re.escape(f"Targets without an MCP client: {target}. ")
            + re.escape("Re-run with an MCP-capable target (for example `--target copilot`) ")
            + re.escape("to install MCP servers.")
        )
        lines["stderr"] = [
            re.escape(
                "[x] MCP dependencies are declared, but no effective target can accept their "
                "configuration. Choose a supported --target and retry."
            )
        ]
    for stream, patterns in lines.items():
        text = getattr(result, stream)
        for line in patterns:
            assert _has_line(text, line), f"{stream} has no line /{line}/:\n{text}"
    evidence = Evidence(
        exit=0 if beside else 1,
        output_matches=[_line(line) for patterns in lines.values() for line in patterns],
        absent={"project": [mcp_json]},
    )
    scene.witness("HC-MCP-02", before, result, evidence)


# -- HC-AUDIT-02 / HC-POLICY-01 --------------------------------------------------

HIDDEN = "\u202e"


@pytest.mark.parametrize(("target", "scope"), _hc("HC-AUDIT-02"))
def test_hc_audit_02(lifecycle_world: World, target, scope) -> None:
    """A hidden character planted in each deployed primitive file is a finding."""
    scene = _scene(lifecycle_world, target, scope)
    scene.apm("install", scene.spec)
    planted = sorted(set(scene.deployed()))
    for rel in planted:
        path = scene.deploy_root / rel
        path.write_text(path.read_text(encoding="utf-8") + f"Hidden {HIDDEN} text.\n", "utf-8")
    before = scene.snapshot()

    if scope == USER:  # audit has no -g form: scan each user-scope file by path
        runs = [
            driver.run(lifecycle_world, ("audit", "--file", str(scene.deploy_root / rel)))
            for rel in planted
        ]
        clean = [rel for rel, r in zip(planted, runs, strict=True) if r.returncode == 0]
        assert not clean, f"[{target}/{scope}] audit --file found nothing in {clean}"
        result, shown = runs[-1], planted[-1:]
        output = " ".join(_flat(r) for r in runs)
    else:
        result, shown = scene.apm("audit", expect=None), planted
        output = _flat(result)
    assert result.returncode != 0, output
    missed = [rel for rel in planted if Path(rel).name not in output]
    assert not missed, f"[{target}/{scope}] audit did not report {missed}: {output}"
    scene.witness(
        "HC-AUDIT-02",
        before,
        result,
        Evidence(
            exit=result.returncode,
            output_matches=[re.escape(Path(rel).name) for rel in shown],
            unchanged={scene.root_id: planted},
        ),
    )


@pytest.mark.parametrize(("target", "scope"), _hc("HC-POLICY-01"))
def test_hc_policy_01(lifecycle_world: World, target, scope) -> None:
    """A hand-written file under the target root is surfaced by an unmanaged_files deny."""
    scene = _scene(lifecycle_world, target, scope)
    scene.apm("install", scene.spec)
    use_policy(lifecycle_world, "unmanaged-deny")
    profile = _profile(target)
    kind = next(
        k
        for k in ("instructions", "commands", "agents", "skills", *profile.primitives)
        if k in profile.primitives and not profile.primitives[k].deploy_root
    )
    rel = scene.primitive_path(kind, "hc-hand-written")
    (scene.deploy_root / rel).parent.mkdir(parents=True, exist_ok=True)
    (scene.deploy_root / rel).write_text("hand written\n", encoding="utf-8")
    before = scene.snapshot()

    result = scene.apm("audit", "--ci", "--no-cache", expect=1)

    output = _flat(result)
    assert result.returncode == 1, output
    assert "hc-hand-written" in output, f"[{target}] {rel} was not surfaced: {output}"
    scene.witness(
        "HC-POLICY-01",
        before,
        result,
        Evidence(exit=1, output_matches=[r"hc-hand-written"], unchanged={scene.root_id: [rel]}),
    )


# -- HC-PLUGIN-01.refuse / HC-PLUGIN-03 ------------------------------------------

AGENT_PLUGIN = "hc-ap-kit"
CLAUDE_PLUGIN = "hc-claude-kit"
PLUGIN_SKILL = "hc-plugin-skill"
PLUGIN_COMMAND = "hc-plugin-command"


def _plugin_root(scene: Scene, name: str) -> Path:
    base = scene.world.root / "hc-src" if scene.scope == "user" else scene.world.project / "vendor"
    root = base / name
    skill = root / "skills" / PLUGIN_SKILL / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text(f"---\nname: {PLUGIN_SKILL}\ndescription: hc\n---\n\nUse hc.\n", "utf-8")
    return root


def _plugin_spec(scene: Scene, root: Path) -> str:
    if scene.scope == "user":
        return str(root)
    return "./" + root.relative_to(scene.world.project).as_posix()


def _agent_plugin(scene: Scene) -> str:
    root = _plugin_root(scene, AGENT_PLUGIN)
    manifest = {
        "$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
        "name": AGENT_PLUGIN,
        "version": "1.0.0",
        "description": "hc",
        "license": "MIT",
    }
    (root / "plugin.json").write_text(json.dumps(manifest, indent=2) + "\n", "utf-8")
    return _plugin_spec(scene, root)


def _claude_plugin(scene: Scene) -> str:
    root = _plugin_root(scene, CLAUDE_PLUGIN)
    (root / ".claude-plugin").mkdir()
    manifest = {"name": CLAUDE_PLUGIN, "version": "1.0.0", "description": "hc"}
    (root / ".claude-plugin" / "plugin.json").write_text(json.dumps(manifest) + "\n", "utf-8")
    (root / "commands").mkdir()
    (root / "commands" / f"{PLUGIN_COMMAND}.md").write_text(
        "---\ndescription: hc\n---\n\nReview hc.\n", "utf-8"
    )
    return _plugin_spec(scene, root)


def _skill_copies(scene: Scene) -> list[str]:
    return sorted(
        p.relative_to(scene.deploy_root).as_posix()
        for p in scene.deploy_root.rglob(f"{PLUGIN_SKILL}/SKILL.md")
        if "apm_modules" not in p.parts and "vendor" not in p.parts
    )


@pytest.mark.parametrize(("target", "scope"), _hc("HC-PLUGIN-01.refuse", USER))
def test_hc_plugin_01_refuse(lifecycle_world: World, target, scope) -> None:
    """An Agent Plugins dependency is skipped with one [!] line; nothing is written."""
    scene = _scene(lifecycle_world, target, scope)
    scene.package = Path(_agent_plugin(scene))
    scene.drop_dependencies()
    manifest = scene.manifest_root / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"]["apm"] = [str(scene.package)]
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    skill = scene.primitive_path("skills", PLUGIN_SKILL)
    before = scene.snapshot()

    result = scene.apm("install", expect=None)

    output = f"{result.stdout}\n{result.stderr}"
    lines = [line for line in output.splitlines() if "[!]" in line and "Agent Plugins" in line]
    assert len(lines) == 1, f"[{target}/{scope}] expected one Agent Plugins line: {output}"
    assert not _skill_copies(scene), f"[{target}/{scope}] a plugin skill was written"
    scene.witness(
        "HC-PLUGIN-01.refuse",
        before,
        result,
        Evidence(exit=result.returncode, absent={scene.root_id: [skill]}, expected=1, observed=1),
    )


@pytest.mark.parametrize(("target", "scope"), _hc("HC-PLUGIN-03"))
def test_hc_plugin_03(lifecycle_world: World, target, scope) -> None:
    """A Claude-format plugin splits into the target's skill and command files."""
    scene = _scene(lifecycle_world, target, scope)
    spec = _claude_plugin(scene)
    expected = [scene.primitive_path("skills", PLUGIN_SKILL)]
    if "commands" in (_profile(target).for_scope(user_scope=scope == USER).primitives or {}):
        expected.append(scene.primitive_path("commands", PLUGIN_COMMAND))
    before = scene.snapshot()

    result = scene.apm("install", spec)

    missing = [rel for rel in expected if not (scene.deploy_root / rel).is_file()]
    assert not missing, f"[{target}/{scope}] plugin not split into {missing}"
    scene.witness(
        "HC-PLUGIN-03", before, result, Evidence(exit=0, present={scene.root_id: expected})
    )


def _native_neighbour(target: str) -> str:
    """A native plugin harness whose skills root is *target*'s (registry data)."""
    profile = _profile(target)
    shared = harness_contract._skills_root(profile)
    return next(
        name
        for name, other in KNOWN_TARGETS.items()
        if other is not profile
        and harness_contract._native_plugin_harness(other)
        and harness_contract._skills_root(other) == shared
    )


@pytest.mark.parametrize(("target", "scope"), _hc("HC-PLUGIN-03.overlap"))
def test_hc_plugin_03_overlap(lifecycle_world: World, target, scope) -> None:
    """With a native harness on the same skills root, each plugin skill lands once."""
    scene = _scene(lifecycle_world, target, scope)
    neighbour = _native_neighbour(target)
    _enable_flag(lifecycle_world, _profile(neighbour))
    scene.set_targets(target, neighbour)
    spec = _claude_plugin(scene)
    before = scene.snapshot()

    result = scene.apm("install", spec)

    assert result.returncode == 0, _flat(result)
    copies = _skill_copies(scene)
    assert len(copies) == 1, f"[{target}+{neighbour}] plugin skill copies: {copies}"
    scene.witness(
        "HC-PLUGIN-03.overlap",
        before,
        result,
        Evidence(exit=0, present={scene.root_id: copies}, expected=1, observed=len(copies)),
    )


# -- HC-PLUGIN-01.dryrun ---------------------------------------------------------


@pytest.mark.parametrize(("target", "scope"), _hc("HC-PLUGIN-01.dryrun"))
def test_hc_plugin_01_dryrun(lifecycle_world: World, target, scope) -> None:
    """req-tg-011: --dry-run reports the per-dependency decision of the real install (the
    Agent Plugins dependency skipped, the ordinary one installed) and writes nothing."""
    scene = _scene(lifecycle_world, target, scope)
    ordinary = scene.spec
    plugin = _agent_plugin(scene)
    manifest = scene.manifest_root / "apm.yml"
    holder = next(
        (rid, base)
        for rid, base in (
            ("project", lifecycle_world.project),
            ("home", lifecycle_world.home),
            ("apm-home", lifecycle_world.apm_home),
        )
        if manifest.resolve().is_relative_to(base.resolve())
    )
    manifest_rel = manifest.resolve().relative_to(holder[1].resolve()).as_posix()
    data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
    data["dependencies"] = {"apm": [ordinary, plugin]}
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    before = scene.snapshot()

    result = scene.apm("install", "--dry-run")

    assert scene.snapshot() == before, f"[{target}/{scope}] install --dry-run changed files"
    # The preview's owner stream is stdout (logger.progress); compare whole lines.
    lines = result.stdout.replace("\r\n", "\n").split("\n")
    shown = [line for line in lines if PACKAGE in line and "->" in line]
    assert shown and "install" in shown[0], f"[{target}/{scope}] no decision for {PACKAGE}"
    decided = [line for line in lines if AGENT_PLUGIN in line and "->" in line]
    assert decided, f"[{target}/{scope}] no decision for {AGENT_PLUGIN}: {lines}"
    assert all("-> install" not in line for line in decided), (
        f"dry-run reports {AGENT_PLUGIN} as installed, not skipped: {decided}"
    )
    skip_line = f"[i]   - {plugin} -> skip"
    assert skip_line in lines, f"[{target}/{scope}] no exact line {skip_line!r}: {decided}"
    scene.witness(
        "HC-PLUGIN-01.dryrun",
        before,
        result,
        Evidence(
            exit=0,
            output_matches=[rf"(?m)^{re.escape(skip_line)}$"],
            unchanged={holder[0]: [manifest_rel]},
        ),
    )
