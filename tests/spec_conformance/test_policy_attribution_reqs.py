"""Policy attribution follows the OpenAPM merge semantics (req-pl-005, req-pl-006).

`apm audit --ci` JSON names which composed policy authored the rule behind a
violation (#6000). The answer must agree with how the chain merges:
three-state lists (req-pl-005) and the per-field merge table (req-pl-006).
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from apm_cli.policy.attribution import attribution_rows, compose_origins, single_origins
from apm_cli.policy.inheritance import resolve_policy_chain
from apm_cli.policy.parser import load_policy
from apm_cli.policy.policy_checks import (
    _check_dependency_allowlist,
    _check_dependency_denylist,
    _check_transitive_depth,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("req-pl-005", "req-pl-006")]


def _chain(*documents: str):
    policies = [load_policy(document)[0] for document in documents]
    return resolve_policy_chain(policies), compose_origins([single_origins(p) for p in policies])


def _basis(check, origins) -> list[tuple[str, list[int]]]:
    return [(row["basis"], row["sources"]) for row in attribution_rows(check, origins)]


def _deps(*refs: str) -> list:
    from apm_cli.models.apm_package import DependencyReference

    return [DependencyReference.parse(ref) for ref in refs]


@pytest.mark.req("req-pl-005")
@pytest.mark.parametrize(
    ("child_allow", "expected"),
    [
        pytest.param("null", [("direct", [0])], id="null-is-no-opinion"),
        pytest.param("[]", [("direct", [0, 1])], id="empty-list-allows-nothing"),
    ],
)
def test_omitted_or_null_list_has_no_author_and_empty_list_does(child_allow, expected) -> None:
    merged, origins = _chain(
        "name: org\ndependencies:\n  allow: [acme/*]\n",
        f"name: team\ndependencies:\n  allow: {child_allow}\n",
    )

    check = _check_dependency_allowlist(_deps("other/pkg"), merged.dependencies)

    assert check.passed is False
    assert _basis(check, origins) == expected


@pytest.mark.req("req-pl-006")
def test_union_deny_names_every_author_of_the_matched_entry() -> None:
    merged, origins = _chain(
        "name: org\ndependencies:\n  deny: [evil/*]\n",
        "name: team\ndependencies:\n  deny: [evil/*, other/*]\n",
    )

    check = _check_dependency_denylist(_deps("evil/pkg", "other/pkg"), merged.dependencies)

    assert _basis(check, origins) == [("direct", [0, 1]), ("direct", [1])]


@pytest.mark.req("req-pl-006")
def test_intersected_allow_is_joint_when_no_list_alone_rejects() -> None:
    merged, origins = _chain(
        "name: org\ndependencies:\n  allow: [acme/*]\n",
        "name: team\ndependencies:\n  allow: [acme/pkg]\n",
    )

    check = _check_dependency_allowlist(_deps("acme/pkg"), merged.dependencies)

    assert check.passed is False
    assert _basis(check, origins) == [("joint", [0, 1])]


@pytest.mark.req("req-pl-006")
@pytest.mark.parametrize(
    ("parent_allow", "child_allow", "expected"),
    [
        pytest.param(
            "owner/repo",
            f"owner/repo#{'a' * 40}",
            (f"owner/repo#{'a' * 40}",),
            id="child-pin-narrows",
        ),
        pytest.param(
            f"owner/repo#{'a' * 40}",
            "owner/repo",
            (f"owner/repo#{'a' * 40}",),
            id="parent-pin-holds",
        ),
        pytest.param(
            f"owner/repo#{'a' * 40}",
            f"owner/repo#{'b' * 40}",
            (),
            id="different-pins-block",
        ),
    ],
)
def test_dependency_allow_commit_pins_intersect_across_policy_layers(
    parent_allow: str, child_allow: str, expected: tuple[str, ...]
) -> None:
    merged, _origins = _chain(
        f"name: org\ndependencies:\n  allow: [{parent_allow}]\n",
        f"name: team\ndependencies:\n  allow: [{child_allow}]\n",
    )

    assert merged.dependencies.allow == expected


@pytest.mark.req("req-pl-006")
def test_minimum_limit_names_the_stricter_author() -> None:
    merged, origins = _chain(
        "name: org\ndependencies:\n  max_depth: 4\n",
        "name: team\ndependencies:\n  max_depth: 2\n",
    )
    lock = SimpleNamespace(dependencies={"acme/deep": SimpleNamespace(depth=3)})

    check = _check_transitive_depth(lock, merged.dependencies)

    assert _basis(check, origins) == [("direct", [1])]
