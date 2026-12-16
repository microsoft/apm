"""O10 twin fidelity on the PR tier: the recorded-manifest route (#6512, #6277 lane 4).

Each authored content twin (``tests/lifecycle/journeys/twins.py``) has the
primitive layout of its real upstream at the documented ref. The upstream
layout is recorded in ``tests/lifecycle/journeys/twin_layouts.json``; the
nightly ``live`` node ``test_twin_fidelity_o10`` asserts the recording still
equals a real clone, and the journey runner's O10 compares the twin repository
the world serves with the recording, so a seeded layout fault turns O10 red
without network. The pure diff cells are
``tests/unit/lifecycle/test_twin_layout_diff.py``.
"""

from __future__ import annotations

import ast
import json
import os
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from tests.lifecycle.journeys import twins
from tests.utils.local_git_repository import LocalGitRepositoryFactory

RATCHET_TEST_SCOPE = "repository"

pytestmark = [pytest.mark.component, pytest.mark.promise("P-LAW-journey.twin_fidelity")]

SAMPLE = twins.SAMPLE_PACKAGE.slug


def _recording() -> dict:
    return json.loads(twins.LAYOUTS_FILE.read_text(encoding="utf-8"))["twins"]


def test_every_authored_twin_matches_its_recorded_upstream_layout() -> None:
    recorded = json.loads(twins.LAYOUTS_FILE.read_text(encoding="utf-8"))["twins"]
    authored = {slug for slug, twin in twins.TWINS.items() if not twin.copy_from}
    assert set(recorded) == authored
    for slug in sorted(authored):
        twin = twins.TWINS[slug]
        assert recorded[slug]["ref"] == twin.ref
        assert recorded[slug]["scope"] == list(twin.scope)
        served = twins.primitive_layout(twin.files, twin.scope)
        assert twins.twin_layout_diff(served, recorded[slug]["layout"]) == []


def _serve(tmp_path: Path, twin: twins.Twin, files: dict[str, str]) -> tuple[Path, dict]:
    """A bare repository serving *files* at *twin*'s ref, as publish_twins serves a twin."""
    tree = tmp_path / "tree"
    for relative, text in files.items():
        path = tree / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="ascii", newline="\n")
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(tmp_path),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }
    factory = LocalGitRepositoryFactory(tmp_path / "repos", env=env)
    repository = factory.create("twin", source_tree=tree)
    commit = factory.commit(repository, message=twin.ref)
    if twin.ref != "main":
        factory.tag(repository, twin.ref, commit)
    return repository.origin, env


class _Facts:
    def __init__(self) -> None:
        self.evidence: dict = {}

    def record(self, law, evidence, result=None) -> None:
        self.evidence[law] = evidence


@pytest.mark.parametrize("fault", [None, "removed", "reshaped"])
def test_the_runner_o10_reads_the_served_twin_and_turns_red_on_a_fault(
    tmp_path: Path, fault: str | None
) -> None:
    """The journey runner's O10 compares the twin repository it serves with the recording."""
    from tests.lifecycle.journeys.test_journeys import JourneyRun

    twin = twins.SAMPLE_PACKAGE
    files = dict(twin.files)
    if fault == "removed":
        del files[".apm/agents/design-reviewer.agent.md"]
    if fault == "reshaped":
        files[".apm/prompts/design-review.prompt.md"] = "---\ndescription: x\n---\n\nx\n"
    origin, env = _serve(tmp_path, twin, files)
    served = sorted(p.name for p in (tmp_path / "tree" / ".apm" / "prompts").iterdir())
    run = SimpleNamespace(twin_origins={SAMPLE: origin}, world=SimpleNamespace(env=env))
    facts = _Facts()

    found = JourneyRun._o10(run, facts)

    evidence = facts.evidence["O10"]
    assert evidence.expected == {SAMPLE: _recording()[SAMPLE]["layout"]}
    assert served == ["accessibility-audit.prompt.md", "design-review.prompt.md"]
    if fault is None:
        assert found == [] and evidence.observed == evidence.expected
    else:
        assert len(found) == 1 and found[0].startswith(f"{SAMPLE}@v1.0.0: "), found
        assert evidence.observed != evidence.expected


def test_the_nightly_selects_every_live_node_of_the_journey_runner() -> None:
    """A ``live`` fidelity node runs only if lifecycle-journeys.yml's twin-fidelity-live
    job selects it by name; an unselected one would credit a check that never runs."""
    root = Path(__file__).parents[2]
    workflow = yaml.safe_load(
        (root / ".github/workflows/lifecycle-journeys.yml").read_text(encoding="utf-8")
    )
    run = next(
        str(step["run"])
        for step in workflow["jobs"]["twin-fidelity-live"]["steps"]
        if "-m live" in str(step.get("run", ""))
    )
    source = ast.parse(
        (root / "tests/lifecycle/journeys/test_journeys.py").read_text(encoding="utf-8")
    )
    live = sorted(
        node.name
        for node in source.body
        if isinstance(node, ast.FunctionDef)
        and any(ast.unparse(d) == "pytest.mark.live" for d in node.decorator_list)
    )

    selected = re.search(r'-k (?:"([^"]+)"|(\S+))', run)
    names = (selected.group(1) or selected.group(2)).split(" or ")
    assert live == sorted(names), (live, names)
