"""The designed-partial-progress predicate: a planted violation of each condition is red."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from tests.lifecycle.partial_progress import (
    RemedyRun,
    designed_partial_progress,
    named_remedy,
    run_remedy,
)

pytestmark = [
    pytest.mark.unit,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-INV-I7", "P-LAW-transaction.failed_command_preserves_state"),
]

_BEFORE = {"apm.yml": "a", "apm.lock.yaml": "l", ".agents/skills/lint/SKILL.md": "s", "x.md": "u"}
_AFTER = {"apm.yml": "a", "apm.lock.yaml": "l", "x.md": "u"}  # the owned skill is gone
_OWN = (".agents/skills/lint", "apm.yml", "apm.lock.yaml")
_OUTPUT = (
    "[x] Failed to update apm.lock.yaml\n"
    "Filesystem cleanup may be partial. Run 'apm prune' to finish, then run 'apm audit'.\n"
)
_CONVERGED = RemedyRun(("prune",), 0, 0, ())


def _check(**overrides) -> list[str]:
    fields = {
        "own_writes": _OWN,
        "edited": (),
        "failure_output": _OUTPUT,
        "remedy": _CONVERGED,
    }
    fields.update(overrides)
    before = fields.pop("before", _BEFORE)
    after = fields.pop("after", _AFTER)
    return designed_partial_progress(before, after, **fields)


def test_owned_progress_with_a_named_converging_remedy_holds() -> None:
    assert _check() == []


def test_i_a_changed_byte_outside_the_own_writes_is_red() -> None:
    problems = _check(after={**_AFTER, "x.md": "rewritten"})
    assert problems == ["(i) changed x.md, not a write it owns"]


def test_i_a_changed_user_edited_file_is_red_even_when_owned() -> None:
    problems = _check(edited=(".agents/skills/lint/SKILL.md",))
    assert problems == ["(i) changed the user-edited .agents/skills/lint/SKILL.md"]


def test_ii_a_failure_output_naming_no_remedy_is_red() -> None:
    output = "[!] Failed to update lockfile -- it may be out of sync with uninstalled packages.\n"
    assert named_remedy(output) is None
    assert _check(failure_output=output) == [
        "(ii) the failure output names no remedy command (Run 'apm ...')"
    ]


def test_iii_a_remedy_that_was_not_run_is_red() -> None:
    assert _check(remedy=None) == ["(iii) the named remedy 'apm prune' was not run (ran None)"]
    assert _check(remedy=RemedyRun(("install",), 0, 0, ())) == [
        "(iii) the named remedy 'apm prune' was not run (ran install)"
    ]


def test_iii_a_remedy_that_fails_or_does_not_converge_is_red() -> None:
    assert _check(remedy=RemedyRun(("prune",), 1, 0, ())) == ["(iii) 'apm prune' exited 1, not 0"]
    assert _check(remedy=RemedyRun(("prune",), 0, 0, ("apm.lock.yaml",))) == [
        "(iii) a second 'apm prune' exited 0 and changed ['apm.lock.yaml']: "
        "the remedy did not converge"
    ]


_PRUNE_FAILURE = (
    "[x] Failed to update apm.lock.yaml: Could not generate apm.lock.yaml\n"
    "Package directories already removed: _local/lint.\n"
    "Filesystem cleanup may be partial. Run 'apm prune' to finish, then run 'apm audit'.\n"
)


@pytest.mark.parametrize(
    ("output", "argv"),
    [
        (_PRUNE_FAILURE, ("prune",)),  # named on a continuation line of the [x] block
        ("[!] run `apm install` to bring apm.lock.yaml back in sync\n", ("install",)),
        ('Error: Run "apm install --frozen" first\n', ("install", "--frozen")),
        ("[x] Run apm install\n", None),  # unquoted: not a named command
    ],
)
def test_the_remedy_is_the_first_quoted_apm_command_on_a_failure_line(output, argv) -> None:
    assert named_remedy(output) == argv


def test_an_info_hint_before_the_failure_never_stands_in_for_its_remedy() -> None:
    output = "[i] Run 'apm compile' to refresh AGENTS.md.\n" + _PRUNE_FAILURE
    assert named_remedy(output) == ("prune",)


@pytest.mark.parametrize(
    "output",
    [
        "[i] Run 'apm compile' to refresh AGENTS.md.\n[x] Install failed.\n",
        "[x] Install failed: Permission denied.\n  |-- Run 'apm compile' to see the tree\n",
        "[+] Installed 2 dependencies. Run 'apm audit' to check them.\n",
    ],
    ids=["info-hint-only", "tree-line-after-failure", "success-line"],
)
def test_a_remedy_named_outside_a_failure_report_credits_nothing(output) -> None:
    assert named_remedy(output) is None
    assert _check(failure_output=output) == [
        "(ii) the failure output names no remedy command (Run 'apm ...')"
    ]


def test_run_remedy_runs_the_remedy_twice_and_records_the_second_diff() -> None:
    calls, states = [], iter(({"a": "1"}, {"a": "2"}))
    rerun = run_remedy(
        ("prune",),
        run=lambda argv: calls.append(argv) or SimpleNamespace(returncode=0),
        snapshot=lambda: next(states),
    )
    assert calls == [("prune",), ("prune",)]
    assert rerun == RemedyRun(("prune",), 0, 0, ("a",))
    assert run_remedy(None, run=lambda argv: None, snapshot=dict) is None
