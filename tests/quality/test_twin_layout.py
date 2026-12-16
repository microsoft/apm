"""O10 twin fidelity on the PR tier: the recorded-manifest route (#6512, #6277 lane 4).

Each authored content twin (``tests/lifecycle/journeys/twins.py``) has the
primitive layout of its real upstream at the documented ref. The upstream
layout is recorded in ``tests/lifecycle/journeys/twin_layouts.json``; the
nightly ``live`` node ``test_twin_fidelity_o10`` asserts the recording still
equals a real clone, and the journey runner's O10 compares the served twin
with the recording, so a seeded layout fault turns O10 red without network.
"""

from __future__ import annotations

import json

import pytest

from tests.lifecycle.journeys import twins

pytestmark = [pytest.mark.component, pytest.mark.promise("P-LAW-journey.twin_fidelity")]

SAMPLE = twins.SAMPLE_PACKAGE.slug


def _served(slug: str) -> dict[str, list[str]]:
    twin = twins.TWINS[slug]
    return twins.primitive_layout(twin.files, twin.scope)


def test_every_authored_twin_matches_its_recorded_upstream_layout() -> None:
    recorded = twins.recorded_layouts()
    authored = {slug for slug, twin in twins.TWINS.items() if not twin.copy_from}
    assert set(recorded) == authored
    for slug in sorted(authored):
        assert recorded[slug]["ref"] == twins.TWINS[slug].ref
        assert twins.twin_layout_diff(_served(slug), recorded[slug]["layout"]) == []


def test_twin_layout_diff_flags_a_seeded_layout_fault() -> None:
    """Killing control: a removed, an extra and a reshaped primitive are each reported."""
    upstream = twins.recorded_layouts()[SAMPLE]["layout"]
    served = _served(SAMPLE)
    removed = {k: v for k, v in served.items() if k != ".apm/agents/design-reviewer.agent.md"}
    assert twins.twin_layout_diff(removed, upstream) == [
        "upstream has .apm/agents/design-reviewer.agent.md; the twin lacks it"
    ]
    extra = {**served, ".apm/prompts/extra.prompt.md": ["description"]}
    assert twins.twin_layout_diff(extra, upstream) == [
        "the twin has .apm/prompts/extra.prompt.md; upstream lacks it"
    ]
    reshaped = {**served, ".apm/prompts/design-review.prompt.md": ["description"]}
    assert twins.twin_layout_diff(reshaped, upstream) == [
        ".apm/prompts/design-review.prompt.md: the twin has ['description'], "
        "upstream has ['description', 'mode']"
    ]


def test_twin_layout_diff_flags_upstream_drift() -> None:
    """Negative control the other way: an upstream primitive the twin never modelled."""
    upstream = {
        **twins.recorded_layouts()[SAMPLE]["layout"],
        ".apm/skills/new-skill/SKILL.md": ["description", "name"],
    }
    assert twins.twin_layout_diff(_served(SAMPLE), upstream) == [
        "upstream has .apm/skills/new-skill/SKILL.md; the twin lacks it"
    ]


def test_a_dependency_change_is_a_layout_change() -> None:
    files = dict(twins.SAMPLE_PACKAGE.files)
    files["apm.yml"] = files["apm.yml"].replace("review-and-refactor", "other-skill")
    changed = twins.primitive_layout(files, twins.SAMPLE_PACKAGE.scope)
    diff = twins.twin_layout_diff(changed, twins.recorded_layouts()[SAMPLE]["layout"])
    assert len(diff) == 1 and diff[0].startswith("apm.yml: the twin has "), diff
    assert "other-skill" in diff[0] and "review-and-refactor" in diff[0]


def test_the_layout_is_read_only_under_the_twin_scope() -> None:
    files = {**twins.AWESOME_COPILOT.files, "skills/unmodelled/SKILL.md": "---\nname: x\n---\n"}
    layout = twins.primitive_layout(files, twins.AWESOME_COPILOT.scope)
    assert sorted(layout) == ["skills/review-and-refactor/SKILL.md"]
    assert json.loads(json.dumps(layout)) == layout
