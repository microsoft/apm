"""The hook root rule guard cannot be bypassed by a non-ASCII spelling (#5488)."""

from __future__ import annotations

import ast

import pytest

from scripts.architecture_linter.checks.mutation_hook_root_rule import (
    _may_name_the_rule,
    _rule_reads,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-install-commit-order")]

# A fullwidth "r" (U+FF52): Python NFKC-normalizes it to attr "require_dir".
_FULLWIDTH = "def reaches(config, root):\n    return config.\uff52equire_dir and root.exists()\n"


def test_a_fullwidth_spelling_is_still_parsed_and_flagged() -> None:
    assert _may_name_the_rule(_FULLWIDTH)
    assert _rule_reads(ast.parse(_FULLWIDTH)) == [2]


def test_ascii_files_that_never_name_the_rule_are_skipped() -> None:
    assert not _may_name_the_rule("def reaches(root):\n    return root.exists()\n")
