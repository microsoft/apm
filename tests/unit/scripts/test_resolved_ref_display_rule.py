"""The resolved-ref display guard cannot be bypassed by a non-ASCII spelling (#5950)."""

from __future__ import annotations

import ast

import pytest

from scripts.architecture_linter.checks.transport_credential_value_rendering import (
    _may_read_resolved_ref,
    _raw_ref_reads,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-credential-value-rendering")]

# A fullwidth "r" (U+FF52): Python NFKC-normalizes it to attr "resolved_ref".
_FULLWIDTH = "def show(dep):\n    print(dep.\uff52esolved_ref)\n"


def test_a_fullwidth_spelling_is_still_parsed_and_flagged() -> None:
    assert _may_read_resolved_ref(_FULLWIDTH)
    assert _raw_ref_reads(ast.parse(_FULLWIDTH)) == [("show", 2)]


def test_ascii_files_that_never_name_the_field_are_skipped() -> None:
    assert not _may_read_resolved_ref("def show(dep):\n    print(dep.version)\n")
    assert _may_read_resolved_ref("x = display_ref(dep.resolved_ref)\n")
