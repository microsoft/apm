"""Personal overlay safety matrix (team adoption S4, #6608 review threads; Refs #5955).

One oracle for every personal-overlay mutation. Rows cross the overlay
operation (apply, update, retire, uninstall) with the kind of path it meets
(untracked, TRACKED with identical bytes, a harness folder that is a symlink
pointing outside the project, merged hook config, a project-local ``.apm``
output) and the team mode (declared ``targets:``, inferred from the committed
lock). User scope has no overlay: those rows prove it stays inert.

Invariants checked after every row:

* OUTSIDE  nothing outside the project is deleted or changed;
* TRACKED  a git-tracked file is never receipted personal, changed or deleted;
* T1       no personal (cursor) output enters the shared apm.lock.yaml;
* EXCLUDED every personal output, hook config included, stays out of git status;
* SEAM     a failed commit rolls personal state back with the rest (journaled).

A red row is a strict known failure naming its review thread, so it turns
green only when the owner fold lands (the fixing PR removes the mark). The
inferred rows flip at T-TEAM compose with #6616, which wires the inferred team;
the ``targets: []`` mode crosses at compose with #6613, which admits it.
POLICY rows run in a policy-capable world (``base=lifecycle_world``): a denied
personal target is refused exactly like a denied team target (targets.py:455).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from tests.lifecycle import team_oracles as oracles
from tests.lifecycle.known import KnownFailure
from tests.lifecycle.team_world import Dev, TeamWorld

pytestmark = [pytest.mark.integration, pytest.mark.promise("P-INV-I5", "P-INV-I7")]

_SKILL = "---\nname: review\ndescription: Review\n---\nReview the change.\n"
_SKILL_V2 = "---\nname: review\ndescription: Review\n---\nReview the change, twice.\n"
_LOCAL = "---\nname: house\ndescription: House rules\n---\nFollow the house rules.\n"
_HOOK = {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "echo t"}]}]}}
_PERSONAL_SKILL = ".agents/skills/review/SKILL.md"

OPS = ("apply", "update", "retire", "uninstall")
PATHS = ("untracked", "tracked", "symlink-out", "hook-config", "apm-local")
MODES = ("declared", "inferred")


def _thread(line: str, why: str, match: str) -> KnownFailure:
    return KnownFailure("#6608", f"review thread {line}: {why}", match, kind="deferred-design")


_INFERRED_OFF = KnownFailure(
    "#5955",
    "inferred team mode is wired by #6616; on #6608 alone the overlay stays off",
    r"PRECONDITION the personal overlay did not deploy",
    kind="deferred-design",
)
_TRACKED_RECEIPTED = _thread(
    ":969", "a tracked skill with identical bytes is receipted personal", r"TRACKED receipted"
)
_TRACKED_DELETED = _thread(
    ":969", "targets remove --local deletes a tracked skill", r"TRACKED deleted"
)
_SYMLINK_OUT = _thread(
    ":679", "retirement follows a linked harness folder out of the project", r"OUTSIDE changed"
)
_LOCAL_IN_LOCK = _thread(
    "team_lock.py:51", "project-local .apm outputs of a personal harness enter the lock", r"T1 "
)
_HOOK_OVERLAP = _thread(
    ":969 [P1]",
    "personal Cursor hooks fail the team install (overlap with Claude); the hook config"
    " receipt/exclude gap sits behind it",
    r"TEAM-INSTALL-FAILED.*Cursor native hooks overlap Claude",
)

# Observed at #6608 737d80f4: (op, path, mode) -> the thread each red row proves.
_KNOWN: dict[tuple[str, str, str], KnownFailure] = {
    **{(op, path, "inferred"): _INFERRED_OFF for op in OPS for path in PATHS if path != "tracked"},
    ("apply", "tracked", "declared"): _TRACKED_RECEIPTED,
    ("update", "tracked", "declared"): _TRACKED_RECEIPTED,
    ("uninstall", "tracked", "declared"): _TRACKED_RECEIPTED,
    ("retire", "tracked", "declared"): _TRACKED_DELETED,
    ("retire", "symlink-out", "declared"): _SYMLINK_OUT,
    ("apply", "apm-local", "declared"): _LOCAL_IN_LOCK,
    ("retire", "apm-local", "declared"): _LOCAL_IN_LOCK,
    ("uninstall", "apm-local", "declared"): _LOCAL_IN_LOCK,
    **{(op, "hook-config", "declared"): _HOOK_OVERLAP for op in OPS},
}


def _team(world: TeamWorld, mode: str, path: str) -> Dev:
    ana = world.dev("ana", harness="claude")
    targets = "targets: [claude]\n" if mode == "declared" else ""
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("CLAUDE.md", "# Team\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    if path == "hook-config":
        ana.write("packages/review/.apm/hooks/session.json", json.dumps(_HOOK) + "\n")
    if path == "apm-local":
        ana.write(".apm/skills/house/SKILL.md", _LOCAL)
    ana.write(
        "apm.yml",
        f"name: team\nversion: 1.0.0\n{targets}"
        "dependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    setup = ana.apm("install")
    assert setup.returncode == 0, setup.stdout + setup.stderr
    if path == "tracked":
        # The team commits the exact bytes the personal harness would write.
        ana.write(_PERSONAL_SKILL, _SKILL)
    ana.commit_push("team setup")
    return ana


# Team outputs, the team's own sources and manifests change with the team's
# commands; the invariant guards every OTHER tracked file from personal routing.
_TEAM_OWNED = oracles._owned(["claude"])
_TEAM_FILES = frozenset({"apm.yml", "apm.lock.yaml", ".gitattributes", "CLAUDE.md"})


def _tracked_bytes(dev: Dev) -> dict[str, bytes]:
    listed = dev.git("ls-files", "-z").stdout.split("\0")
    return {
        p: (dev.project / p).read_bytes()
        for p in listed
        if p
        and (dev.project / p).is_file()
        and p not in _TEAM_FILES
        and not p.startswith("packages/")
        and not oracles._in(p, _TEAM_OWNED)
    }


def _receipt(dev: Dev) -> dict:
    from apm_cli.install.harness_overlay import load_receipt

    return load_receipt(dev.project)


def _receipt_paths(dev: Dev) -> set[str]:
    return set(_receipt(dev))


def _outside(world: TeamWorld) -> Path:
    folder = world.root / "outside"
    folder.mkdir(exist_ok=True)
    return folder


def _snapshot_tree(root: Path) -> dict[str, bytes]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file() and not p.is_symlink()
    }


def _args(dev: Dev, result) -> tuple:
    return (
        dev.name,
        *result.command[-3:],
        result.returncode,
        result.stdout[-3000:],
        result.stderr[-3000:],
    )


def _check(dev: Dev, world: TeamWorld, tracked_before, outside_before, args) -> None:
    violations: list[str] = []
    outside_after = _snapshot_tree(_outside(world))
    if outside_after != outside_before:
        violations.append(f"OUTSIDE changed: {sorted(set(outside_before) ^ set(outside_after))}")
    receipted = _receipt_paths(dev)
    for path, data in tracked_before.items():
        target = dev.project / path
        if path in receipted:
            violations.append(f"TRACKED receipted personal: {path}")
        if not target.is_file():
            violations.append(f"TRACKED deleted: {path}")
        elif target.read_bytes() != data:
            violations.append(f"TRACKED changed: {path}")
    lock = dev.project / "apm.lock.yaml"
    if lock.is_file() and "target: cursor" in lock.read_text(encoding="utf-8"):
        violations.append("T1 personal cursor output in apm.lock.yaml")
    status = [
        line
        for line in dev.status()
        if line[3:] != ".agents"  # the developer's own link in the symlink rows
        and line[3:] not in _TEAM_FILES
        and not oracles._in(line[3:], _TEAM_OWNED)
    ]
    if status:
        violations.append(f"EXCLUDED git status shows personal state: {status}")
    assert not violations, "\n".join([*violations, repr(args)])


def _prepare(world: TeamWorld, bob: Dev, path: str) -> None:
    first = bob.apm("install")
    if first.returncode != 0:
        raise AssertionError(f"TEAM-INSTALL-FAILED with a personal harness: {_args(bob, first)}")
    if not (bob.project / _PERSONAL_SKILL).is_file():
        raise AssertionError(
            f"PRECONDITION the personal overlay did not deploy: {_args(bob, first)}"
        )
    if path == "symlink-out":
        # The developer moves the personal folder elsewhere and links it back.
        outside = _outside(world) / "agents"
        shutil.copytree(bob.project / ".agents", outside)
        shutil.rmtree(bob.project / ".agents")
        os.symlink(outside, bob.project / ".agents", target_is_directory=True)


def _run_op(ana: Dev, bob: Dev, op: str):
    if op == "apply":
        return bob.apm("install")
    if op == "update":
        ana.pull()
        ana.write("packages/review/SKILL.md", _SKILL_V2)
        ana.commit_push("team updates the skill")
        bob.pull()
        return bob.apm("install")
    if op == "retire":
        return bob.apm("targets", "remove", "cursor", "--local")
    return bob.apm("uninstall", "./packages/review")


_CELLS = [
    pytest.param(op, path, mode, id=f"{op}-{path}-{mode}", marks=[_KNOWN[(op, path, mode)].mark()])
    if (op, path, mode) in _KNOWN
    else pytest.param(op, path, mode, id=f"{op}-{path}-{mode}")
    for op in OPS
    for path in PATHS
    for mode in MODES
]


@pytest.mark.parametrize(("op", "path", "mode"), _CELLS)
def test_a_personal_overlay_mutation_keeps_every_safety_invariant(
    tmp_path: Path, op: str, path: str, mode: str
) -> None:
    world = TeamWorld(tmp_path)
    ana = _team(world, mode, path)
    bob = world.dev("bob", harness="cursor")
    (_outside(world) / "sentinel.md").write_text(_SKILL, encoding="utf-8")
    tracked_before = _tracked_bytes(bob)
    _prepare(world, bob, path)
    outside_before = _snapshot_tree(_outside(world))

    result = _run_op(ana, bob, op)

    _check(bob, world, tracked_before, outside_before, _args(bob, result))


@pytest.mark.parametrize(
    "mode", ["declared", pytest.param("inferred", marks=[_INFERRED_OFF.mark()])]
)
def test_a_failed_commit_rolls_personal_state_back(tmp_path: Path, mode: str) -> None:
    """SEAM: personal retirement and receipt writes roll back with a failed lock commit."""
    world = TeamWorld(tmp_path)
    ana = _team(world, mode, "untracked")
    bob = world.dev("bob", harness="cursor")
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)
    ana.pull()
    ana.write("packages/review/SKILL.md", _SKILL_V2)
    ana.commit_push("team updates the skill")
    bob.pull()
    if not (bob.project / _PERSONAL_SKILL).is_file():
        raise AssertionError(
            f"PRECONDITION the personal overlay did not deploy: {_args(bob, first)}"
        )
    personal_before = (bob.project / _PERSONAL_SKILL).read_bytes()
    receipt_before = _receipt(bob)
    assert receipt_before, "precondition: no personal receipt"
    bob.env["APM_TEST_FAIL_LOCK_REPLACE"] = "1"

    failed = bob.apm("install")

    args = _args(bob, failed)
    assert failed.returncode != 0, f"precondition: the armed lock write did not fail: {args}"
    violations = []
    if (bob.project / _PERSONAL_SKILL).read_bytes() != personal_before:
        violations.append("SEAM personal file changed by a failed install")
    if _receipt(bob) != receipt_before:
        violations.append("SEAM personal receipt changed by a failed install")
    assert not violations, "\n".join([*violations, repr(args)])


@pytest.mark.parametrize("mode", MODES)
def test_user_scope_has_no_personal_overlay(tmp_path: Path, mode: str) -> None:
    """At -g there is no team and no overlay: no receipt, no exclude block, project untouched."""
    world = TeamWorld(tmp_path)
    _team(world, mode, "untracked")
    bob = world.dev("bob", harness="cursor")
    before = bob.snapshot()
    tracked_before = _tracked_bytes(bob)

    result = bob.apm("install", "-g", str(bob.project / "packages" / "review"))

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert bob.snapshot() == before, f"a user-scope install wrote into the project: {args}"
    assert not _receipt(bob), args
    _check(bob, world, tracked_before, _snapshot_tree(_outside(world)), args)


_SEAM_RETIRE = _thread(
    ":975", "personal retirement is not journaled: a failed commit keeps it", r"SEAM"
)


@pytest.mark.parametrize("mode", ["declared"])
@_SEAM_RETIRE.mark()
def test_a_failed_commit_after_a_retire_restores_personal_state(tmp_path: Path, mode: str) -> None:
    """SEAM probe: the team swaps its package, so install retires the old personal copy,
    then the lock write fails. The retired personal file and the receipt must be as before the run."""
    world = TeamWorld(tmp_path)
    ana = _team(world, mode, "untracked")
    bob = world.dev("bob", harness="cursor")
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)
    if not (bob.project / _PERSONAL_SKILL).is_file():
        raise AssertionError(
            f"PRECONDITION the personal overlay did not deploy: {_args(bob, first)}"
        )
    ana.pull()
    ana.write("packages/other/SKILL.md", _SKILL.replace("name: review", "name: other"))
    manifest = (ana.project / "apm.yml").read_text(encoding="utf-8")
    ana.write("apm.yml", manifest.replace("./packages/review", "./packages/other"))
    ana.commit_push("team swaps the package, retiring the old copy")
    bob.pull()
    personal_before = (bob.project / _PERSONAL_SKILL).read_bytes()
    receipt_before = _receipt(bob)
    bob.env["APM_TEST_FAIL_LOCK_REPLACE"] = "1"

    failed = bob.apm("install")

    args = _args(bob, failed)
    assert failed.returncode != 0, f"precondition: the armed lock write did not fail: {args}"
    violations = []
    personal = bob.project / _PERSONAL_SKILL
    if not personal.is_file() or personal.read_bytes() != personal_before:
        violations.append("SEAM a retired personal file is gone after a failed install")
    if _receipt(bob) != receipt_before:
        violations.append("SEAM the personal receipt changed after a failed install")
    assert not violations, "\n".join([*violations, repr(args)])
    # Control: healed, the same install does retire the stale copy, so the probe is not vacuous.
    bob.env.pop("APM_TEST_FAIL_LOCK_REPLACE")
    healed = bob.apm("install")
    assert healed.returncode == 0, _args(bob, healed)
    assert not personal.exists(), f"control: the stale personal copy was not retired: {args}"


_POLICY_BYPASS = _thread(
    "targets.py:455", "personal targets bypass the target policy gate", r"POLICY"
)


def _govern(world: TeamWorld, dev: Dev, org: str, allow: list[str]) -> None:
    """Serve an org policy allowing only *allow* targets and point *dev*'s remote at it."""
    tree = world.root / f"policy-src-{org}"
    tree.mkdir()
    document = {
        "name": org,
        "version": "1.0",
        "enforcement": "block",
        "compilation": {"target": {"allow": allow}},
    }
    (tree / "apm-policy.yml").write_text(yaml.safe_dump(document), encoding="utf-8")
    world.base.services.publish(f"{org}/.github", tree, tag=None)
    url = f"https://github.com/{org}/consumer.git"
    subprocess.run(
        ("git", "-C", str(dev.project), "remote", "set-url", "origin", url),
        env=dev.env,
        check=True,
    )


def test_a_denied_team_target_is_refused(tmp_path: Path, lifecycle_world) -> None:
    """POLICY control: the same policy refuses cursor when the TEAM declares it."""
    world = TeamWorld(tmp_path, base=lifecycle_world)
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [claude, cursor]\n"
        "dependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    ana.commit_push("team declares claude and cursor")
    bob = world.dev("bob", harness="claude")
    _govern(world, bob, "policy-m-team-deny", ["claude"])

    result = bob.apm("install")

    args = _args(bob, result)
    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode != 0 and "cursor" in text, args
    assert not (bob.project / _PERSONAL_SKILL).exists(), args


@_POLICY_BYPASS.mark()
def test_a_denied_personal_target_is_refused_like_a_team_target(
    tmp_path: Path, lifecycle_world
) -> None:
    """POLICY: a home-detected personal cursor under a policy that allows only claude."""
    world = TeamWorld(tmp_path, base=lifecycle_world)
    _team(world, "declared", "untracked")
    bob = world.dev("bob", harness="cursor")
    _govern(world, bob, "policy-m-personal-deny", ["claude"])

    result = bob.apm("install")

    args = _args(bob, result)
    text = " ".join((result.stdout + result.stderr).split())
    violations = []
    if (bob.project / _PERSONAL_SKILL).exists():
        violations.append("POLICY a denied personal cursor target deployed")
    if "cursor" not in text:
        violations.append("POLICY the refusal does not name the denied cursor target")
    assert not violations, "\n".join([*violations, repr(args)])
