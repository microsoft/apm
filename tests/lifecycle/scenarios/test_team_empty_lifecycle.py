"""J34's TeamWorld companion: AGENTS.md ownership across developers, a bot and CI (G1).

The J34 journey (tests/lifecycle/journeys/consumer/J34-empty-team-lifecycle.yaml)
shares one HOME. Here each actor has its own HOME and harnesses: ana runs Claude
Code, ben runs Copilot and Cursor (so ``.github/instructions/`` and
``.cursor/rules/`` sit in his clone), the bot and CI have none. The team keeps a
hand-written ``AGENTS.md``, either unmarked or with an APM-managed block
(``compilation.agents_md.mode: managed_section``). Promises (#6609, #3115):

- the hand-written text is never rewritten or removed, by any actor or command
  (Law A, P-LAW-ownership.preserve_unowned);
- the managed block is byte-identical whoever compiles it, whatever ``--target``
  and whatever native rule folders a clone holds (P-LAW-idempotency.byte_stable);
- a managed block a dependency bump left stale fails ``apm audit --ci`` with a
  remedy that converges, while a hand edit outside the markers never does (#6609 T12).

Org policy runs in the journey; this world has no org remote.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.lifecycle.known import KnownFailure
from tests.lifecycle.team_world import Dev, TeamWorld

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise("P-INV-I2", "P-INV-I5", "P-INV-I7"),
]

START = "<!-- apm:start -->"
END = "<!-- apm:end -->"
HAND_TOP = "# Team agents\n\nHand-written by the team. Ask before large refactors.\n"
HAND_BOTTOM = "\n## Review\n\nTwo approvals for anything under src/.\n"
VARIANTS = ("unmarked", "managed")
# What compile prints for an unmarked hand-written AGENTS.md: it keeps it, and says so.
PROTECTED = "Protected AGENTS.md: hand-authored file will not be overwritten."


def _agents_md(variant: str) -> str:
    if variant == "unmarked":
        return HAND_TOP + HAND_BOTTOM
    return f"{HAND_TOP}\n{START}\n{END}\n{HAND_BOTTOM}"


def _manifest(targets: str, variant: str) -> str:
    compilation = (
        "compilation:\n  agents_md:\n    mode: managed_section\n" if variant == "managed" else ""
    )
    return (
        f"name: team\nversion: 1.0.0\ntargets: {targets}\n{compilation}"
        "dependencies:\n  apm:\n    - path: ./packages/kit\n"
    )


def _kit(dev: Dev, version: str) -> None:
    dev.write("packages/kit/apm.yml", f"name: kit\nversion: {version}\n")
    dev.write(
        "packages/kit/.apm/instructions/style.instructions.md",
        f'---\ndescription: Team style\napplyTo: "**"\n---\nKeep functions short ({version}).\n',
    )
    dev.write(
        "packages/kit/.apm/skills/review/SKILL.md",
        f"---\nname: review\ndescription: review code\n---\nReview it ({version}).\n",
    )


def _team(world: TeamWorld, targets: str, variant: str) -> Dev:
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("AGENTS.md", _agents_md(variant))
    ana.write("apm.yml", _manifest(targets, variant))
    _kit(ana, "1.0.0")
    return ana


def _hand(text: str) -> str:
    """The hand-written part of AGENTS.md: everything outside the managed block."""
    if START in text and END in text:
        head, _, rest = text.partition(START)
        _, _, tail = rest.partition(END)
        return head + tail
    return text


def _block(text: str) -> str | None:
    if START not in text or END not in text:
        return None
    return text.partition(START)[2].partition(END)[0]


def _agents(dev: Dev) -> str:
    path = dev.project / "AGENTS.md"
    assert path.is_file(), f"{dev.name}: AGENTS.md was removed"
    return path.read_bytes().decode("utf-8")  # no newline translation: CRLF stays visible


def _evidence(who: str, result) -> tuple:
    return (
        who,
        result.command[-4:],
        result.returncode,
        result.stdout[-1500:],
        result.stderr[-800:],
    )


def _push_if_changed(dev: Dev, message: str) -> None:
    if dev.status():
        dev.commit_push(message)


class _Ledger:
    """Runs each actor's command and checks the hand-written text after every one."""

    def __init__(self, variant: str) -> None:
        self.hand = _hand(_agents_md(variant))
        self.blocks: list[tuple[str, str]] = []

    def run(self, dev: Dev, *args: str, ok: bool = True):
        result = dev.apm(*args)
        evidence = _evidence(dev.name, result)
        if ok:
            assert result.returncode == 0, evidence
        text = _agents(dev)
        assert _hand(text) == self.hand, f"hand-written AGENTS.md text changed: {evidence}"
        block = _block(text)
        if block is not None and args[0] == "compile":
            self.blocks.append((f"{dev.name} {' '.join(args)}", block))
        return result


@pytest.mark.parametrize("variant", VARIANTS)
def test_no_actor_or_command_rewrites_the_hand_written_agents_md(
    tmp_path: Path, variant: str
) -> None:
    """Law A across the empty-team lifecycle: ana declares claude then migrates to
    ``targets: []``, ben installs and compiles for copilot and cursor, the bot bumps
    the kit, CI verifies, ana pulls, recompiles and uninstalls. The hand-written text
    of AGENTS.md is byte-identical after every command."""
    world = TeamWorld(tmp_path)
    ledger = _Ledger(variant)
    ana = _team(world, "[claude]", variant)
    ledger.run(ana, "install")
    ledger.run(ana, "compile")
    ana.commit_push("team declares claude")
    ledger.run(ana, "targets", "remove", "claude")
    assert "targets: []" in (ana.project / "apm.yml").read_text(encoding="utf-8")
    _push_if_changed(ana, "the team commits no harness files")

    ben = world.dev("ben", harness=("copilot", "cursor"))
    ledger.run(ben, "install")
    ledger.run(ben, "compile", "--target", "copilot")
    ledger.run(ben, "compile", "--target", "cursor")
    ledger.run(ben, "compile", "--clean", "--target", "copilot")

    bot = world.ci("bot")
    _kit(bot, "2.0.0")
    ledger.run(bot, "install", "--no-frozen")
    bot.commit_push("bump kit to 2.0.0")

    ci = world.ci()
    ledger.run(ci, "install", "--frozen")
    ledger.run(ci, "audit", "--ci", ok=False)  # exit is the S2 cell (#6968) in J34

    ana.pull()
    ledger.run(ana, "install")
    ledger.run(ana, "compile", "--target", "claude")
    ledger.run(ana, "compile", "--clean", "--target", "claude")
    ledger.run(ana, "uninstall", "./packages/kit")
    ana.commit_push("drop the kit")
    ben.pull()
    ledger.run(ben, "install")


@pytest.mark.parametrize("variant", VARIANTS)
def test_agents_md_is_byte_identical_whoever_compiles(tmp_path: Path, variant: str) -> None:
    """#3115 problem 1 on a team that declares codex (AGENTS.md is its team output):
    ana (personal claude rules on disk), ben (personal copilot and cursor rules on
    disk) and CI compile with each --target; AGENTS.md holds the bytes ana committed."""
    world = TeamWorld(tmp_path)
    ledger = _Ledger(variant)
    ana = _team(world, "[codex]", variant)
    ledger.run(ana, "install")
    first = ledger.run(ana, "compile")
    committed = _agents(ana)
    if variant == "unmarked":
        assert PROTECTED in first.stdout + first.stderr, _evidence("ana", first)
    if variant == "managed":
        assert "Keep functions short (1.0.0)." in (_block(committed) or ""), committed
    ana.commit_push("team compiles AGENTS.md for codex")

    ben = world.dev("ben", harness=("copilot", "cursor"))
    ci = world.ci()
    runs = [
        (ana, ("compile", "--target", "claude")),
        (ana, ("compile",)),
        (ben, ("install",)),
        (ben, ("compile",)),
        (ben, ("compile", "--target", "codex")),
        (ben, ("compile", "--target", "copilot")),
        (ben, ("compile", "--target", "cursor")),
        (ben, ("compile",)),
        (ci, ("install", "--frozen")),
        (ci, ("compile",)),
    ]
    drifted = []
    for dev, args in runs:
        result = ledger.run(dev, *args)
        if _agents(dev) != committed:
            drifted.append(_evidence(dev.name, result))
            dev.git("checkout", "--", "AGENTS.md")
    assert not drifted, f"AGENTS.md bytes depend on who compiles: {drifted}"


_STALE_BLOCK = KnownFailure(
    "#6981",
    "audit --ci does not run the compile check, so a stale managed AGENTS.md block passes",
    r"stale managed AGENTS.md block passed audit --ci",
)
_REMEDY = "apm compile"


def _codex_team_with_managed_block(world: TeamWorld, ledger: _Ledger) -> tuple[Dev, Dev]:
    ana = _team(world, "[codex]", "managed")
    ledger.run(ana, "install")
    ledger.run(ana, "compile")
    ana.commit_push("team compiles AGENTS.md")
    ci = world.ci()
    ledger.run(ci, "install", "--frozen")
    return ana, ci


@_STALE_BLOCK.mark()
def test_a_stale_managed_block_fails_audit_ci_and_its_remedy_converges(tmp_path: Path) -> None:
    """#6981 (a): the kit moves to 2.0.0 and nobody recompiles, so the APM-owned block
    is stale. ``apm audit --ci`` fails, names AGENTS.md and prints the compile remedy;
    running that remedy and committing makes CI green (O8a)."""
    world = TeamWorld(tmp_path)
    ledger = _Ledger("managed")
    ana, ci = _codex_team_with_managed_block(world, ledger)
    _kit(ana, "2.0.0")
    ledger.run(ana, "install")
    ana.commit_push("bump kit, no recompile")
    ci.pull()
    ledger.run(ci, "install", "--frozen")

    stale = ledger.run(ci, "audit", "--ci", ok=False)

    output = stale.stdout + stale.stderr
    assert stale.returncode != 0 and "AGENTS.md" in output and _REMEDY in output, (
        f"stale managed AGENTS.md block passed audit --ci: {_evidence('ci', stale)}"
    )
    ledger.run(ana, *_REMEDY.split()[1:])
    ana.commit_push("recompile AGENTS.md")
    ci.pull()
    green = ledger.run(ci, "audit", "--ci", ok=False)
    assert green.returncode == 0, f"the compile remedy does not converge: {_evidence('ci', green)}"


def test_a_hand_edit_outside_the_managed_block_never_fails_audit_ci(tmp_path: Path) -> None:
    """#6981 (b): the compile check judges only APM-owned content: a teammate's edit of
    the hand-written text around the managed block keeps ``apm audit --ci`` green."""
    world = TeamWorld(tmp_path)
    ledger = _Ledger("managed")
    ana, ci = _codex_team_with_managed_block(world, ledger)
    edited = _agents(ana).replace(HAND_BOTTOM, HAND_BOTTOM + "Pair on risky migrations.\n")
    ana.write("AGENTS.md", edited)
    ledger.hand = _hand(edited)
    ana.commit_push("edit the hand-written part of AGENTS.md")
    ci.pull()

    result = ledger.run(ci, "audit", "--ci", ok=False)

    assert result.returncode == 0, f"a hand edit fails audit --ci: {_evidence('ci', result)}"
    assert _agents(ci) == edited, _evidence("ci", result)
