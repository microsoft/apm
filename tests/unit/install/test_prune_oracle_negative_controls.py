"""Negative controls for the #6327 mask of the generated-graph prune oracle.

PROMISE: P-OWN-orphan-package-selection -- the convergence oracle of
tests/integration/test_prune_generated_local_graphs.py masks a row install
draws under a promoted survivor whose recorded parent prune keeps (#5435
record v4) only while the row gets shallower and changes nothing but its
parent fields; any other change still fails (source: #6327 scope record).
"""

from __future__ import annotations

import pytest

from tests.integration.test_prune_generated_local_graphs import _drawn_under_promoted, _Exempt

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-orphan-package-selection")]


def _p7_locks(**p7_after) -> tuple[dict, dict]:
    """Seed 628739199's rows: apm.yml promotes p6, whose parent p1 prune keeps."""

    def row(name, depth=None, parent=None, **extra):
        return {
            "name": name,
            "repo_url": f"_local/{name}",
            "depth": depth,
            "resolved_by": parent and f"_local/{parent}",
            "declaring_parent": parent and (f"local:vendor/{parent}" if parent == "p3" else None),
            "local_path": f"../../vendor/{name}" if depth else f"./vendor/{name}",
            "anchored_local_path": f"vendor/{name}" if depth else None,
            "content_hash": f"sha256:{name}",
            **extra,
        }

    p3 = {**row("p3", 2, "p1"), "declaring_parent": "./vendor/p1"}
    p6 = {**row("p6", 2, "p1"), "declaring_parent": "./vendor/p1"}
    p7_under_p6 = {**row("p7", 2, "p6"), "declaring_parent": "./vendor/p6"}
    before = [row("p1"), p3, p6, row("p7", 3, "p3")]
    after = [row("p1"), p3, row("p6"), {**p7_under_p6, **p7_after}]
    return {"dependencies": before}, {"dependencies": after}


def _exempt(*, promoted=("p6",), p6_declares=("p7",)) -> _Exempt:
    return _Exempt(
        frozenset(),
        frozenset(),
        frozenset(),
        parent_kept=frozenset({"p6"}),
        promoted=frozenset(promoted),
        declares={
            "p1": frozenset({"p3", "p6"}),
            "p3": frozenset({"p7"}),
            "p6": frozenset(p6_declares),
        },
    )


@pytest.mark.parametrize(
    ("p7_after", "broken"),
    [
        pytest.param({}, None, id="shallower-masked"),
        pytest.param({"depth": 4}, "depth", id="deeper-fails"),
        pytest.param({"depth": 1}, "not one below", id="depth-not-below-parent-fails"),
        pytest.param(
            {"declaring_parent": "local:vendor/nonexistent"}, "named", id="wrong-declaring-parent"
        ),
        pytest.param({"repo_url": "_local/p7-link"}, "beyond", id="repo-url-fails"),
        pytest.param({"local_path": "../p7"}, "beyond", id="local-path-fails"),
        pytest.param({"anchored_local_path": "vendor/x"}, "beyond", id="anchored-path-fails"),
        pytest.param({"content_hash": "sha256:x"}, "beyond", id="hash-fails"),
    ],
)
def test_only_a_shallower_row_under_a_promoted_survivor_is_masked(
    p7_after: dict, broken: str | None
) -> None:
    """#6327 negative control: a drawn row that moves anything but its parent still fails."""
    before, after = _p7_locks(**p7_after)

    drawn, verdict = _drawn_under_promoted(before, after, _exempt())

    assert drawn == frozenset({"p7"})
    assert (verdict is None) == (broken is None), verdict
    assert broken is None or broken in verdict


def test_a_row_drawn_under_the_wrong_tied_parent_fails() -> None:
    """Root p0 also declares p7: at one depth with p6, p0 is the lowest key and wins."""
    before, after = _p7_locks()
    for lock in (before, after):
        lock["dependencies"].insert(
            0,
            {
                **lock["dependencies"][0],
                "name": "p0",
                "repo_url": "_local/p0",
                "local_path": "./vendor/p0",
            },
        )
    exempt = _exempt()
    exempt.declares["p0"] = frozenset({"p7"})

    _, verdict = _drawn_under_promoted(before, after, exempt)

    assert verdict is not None and "lowest-key parent is p0" in verdict


def test_a_row_drawn_under_a_survivor_that_does_not_declare_it_fails() -> None:
    before, after = _p7_locks()

    _, verdict = _drawn_under_promoted(before, after, _exempt(p6_declares=()))

    assert verdict is not None and "does not declare it" in verdict


@pytest.mark.parametrize(
    "case", ["alias-rekey", "direct-but-not-promoted-in-apm-yml"], ids=lambda case: case
)
def test_no_row_is_drawn_without_a_promotion(case: str) -> None:
    """A parent-kept survivor apm.yml did not promote draws nothing: p7 stays compared."""
    before, after = _p7_locks()
    exempt = _exempt()
    if case == "alias-rekey":
        after["dependencies"][2] = before["dependencies"][2]
    else:
        exempt = _exempt(promoted=())

    drawn, verdict = _drawn_under_promoted(before, after, exempt)

    assert (drawn, verdict) == (frozenset(), None)


@pytest.mark.parametrize("change", ["deployed", "added"])
def test_a_drawn_row_fails_when_install_changes_more_than_its_parent(change: str) -> None:
    before, after = _p7_locks()
    deployed = ({"p7": b"old"}, {"p7": b"new"}) if change == "deployed" else ({}, {})
    if change == "added":
        after["dependencies"].append({**after["dependencies"][0], "name": "p8"})

    _, verdict = _drawn_under_promoted(before, after, _exempt(), deployed=deployed)

    assert verdict is not None
    assert ("beyond" if change == "deployed" else "added or removed") in verdict
