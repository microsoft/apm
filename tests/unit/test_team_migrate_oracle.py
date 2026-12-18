"""The J-MIGRATE converged-output oracle (QL rule (e) on #6614), pinned on fixed transcripts.

A converged install prints exactly one ``[i] Targets:`` selection line, which may
differ from the release's, and no other added information line. The journey runs
on the upgrade lane only; its oracle is pure, so it is checked here on every run.
"""

from __future__ import annotations

import pytest

from tests.lifecycle.upgrade.test_team_migrate_journey import _converged_information

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-team.upgrade_is_seamless")]


_RELEASED = ["[i] Targets: claude  (source: apm.yml)", "[+] Up to date: 3 packages"]
_PERSONAL = "[i] Targets: claude, cursor  (source: claude from apm.lock.yaml (team); cursor yours)"


@pytest.mark.parametrize(
    ("stdout", "violations"),
    [
        ("\n".join([_PERSONAL, _RELEASED[1]]), 0),
        ("\n".join([_PERSONAL, "[i] Something new", _RELEASED[1]]), 1),
        ("\n".join([_PERSONAL, _RELEASED[0], _RELEASED[1]]), 1),
        (_RELEASED[1], 1),
    ],
    ids=["one-replaced-selection-line", "another-added-line", "two-targets-lines", "no-targets"],
)
def test_the_converged_oracle_allows_only_the_one_selection_line(
    stdout: str, violations: int
) -> None:
    """Negative control (QL rule (e) on #6614): only the run's one Targets line may change."""
    assert len(_converged_information(stdout, _RELEASED)) == violations
