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
