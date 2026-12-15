"""Invocation memos are told apart only by name, so a memo needs a real one."""

from __future__ import annotations

import pytest

from apm_cli.core.invocation_memo import invocation_memo, invocation_scope

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-PERF-install-run-memos")]


@pytest.mark.parametrize("name", [None, "", 0, b"memo"])
@pytest.mark.parametrize("in_scope", [False, True])
def test_a_memo_without_a_non_empty_string_name_is_refused(name: object, in_scope: bool) -> None:
    """Refused inside and outside a command, so a bad name never shares a memo."""
    if in_scope:
        with invocation_scope(), pytest.raises(ValueError, match="non-empty string"):
            invocation_memo(name)  # type: ignore[arg-type]
    else:
        with pytest.raises(ValueError, match="non-empty string"):
            invocation_memo(name)  # type: ignore[arg-type]
