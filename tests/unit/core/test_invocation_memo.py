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


@pytest.mark.parametrize("before", ["parent-checkout", "no-checkout"])
def test_a_nested_checkout_created_mid_run_is_found_after_the_forget(tmp_path, before) -> None:
    """#6852 paths.py:187 and #6858 FX8I3 (data): a lifecycle script that creates a
    .git mid-command is seen after forget_invocation_memos(). Neither a cached parent
    checkout nor a cached "no checkout" answer outlives the forget, so per-clone
    records route to the new checkout."""
    from apm_cli.core.git_checkout import find_git_checkout
    from apm_cli.core.invocation_memo import forget_invocation_memos, invocation_scope

    def checkout(root):
        for folder in (".git/objects", ".git/refs/heads"):
            (root / folder).mkdir(parents=True, exist_ok=True)
        (root / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")

    outer = tmp_path / "outer"
    nested = outer / "sub"
    nested.mkdir(parents=True)
    if before == "parent-checkout":
        checkout(outer)
    with invocation_scope():
        found = find_git_checkout(nested)
        if before == "parent-checkout":
            assert found.worktree == outer.resolve()
        else:
            assert found is None
        checkout(nested)  # what a lifecycle script did
        forget_invocation_memos()
        assert find_git_checkout(nested).worktree == nested.resolve()
