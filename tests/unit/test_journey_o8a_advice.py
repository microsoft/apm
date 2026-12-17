"""O8a credits advice wherever a step prints it, not only on a failing step (#6510).

The journey runner's own O8a decisions on stub steps: a warning step that declares its
remedy, a step that runs an earlier step's printed advice (``hint``), and a step that
prints and runs its own advice (``advice_in_step``). The journeys that use them run in
tests/lifecycle/journeys/test_journeys.py.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.lifecycle.journeys.test_journeys import JourneyRun, _credited

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-remediation-advice")]


def test_o8a_credits_the_remedy_a_warning_step_prints() -> None:
    """#6510: a step that exits 0 but warns with 'apm ...' advice and declares the remedy
    earns O8a; a green step without a remedy earns none."""
    step = {
        "n": 3,
        "run": ["apm install"],
        "exit": 0,
        "remediate": [{"advice": "apm lifecycle trust"}],
        "rerun": ["apm install"],
    }

    assert _credited(step, "O8a")
    assert not _credited({**step, "remediate": None, "rerun": None}, "O8a")


_APPROVE = "Review each definition, then run 'apm approve <package>' to pin its executables."
# The same remedy in a reworded, recounted warning (#6746 review): still not cleared.
_RECOUNTED = "[!] 2 package(s) not approved: run 'apm approve <package>' for each."


@pytest.mark.parametrize(
    ("printed", "later", "expected"),
    [
        (True, "[+] Approved lifecycle/p-exec", []),
        (True, _APPROVE, ["the advice did not clear step 2's warning: " + repr(_APPROVE)]),
        (False, "[+] Approved lifecycle/p-exec", ["step 2 prints no line carrying the advice"]),
        (True, _RECOUNTED, ["the advice did not clear step 2's warning: " + repr(_RECOUNTED)]),
    ],
    ids=["cleared", "still-warns", "advice-not-printed", "recount"],
)
def test_o8a_on_a_hint_step_requires_the_printed_advice_to_clear_the_warning(
    tmp_path: Path, printed: bool, later: str, expected: list[str]
) -> None:
    """#6510: a step that runs the advice an earlier warning step printed earns O8a only
    when the advice was printed and the printing step's warning is gone from its output."""
    source = f"[!] 1 package(s) not approved.\n{_APPROVE}\n" if printed else "[+] Done.\n"
    stub = SimpleNamespace(
        world=SimpleNamespace(project=tmp_path),
        _hint=lambda hint: (hint["advice"], ""),
        _printed=lambda n: source,
    )
    stub._o8a_hint = lambda facts: JourneyRun._o8a_hint(stub, facts)
    hint = {"from": 2, "advice": "apm approve <package>", "values": {"<package>": "p"}}
    facts = SimpleNamespace(step={"n": 3, "hint": hint}, text=later, record=lambda *_a: None)

    assert JourneyRun._o8a(stub, facts) == expected


_PREVIEWED = "[i] Run 'apm audit --strip' to apply the previewed removals."


@pytest.mark.parametrize(("cleaned", "expected"), [(True, 0), (False, 1)])
def test_o8a_in_step_requires_a_read_only_rerun_without_the_advice(
    cleaned: bool, expected: int
) -> None:
    """#6510: a dry-run's advice run by a later command of the same step earns O8a only when
    a read-only rerun after the step no longer prints it (an incomplete strip still does)."""

    def command(line: str, stdout: str) -> SimpleNamespace:
        result = SimpleNamespace(returncode=0, stdout=stdout, stderr="")
        return SimpleNamespace(line=line, result=result, stdout=stdout, stderr="")

    rerun = command(
        "apm audit --strip --dry-run", "[+] Nothing to strip." if cleaned else _PREVIEWED
    )
    stub = SimpleNamespace(_execute=lambda line, world=None: rerun)
    stub._o8a_in_step = lambda facts: JourneyRun._o8a_in_step(stub, facts)
    step = {
        "n": 5,
        "advice_in_step": {"advice": "apm audit --strip", "rerun": ["apm audit --strip --dry-run"]},
    }
    commands = [
        command("apm audit --strip --dry-run", f"[i] 1 file(s) would be modified\n{_PREVIEWED}"),
        command("apm audit --strip", "[+]   Cleaned: SKILL.md"),
    ]
    facts = SimpleNamespace(step=step, commands=commands, record=lambda *_a: None)

    problems = JourneyRun._o8a(stub, facts)

    assert len(problems) == expected, problems
    assert all("still warns" in problem for problem in problems), problems
