"""The output a docs page shows for a journey step is what the CLI prints for it (#6511).

O2 compares a step's transcribed ``docs.output`` with the step's output. These cells
replay a step's recorded golden output (tests/lifecycle/journeys/goldens/) through the
runner's O2, so a transcription that drifts from the CLI fails without a journey run.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.lifecycle.journeys import normalize as norm
from tests.lifecycle.journeys.test_journeys import (
    HERE,
    REPO,
    JourneyRun,
    _Command,
    _o2_form,
    _StepFacts,
    load_journey,
)
from tests.lifecycle.journeys.twins import catalog_drift
from tests.lifecycle.journeys.twins_consumer_a import (
    MARKETPLACE_CATALOG,
    TWIN_ONLY_PLUGINS,
    UPSTREAM_PLUGINS,
)
from tests.utils.apm_lifecycle_runner import CommandResult

pytestmark = [pytest.mark.component, pytest.mark.promise("P-LAW-docs.output_matches_cli")]

# Steps whose docs output is transcribed and whose output a golden records.
_TRANSCRIBED = [
    ("consumer/J05-marketplace-plugin.yaml", 1),
    ("consumer/J05-marketplace-plugin.yaml", 3),
    ("consumer/J06-mcp-server.yaml", 1),
]
_IDS = ["J05-1", "J05-3", "J06-1"]


def _step(path: str, n: int) -> dict:
    journey = load_journey(HERE / path)
    return next(step for step in journey["steps"] if step["n"] == n)


def _golden_facts(path: str, n: int, step: dict) -> _StepFacts:
    """The step's facts as its golden records them: each command with its stdout and stderr."""
    jid = Path(path).stem.split("-")[0]
    text = norm.golden_path(jid, n).read_text(encoding="utf-8")
    commands = []
    for block in text.split("\n$ ")[1:]:
        line, rest = block.split("\n", 1)
        stdout = rest.split("--- stdout\n", 1)[1].split("--- stderr\n", 1)[0]
        stderr = rest.split("--- stderr\n", 1)[1]
        result = CommandResult(tuple(line.split()), 0, stdout, stderr, HERE)
        commands.append(_Command(line, result, stdout, stderr))
    return _StepFacts(step, commands, [], None, None)


@pytest.mark.parametrize(("path", "n"), _TRANSCRIBED, ids=_IDS)
def test_a_transcribed_docs_output_is_what_the_cli_prints(path: str, n: int) -> None:
    """The step carries the page's output block, and O2 finds it, in order, in the output
    the CLI printed for the step."""
    step = _step(path, n)
    output = (step.get("docs") or {}).get("output") or []
    facts = _golden_facts(path, n, step)

    printed = {_o2_form(line) for c in facts.commands for line in c.stdout.splitlines()}

    assert output, f"{path} step {n} transcribes no docs output"
    assert all(_o2_form(line) in printed for line in output if line != "..."), printed
    assert JourneyRun._o2(None, facts) == []


@pytest.mark.parametrize(("path", "n"), _TRANSCRIBED, ids=_IDS)
def test_a_docs_output_line_the_cli_does_not_print_fails_o2(path: str, n: int) -> None:
    """Negative control: one character changed in a transcribed line makes O2 fail."""
    step = _step(path, n)
    output = list((step.get("docs") or {}).get("output") or [])
    assert output, f"{path} step {n} transcribes no docs output"
    output[0] = output[0].replace("[", "(", 1)
    drifted = {**step, "docs": {**step["docs"], "output": output}}

    facts = _golden_facts(path, n, drifted)
    printed = {_o2_form(line) for c in facts.commands for line in c.stdout.splitlines()}

    problems = JourneyRun._o2(None, facts)

    assert _o2_form(output[0]) not in printed
    assert problems == [f"docs line not printed in order: {_o2_form(output[0])!r}"]


def test_a_docs_block_that_drops_a_warning_the_cli_prints_fails_o2() -> None:
    """Negative control for the marketplace-id mask: a page that leaves out the Claude
    trust warning still fails O2, though the warning names the reader's own project."""
    path, n = "consumer/J05-marketplace-plugin.yaml", 3
    step = _step(path, n)
    output = step["docs"]["output"]
    trust = next(line for line in output if "does not trust" in line)
    dropped = {**step, "docs": {**step["docs"], "output": [x for x in output if x != trust]}}

    facts = _golden_facts(path, n, dropped)
    printed = {_o2_form(line) for c in facts.commands for line in c.stdout.splitlines()}

    problems = JourneyRun._o2(None, facts)

    assert _o2_form(trust) in printed, "the CLI prints the trust warning"
    assert problems == [f"extra diagnostic not in the docs block: {_o2_form(trust).strip()!r}"]


def _documented_catalog_count() -> int:
    """The plugin count the coming-from page shows for J05 step 1's marketplace add."""
    line = _step("consumer/J05-marketplace-plugin.yaml", 1)["docs"]["output"][0]
    page = (REPO / "docs/src/content/docs/getting-started/coming-from.md").read_text("utf-8")
    assert line in page.splitlines(), "the step's docs output is the page's line"
    return int(re.search(r"\((\d+) plugins\)", line).group(1))


def test_the_marketplace_twin_serves_the_real_catalog_and_the_page_its_count() -> None:
    """O2 masks numbers, so the count a reader sees is checked here: the twin J05 reads
    serves the recorded upstream catalog plus only the entries it declares as its own,
    and the page shows the upstream count, not the twin's."""
    served = [plugin["name"] for plugin in MARKETPLACE_CATALOG["plugins"]]

    assert catalog_drift(served, UPSTREAM_PLUGINS, TWIN_ONLY_PLUGINS) == []
    assert _documented_catalog_count() == len(UPSTREAM_PLUGINS) < len(served)


@pytest.mark.parametrize(
    ("served", "drift"),
    [
        (
            [*UPSTREAM_PLUGINS, *TWIN_ONLY_PLUGINS, "twin-extra"],
            ["the twin serves 'twin-extra'; upstream lacks it"],
        ),
        (
            [*UPSTREAM_PLUGINS[1:], *TWIN_ONLY_PLUGINS],
            [f"upstream has {UPSTREAM_PLUGINS[0]!r}; the twin lacks it"],
        ),
    ],
    ids=["undeclared-extra", "missing-upstream"],
)
def test_a_twin_catalog_unlike_the_recorded_upstream_fails(served: list, drift: list) -> None:
    """Negative control: a twin catalog with an undeclared entry, or without a real one,
    is reported, so the page count cannot silently follow the twin."""
    assert catalog_drift(served, UPSTREAM_PLUGINS, TWIN_ONLY_PLUGINS) == drift
