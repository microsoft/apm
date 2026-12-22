"""The shared OpenAPM schema ``$id`` grammar (#6625)."""

from __future__ import annotations

import pytest

from apm_cli.models.openapm_schema_id import SCHEMA_BASE, parse_schema_id

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-SPEC-newer-minor-manifest")]


@pytest.mark.parametrize(
    ("uri", "kind", "text", "v_prefix"),
    [
        (f"{SCHEMA_BASE}manifest-1.0.0-rc.1.schema.json", "manifest", "1.0.0-rc.1", False),
        (f"{SCHEMA_BASE}manifest-1.2.3.schema.json", "manifest", "1.2.3", False),
        (f"{SCHEMA_BASE}policy-v0.1.schema.json", "policy", "0.1", True),
        (f"{SCHEMA_BASE}policy-0.9.0.schema.json", "policy", "0.9.0", False),
    ],
)
def test_a_published_id_names_its_version(uri: str, kind: str, text: str, v_prefix: bool) -> None:
    version = parse_schema_id(uri, kind)

    assert version is not None
    assert (version.text, version.v_prefix) == (text, v_prefix)


@pytest.mark.parametrize(
    "uri",
    [
        f"{SCHEMA_BASE}policy-v0.1.schema.json",
        f"{SCHEMA_BASE}manifest-01.0.0.schema.json",
        f"{SCHEMA_BASE}manifest-1.0.0-rc.0.schema.json",
        f"{SCHEMA_BASE}manifest-source-replacements-v1.schema.json",
        "https://example.invalid/specs/schemas/manifest-1.0.0.schema.json",
        f"{SCHEMA_BASE}manifest-1.0.0.schema.json?x=1",
        None,
    ],
)
def test_anything_else_is_not_a_manifest_id(uri: object) -> None:
    assert parse_schema_id(uri, "manifest") is None


def test_a_release_candidate_sorts_before_its_release() -> None:
    order = ["1.0.0-rc.1", "1.0.0-rc.2", "1.0.0", "1.0.1", "1.1.0", "2.0.0-rc.1"]
    versions = [
        parse_schema_id(f"{SCHEMA_BASE}manifest-{v}.schema.json", "manifest") for v in order
    ]

    assert [v.text for v in sorted(versions, key=lambda v: v.sort_key())] == order


@pytest.mark.parametrize(
    ("named", "known", "newer"),
    [
        ("1.0", "1.0.0-rc.2", True),
        ("1.0-rc.3", "1.0.0-rc.2", True),
        ("1.0.0", "1.0.0-rc.2", True),
        ("1.0.0-rc.2", "1.0.0-rc.2", False),
        ("1.0.0-rc.1", "1.0.0-rc.2", False),
        ("1.0-rc.2", "1.0.0-rc.2", False),
    ],
)
def test_is_newer_counts_a_missing_patch_as_zero(named: str, known: str, newer: bool) -> None:
    """The one ordering negotiators use (#6742): no minor-precision fallback for major 1."""
    from apm_cli.models.openapm_schema_id import is_newer, parse_version

    left, right = parse_version(named), parse_version(known)
    assert left is not None and right is not None
    assert is_newer(left, right) is newer


@pytest.mark.parametrize("kind", ["manifest", "policy"])
def test_an_overlong_numeric_component_is_not_an_id(kind: str) -> None:
    assert parse_schema_id(f"{SCHEMA_BASE}{kind}-1.0.{'9' * 5000}.schema.json", kind) is None
    assert parse_schema_id(f"{SCHEMA_BASE}{kind}-1.0.999999999.schema.json", kind) is not None


def test_an_unknown_major_manifest_refusal_cautions_before_its_contract_list() -> None:
    """0.1.100 req-sid-003: the upgrade comes first, and a listed pin carries the caution."""
    from apm_cli.models.manifest_contract import (
        UnsupportedManifestContractError,
        choose_manifest_contract,
    )

    with pytest.raises(UnsupportedManifestContractError) as caught:
        choose_manifest_contract({"$schema": f"{SCHEMA_BASE}manifest-2.0.0.schema.json"})
    message = str(caught.value)
    listed = message.index("Use a supported explicit contract:")

    assert -1 < message.find("Upgrade APM") < listed, message
    assert -1 < message.find("safe only if the manifest uses nothing beyond what") < listed, message
