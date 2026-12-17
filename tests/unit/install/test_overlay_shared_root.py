"""D1 guarded sharing at the real install decision (#5955 record 7800080604).

PROMISE: a personal skill in a folder a team harness reads through the reader catalog
is written only when org policy allows it for every reading team harness, named once
with [i]; otherwise that personal harness is withheld with a [!] naming the denying
harness and the rule. The policy owner's deny branch cannot trigger e2e with today's
schema (check 11 and the dependency gate judge personal harnesses upstream), so it is
pinned here with real policy objects and an injected judge.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace

import pytest

from apm_cli.install.overlay_cross_read import CrossReadRefusal, cross_read_denial
from apm_cli.install.overlay_shared_root import SharedRootVeto
from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.models.dependency.reference import DependencyReference
from apm_cli.policy.parser import load_policy_text

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I5")]


@dataclass(frozen=True)
class _Selection:
    targets: tuple


@dataclass(frozen=True)
class _Plan:
    target_selection: _Selection
    source_plan: object = None

    @property
    def projection_targets(self) -> tuple:
        return self.target_selection.targets


class _Logger:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def info(self, message: str) -> None:
        self.lines.append(f"[i] {message}")

    def warning(self, message: str) -> None:
        self.lines.append(f"[!] {message}")


def _ctx(team: tuple[str, ...], personal: tuple[str, ...], policy: str | None = None):
    fetch = None if policy is None else SimpleNamespace(policy=load_policy_text(policy)[0])
    return SimpleNamespace(
        personal_targets=personal,
        targets=[KNOWN_TARGETS[name] for name in (*team, *personal)],
        integrators={},
        policy_fetch=fetch,
        no_policy=False,
        logger=_Logger(),
        shared_root_named=set(),
    )


def _plan(names: tuple[str, ...]) -> _Plan:
    return _Plan(_Selection(tuple(KNOWN_TARGETS[name] for name in names)))


def _decide(team, personal, judge):
    ctx = _ctx(team, personal)
    veto = SharedRootVeto(ctx, judge=judge)
    narrowed = veto.narrow("review", _plan((*team, *personal)), None)
    veto.name(ctx)
    return [t.name for t in narrowed.projection_targets], ctx.logger.lines


def test_an_allowed_cross_read_keeps_the_personal_harness_and_names_the_reader() -> None:
    kept, lines = _decide(("copilot",), ("claude",), lambda *_: None)

    assert kept == ["copilot", "claude"]
    assert lines == [
        "[i] Your claude skill 'review' in .claude/skills is also read by your team's "
        "copilot; it stays out of git and apm.lock.yaml."
    ]


def test_a_denied_cross_read_withholds_the_personal_harness_naming_folder_and_remedy() -> None:
    """Negative control: the judge refuses under block enforcement, so claude is dropped
    from the plan; the [!] names the reader, the folder, the rule and a remedy."""
    refusal = CrossReadRefusal("compilation.target refuses it for your team's copilot", True)
    kept, lines = _decide(("copilot",), ("claude",), lambda *_: refusal)

    assert kept == ["copilot"]
    assert lines == [
        "[!] Not deploying review to your claude: your team's copilot reads .claude/skills, "
        "and org policy compilation.target refuses it for your team's copilot. To deploy "
        "it, ask your org to allow it there, or stop using claude as a personal harness in "
        "this clone."
    ]


def test_a_warn_only_refusal_writes_the_skill_and_warns() -> None:
    """QL (4): under enforcement warn, the cross-read is written (one [i]) and the usual
    policy warning names the rule; nothing is withheld."""
    refusal = CrossReadRefusal("dependencies.deny refuses it for your team's copilot", False)
    kept, lines = _decide(("copilot",), ("claude",), lambda *_: refusal)

    assert kept == ["copilot", "claude"]
    assert lines == [
        "[i] Your claude skill 'review' in .claude/skills is also read by your team's "
        "copilot; it stays out of git and apm.lock.yaml.",
        "[!] Your claude skills in .claude/skills are written although org policy "
        "(enforcement: warn) dependencies.deny refuses it for your team's copilot.",
    ]


def test_a_cross_read_denial_never_hides_a_shared_root_withhold() -> None:
    """QL (3): in one run, a cross-read denial for one package and the shared-root rule
    for another are both named, each with its own remedy."""
    ctx = _ctx(("copilot",), ("claude", "codex"))
    refusal = CrossReadRefusal("compilation.target refuses it for your team's copilot", True)
    veto = SharedRootVeto(ctx, judge=lambda *_: refusal)
    veto.narrow("review", _plan(("copilot", "claude")), None)
    veto.narrow("helper", _plan(("codex",)), None)
    veto.name(ctx)

    lines = ctx.logger.lines
    assert any("review to your claude" in line and ".claude/skills" in line for line in lines)
    shared = [line for line in lines if "helper to your codex" in line]
    assert len(shared) == 1 and "apm targets add codex" in shared[0], lines


def test_a_skill_no_team_harness_cross_reads_is_never_judged() -> None:
    """Codex skills land in .agents/skills, the team copilot's own root: the existing
    shared-root rule decides, never the cross-read judge."""

    def judge(*_):
        raise AssertionError("judged a folder no catalog cross-read names")

    kept, _lines = _decide(("cursor",), ("codex",), judge)

    assert "cursor" in kept


_POLICY = 'name: org\nversion: "1.0"\nenforcement: block\n'


def test_mixed_readers_deny_names_only_the_refused_reader() -> None:
    """QL (c), unit only: target rules are uniform today, so a mixed verdict cannot be
    built e2e. cursor and copilot both read .claude/skills; policy admits copilot only,
    so the crossing is refused naming cursor and the rule."""
    ctx = _ctx(
        ("copilot", "cursor"),
        ("claude",),
        _POLICY + "compilation:\n  target:\n    allow: [copilot, claude]\n",
    )

    denial = cross_read_denial(ctx, None, frozenset({"copilot", "cursor"}))

    assert denial is not None and denial.blocks
    assert "compilation.target refuses it for your team's cursor" in denial.rules
    assert "copilot" not in denial.rules


def test_a_dependency_deny_refuses_every_reader() -> None:
    ctx = _ctx(("copilot",), ("claude",), _POLICY + "dependencies:\n  deny: [acme/*]\n")
    package = SimpleNamespace(dependency_ref=DependencyReference.parse("acme/review"))

    denial = cross_read_denial(ctx, package, frozenset({"copilot"}))

    assert denial is not None and denial.blocks
    assert "dependencies.deny refuses it for your team's copilot" in denial.rules


@pytest.mark.parametrize(
    "policy",
    [None, _POLICY, _POLICY.replace("block", "off") + "dependencies:\n  deny: [acme/*]\n"],
    ids=["no-policy", "nothing-refused", "enforcement-off"],
)
def test_no_policy_or_nothing_refused_allows_the_cross_read(policy) -> None:
    ctx = _ctx(("copilot",), ("claude",), policy)
    package = SimpleNamespace(dependency_ref=DependencyReference.parse("acme/review"))

    assert cross_read_denial(ctx, package, frozenset({"copilot"})) is None


def test_a_warn_policy_refusal_does_not_block() -> None:
    ctx = _ctx(
        ("copilot",),
        ("claude",),
        _POLICY.replace("block", "warn") + "dependencies:\n  deny: [acme/*]\n",
    )
    package = SimpleNamespace(dependency_ref=DependencyReference.parse("acme/review"))

    refusal = cross_read_denial(ctx, package, frozenset({"copilot"}))

    assert refusal is not None and refusal.blocks is False
    assert "dependencies.deny refuses it for your team's copilot" in refusal.rules
