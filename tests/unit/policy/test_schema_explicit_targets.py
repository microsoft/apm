"""manifest.require_explicit_targets: schema, parse, inheritance and the audit check (#1882)."""

from __future__ import annotations

import pytest

from apm_cli.policy.explicit_targets_check import check_explicit_targets
from apm_cli.policy.inheritance import merge_policies
from apm_cli.policy.parser import PolicyValidationError, load_policy
from apm_cli.policy.schema import ApmPolicy, ManifestPolicy

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-OWN-manifest-target-declaration", "P-OWN-cached-policy-shape"),
]


def _required(value: bool) -> ApmPolicy:
    return ApmPolicy(manifest=ManifestPolicy(require_explicit_targets=value))


def test_the_requirement_is_off_by_default() -> None:
    assert ManifestPolicy().require_explicit_targets is False
    policy, warnings = load_policy("manifest:\n  required_fields: [name]\n")
    assert warnings == []
    assert policy.manifest.require_explicit_targets is False


@pytest.mark.parametrize("value", [True, False])
def test_the_requirement_parses_without_an_unknown_key_warning(value: bool) -> None:
    policy, warnings = load_policy(f"manifest:\n  require_explicit_targets: {str(value).lower()}\n")
    assert warnings == []
    assert policy.manifest.require_explicit_targets is value


@pytest.mark.parametrize("value", ['"true"', "1"])
def test_a_non_bool_requirement_is_refused(value: str) -> None:
    with pytest.raises(PolicyValidationError, match="require_explicit_targets"):
        load_policy(f"manifest:\n  require_explicit_targets: {value}\n")


@pytest.mark.parametrize(
    ("parent", "child", "merged"),
    [(True, False, True), (False, True, True), (False, False, False)],
    ids=["child-cannot-disable", "child-can-enable", "both-off"],
)
def test_inheritance_or_merges_the_requirement(parent: bool, child: bool, merged: bool) -> None:
    result = merge_policies(_required(parent), _required(child))
    assert result.manifest.require_explicit_targets is merged


# apm.yml fields -> whether they satisfy the requirement.
_DECLARATIONS = {
    "plural": ({"targets": ["copilot"]}, True),
    "plural-scalar": ({"targets": "claude"}, True),
    "singular": ({"target": "copilot"}, True),
    "singular-csv": ({"target": "copilot,claude"}, True),
    "singular-list": ({"target": ["copilot", "claude"]}, True),
    "absent": ({}, False),
    "empty-plural": ({"targets": []}, True),  # the explicit empty team (req-mf-030)
    "null-plural": ({"targets": None}, False),
    "empty-singular": ({"target": ""}, False),
    "null-singular": ({"target": None}, False),
    "empty-singular-list": ({"target": []}, False),
    "legacy-all": ({"targets": ["all"]}, False),
    "legacy-all-singular": ({"target": "all"}, False),
    "invalid": ({"targets": ["not-a-harness"]}, False),
    "conflicting": ({"targets": ["copilot"], "target": "claude"}, False),
}


@pytest.mark.parametrize("shape", sorted(_DECLARATIONS))
def test_only_a_valid_declaration_satisfies_the_requirement(shape: str) -> None:
    fields, satisfied = _DECLARATIONS[shape]
    check = check_explicit_targets({"name": "consumer", **fields}, _required(True).manifest)
    assert check.name == "explicit-targets"
    assert check.passed is satisfied, check
    if not satisfied:
        assert "apm.yml" in check.message, check.message
        assert len(check.details) == 1, check
        assert "add 'targets: [" in check.details[0] and "apm.yml" in check.details[0], check


def test_the_check_passes_any_manifest_when_not_required() -> None:
    check = check_explicit_targets({"name": "consumer"}, ManifestPolicy())
    assert check.name == "explicit-targets"
    assert check.passed


def test_a_missing_manifest_document_does_not_satisfy_the_requirement() -> None:
    check = check_explicit_targets(None, _required(True).manifest)
    assert not check.passed
