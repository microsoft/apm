"""The policy ``$schema`` reader uses the shared OpenAPM schema-id grammar (#6299).

``policy/parser.py`` decides what a policy contract means; the grammar of a
published ``$id`` (``[v]MAJOR.MINOR[.PATCH][-rc.N]``) belongs to
``models/openapm_schema_id.py``, the owner the manifest reader uses. These
cells pin that the policy reader reads major 1 and release-candidate ids,
keeps reading policy 0.1, and still refuses an unknown or newer-required one.
"""

from __future__ import annotations

import json

import pytest

from apm_cli.policy.parser import UnsupportedPolicySchemaError, load_policy, policy_schema_pin

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-DOC-policy-schema-pin")]

_SCHEMAS = "https://microsoft.github.io/apm/specs/schemas/"
_BODY = {"name": "p", "dependencies": {"deny": ["evil/*"]}}


def _load(schema: str, **extra):
    return load_policy(json.dumps({"$schema": schema, **extra, **_BODY}))


def _plain():
    return load_policy(json.dumps(_BODY))


@pytest.mark.parametrize(
    "schema",
    [
        f"{_SCHEMAS}policy-1.0.0-rc.2.schema.json",
        f"{_SCHEMAS}policy-v0.1.schema.json",
        f"{_SCHEMAS}policy-0.1.0.schema.json",
        f"{_SCHEMAS}policy-v0.1.92.schema.json",
    ],
)
def test_a_published_policy_id_this_apm_reads_loads_like_the_unpinned_policy(schema: str) -> None:
    policy, warnings = _load(schema)
    base, base_warnings = _plain()
    assert policy == base
    assert warnings == base_warnings
    assert policy_schema_pin(policy) == schema


def test_a_required_rc2_policy_loads() -> None:
    """The 1.0.0-rc.2 cut publishes policy-1.0.0-rc.2; a required pin of it is read."""
    policy, warnings = _load(f"{_SCHEMAS}policy-1.0.0-rc.2.schema.json", schema_required=True)
    assert policy == _plain()[0]
    assert warnings == []


@pytest.mark.parametrize(
    ("schema", "newer"),
    [
        (f"{_SCHEMAS}policy-1.0.0.schema.json", "1.0.0"),
        (f"{_SCHEMAS}policy-1.2.0.schema.json", "1.2.0"),
        (f"{_SCHEMAS}policy-v0.9.schema.json", "0.9"),
    ],
)
def test_a_later_version_of_a_known_major_loads_with_one_notice(schema: str, newer: str) -> None:
    policy, warnings = _load(schema)
    assert policy == _plain()[0]
    assert len(warnings) == 1 and newer in warnings[0], warnings


@pytest.mark.parametrize(
    "schema",
    [f"{_SCHEMAS}policy-1.0.0.schema.json", f"{_SCHEMAS}policy-v0.9.schema.json"],
)
def test_a_required_newer_version_refuses_naming_it(schema: str) -> None:
    with pytest.raises(UnsupportedPolicySchemaError) as caught:
        _load(schema, schema_required=True)
    assert "requires OpenAPM policy schema" in str(caught.value)


@pytest.mark.parametrize(
    ("schema", "major"),
    [
        (f"{_SCHEMAS}policy-2.0.0.schema.json", "2"),
        (f"{_SCHEMAS}policy-3.1.0-rc.1.schema.json", "3"),
    ],
)
def test_an_unknown_major_refuses_naming_the_supported_majors(schema: str, major: str) -> None:
    with pytest.raises(UnsupportedPolicySchemaError) as caught:
        _load(schema)
    message = str(caught.value)
    assert f"major {major}" in message and "major 0" in message and "major 1" in message, message


@pytest.mark.parametrize(
    "schema",
    [
        f"{_SCHEMAS}policy-v01.1.schema.json",
        f"{_SCHEMAS}policy-1.0.0-rc.0.schema.json",
        f"{_SCHEMAS}policy-1.0.0-beta.schema.json",
        f"{_SCHEMAS}manifest-1.0.0-rc.2.schema.json",
    ],
)
def test_an_id_outside_the_shared_grammar_refuses(schema: str) -> None:
    with pytest.raises(UnsupportedPolicySchemaError):
        _load(schema)


@pytest.mark.parametrize(
    "schema",
    [f"{_SCHEMAS}policy-1.0.0-rc.1.schema.json", f"{_SCHEMAS}policy-v1.0.schema.json"],
)
def test_an_unpublished_major_1_id_fails_closed_as_unknown(schema: str) -> None:
    """Record 7762636920: #6299 published no policy rc.1 (nor a v-prefixed 1.x)."""
    with pytest.raises(UnsupportedPolicySchemaError) as caught:
        _load(schema)
    assert "not a published OpenAPM policy schema" in str(caught.value), str(caught.value)


@pytest.mark.parametrize(
    ("schema", "newer"),
    [
        (f"{_SCHEMAS}policy-1.0.schema.json", "1.0"),
        (f"{_SCHEMAS}policy-1.0-rc.3.schema.json", "1.0-rc.3"),
    ],
)
def test_a_major_1_id_without_patch_above_rc2_is_newer(schema: str, newer: str) -> None:
    """L1: a missing patch counts as 0 for major 1, so 1.0 and 1.0-rc.3 sort after rc.2."""
    policy, warnings = _load(schema)
    assert policy == _plain()[0]
    assert len(warnings) == 1 and newer in warnings[0], warnings
    with pytest.raises(UnsupportedPolicySchemaError) as caught:
        _load(schema, schema_required=True)
    assert "requires OpenAPM policy schema" in str(caught.value)
