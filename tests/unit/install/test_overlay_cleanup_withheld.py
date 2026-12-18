"""Team orphan cleanup and personal publish share one "every personal write withheld" answer.

#5955 clause 8 (Copilot on #6862, overlay_policy:79): a personal write that cannot
update the exclude block after a successful setup cancels personal retirement, so team
orphan cleanup must leave every personal file to the overlay in that run too.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from apm_cli.core.deployment_personal import protect_tracked_personal
from apm_cli.core.invocation_memo import invocation_scope
from apm_cli.install.overlay_policy import cleanup_withheld

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-ownership.preserve_unowned")]


def test_a_late_exclude_refusal_withholds_every_harness_from_team_cleanup() -> None:
    ctx = SimpleNamespace(policy_withheld=(), personal_exclude_refused=None)
    with invocation_scope():
        before = cleanup_withheld(ctx)  # the exclude block was established
        protect_tracked_personal((), ("cursor",), refused="the exclude file is read-only")
        after = cleanup_withheld(ctx)

    assert before == ()
    assert {"cursor", "claude", "copilot"} <= set(after)


_ENFORCE_CLAUDE = (
    'name: enforce-claude\nversion: "1.0"\nenforcement: block\n'
    "compilation:\n  target:\n    enforce: claude\n"
)
_ALLOW_CLAUDE = (
    'name: allow-claude\nversion: "1.0"\nenforcement: block\n'
    "compilation:\n  target:\n    allow:\n      - claude\n"
)


@pytest.mark.parametrize(
    ("team", "names", "rule", "refused"),
    [
        (None, ("claude", "cursor"), _ENFORCE_CLAUDE, ()),
        ([], ("claude", "cursor"), _ENFORCE_CLAUDE, ()),
        ([], ("cursor",), _ENFORCE_CLAUDE, ()),
        ([], ("claude", "cursor"), _ALLOW_CLAUDE, ("cursor",)),
    ],
    ids=["no-team-enforce", "empty-team-enforce", "enforced-absent", "allow-list-control"],
)
def test_a_candidate_is_judged_alone_only_when_the_combined_selection_fails(
    team, names, rule, refused
) -> None:
    """#6915 review (overlay_policy:111): with no team targets and a rule that enforces
    claude, [claude, cursor] passes, so cursor is never withheld for failing alone. A
    personal harness is judged by allow only (#6968, option B): under enforce a declared
    empty team fails the team check itself, which blocks, so no personal harness is
    withheld; an allow-list that excludes cursor still refuses it."""
    from apm_cli.install.overlay_policy import _refused_beside_team
    from apm_cli.policy.parser import load_policy_text

    policy, _ = load_policy_text(rule)
    ctx = SimpleNamespace(target_decision=SimpleNamespace(value=team))

    assert _refused_beside_team(ctx, list(names), policy) == refused
