"""#7250: an ``apm prune`` killed at any of its delete, move or lock-commit steps
converges on one rerun.

PROMISE: P-LAW-transaction.committed_command_finishes -- after a kill at any step,
one ``apm prune`` exits 0 and leaves the project byte-equal to an uninterrupted
prune; ``install --frozen`` and ``audit --ci`` then both exit 0 (source: #7250).
CELL: OP=prune SRC=local PRIM=instruction|skill SCOPE=project LAYOUT=a/b->c with one of
them spelling c through the link alias c-alias, so prune re-keys c and moves its copy
KILL=<phase>:<before|after> (SIGKILL through the seam's injected kill point; no timing)
"""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

import pytest

from tests.lifecycle.crash import seam
from tests.lifecycle.crash.kill_points import SIDES
from tests.lifecycle.world.builder import WORLD_COLUMNS
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.lifecycle_evidence import expect_output_violation

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.promise("P-LAW-transaction.committed_command_finishes", "P-INV-I2"),
    pytest.mark.skipif(os.name == "nt", reason="POSIX-only: the seam sends SIGKILL"),
]

# Prune's steps in order: the orphan copy's delete, the stale deployed files' delete,
# the re-keyed survivor's copy move, the lockfile commit.
_PHASES = (
    "apm_cli.utils.path_security:safe_rmtree",
    "apm_cli.integration.cleanup:remove_stale_deployed_files",
    "apm_cli.core.deployment_reanchor:move_materializations",
    "apm_cli.deps.lockfile_write_authority:_commit",
)
_POLICY = (
    "name: org\nversion: '1.0'\nenforcement: block\n"
    "dependencies:\n  deny:\n    - contoso/forbidden\n"
)


def _package(root: Path, name: str, primitive: str, deps: tuple[str, ...] = ()) -> None:
    root.mkdir(parents=True)
    manifest = f"name: {name}\nversion: 1.0.0\n"
    if deps:
        manifest += "dependencies:\n  apm:\n" + "".join(f"    - {dep}\n" for dep in deps)
    (root / "apm.yml").write_text(manifest, encoding="ascii")
    stem = root.name
    if primitive == "skill":
        path = root / ".apm" / "skills" / f"{stem}-skill" / "SKILL.md"
        text = f"---\nname: {stem}-skill\ndescription: Skill of {stem}\n---\n# {stem}\n"
    else:
        path = root / ".apm" / "instructions" / f"{stem}.instructions.md"
        text = f"---\napplyTo: '**/*.{stem}'\n---\n# {stem} rules\n"
    path.parent.mkdir(parents=True)
    path.write_text(text, encoding="ascii")


def _declare(project: Path, deps: list[str], targets: str) -> None:
    (project / "apm.yml").write_text(
        f"name: c\nversion: 1.0.0\ntargets: [{targets}]\ndependencies:\n  apm:\n"
        + "".join(f"    - {dep}\n" for dep in deps),
        encoding="ascii",
    )


# (primitive, targets, a's spelling of c, b's spelling of c, link target written)
_LAYOUTS = {
    # The issue's world as Quality measured it: a reaches c through the relative link
    # alias c-alias, b through c; prune keeps c under b's spelling.
    "alias-via-a": ("instruction", "claude, copilot", "../c-alias", "../c", "c"),
    # The mirror: b reaches c through an absolute link alias; c is re-keyed to c-alias.
    "alias-via-b": ("skill", "claude", "../c", "../c-alias", None),
}


class _World:
    """a and b both depend on c, one of them through the link alias c-alias. Installed,
    then apm.yml drops a, so prune removes a and re-keys c under b's spelling."""

    def __init__(self, root: Path, command: tuple[str, ...], layout: str) -> None:
        primitive, self.targets, a_spells, b_spells, relative = _LAYOUTS[layout]
        isolated = IsolatedApmEnvironment.create(root / "w", base_env=dict(os.environ))
        self.env = isolated.subprocess_env()
        self.project = isolated.work_root / "proj"
        vendor = self.project / "vendor"
        _package(vendor / "c", "pc", primitive)
        os.symlink(relative or vendor / "c", vendor / "c-alias", target_is_directory=True)
        _package(vendor / "a", "pa", primitive, (a_spells,))
        _package(vendor / "b", "pb", primitive, (b_spells,))
        _declare(self.project, ["./vendor/a", "./vendor/b"], self.targets)
        (self.project / ".claude").mkdir()
        self.policy = root / "org-policy.yml"
        self.policy.write_text(_POLICY, encoding="ascii")
        self.runner = ApmLifecycleRunner(command, timeout_seconds=180)
        installed = self.apm("install")
        assert installed.returncode == 0, installed.stdout + installed.stderr
        _declare(self.project, ["./vendor/b"], self.targets)

    def apm(self, *args: str, env: dict | None = None) -> CommandResult:
        return self.runner.run(args, cwd=self.project, env=env or self.env)

    def state(self) -> dict[str, bytes]:
        # apm_modules/ under its own label: the seam's project root leaves it out (noise).
        return seam.snapshot({"project": self.project, "apm_modules": self.project / "apm_modules"})

    def faulted(self, tmp_path: Path, hook_source: str) -> dict:
        """The world's env with *hook_source* loaded at interpreter start (sitecustomize)."""
        hook = tmp_path / "fault-hook"
        hook.mkdir()
        (hook / "sitecustomize.py").write_text(hook_source, encoding="utf-8")
        return {
            **self.env,
            # A restore line names two absolute paths: keep each on one line.
            "COLUMNS": str(WORLD_COLUMNS * 10),
            "PYTHONPATH": os.pathsep.join([str(hook), self.env.get("PYTHONPATH", "")]),
        }


@pytest.mark.parametrize("side", [*SIDES, None], ids=[*SIDES, "uninterrupted"])
@pytest.mark.parametrize("phase", _PHASES, ids=[p.rsplit(":", 1)[1] for p in _PHASES])
@pytest.mark.parametrize("layout", list(_LAYOUTS))
def test_a_prune_killed_at_any_step_converges_on_one_rerun(
    tmp_path: Path, layout: str, phase: str, side: str | None
) -> None:
    """Killed before or after each step, one rerun of ``apm prune`` exits 0 and leaves
    every byte as an uninterrupted prune does (main: a kill after the copy move and
    before the lock commit left a row whose copy was gone, and the rerun exited 1);
    ``install --frozen`` and ``audit --ci``, under a block policy, then both exit 0."""
    if side is None and phase != _PHASES[0]:
        pytest.skip("one uninterrupted control")
    command = seam.candidate_command()
    control = _World(tmp_path / "control", command, layout)
    pruned = control.apm("prune")
    assert pruned.returncode == 0, pruned.stdout + pruned.stderr
    own = _World(tmp_path / "own", command, layout)
    if side is not None:
        hook = tmp_path / "hook"
        hook.mkdir()
        (hook / "sitecustomize.py").write_text(seam._PREAMBLE, encoding="utf-8")
        log = tmp_path / "kill.log"
        with expect_output_violation("I8", reason="the seam SIGKILLs"):
            killed = own.apm(
                "prune",
                env={
                    **own.env,
                    "PYTHONPATH": os.pathsep.join([str(hook), own.env.get("PYTHONPATH", "")]),
                    "APM_TEST_KILL_PHASE": f"{phase}:{side}",
                    "APM_TEST_KILL_LOG": str(log),
                },
            )
        assert killed.returncode in seam.KILLED, killed.stdout + killed.stderr
        assert f"{phase}:{side}" in log.read_text(encoding="ascii")

    rerun = own.apm("prune")

    output = rerun.stdout + rerun.stderr
    assert rerun.returncode == 0, output
    assert output.isascii(), output
    assert not seam.differences(
        own.state(), str(own.project), control.state(), str(control.project)
    ), output
    again = own.apm("prune")
    assert again.returncode == 0, again.stdout + again.stderr
    assert not seam.differences(
        own.state(), str(own.project), control.state(), str(control.project)
    ), again.stdout
    frozen = own.apm("install", "--frozen", "--policy", str(own.policy))
    assert frozen.returncode == 0, frozen.stdout + frozen.stderr
    assert "enforcement=block" in frozen.stdout + frozen.stderr, frozen.stdout
    audit = own.apm("audit", "--ci", "--policy", str(own.policy))
    assert audit.returncode == 0, audit.stdout + audit.stderr


def _deployed(state: dict[str, bytes]) -> dict[str, bytes]:
    """Everything but the apm_modules cache: the lock, apm.yml and every deployed file."""
    return {key: value for key, value in state.items() if not key.startswith("apm_modules/")}


@pytest.mark.parametrize("layout", list(_LAYOUTS))
def test_a_prune_whose_lock_commit_fails_keeps_every_deployed_file(
    tmp_path: Path, layout: str
) -> None:
    """The lockfile commit fails (an injected OSError at the commit point, as an immutable
    apm.lock.yaml or a full disk does): prune exits 1 and the lock and every deployed
    file are byte-identical to before (main: a's deployed rules were already deleted).
    Only the apm_modules cache may be partly pruned. The plain rerun then converges to an
    uninterrupted prune, with I1/I3 (frozen and audit rc 0) and I2 (a second prune)."""
    command = seam.candidate_command()
    control = _World(tmp_path / "control", command, layout)
    assert control.apm("prune").returncode == 0
    own = _World(tmp_path / "own", command, layout)
    before = own.state()
    hook = tmp_path / "hook"
    hook.mkdir()
    (hook / "sitecustomize.py").write_text(seam._PREAMBLE, encoding="utf-8")
    log = tmp_path / "fault.log"

    failed = own.apm(
        "prune",
        env={
            **own.env,
            "PYTHONPATH": os.pathsep.join([str(hook), own.env.get("PYTHONPATH", "")]),
            "APM_TEST_FAIL_PHASE": "apm_cli.deps.lockfile_write_authority:_commit",
            "APM_TEST_KILL_LOG": str(log),
        },
    )

    output = failed.stdout + failed.stderr
    assert failed.returncode == 1, output
    assert "fail apm_cli.deps.lockfile_write_authority:_commit" in log.read_text("ascii")
    assert "Failed to update apm.lock.yaml" in output, output
    root = str(own.project)
    assert not seam.differences(_deployed(before), root, _deployed(own.state()), root), output
    rerun = own.apm("prune")
    assert rerun.returncode == 0, rerun.stdout + rerun.stderr
    assert not seam.differences(
        own.state(), str(own.project), control.state(), str(control.project)
    ), rerun.stdout
    again = own.apm("prune")
    assert again.returncode == 0, again.stdout + again.stderr
    assert not seam.differences(
        own.state(), str(own.project), control.state(), str(control.project)
    ), again.stdout
    frozen = own.apm("install", "--frozen", "--policy", str(own.policy))
    assert frozen.returncode == 0, frozen.stdout + frozen.stderr
    audit = own.apm("audit", "--ci", "--policy", str(own.policy))
    assert audit.returncode == 0, audit.stdout + audit.stderr


def test_a_second_prune_changes_no_byte_across_repeats(tmp_path: Path) -> None:
    """Pin (QL 10:22): in the alias world, prune then prune again leaves the lockfile and
    every apm_modules path byte-identical, ten times over, and audit --ci exits 0."""
    command = seam.candidate_command()
    for repeat in range(10):
        world = _World(tmp_path / f"r{repeat}", command, "alias-via-a")
        assert world.apm("prune").returncode == 0
        first = world.state()
        again = world.apm("prune")
        assert again.returncode == 0, again.stdout + again.stderr
        root = str(world.project)
        assert not seam.differences(first, root, world.state(), root), (repeat, again.stdout)
        audit = world.apm("audit", "--ci", "--policy", str(world.policy))
        assert audit.returncode == 0, (repeat, audit.stdout + audit.stderr)


# The lockfile commit fails once and then works: the writer scope's retry at exit must
# not publish the pruned lock after the deployed files were put back.
_FAIL_COMMIT_ONCE = """
from apm_cli.deps import lockfile_write_authority as authority

_original = authority._commit
_calls = [0]


def _commit(*args, **kwargs):
    _calls[0] += 1
    if _calls[0] == 1:
        raise OSError(5, "injected: the first lockfile commit fails")
    return _original(*args, **kwargs)


authority._commit = _commit
"""


def test_a_failed_lock_commit_is_never_retried_after_the_rollback(tmp_path: Path) -> None:
    """#7263 review: the first commit fails, so prune exits 1 and restores every deployed
    file; the staged lock is discarded, so the writer scope does not publish it on the
    way out. The lock and every deployed file stay byte-identical to before."""
    command = seam.candidate_command()
    own = _World(tmp_path / "own", command, "alias-via-a")
    before = own.state()

    failed = own.apm("prune", env=own.faulted(tmp_path, _FAIL_COMMIT_ONCE))

    output = failed.stdout + failed.stderr
    assert failed.returncode == 1, output
    assert "Failed to update apm.lock.yaml" in output, output
    root = str(own.project)
    assert not seam.differences(_deployed(before), root, _deployed(own.state()), root), output


def test_a_moved_copy_is_kept_by_its_planned_destination_not_by_its_bytes(
    tmp_path: Path,
) -> None:
    """#7263 review: after a kill between the copy move and the lock commit, an unrelated
    orphan with the moved copy's exact bytes, sorting before it, is still deleted; the
    re-key plan keeps the copy at its planned destination, so the rerun converges to an
    uninterrupted prune."""
    command = seam.candidate_command()
    control = _World(tmp_path / "control", command, "alias-via-a")
    assert control.apm("prune").returncode == 0
    own = _World(tmp_path / "own", command, "alias-via-a")
    hook = tmp_path / "hook"
    hook.mkdir()
    (hook / "sitecustomize.py").write_text(seam._PREAMBLE, encoding="utf-8")
    phase = "apm_cli.deps.lockfile_write_authority:_commit:before"
    with expect_output_violation("I8", reason="the seam SIGKILLs"):
        killed = own.apm(
            "prune",
            env={
                **own.env,
                "PYTHONPATH": os.pathsep.join([str(hook), own.env.get("PYTHONPATH", "")]),
                "APM_TEST_KILL_PHASE": phase,
                "APM_TEST_KILL_LOG": str(tmp_path / "kill.log"),
            },
        )
    assert killed.returncode in seam.KILLED, killed.stdout + killed.stderr
    moved = [p.parent for p in (own.project / "apm_modules" / "_local").glob("*/c/apm.yml")]
    assert len(moved) == 1, moved
    shutil.copytree(moved[0], moved[0].parent / "0-twin", symlinks=True)

    rerun = own.apm("prune")

    assert rerun.returncode == 0, rerun.stdout + rerun.stderr
    assert (moved[0] / "apm.yml").is_file(), rerun.stdout
    assert not (moved[0].parent / "0-twin").exists(), rerun.stdout
    assert not seam.differences(
        own.state(), str(own.project), control.state(), str(control.project)
    ), rerun.stdout


# The lockfile commit fails and so does every restore: the journal keeps the copies.
_FAIL_COMMIT_AND_RESTORE = """
from apm_cli.deps import lockfile_write_authority as authority
from apm_cli.install.deploy_snapshot import DeployJournal


def _commit(*args, **kwargs):
    raise OSError(5, "injected: the lockfile commit fails")


def _restore_unit(*args, **kwargs):
    raise OSError(5, "injected: the restore fails")


authority._commit = _commit
DeployJournal._restore_unit = staticmethod(_restore_unit)
"""
_UNRESTORED = re.compile(r"Deploy restore path (\S+): could not restore: .*; its copy is (\S+)")


def test_an_incomplete_restore_names_each_file_and_its_copy(tmp_path: Path) -> None:
    """#7263 review: when a failed prune cannot put a deployed file back, it names every
    such file and where its pre-command copy is kept (not only a summary). Following that
    remedy, copying each copy back, restores every deployed file byte for byte, and the
    plain rerun then converges."""
    command = seam.candidate_command()
    control = _World(tmp_path / "control", command, "alias-via-a")
    assert control.apm("prune").returncode == 0
    own = _World(tmp_path / "own", command, "alias-via-a")
    before = own.state()

    failed = own.apm("prune", env=own.faulted(tmp_path, _FAIL_COMMIT_AND_RESTORE))

    output = failed.stdout + failed.stderr
    assert failed.returncode == 1, output
    assert "Some deployed files could not be restored." in output, output
    assert "pre-install copies retained here for recovery" in output, output
    named = _UNRESTORED.findall(output)
    in_project = sorted(
        Path(path).name for path, _copy in named if Path(path).is_relative_to(own.project)
    )
    assert in_project == ["a.instructions.md", "a.md"], output
    for path, copy in named:  # the printed remedy: copy each one back from its copy
        shutil.copy2(copy, path)
    root = str(own.project)
    assert not seam.differences(_deployed(before), root, _deployed(own.state()), root), output
    rerun = own.apm("prune")
    assert rerun.returncode == 0, rerun.stdout + rerun.stderr
    assert not seam.differences(
        own.state(), str(own.project), control.state(), str(control.project)
    ), rerun.stdout
