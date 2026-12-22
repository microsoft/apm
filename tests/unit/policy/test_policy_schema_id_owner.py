"""The policy ``$schema`` reader uses the shared OpenAPM schema-id grammar (#6299).

``policy/parser.py`` decides what a policy contract means; the grammar of a
published ``$id`` (``[v]MAJOR.MINOR[.PATCH][-rc.N]``) belongs to
``models/openapm_schema_id.py``, the owner the manifest reader uses. These
cells pin that the policy reader keeps reading policy 0.1 (every 0.1.x revision,
such as policy-v0.1.92) and policy major 1 at its published ids (policy-1.0.0-rc.2),
refuses an unpublished major-1 id at or below that, refuses a major it has no
published policy schema for, and refuses an unknown or newer-required id.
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


@pytest.mark.parametrize(
    ("schema", "newer"),
    [
        (f"{_SCHEMAS}policy-v0.9.schema.json", "0.9"),
        (f"{_SCHEMAS}policy-0.2.0.schema.json", "0.2"),
    ],
)
def test_a_later_version_of_a_known_major_loads_with_one_notice(schema: str, newer: str) -> None:
    policy, warnings = _load(schema)
    assert policy == _plain()[0]
    assert len(warnings) == 1 and newer in warnings[0], warnings


@pytest.mark.parametrize(
    "schema",
    [f"{_SCHEMAS}policy-v0.9.schema.json", f"{_SCHEMAS}policy-0.2.0.schema.json"],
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
    assert f"major {major}" in message and "supports policy major 0 or major 1." in message, message


@pytest.mark.req("req-sid-002")
@pytest.mark.parametrize(
    "schema",
    [
        f"{_SCHEMAS}policy-1.0.0-rc.1.schema.json",
        f"{_SCHEMAS}policy-1.0.schema.json",
        f"{_SCHEMAS}policy-1.0-rc.3.schema.json",
        f"{_SCHEMAS}policy-v1.0.0-rc.2.schema.json",
        f"{_SCHEMAS}policy-v1.1.0.schema.json",
    ],
    ids=["below-reader", "no-patch", "no-patch-rc", "v-prefix-published", "v-prefix-later"],
)
def test_a_major_1_id_outside_the_published_form_refuses_as_not_published(schema: str) -> None:
    """Below the reader, without PATCH, or v-prefixed: never a published major-1 id."""
    with pytest.raises(UnsupportedPolicySchemaError) as caught:
        _load(schema)
    assert "is not a published OpenAPM policy schema" in str(caught.value)


_NEWER_MAJOR_1 = [
    (f"{_SCHEMAS}policy-1.0.0-rc.3.schema.json", "1.0.0-rc.3"),
    (f"{_SCHEMAS}policy-1.0.0.schema.json", "1.0.0"),
    (f"{_SCHEMAS}policy-1.1.0.schema.json", "1.1.0"),
]


@pytest.mark.parametrize(("schema", "newer"), _NEWER_MAJOR_1)
def test_a_major_1_id_newer_than_the_reader_loads_with_one_notice(schema: str, newer: str) -> None:
    policy, warnings = _load(schema)
    assert policy == _plain()[0]
    assert len(warnings) == 1 and f"schema {newer}," in warnings[0], warnings
    assert "(1.0.0-rc.2)" in warnings[0], warnings


@pytest.mark.parametrize(("schema", "newer"), _NEWER_MAJOR_1)
def test_a_required_major_1_id_newer_than_the_reader_refuses(schema: str, newer: str) -> None:
    with pytest.raises(UnsupportedPolicySchemaError) as caught:
        _load(schema, schema_required=True)
    assert f"requires OpenAPM policy schema {newer};" in str(caught.value)


@pytest.mark.req("req-sid-001")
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


def _notice(version: str) -> str:
    return (
        f"policy uses schema {version}, newer than this APM supports (x); "
        "unknown fields are ignored. Upgrade APM."
    )


def test_a_full_version_notice_is_recognised_and_ordered() -> None:
    """Notices carrying MAJOR.MINOR.PATCH[-rc.N] are found and the newest wins."""
    from apm_cli.policy.parser import normalize_schema_notices, schema_notice

    other = "Unknown policy key: 'mcp.transpot' (ignored)"
    warnings = [_notice("1.0.0-rc.3"), other, _notice("1.0.0"), _notice("0.3")]
    assert schema_notice(warnings) == _notice("1.0.0")
    assert normalize_schema_notices(warnings) == [_notice("1.0.0"), other]


def test_a_minor_only_notice_keeps_its_order() -> None:
    """Control: 0.x notices order by minor, as before."""
    from apm_cli.policy.parser import schema_notice

    assert schema_notice([_notice("0.2"), _notice("0.9")]) == _notice("0.9")


_RC2 = f"{_SCHEMAS}policy-1.0.0-rc.2.schema.json"


def test_the_published_rc2_policy_id_is_enforced_as_without_it() -> None:
    """rc.2 verdict identity (#6626): naming policy-1.0.0-rc.2 changes no verdict."""
    unpinned, unpinned_warnings = load_policy(json.dumps(_BODY))
    pinned, pinned_warnings = _load(_RC2)

    assert pinned == unpinned
    assert pinned_warnings == unpinned_warnings


@pytest.mark.req("req-sid-003")
def test_a_not_published_refusal_names_the_published_pins() -> None:
    """0.1.100: the remedy names the published ids this APM reads, not an upgrade."""
    from urllib.parse import urlparse

    with pytest.raises(UnsupportedPolicySchemaError) as caught:
        _load(f"{_SCHEMAS}policy-1.0.0-rc.1.schema.json")
    message = str(caught.value)
    caution = "A pin of another major is safe only if the policy uses nothing beyond that version:"
    remedy, other_major = message.split(caution, 1)

    def pins(text: str) -> list[tuple[str | None, str]]:
        parsed = [urlparse(word.strip("',.:")) for word in text.split()]
        return [(url.hostname, url.path) for url in parsed if url.scheme == "https"]

    assert "Upgrade APM" not in message
    assert pins(remedy)[1:] == [
        ("microsoft.github.io", "/apm/specs/schemas/policy-1.0.0-rc.2.schema.json")
    ], message
    assert "if the policy uses nothing beyond that version" in remedy, message
    assert pins(other_major) == [
        ("microsoft.github.io", "/apm/specs/schemas/policy-v0.1.schema.json")
    ], message


@pytest.mark.req("req-sid-003")
def test_a_major_1_newer_notice_names_the_major_1_pin() -> None:
    """0.1.100: the notice names the newest published pin of the named major."""
    _, warnings = _load(f"{_SCHEMAS}policy-1.1.0.schema.json")

    assert warnings == [
        "policy uses schema 1.1.0, newer than this APM supports (1.0.0-rc.2); "
        "unknown fields are ignored. Schema 1.1.0 is not known to be published, so a "
        "later APM may refuse it. Upgrade APM to a release that reads OpenAPM policy "
        "schema 1.1.0, or set $schema to "
        "https://microsoft.github.io/apm/specs/schemas/policy-1.0.0-rc.2.schema.json, "
        "a published policy schema this APM reads."
    ]


@pytest.mark.parametrize(
    "schema", [f"{_SCHEMAS}policy-v0.9.schema.json", f"{_SCHEMAS}policy-1.1.0.schema.json"]
)
def test_the_notice_pin_is_a_runnable_schema(schema: str) -> None:
    """0.1.100: the pin a notice names loads when pasted back into $schema."""
    from urllib.parse import urlparse

    _, warnings = _load(schema)
    pins = [w for w in warnings[0].rstrip(".,").split() if urlparse(w).scheme == "https"]
    assert len(pins) == 1, warnings
    policy, pinned_warnings = _load(pins[0].rstrip(","))

    assert policy == _plain()[0]
    assert pinned_warnings == []


def test_an_unknown_major_refusal_names_the_upgrade_before_any_pin() -> None:
    """0.1.100: for a major this APM does not read, re-pinning is not the first remedy."""
    with pytest.raises(UnsupportedPolicySchemaError) as caught:
        _load(f"{_SCHEMAS}policy-2.0.0.schema.json")
    message = str(caught.value)
    first_url = message.index("https://", message.index("this APM supports"))

    assert -1 < message.find("Upgrade APM") < first_url, message
    assert "only if the policy uses nothing beyond it" in message
