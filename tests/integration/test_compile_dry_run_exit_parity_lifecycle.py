"""APMLifecycle: ``apm compile --dry-run`` exits as ``apm compile`` would (#7428).

PROMISE: P-LAW-outcome.status_matches_state -- a preview reports the outcome of
the command it previews: with no APM content to compile, ``--dry-run`` exits 1
like ``apm compile``, prints the same ``[x]`` line once and writes nothing; with
content both exit 0 and the preview still writes nothing (source: issue #7428
accepted scope).
CELL: OP=compile DRYRUN={on,off} LOCK=absent CONTENT={none,local} SCOPE=project
GATE=policy(block)
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.integration._target_compile_kit import Scenario, tree_digest, write

pytestmark = [
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.requires_apm_binary,
    pytest.mark.e2e,
    pytest.mark.promise(
        "P-LAW-outcome.status_matches_state", "P-INV-I5", "P-INV-I6", "P-INV-I8", "P-INV-I9"
    ),
]

_POLICY = "name: org\nversion: '1.0'\nenforcement: block\ndependencies:\n  deny:\n    - contoso/forbidden\n"
_NO_CONTENT = "[x] No APM content found to compile"


def _world(tmp_path: Path, apm_binary_path: Path, *, content: bool) -> tuple[Scenario, Path]:
    scenario = Scenario.create(tmp_path, apm_binary_path)
    policy = scenario.isolated.work_root / "org-policy.yml"
    write(policy, _POLICY)
    scenario.env["APM_POLICY_SOURCE"] = str(policy)
    project = scenario.isolated.work_root / "proj"
    write(project / "apm.yml", "name: proj\nversion: 1.0.0\ntargets: [codex]\n")
    if content:
        write(
            project / ".apm/instructions/style.instructions.md",
            '---\ndescription: style\napplyTo: "**"\n---\nUse four spaces.\n',
        )
    return scenario, project


def test_dry_run_exits_like_compile_when_there_is_no_content(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """No lockfile, no content: both runs exit 1, print the [x] line once, write nothing."""
    scenario, project = _world(tmp_path, apm_binary_path, content=False)
    before = tree_digest(project)

    dry = scenario.run("compile", "--dry-run", cwd=project, expect=None)

    assert dry.returncode == 1, dry.stdout + dry.stderr
    assert (dry.stdout + dry.stderr).count(_NO_CONTENT) == 1, dry.stdout + dry.stderr
    assert (dry.stdout + dry.stderr).isascii(), dry.stdout + dry.stderr
    assert tree_digest(project) == before, dry.stdout + dry.stderr
    assert not (project / "apm.lock.yaml").exists(), dry.stdout + dry.stderr

    real = scenario.run("compile", cwd=project, expect=None)

    assert real.returncode == dry.returncode, real.stdout + real.stderr
    assert (real.stdout + real.stderr).count(_NO_CONTENT) == 1, real.stdout + real.stderr
    assert real.stdout.splitlines() == dry.stdout.splitlines(), (dry.stdout, real.stdout)
    assert tree_digest(project) == before, real.stdout + real.stderr


def test_dry_run_and_compile_agree_when_there_is_content(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control: with local content both exit 0; only the real compile writes AGENTS.md."""
    scenario, project = _world(tmp_path, apm_binary_path, content=True)
    before = tree_digest(project)

    dry = scenario.run("compile", "--dry-run", cwd=project, expect=None)

    assert dry.returncode == 0, dry.stdout + dry.stderr
    assert _NO_CONTENT not in dry.stdout + dry.stderr, dry.stdout + dry.stderr
    assert (dry.stdout + dry.stderr).isascii(), dry.stdout + dry.stderr
    assert tree_digest(project) == before, dry.stdout + dry.stderr

    real = scenario.run("compile", cwd=project, expect=None)

    assert real.returncode == dry.returncode, real.stdout + real.stderr
    assert "Use four spaces." in (project / "AGENTS.md").read_text(encoding="utf-8")
    assert set(tree_digest(project)) - set(before) == {"AGENTS.md"}, real.stdout
