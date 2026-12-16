"""The trust-reader wrappers' no_policy closed world, keyed on (file, qualname,
argument) by an AST walk (#6724 QL ruling on L1's advisory)."""

from __future__ import annotations

import pytest

from scripts.architecture_linter.checks import install_trust_integrity as rule

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-OWN-trust-policy-outcome", "P-OWN-policy-outcome-routing"),
]

_PRUNE = "src/apm_cli/commands/prune.py"


def _flagged(path: str, source: str) -> list[tuple[str, str, str]]:
    return [
        call
        for call in rule._wrapper_skip_calls(source)
        if (path, call[0], call[2]) not in rule._SKIP_WRAPPER_ARGS
    ]


def test_a_new_literal_skip_in_an_allowlisted_file_is_flagged() -> None:
    source = (
        "def _prune_may_rewrite_hooks():\n"
        "    scope_bundle_hook_inputs(scope, package, no_policy=True, logger=None)\n"
        "def a_new_reader():\n"
        "    scope_bundle_hook_inputs(scope, package, no_policy=True, logger=None)\n"
    )

    assert _flagged(_PRUNE, source) == [("a_new_reader", "scope_bundle_hook_inputs", "True")]


def test_a_call_nested_three_deep_is_still_seen() -> None:
    source = (
        "def reader():\n"
        "    keep(wrap(pick(resolve_project_exec_allow_map(root, pkg, no_policy=mine))))\n"
    )

    assert _flagged(_PRUNE, source) == [("reader", "resolve_project_exec_allow_map", "mine")]


def test_a_dict_unpacked_keyword_is_flagged() -> None:
    source = "def reader():\n    scope_bundle_hook_inputs(scope, pkg, **{'no_policy': True})\n"

    assert _flagged(_PRUNE, source) == [
        ("reader", "scope_bundle_hook_inputs", "**{'no_policy': True}")
    ]
