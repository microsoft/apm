"""Law A: a git-tracked file identical to a package's skill is never claimed personal.

A project with no team harness commits a hand-copied SKILL.md that equals the
package output byte for byte. A personal ``apm install <pkg> --target claude`` must
not record that tracked file in this clone's personal receipt (.git/apm), and
``apm targets remove claude --local`` must keep it, bytes and git state unchanged
(QL 22:50, J15 step 5 ruling, guard (3)).

The cell is a CI pair: on a developer machine the install names the inferred team
harness; in CI it prints no team notice (#7008). Both legs keep the core promise.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from apm_cli.lens.ci_scope import CI_ENV_VARS
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.e2e,
    pytest.mark.promise("P-INV-I1"),
]

_SKILL = "---\nname: live\ndescription: A live skill\n---\nlive\n"
_REL = ".claude/skills/live/SKILL.md"
_TEAM_NOTICE = "git-tracked harness markers (team): claude"


def _evidence(result: CommandResult) -> str:
    return f"exit={result.returncode}\nstdout={result.stdout!r}\nstderr={result.stderr!r}"


def _receipt_paths(project: Path) -> set[str]:
    state = project / ".git" / "apm" / "harness-overlay.json"
    if not state.is_file():
        return set()
    files = json.loads(state.read_text(encoding="utf-8")).get("receipt", {}).get("files", {})
    return set(files)


@pytest.mark.parametrize("where", ["dev", "ci"])
def test_a_tracked_identical_skill_is_never_claimed_by_a_personal_install(
    tmp_path: Path, apm_binary_path: Path, where: str
) -> None:
    isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    for name in CI_ENV_VARS:  # from the CI predicate's owner, never a copy
        env.pop(name, None)
    if where == "ci":
        env["CI"] = "true"
    env.update(APM_NON_INTERACTIVE="1", COLUMNS="200")
    packages = LocalPackageFactory(isolated.package_root)
    source = packages.create("live-kit", version="1.0.0")
    packages.add_skill(source, "live", _SKILL)

    project = isolated.work_root / "proj"
    (project / ".claude" / "skills" / "live").mkdir(parents=True)
    (project / _REL).write_text(_SKILL, encoding="utf-8")

    def git(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
            cwd=project,
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )

    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)

    def apm(*args: str) -> CommandResult:
        return runner.run(args, cwd=project, env=env, scenario_id=" ".join(args))

    git("init", "-q", "--initial-branch=main")
    # As in J15: discovery records the project with no team harness, then the
    # identical hand-copied skill and the manifest are committed.
    discovered = apm("init", "--discover", "--apply", "--yes")
    assert discovered.returncode == 0, _evidence(discovered)
    git("add", "-A")
    git("commit", "-qm", "hand-copied skill")
    tracked = (project / _REL).read_bytes()

    personal = apm("install", str(source.root), "--target", "claude")
    assert personal.returncode == 0, _evidence(personal)
    # The tracked copy is a team harness marker: claude is inferred as the team's,
    # so the install never treats it as this developer's own (personal) file. A
    # developer is told so; CI prints no team notice (#7008).
    if where == "dev":
        assert _TEAM_NOTICE in personal.stdout, _evidence(personal)
    else:
        assert "harness markers (team)" not in personal.stdout + personal.stderr, _evidence(
            personal
        )
    assert "personal file" not in personal.stdout, _evidence(personal)
    assert _REL not in _receipt_paths(project), _evidence(personal)
    assert (project / _REL).read_bytes() == tracked, _evidence(personal)

    removed = apm("targets", "remove", "claude", "--local")
    assert removed.returncode == 0, _evidence(removed)
    assert (project / _REL).read_bytes() == tracked, _evidence(removed)
    assert git("status", "--porcelain", "--", _REL).stdout == "", _evidence(removed)
    assert _REL not in _receipt_paths(project), _evidence(removed)
