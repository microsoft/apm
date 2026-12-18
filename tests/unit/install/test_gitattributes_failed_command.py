"""#6415: a command that commits its lockfile and then fails keeps the block in step.

Install itself is transactional (a failure restores deploys and the lock), so the
partial-work branch is pinned at its owner: the generated-marking wrapper.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.install.helpers.gitattributes import keeps_generated_marking

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-DOC-gitattributes-generated-marking"),
]

_CLAIMS = (".claude/rules/alpha.md", ".claude/skills/beta/SKILL.md")


def _lock(claims: tuple[str, ...]) -> str:
    rows = "".join(f"  - {claim}\n" for claim in claims)
    deployments = "".join(
        "- kind: project-relative\n  target: claude\n"
        f"  value: {claim}\n  scope: project\n  owners: [../alpha]\n"
        "  active_owner: ../alpha\n  content_hash: null\n"
        for claim in claims
    )
    return (
        "lockfile_version: '4'\ndependencies:\n- repo_url: _local/alpha\n  name: alpha\n"
        "  version: 0.1.0\n  source: local\n  local_path: ../alpha\n"
        f"  deployed_files:\n{rows}deployments:\n{deployments}"
    )


@pytest.mark.parametrize("exit_code", [1, 2])
def test_a_command_that_fails_after_its_lock_commit_marks_the_surviving_work(
    tmp_path: Path, exit_code: int
) -> None:
    (tmp_path / ".git").mkdir()  # the repository root, found by its .git entry

    @keeps_generated_marking
    def command(root: str | None = None) -> None:
        for claim in _CLAIMS:
            (tmp_path / claim).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / claim).write_text("deployed\n", encoding="utf-8")
        (tmp_path / "apm.lock.yaml").write_text(_lock(_CLAIMS), encoding="utf-8")
        raise SystemExit(exit_code)

    with pytest.raises(SystemExit) as failed:
        command(root=str(tmp_path))

    assert failed.value.code == exit_code
    assert (tmp_path / ".gitattributes").read_text(encoding="utf-8") == (
        "# BEGIN apm generated files: /\n"
        "/.claude/rules/alpha.md linguist-generated\n"
        "/.claude/skills/beta/SKILL.md linguist-generated\n"
        "# END apm generated files: /\n"
    )


def test_a_command_that_fails_before_any_lock_change_writes_no_block(tmp_path: Path) -> None:
    """Control: no lock change, so the failed command leaves the repository alone."""
    (tmp_path / ".git").mkdir()

    @keeps_generated_marking
    def command(root: str | None = None) -> None:
        raise SystemExit(1)

    with pytest.raises(SystemExit):
        command(root=str(tmp_path))

    assert not (tmp_path / ".gitattributes").exists()
