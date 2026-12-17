"""One CLI selection, judged the same whatever the flag spelling (#6608, Refs #5955).

``apm install --runtime X`` is the legacy single-value spelling of ``--target X``,
and ``apm update --target X`` names the same selection as install's. In a git
checkout whose apm.yml ``targets:`` is ``[claude]``, each spelling reaches every
preflight and the team/personal split: a harness outside the team set deploys
for this developer only (never in apm.lock.yaml, git-ignored), a disabled
experimental target is refused before anything is written, and an MCP server
for an out-of-team harness is refused before any write.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.lifecycle import team_oracles as oracles
from tests.lifecycle.team_world import Dev, TeamWorld
from tests.lifecycle.world import World

pytestmark = [pytest.mark.e2e, pytest.mark.integration, pytest.mark.promise("P-INV-I5", "P-INV-I7")]

_SKILL = "---\nname: review\ndescription: Review\n---\nReview the change.\n"
_SERVER = ("--", "apm-lifecycle-inert-server", "--stdio")
_CURSOR_SKILL = ".agents/skills/review/SKILL.md"
_STATUS = re.compile(r"^\s*\[[!ix+*>]\]")
_SECONDS = re.compile(r"\b\d+(\.\d+)?s\b")


def _team(
    world: TeamWorld, dependency: str = "    - path: ./packages/review\n", team: str = "claude"
) -> Dev:
    """Ana (Claude Code) pushes the team project: ``targets: [<team>]`` and one skill."""
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("CLAUDE.md", "# Team\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    ana.write(
        "apm.yml",
        f"name: team\nversion: 1.0.0\ntargets: [{team}]\ndependencies:\n  apm:\n{dependency}",
    )
    setup = ana.apm("install")
    assert setup.returncode == 0, setup.stdout + setup.stderr
    ana.commit_push("team setup")
    return ana


def _args(dev: Dev, result) -> tuple:
    return (
        dev.name,
        result.command,
        result.returncode,
        result.stdout[-4000:],
        result.stderr[-4000:],
    )


def _team_bytes(dev: Dev) -> dict[str, bytes]:
    """apm.yml, CLAUDE.md and every Claude output: the files the team owns."""
    paths = [dev.project / "apm.yml", dev.project / "CLAUDE.md"]
    paths += sorted(p for p in (dev.project / ".claude").rglob("*") if p.is_file())
    return {p.relative_to(dev.project).as_posix(): p.read_bytes() for p in paths if p.is_file()}


def _ignored(dev: Dev, relative: str) -> bool:
    return dev.git("check-ignore", "-q", relative, check=False).returncode == 0


def _status_paths(dev: Dev) -> set[str]:
    return {line[3:].strip('"') for line in dev.status()}


def test_a_runtime_flag_outside_the_team_set_deploys_personally(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    _team(world)
    bob = world.dev("bob")
    assert bob.apm("install").returncode == 0
    lock_before, team_before = world.lock_bytes(bob), _team_bytes(bob)

    result = bob.apm("install", "--runtime", "cursor")

    args = _args(bob, result)
    assert result.returncode == 0, args
    oracles.team_lock_stable(lock_before, world.lock_bytes(bob), who="bob", args=args)
    assert b"cursor" not in (world.lock_bytes(bob) or b""), args
    oracles.harness_receives(bob, "cursor", ["review"], args=args)
    assert _ignored(bob, _CURSOR_SKILL), args
    oracles.no_personal_files(bob, ["cursor"], args=args)
    assert _team_bytes(bob) == team_before, args


def test_update_with_a_target_outside_the_team_set_deploys_personally(
    tmp_path: Path, lifecycle_world: World
) -> None:
    tree = tmp_path / "review-source"
    tree.mkdir()
    (tree / "apm.yml").write_text("name: review\nversion: 1.0.0\n", encoding="utf-8")
    (tree / "SKILL.md").write_text(_SKILL, encoding="utf-8")
    lifecycle_world.services.publish("org/review", tree, tag=None)
    world = TeamWorld(tmp_path, base=lifecycle_world)
    _team(world, dependency="    - org/review\n")
    bob = world.dev("bob")
    assert bob.apm("install").returncode == 0
    # A new upstream revision gives update something to do; the skill text is unchanged.
    lifecycle_world.services.publish_revision(
        "org/review", {"apm.yml": "name: review\nversion: 1.0.1\n"}
    )
    team_before = _team_bytes(bob)

    result = bob.apm("update", "--target", "cursor", "--yes")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert b"cursor" not in (world.lock_bytes(bob) or b""), args
    oracles.harness_receives(bob, "cursor", ["review"], args=args)
    assert _ignored(bob, _CURSOR_SKILL), args
    oracles.no_personal_files(bob, ["cursor"], args=args)
    assert _status_paths(bob) <= {"apm.lock.yaml"}, (bob.status(), args)
    assert _team_bytes(bob) == team_before, args


def test_an_mcp_install_with_a_runtime_outside_the_team_set_is_refused(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    _team(world)
    bob = world.dev("bob")
    lock_before, snapshot_before = world.lock_bytes(bob), bob.snapshot()

    result = bob.apm("install", "--mcp", "p-inline", "--runtime", "cursor", *_SERVER)

    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 2, output
    assert "apm targets add cursor" in output, output
    assert "nothing was written" in output, output
    assert world.lock_bytes(bob) == lock_before, output
    assert bob.snapshot() == snapshot_before, output
    assert not (bob.project / ".cursor" / "mcp.json").exists(), output


_CLAUDE_ONLY = (
    'name: claude-only\nversion: "1.0"\nenforcement: block\n'
    "compilation:\n  target:\n    allow:\n      - claude\n"
)


def _outcome(
    base: Path, argv: tuple[str, ...], *, policy: bool, team: tuple[str, str] | None = None
) -> tuple:
    """The run's result, then (status lines, paths and timings normalised; written paths;
    whether the lock changed). *team* is ``(dependencies, targets)`` for ``_team``."""
    base.mkdir()
    world = TeamWorld(base)
    _team(world, *(team or ()))
    bob = world.dev("bob")
    if policy:
        source = base / "claude-only.yml"
        source.write_text(_CLAUDE_ONLY, encoding="utf-8")
        bob.env["APM_POLICY_SOURCE"] = str(source)
    assert bob.apm("install").returncode == 0
    lock_before, before = world.lock_bytes(bob), bob.snapshot()

    result = bob.apm(*argv)

    after = bob.snapshot()
    lines = []
    for line in f"{result.stdout}\n{result.stderr}".splitlines():
        if _STATUS.match(line):
            line = line.replace(str(base.resolve()), "<world>").replace(str(base), "<world>")
            lines.append(_SECONDS.sub("<t>", line.strip()))
    written = sorted(p for p in set(before) | set(after) if before.get(p) != after.get(p))
    return result, (lines, written, world.lock_bytes(bob) != lock_before)


@pytest.mark.parametrize(
    ("command", "harness", "policy"),
    [
        pytest.param("install", "cursor", True, id="install-policy-allows-only-claude"),
        pytest.param("install", "openclaw", False, id="install-disabled-experimental"),
        pytest.param("update", "openclaw", False, id="update-disabled-experimental"),
        pytest.param("install", "bogus", False, id="install-unknown-target"),
    ],
)
def test_every_spelling_of_the_selection_gets_the_target_flag_outcome(
    tmp_path: Path, command: str, harness: str, policy: bool
) -> None:
    """``install --runtime X`` and ``update --target X`` end exactly as ``install
    --target X`` does in the same world: same exit, same status lines, same files."""
    spelled = (
        ("install", "--runtime", harness)
        if command == "install"
        else ("update", "--target", harness, "--yes")
    )
    reference, expected = _outcome(
        tmp_path / "target", ("install", "--target", harness), policy=policy
    )

    result, outcome = _outcome(tmp_path / "spelled", spelled, policy=policy)

    assert result.returncode == reference.returncode, (spelled, outcome, expected)
    assert outcome == expected, (spelled, outcome, expected)
    if harness == "bogus":  # #6608 C3i S4: refused before any lock work, as --target is
        assert result.returncode == 2, (spelled, outcome)
        said = (result.stdout + result.stderr, reference.stdout + reference.stderr)
        assert all("Unknown target 'bogus'" in text for text in said), (spelled, said)


_SERVICES = (
    "    - path: ./packages/review\n"
    "  mcp:\n    - name: lit\n      registry: false\n      transport: stdio\n"
    "      command: /bin/true\n"
    "  lsp:\n    - name: root-lsp\n      command: apm-lifecycle-inert-server\n"
    "      args: [--stdio]\n      extensionToLanguage: {.fixture: fixture}\n"
)


def test_a_runtime_flag_gets_the_target_flag_services_and_lsp(tmp_path: Path) -> None:
    """#6608 FX8G9: ``install --runtime claude`` in a ``targets: [copilot]`` checkout with an
    MCP and an LSP dependency ends as ``--target claude``: the services and LSP read the
    one normalized selection (the team's copilot), never the raw ``--runtime`` value."""
    reference, expected = _outcome(
        tmp_path / "target",
        ("install", "--target", "claude"),
        policy=False,
        team=(_SERVICES, "copilot"),
    )
    assert reference.returncode == 0, (reference.stdout, reference.stderr)

    result, outcome = _outcome(
        tmp_path / "runtime",
        ("install", "--runtime", "claude"),
        policy=False,
        team=(_SERVICES, "copilot"),
    )

    said = (result.stdout[-4000:], result.stderr[-4000:])
    assert result.returncode == reference.returncode, (outcome, expected, said)
    assert outcome == expected, (outcome, expected, said)
