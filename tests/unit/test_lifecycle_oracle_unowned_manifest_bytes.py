"""The unowned-manifest-bytes oracle judges text, not parsed YAML (S1, QL 22:11)."""

from __future__ import annotations

import pytest

from tests.lifecycle.oracles import unowned_manifest_bytes_kept

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-ownership.preserve_unowned")]

_BEFORE = (
    "name: team  # the team name\n"
    "version: 1.0.0\n"
    "targets:\n  - claude\n"
    "# a trailing user comment\n"
    "dependencies:\n  apm:\n    - path: ./packages/review\n"
)


def test_an_owned_key_edit_that_keeps_every_other_byte_passes() -> None:
    after = _BEFORE.replace("targets:\n  - claude\n", "targets: []\n")

    assert unowned_manifest_bytes_kept(_BEFORE, after, {"targets"}) == []


@pytest.mark.parametrize(
    ("after", "problem"),
    [
        pytest.param(
            _BEFORE.replace("# a trailing user comment\n", ""),
            "comment dropped: '# a trailing user comment'",
            id="dropped-comment",
        ),
        pytest.param(
            _BEFORE.replace("  # the team name", ""),
            "comment dropped: '# the team name'",
            id="dropped-end-of-line-note",
        ),
        pytest.param(
            _BEFORE.replace("./packages/review", "./packages/other"),
            "unowned key 'dependencies' changed",
            id="changed-unowned-key",
        ),
    ],
)
def test_a_lost_unowned_byte_is_a_problem(after: str, problem: str) -> None:
    """Negative control: equal parsed YAML is not enough; the text must survive."""
    problems = unowned_manifest_bytes_kept(_BEFORE, after, {"targets"})

    assert any(found.startswith(problem) for found in problems), problems
