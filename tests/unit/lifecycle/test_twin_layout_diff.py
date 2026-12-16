"""twin_layout_diff and primitive_layout, the pure core of O10 twin fidelity (#6512).

In-memory layouts only: the served-twin and recording cells are
``tests/quality/test_twin_layout.py``.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from tests.lifecycle.journeys import twins

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-journey.twin_fidelity")]


def _layout(files=None) -> dict[str, list[str]]:
    twin = twins.SAMPLE_PACKAGE
    return twins.primitive_layout(dict(twin.files) if files is None else files, twin.scope)


UPSTREAM = _layout()


def test_twin_layout_diff_flags_a_seeded_layout_fault() -> None:
    """Killing control: a removed, an extra and a reshaped primitive are each reported."""
    served = _layout()
    assert twins.twin_layout_diff(served, UPSTREAM) == []
    removed = {k: v for k, v in served.items() if k != ".apm/agents/design-reviewer.agent.md"}
    assert twins.twin_layout_diff(removed, UPSTREAM) == [
        "upstream has .apm/agents/design-reviewer.agent.md; the twin lacks it"
    ]
    extra = {**served, ".apm/prompts/extra.prompt.md": ["description"]}
    assert twins.twin_layout_diff(extra, UPSTREAM) == [
        "the twin has .apm/prompts/extra.prompt.md; upstream lacks it"
    ]
    reshaped = {**served, ".apm/prompts/design-review.prompt.md": ["description"]}
    assert twins.twin_layout_diff(reshaped, UPSTREAM) == [
        ".apm/prompts/design-review.prompt.md: the twin has ['description'], "
        "upstream has ['description', 'mode']"
    ]


def test_twin_layout_diff_flags_upstream_drift() -> None:
    """Negative control the other way: an upstream primitive the twin never modelled."""
    upstream = {**UPSTREAM, ".apm/skills/new-skill/SKILL.md": ["description", "name"]}
    assert twins.twin_layout_diff(_layout(), upstream) == [
        "upstream has .apm/skills/new-skill/SKILL.md; the twin lacks it"
    ]


def test_a_dependency_change_is_a_layout_change() -> None:
    files = dict(twins.SAMPLE_PACKAGE.files)
    files["apm.yml"] = files["apm.yml"].replace("review-and-refactor", "other-skill")
    diff = twins.twin_layout_diff(_layout(files), UPSTREAM)
    assert len(diff) == 1 and diff[0].startswith("apm.yml: the twin has "), diff
    assert "other-skill" in diff[0] and "review-and-refactor" in diff[0]


def test_the_layout_is_read_only_under_the_twin_scope() -> None:
    files = {**twins.AWESOME_COPILOT.files, "skills/unmodelled/SKILL.md": "---\nname: x\n---\n"}
    layout = twins.primitive_layout(files, twins.AWESOME_COPILOT.scope)
    assert sorted(layout) == ["skills/review-and-refactor/SKILL.md"]
    assert json.loads(json.dumps(layout)) == layout


def test_the_runner_o10_without_a_served_twin_is_red() -> None:
    from tests.lifecycle.journeys.test_journeys import JourneyRun

    run = SimpleNamespace(twin_origins={}, world=SimpleNamespace(env=None))
    facts = SimpleNamespace(record=lambda law, evidence, result=None: None)
    assert JourneyRun._o10(run, facts) == [
        "no served content twin has a recorded upstream layout to compare"
    ]


@pytest.mark.parametrize(
    ("served", "drift"),
    [
        (["a", "b", "twin-only"], []),
        (["a", "b", "twin-only", "extra"], ["the twin serves 'extra'; upstream lacks it"]),
        (["b", "twin-only"], ["upstream has 'a'; the twin lacks it"]),
    ],
    ids=["upstream-plus-declared", "undeclared-extra", "missing-upstream"],
)
def test_catalog_drift_names_each_entry_unlike_the_recorded_upstream(
    served: list[str], drift: list[str]
) -> None:
    """Killing control for the marketplace twin (#6511): an undeclared entry, or a
    missing real one, is reported, so the page count cannot silently follow the twin."""
    assert twins.catalog_drift(served, ("a", "b"), ("twin-only",)) == drift
