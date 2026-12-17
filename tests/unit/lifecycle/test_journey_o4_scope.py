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
