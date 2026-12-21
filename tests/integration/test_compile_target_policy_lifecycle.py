"""APMLifecycle: ``apm compile`` applies org policy ``compilation.target`` as install does (#7438).

PROMISE: P-LAW-outcome.policy_refusal_parity -- compile judges ``compilation.target.allow``
and ``.enforce`` through the check ``apm install`` runs, before it writes: under
``enforcement: block`` a refused target exits 1 with install's violation line and
writes nothing (``--dry-run`` alike); ``warn`` prints one warning and compiles;
allowed targets and no policy compile as before (source: issue #7438 accepted scope).
CELL: OP=compile SCOPE=project GATE={block,warn,none} RULE={allow,enforce}
SELECT={--target,apm.yml} DRYRUN={off,on}
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tests.integration._target_compile_kit import Scenario, tree_digest, write

pytestmark = [
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.requires_apm_binary,
    pytest.mark.e2e,
    pytest.mark.promise(
        "P-LAW-outcome.policy_refusal_parity", "P-INV-I5", "P-INV-I6", "P-INV-I8", "P-INV-I9"
    ),
]

_ALLOW_COPILOT = "compilation:\n  target:\n    allow: [copilot]\n"
_ENFORCE_COPILOT = "compilation:\n  target:\n    enforce: copilot\n"
_ALLOW_VIOLATION = (
    "[x] Policy violation: compilation-target -- Target(s) ['claude'] not in allowed list "
    "['copilot']: targets: ['claude'] (source: --target flag), allowed: ['copilot']"
)
_REFUSAL = "[x] Compile blocked by org policy (compilation target) -- nothing was written."


def _world(
    tmp_path: Path, binary: Path, *, rules: str | None, enforcement: str = "block"
) -> tuple[Scenario, Path, Path | None]:
    scenario = Scenario.create(tmp_path, binary)
    scenario.env["COLUMNS"] = "400"
    policy = None
    if rules is not None:
        policy = scenario.isolated.work_root / "org-policy.yml"
        write(policy, f"name: org\nversion: '1.0'\nenforcement: {enforcement}\n{rules}")
        scenario.env["APM_POLICY_SOURCE"] = str(policy)
    project = scenario.isolated.work_root / "proj"
    write(project / "apm.yml", "name: proj\nversion: 1.0.0\ntargets: [claude]\n")
    write(
        project / ".apm/instructions/style.instructions.md",
        '---\ndescription: style\napplyTo: "**"\n---\nUse four spaces.\n',
    )
    return scenario, project, policy


def _text(result) -> str:
    return result.stdout + result.stderr


@pytest.mark.parametrize("dry_run", [False, True], ids=["compile", "dry-run"])
def test_block_policy_refuses_a_target_it_does_not_allow(
    tmp_path: Path, apm_binary_path: Path, dry_run: bool
) -> None:
    """allow: [copilot] under block: ``compile -t claude`` exits 1 with install's line and
    writes nothing (main: exit 0, CLAUDE.md written). The printed ``apm policy status``
    hint runs and shows the active policy."""
    scenario, project, policy = _world(tmp_path, apm_binary_path, rules=_ALLOW_COPILOT)
    before = tree_digest(project)

    args = ("compile", "-t", "claude", *(("--dry-run",) if dry_run else ()))
    result = scenario.run(*args, cwd=project, expect=None)

    assert result.returncode == 1, _text(result)
    lines = [line.strip() for line in _text(result).splitlines()]
    assert lines.count(_ALLOW_VIOLATION) == 1, _text(result)
    assert lines.count(_REFUSAL) == 1, _text(result)
    assert f"Blocked by org policy at file:{policy}" in _text(result), _text(result)
    assert _text(result).isascii(), _text(result)
    assert tree_digest(project) == before, _text(result)

    install = scenario.run("install", "-t", "claude", cwd=project, expect=None)
    assert install.returncode == 1, _text(install)
    assert _ALLOW_VIOLATION in [line.strip() for line in _text(install).splitlines()]

    status = scenario.run("policy", "status", cwd=project, expect=None)
    assert status.returncode == 0, _text(status)
    assert str(policy) in " ".join(_text(status).split()), _text(status)


def test_block_policy_compiles_an_allowed_target(tmp_path: Path, apm_binary_path: Path) -> None:
    """allow: [copilot] under block: ``compile -t copilot`` compiles as on main."""
    scenario, project, _ = _world(tmp_path, apm_binary_path, rules=_ALLOW_COPILOT)

    result = scenario.run("compile", "-t", "copilot", cwd=project, expect=None)

    assert result.returncode == 0, _text(result)
    assert "Policy violation" not in _text(result), _text(result)
    assert "Use four spaces." in (project / "AGENTS.md").read_text(encoding="utf-8")
    assert not (project / "CLAUDE.md").exists(), _text(result)


def test_warn_policy_warns_once_and_compiles(tmp_path: Path, apm_binary_path: Path) -> None:
    """allow: [copilot] under warn: one warning, then CLAUDE.md is written as on main."""
    scenario, project, _ = _world(
        tmp_path, apm_binary_path, rules=_ALLOW_COPILOT, enforcement="warn"
    )

    result = scenario.run("compile", "-t", "claude", cwd=project, expect=None)

    assert result.returncode == 0, _text(result)
    warnings = [ln for ln in _text(result).splitlines() if "Policy violation" in ln]
    assert [ln.strip() for ln in warnings] == [_ALLOW_VIOLATION.replace("[x]", "[!]", 1)], _text(
        result
    )
    assert (project / "CLAUDE.md").is_file(), _text(result)
    # It writes what the same compile writes with no policy.
    bare, bare_project, _ = _world(tmp_path / "bare", apm_binary_path, rules=None)
    bare.run("compile", "-t", "claude", cwd=bare_project)
    assert tree_digest(project) == tree_digest(bare_project), _text(result)


def test_block_policy_enforce_refuses_then_its_remedy_converges(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """enforce: copilot under block, team targets: [claude]: compile exits 1 naming
    ``apm targets add copilot`` and writes nothing; running it lets compile through."""
    scenario, project, _ = _world(tmp_path, apm_binary_path, rules=_ENFORCE_COPILOT)
    before = tree_digest(project)

    result = scenario.run("compile", cwd=project, expect=None)

    assert result.returncode == 1, _text(result)
    flat = " ".join(_text(result).split())
    assert flat.count("Enforced target 'copilot' not present in ['claude']") == 1, flat
    assert "Run 'apm targets add copilot'" in flat, flat
    assert tree_digest(project) == before, flat

    scenario.run("targets", "add", "copilot", cwd=project)
    remedied = scenario.run("compile", cwd=project, expect=None)

    assert remedied.returncode == 0, _text(remedied)
    assert "Policy violation" not in _text(remedied), _text(remedied)
    assert "Use four spaces." in (project / "AGENTS.md").read_text(encoding="utf-8")


def test_without_a_policy_compile_is_unchanged(tmp_path: Path, apm_binary_path: Path) -> None:
    """No org policy: ``compile -t claude`` writes CLAUDE.md and prints no policy line."""
    scenario, project, _ = _world(tmp_path, apm_binary_path, rules=None)

    result = scenario.run("compile", "-t", "claude", cwd=project, expect=None)

    assert result.returncode == 0, _text(result)
    assert "olicy" not in _text(result), _text(result)
    assert (project / "CLAUDE.md").is_file(), _text(result)


def test_an_unusable_policy_says_its_target_rules_were_not_enforced(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """I7: a policy compile cannot resolve is not refused (exit 0 as on main) but never
    passes silently: one [!] line says compilation.target was not enforced."""
    scenario, project, policy = _world(tmp_path, apm_binary_path, rules=_ALLOW_COPILOT)
    assert policy is not None
    write(policy, "name: org\nversion: '1.0'\nenforcement: block\ncompilation: [\n")

    result = scenario.run("compile", "-t", "claude", cwd=project, expect=None)

    assert result.returncode == 0, _text(result)
    notice = (
        "[!] Org policy could not be resolved; its compilation.target rules were not "
        "enforced for this compile."
    )
    lines = [line.strip() for line in _text(result).splitlines()]
    assert lines.count(notice) == 1, _text(result)
    assert _text(result).isascii(), _text(result)
    assert (project / "CLAUDE.md").is_file(), _text(result)


def test_enforce_judges_the_inferred_team_as_install_does(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """No ``targets:``: in a git checkout with a lock, whose tracked ``.github/`` makes
    copilot the inferred team, enforce: copilot judges that team, so ``compile -t claude`` (a personal
    harness beside it) compiles, as ``install -t claude`` installs (#7458 review)."""
    scenario, project, _ = _world(tmp_path, apm_binary_path, rules=_ENFORCE_COPILOT)
    write(project / "apm.yml", "name: proj\nversion: 1.0.0\n")
    write(project / ".github" / "copilot-instructions.md", "# Team\n")
    git_env = {
        **scenario.env,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }
    for argv in (("init", "-q"), ("add", "-A"), ("commit", "-q", "-m", "team")):
        subprocess.run(("git", *argv), cwd=project, env=git_env, check=True)
    # Not a new project: the team's install recorded its lock (a new project's
    # --target would select its team, for install too).
    scenario.run("install", cwd=project)

    result = scenario.run("compile", "-t", "claude", cwd=project, expect=None)

    assert result.returncode == 0, _text(result)
    assert "Policy violation" not in _text(result), _text(result)
    installed = scenario.run("install", "-t", "claude", cwd=project, expect=None)
    assert installed.returncode == 0, _text(installed)
    assert "Policy violation" not in _text(installed), _text(installed)
