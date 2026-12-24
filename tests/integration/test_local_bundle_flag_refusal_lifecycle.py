"""APMLifecycle: a local bundle install refused for its flags names a command that works.

PROMISE: P-LAW-outcome.printed_remedy_converges -- the refusal's printed next step,
run as printed, installs the bundle; the refusal itself changes nothing and does not
claim an interrupted install (source: #7538, install/local_bundle_handler.py).
CELLS:
- OP=bundle-install SCOPE=user SELECT=--skill '*' TGT=claude (#7538)
- OP=bundle-install SCOPE=user SELECT=--skill '*' DRYRUN TGT=claude (#7538)
- OP=bundle-install SCOPE=project SELECT=--skill demo + --runtime TGT=claude (#7538)
- control: OP=bundle-install SCOPE=user TGT=claude, no rejected flag
OWNER: src/apm_cli/install/local_bundle_handler.py (the rejected-flag refusal),
src/apm_cli/install/finalization.py (owes_elapsed_line).
"""

from __future__ import annotations

import os
import re
import shlex
from pathlib import Path

import pytest

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-outcome.printed_remedy_converges", "P-INV-I8"),
]

# The catalog remedy (core/remediation.py local-bundle-without-flags), quoted either way.
_REMEDY = re.compile(
    r"Run (?P<q>['\"])(?P<command>apm install .+)(?P=q) "
    r"to install the bundle without (?P<flags>.+)\."
)
_SKILL = "---\nname: demo\ndescription: demo skill\n---\nbody\n"


def _evidence(result: CommandResult) -> str:
    return (
        f"command={result.command!r}\nexit={result.returncode}\n"
        f"stdout={result.stdout!r}\nstderr={result.stderr!r}"
    )


def _tree(root: Path) -> dict[str, bytes]:
    """Every file below *root*, except the empty per-command lock files (no state)."""
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file() and not path.is_symlink() and path.name != ".apm-lifecycle.lock"
    }


class _World:
    """A packed local bundle with one skill, and a consumer project with targets: [claude]."""

    def __init__(self, tmp_path: Path, apm_binary_path: Path) -> None:
        isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
        self.env = {**isolated.subprocess_env(), "COLUMNS": "400"}
        self.home = isolated.home
        self.runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)
        producer = isolated.work_root / "producer"
        (producer / ".apm" / "skills" / "demo").mkdir(parents=True)
        (producer / "apm.yml").write_text(
            "name: mkt\nversion: 1.0.0\ndescription: d\ndependencies: {}\n", encoding="ascii"
        )
        (producer / ".apm" / "skills" / "demo" / "SKILL.md").write_text(_SKILL, encoding="ascii")
        self.apm(producer, "pack", "--offline")
        self.bundle = producer / "build" / "mkt-1.0.0"
        assert self.bundle.is_dir()
        self.project = isolated.work_root / "consumer"
        self.project.mkdir()
        (self.project / "apm.yml").write_text(
            "name: cons\nversion: 1.0.0\ndescription: d\ntargets:\n  - claude\ndependencies: {}\n",
            encoding="ascii",
        )

    def apm(self, cwd: Path, *args: str, exit_code: int = 0) -> CommandResult:
        result = self.runner.run(args, cwd=cwd, env=self.env)
        for stream in (result.stdout, result.stderr):
            assert stream.isascii(), _evidence(result)  # I6
        assert result.returncode == exit_code, _evidence(result)  # I8
        return result

    def state(self) -> tuple[dict[str, bytes], dict[str, bytes]]:
        return _tree(self.project), _tree(self.home)


@pytest.mark.parametrize(
    ("scope", "rejected", "kept_tail", "skill_at"),
    [
        pytest.param(("-g",), ("--skill", "*"), (), ".claude/skills", id="user-skill-star"),
        pytest.param(("-g",), ("--skill", "*"), ("--dry-run",), None, id="user-dry-run"),
        pytest.param(
            (),
            ("--skill", "demo", "--runtime", "copilot"),
            (),
            ".claude/skills",
            id="project-skill-runtime",
        ),
    ],
)
def test_a_refused_flag_names_the_command_that_installs_the_bundle(
    tmp_path: Path,
    apm_binary_path: Path,
    scope: tuple[str, ...],
    rejected: tuple[str, ...],
    kept_tail: tuple[str, ...],
    skill_at: str | None,
) -> None:
    """#7538: exit 2, nothing written, no usage block or elapsed line; the printed
    command keeps -g and --target, drops each rejected flag with its value, and
    installs the bundle when run as printed."""
    world = _World(tmp_path, apm_binary_path)
    kept = (*scope, "--target", "claude", str(world.bundle))
    before = world.state()

    refused = world.apm(world.project, "install", *kept, *rejected, *kept_tail, exit_code=2)

    out = refused.stdout + refused.stderr
    assert world.state() == before, _evidence(refused)  # I7: a refusal changes nothing
    assert "not valid with a local bundle install" in refused.stderr, _evidence(refused)
    assert "Install interrupted" not in out, _evidence(refused)
    assert "Usage:" not in out and "--help" not in out, _evidence(refused)
    remedies = [_REMEDY.fullmatch(line) for line in refused.stderr.splitlines()]
    remedies = [match for match in remedies if match]
    assert len(remedies) == 1, _evidence(refused)  # I9
    command = remedies[0].group("command")
    named = set(remedies[0].group("flags").split(", "))
    assert named == set(rejected[::2]), _evidence(refused)  # in CLI declaration order
    assert shlex.split(command) == ["apm", "install", *kept, *kept_tail], _evidence(refused)
    assert out.count("declare the package in apm.yml with a skills: selection") == 1, out

    # Step 9: the printed command, run as printed, reaches the outcome it promises.
    ran = world.apm(world.project, *shlex.split(command)[1:])

    root = world.home if scope else world.project
    if skill_at is None:
        assert world.state() == before, _evidence(ran)  # the dry run writes nothing
    else:
        skill = root / skill_at / "demo" / "SKILL.md"
        assert skill.read_text(encoding="ascii") == _SKILL, _evidence(ran)


def test_a_bundle_install_without_a_rejected_flag_installs(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control: the same user-scope bundle install, with no rejected flag, deploys the skill."""
    world = _World(tmp_path, apm_binary_path)

    result = world.apm(world.project, "install", "-g", "--target", "claude", str(world.bundle))

    assert "not valid with a local bundle install" not in result.stdout + result.stderr
    skill = world.home / ".claude" / "skills" / "demo" / "SKILL.md"
    assert skill.read_text(encoding="ascii") == _SKILL, _evidence(result)
