"""Law C: a policy-refused personal install writes nothing under .git (#6982 row 23).

An org policy that allows only claude refuses ``apm install --target cursor``
("Nothing was changed"). The run must leave this clone's git state as it was: no
.git/info folder or exclude file created, no overlay record. Control: the same
install without the policy writes cursor's personal files and their exclude lines.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.lifecycle.team_world import Dev, TeamWorld

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.promise("P-LAW-transaction.failed_command_preserves_state"),
]

_SKILL = "---\nname: review\ndescription: Review code.\n---\nReview the change.\n"


def _team(world: TeamWorld) -> Dev:
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("CLAUDE.md", "# Team\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [claude]\n"
        "dependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    assert ana.apm("install").returncode == 0
    ana.commit_push("team setup")
    return ana


def _git_state(dev: Dev) -> dict[str, bytes | None]:
    """Every file under .git/info and .git/apm, and whether each folder exists."""
    state: dict[str, bytes | None] = {}
    for name in ("info", "apm"):
        folder = dev.project / ".git" / name
        state[name] = b"dir" if folder.is_dir() else None
        if folder.is_dir():
            for path in sorted(folder.rglob("*")):
                if path.is_file():
                    state[path.relative_to(dev.project).as_posix()] = path.read_bytes()
    return state


@pytest.mark.parametrize("policy", ["refused", "allowed"])
def test_a_refused_personal_install_writes_no_git_exclude(tmp_path: Path, policy: str) -> None:
    ana = _team(TeamWorld(tmp_path))
    if policy == "refused":
        source = tmp_path / "allow-claude.yml"
        source.write_text(
            'name: claude-only\nversion: "1.0.0"\nenforcement: block\n'
            "compilation:\n  target:\n    allow: [claude]\n",
            encoding="utf-8",
        )
        ana.env["APM_POLICY_SOURCE"] = str(source)
    before = _git_state(ana)

    result = ana.apm("install", "--target", "cursor")
    args = (policy, result.returncode, result.stdout[-1500:], result.stderr[-1500:])

    if policy == "refused":
        assert result.returncode != 0, args
        assert not (ana.project / ".cursor").exists(), args
        assert _git_state(ana) == before, args
    else:  # control: an allowed personal install still excludes what it writes
        assert result.returncode == 0, args
        exclude = ana.project / ".git" / "info" / "exclude"
        text = exclude.read_text(encoding="utf-8")
        assert "# >>> APM-managed personal harness files:" in text, args
        assert "/.agents/skills/review/SKILL.md" in text, args
