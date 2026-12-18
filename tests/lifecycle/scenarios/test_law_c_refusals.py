"""Law C on the CLI: every refusing command writes nothing (1.0 tag hold, rock R9).

``tests/lifecycle/driver.py`` judges Law C on every command a lifecycle world
runs (``tests/lifecycle/law_c.py``): after a refusal (a non-zero exit, or an
exit code) the project (its ``.git/apm`` overlay record and
``.git/info/exclude`` included), HOME and APM_HOME are byte-identical. These
cells only drive each refusing command; the law does the judging, so a write a
refusal makes fails here with ``LawCViolation`` whatever the cell asserts.

PROMISE: P-INV-I7 -- a failed command preserves durable state; Law C widens it to
any refusal, at any exit code, with no bookkeeping exemption.
CELL: OP={install, update, uninstall, targets add/remove, approve, deny, prune,
compile} SCOPE=project WORLD=team (TeamWorld) GATE={none, policy deny on pull}
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from tests.lifecycle.known import KnownFailure
from tests.lifecycle.law_c import LawCViolation
from tests.lifecycle.team_world import Dev, TeamWorld

pytestmark = [pytest.mark.e2e, pytest.mark.integration, pytest.mark.promise("P-INV-I7")]

_SKILL = "---\nname: review\ndescription: Review\n---\nReview the change.\n"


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


@pytest.mark.parametrize(
    "argv",
    [
        ("install", "./no-such-package"),
        ("install", "--frozen", "./no-such-package"),
        ("update", "no-such-package"),
        ("uninstall", "no-such-package"),
        ("targets", "add", "not-a-harness"),
        # Removing the last team target is the designed empty-team edit (req-mf-030);
        # a harness that is not one refuses.
        ("targets", "remove", "not-a-harness"),
        ("approve", "no-such-package"),
        ("deny", "no-such-package"),
        ("prune", "--no-such-option"),
        ("compile", "--target", "not-a-harness"),
    ],
    ids=lambda argv: "-".join(part.lstrip("-") for part in argv),
)
def test_every_refusing_command_writes_nothing(tmp_path: Path, argv: tuple[str, ...]) -> None:
    ana = _team(TeamWorld(tmp_path))
    manifest = (ana.project / "apm.yml").read_bytes()

    result = ana.apm(*argv)

    assert result.returncode != 0, (result.stdout, result.stderr)
    assert (ana.project / "apm.yml").read_bytes() == manifest


def test_a_policy_refused_install_after_a_pull_writes_nothing(tmp_path: Path) -> None:
    """Seed #10 (#6840): a teammate's pull adds Cursor to the team while Bob's personal
    Cursor rule holds his edit; under unmanaged_files: deny (block) the install refuses
    (exit 1), and the refusal must not write the overlay's warned-edit record."""
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n.agents/\n.cursor/\n.claude/\n")
    ana.write("CLAUDE.md", "# Team\n")
    ana.write(
        "packages/p/.apm/instructions/p.instructions.md",
        '---\napplyTo: "**"\ndescription: p\n---\n\nUse p.\n',
    )
    ana.write("packages/p/apm.yml", "name: p\nversion: 1.0.0\n")
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [claude]\n"
        "dependencies:\n  apm:\n    - path: ./packages/p\n",
    )
    assert ana.apm("install").returncode == 0
    ana.commit_push("team setup")
    bob = world.dev("bob", harness="cursor")
    assert bob.apm("install").returncode == 0
    state = json.loads((bob.project / ".git" / "apm" / "harness-overlay.json").read_text("utf-8"))
    rule = bob.project / next(
        p for p in state["receipt"]["files"] if p.startswith(".cursor/rules/")
    )
    rule.write_text(rule.read_text(encoding="utf-8") + "bob edit\n", encoding="utf-8")
    mine = rule.read_bytes()
    assert ana.apm("targets", "add", "cursor").returncode == 0
    assert ana.apm("install").returncode == 0
    ana.commit_push("team adopts cursor")
    bob.pull()
    policy = tmp_path / "deny-policy.yml"
    policy.write_text(
        'name: deny\nversion: "1.0"\nenforcement: block\nunmanaged_files:\n  action: deny\n',
        encoding="utf-8",
    )
    bob.env["APM_POLICY_SOURCE"] = str(policy)

    result = bob.apm("install")

    assert result.returncode == 1, (result.stdout, result.stderr)
    assert rule.read_bytes() == mine


@pytest.mark.skipif(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="a read-only folder needs POSIX modes and a non-root user",
)
def test_a_team_install_that_cannot_save_its_pull_risk_record_never_refuses_after_writing(
    tmp_path: Path,
) -> None:
    """Seed #16a (#6938): Bob's edited personal skill under a .git/apm APM cannot write.
    The team install may succeed and name the folder, or refuse; it must never refuse
    after it has written (the warned-edit record could not be saved, so the install
    failed once the team files were deployed)."""
    world = TeamWorld(tmp_path)
    ana = _team(world)
    bob = world.dev("bob", harness="cursor")
    assert bob.apm("install").returncode == 0
    state = json.loads((bob.project / ".git" / "apm" / "harness-overlay.json").read_text("utf-8"))
    rel = next(p for p in sorted(state["receipt"]["files"]) if p.endswith("review/SKILL.md"))
    personal = bob.project / rel
    personal.write_text(personal.read_text(encoding="utf-8") + "my edit\n", encoding="utf-8")
    before = personal.read_bytes()
    ana.write(rel, "---\nname: review\ndescription: Team\n---\nThe team's copy.\n")
    ana.commit_push("team commits the same path")
    state_dir = bob.project / ".git" / "apm"
    state_dir.chmod(0o500)
    try:
        bob.apm("install")
    finally:
        state_dir.chmod(0o700)

    assert personal.read_bytes() == before


# QL seed (b0822888): _remember_left_team and the exclude sync run before the policy
# gate, not after commit; P's train fix removes this expectation.
_REFUSED_TARGET_WRITES = KnownFailure(
    "#5955",
    "a policy-refused install --target writes the overlay record and the exclude block",
    r"Law C: refused install \(exit 1\) wrote .*\.git/apm/harness-overlay\.json",
    raises=LawCViolation,
)


@_REFUSED_TARGET_WRITES.mark()
@pytest.mark.parametrize("history", ["never-copilot", "copilot-left-team"])
def test_a_policy_refused_target_install_writes_nothing(tmp_path: Path, history: str) -> None:
    """QL seed (b0822888): an org policy that allows only claude refuses
    `apm install --target cursor` ("Nothing was changed"), so the overlay record under
    .git/apm (left_team included) must keep its bytes. [copilot-left-team] first drops
    copilot from a team that had it, the shape that remembered a left harness."""
    world = TeamWorld(tmp_path)
    ana = _team(world)
    if history == "copilot-left-team":
        assert ana.apm("targets", "add", "copilot").returncode == 0
        assert ana.apm("install").returncode == 0
        assert ana.apm("targets", "remove", "copilot").returncode == 0
        assert ana.apm("install").returncode == 0
    policy = tmp_path / "allow-claude.yml"
    policy.write_text(
        'name: claude-only\nversion: "1.0.0"\nenforcement: block\n'
        "compilation:\n  target:\n    allow: [claude]\n",
        encoding="utf-8",
    )
    ana.env["APM_POLICY_SOURCE"] = str(policy)

    result = ana.apm("install", "--target", "cursor")

    assert result.returncode != 0, (result.stdout, result.stderr)
    assert not (ana.project / ".cursor").exists()
