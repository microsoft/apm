"""O4 scope (#6734 ruling A): only a stdout that is one JSON document skips the
duplicate-line law; human output, or a human line beside JSON, stays checked."""

from __future__ import annotations

import pytest

from tests.lifecycle.journeys import normalize as norm

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I9")]


_STATUS_JSON = '{\n  "layers": [\n    {\n      "source": "x"\n    }\n  ],\n  "source": "x"\n}\n'


@pytest.mark.parametrize(
    ("stdout", "exempt"),
    [
        (_STATUS_JSON, True),
        ("[i] Using policy file\n" + _STATUS_JSON, False),
        ("[+] Installed review\n[+] Installed review\n", False),
    ],
    ids=["one-json-document", "human-line-before-json", "human-duplicate"],
)
def test_o4_exempts_only_a_whole_json_stdout(stdout: str, exempt: bool) -> None:
    """O4 scope (#6734 ruling A): only a stdout that is exactly one JSON document skips
    the duplicate-line law; a human line before the JSON, or human output, is checked."""
    duplicates = norm.duplicate_lines(stdout.splitlines())

    assert norm.is_json_document(stdout) is exempt
    assert duplicates, "precondition: the stream repeats a line"


def _golden(stdout: str, stderr: str) -> str:
    return f"$ apm policy status --json\n[exit 0]\n--- stdout\n{stdout}--- stderr\n{stderr}"


def test_golden_problems_checks_json_printed_on_stderr() -> None:
    """O4 scope (#6734 ruling A): the exemption is a whole-JSON STDOUT; JSON on stderr
    is a diagnostic stream and its repeated lines are still reported."""
    problems = norm.golden_problems(_golden("", _STATUS_JSON))

    assert any("duplicate line" in p for p in problems), problems


def test_golden_problems_exempts_json_stdout_beside_a_stderr_warning() -> None:
    """O4 scope (#6734 ruling A): a whole-JSON stdout stays exempt when stderr carries a
    warning, and stderr is still checked on its own."""
    once = norm.golden_problems(_golden(_STATUS_JSON, "[!] policy cache is stale\n"))
    twice = norm.golden_problems(
        _golden(_STATUS_JSON, "[!] policy cache is stale\n[!] policy cache is stale\n")
    )

    assert once == [], once
    assert twice == ["duplicate line '[!] policy cache is stale'"], twice
