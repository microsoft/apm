"""A frozen install creates a user-scope root only when the lock records a claim below it (#7533)."""

from __future__ import annotations

import pytest

from apm_cli.install.phases.targets import lock_records_under

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I5")]


@pytest.mark.parametrize(
    ("root", "claims", "recorded"),
    [
        (".gemini/config", [".gemini/settings.json"], False),
        (".gemini/config", [".gemini/config/skills/s/SKILL.md"], True),
        (".gemini", [".gemini/config/skills/s/SKILL.md"], True),
        (".claude", [".claude-other/x.md", ".claudex/y.md"], False),
        (".claude", ["~/.claude/agents/a.md"], True),
        ("/home/u/shared", ["/home/u/other/skills/s/SKILL.md"], False),
        ("/home/u/shared", ["/home/u/shared/skills/"], True),
        ("/home/u/shared", ["/home/u/shared-two/x.md"], False),
        ("C:\\u\\shared", ["C:/u/shared/skills/s/SKILL.md"], True),
    ],
)
def test_a_frozen_root_is_recorded_only_by_claims_below_its_whole_path(
    root: str, claims: list[str], recorded: bool
) -> None:
    """#7533 review: a frozen install creates a root only when the lock records a claim
    at or below its whole path, a segment boundary included (never its first component)."""
    assert lock_records_under(root, claims) is recorded
