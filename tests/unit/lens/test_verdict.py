"""lens.verdict: the only evidence -> state judgment of apm list."""

from __future__ import annotations

import pytest

from apm_cli.lens.model import Evidence
from apm_cli.lens.verdict import folder_content, item_state, state

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-deployment-provenance-state")]


@pytest.mark.parametrize(
    ("evidence", "expected"),
    [
        (Evidence(), "found"),
        (Evidence(content="modified"), "found"),
        (Evidence(declared="yes", content="matches"), "ok"),
        (Evidence(declared="yes", content="modified"), "modified"),
        (Evidence(declared="yes", present="no", content="missing"), "missing"),
        (Evidence(declared="yes", present="no", content="modified"), "modified"),
        (Evidence(declared="no", content="matches"), "orphaned"),
        (Evidence(declared="no", present="no", content="missing"), "missing"),
        (Evidence(declared="yes", content="not-checked"), "unverifiable"),
        (Evidence(declared="yes", content="unverifiable"), "unverifiable"),
        (Evidence(declared="yes", present="unknown", content="matches"), "unverifiable"),
    ],
)
def test_state_judges_each_location(evidence: Evidence, expected: str) -> None:
    assert state(evidence) == expected


def test_item_state_takes_the_worst_location() -> None:
    assert item_state(["ok", "unverifiable", "missing"]) == "missing"
    assert item_state(["ok", "modified", "missing"]) == "modified"
    assert item_state(["ok", "orphaned"]) == "orphaned"
    assert item_state(["ok", "ok"]) == "ok"
    assert item_state(["found"]) == "found"


@pytest.mark.parametrize(
    ("members", "present", "extra", "expected"),
    [
        (["matches", "matches"], True, False, "matches"),
        (["matches", "modified"], True, False, "modified"),
        (["matches", "missing"], True, False, "modified"),
        (["matches"], True, True, "modified"),
        (["matches"], True, None, "unverifiable"),
        (["modified"], True, None, "modified"),
        (["matches", "unverifiable"], True, False, "unverifiable"),
        ([], True, False, "unverifiable"),
        ([], True, True, "unverifiable"),
        ([], True, None, "unverifiable"),
        ([], False, True, "missing"),
        (["matches"], False, False, "missing"),
    ],
)
def test_folder_content_never_calls_a_partial_comparison_a_match(
    members: list[str], present: bool, extra: bool | None, expected: str
) -> None:
    assert folder_content(members, folder_present=present, extra_files=extra) == expected
