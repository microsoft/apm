"""A designed partial progress runs its remedy as the later step runs it (#6966)."""

from __future__ import annotations

import re

import pytest

from tests.lifecycle.journeys.test_journeys import (
    designed_advice,
    journey_by_id,
    journey_files,
    load_journey,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-remediation-advice")]

_PLACEHOLDER = re.compile(r"<[^>]+>")


def test_j32_step_4_runs_its_remedy_with_the_hint_values() -> None:
    """J32 step 5 runs step 4's 'apm install <packages>' with <packages> = ./pkg."""
    assert designed_advice(journey_by_id("J32"), 4) == "apm install ./pkg"


def test_no_designed_remedy_runs_a_placeholder() -> None:
    """Every designed remedy fills its hint's values; none runs '<...>' literally."""
    found = []
    for path in journey_files():
        journey = load_journey(path)
        for step in journey.get("steps") or ():
            advice = designed_advice(journey, step["n"])
            if _PLACEHOLDER.search(advice):
                found.append(f"{path.name} step {step['n']}: {advice}")
    assert found == []
