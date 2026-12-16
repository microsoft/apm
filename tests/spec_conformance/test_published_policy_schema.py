"""The published policy schemas document the contract pin (#6626).

Revision 0.1.92 and the release-candidate resource 1.0.0-rc.2 share its
constraints, and naming either ``$id`` is enforced exactly as the same file
without ``$schema``.
"""

from __future__ import annotations

import json
import textwrap
from pathlib import Path
from urllib.parse import urlparse

import jsonschema
import pytest

from apm_cli.policy.parser import load_policy
from tests.spec_conformance._manifest import PUBLIC_SPEC_DIR

pytestmark = [pytest.mark.component, pytest.mark.promise("P-DOC-policy-schema-pin")]

_SCHEMAS = PUBLIC_SPEC_DIR / "schemas"
_REVISION = _SCHEMAS / "policy-v0.1.92.schema.json"
_RC2 = _SCHEMAS / "policy-1.0.0-rc.2.schema.json"
_LEDGER = Path(__file__).with_name("published_schema_digests.json")
_PUBLISHED = pytest.mark.parametrize("path", [_REVISION, _RC2], ids=["v0.1.92", "1.0.0-rc.2"])
_BODY = textwrap.dedent(
    """\
    name: pinned
    enforcement: block
    dependencies:
      deny: [evil/*]
    mcp:
      deny: [bad-mcp]
    """
)


@_PUBLISHED
def test_the_schema_names_and_describes_the_contract_pin(path) -> None:
    schema = json.loads(path.read_text(encoding="utf-8"))
    validator = jsonschema.Draft202012Validator(schema)

    assert {"$schema", "schema_required"} <= set(schema["properties"])
    assert all(schema["properties"][key]["description"] for key in ("$schema", "schema_required"))
    assert validator.is_valid({"$schema": schema["$id"], "schema_required": True, "name": "p"})
    assert not validator.is_valid({"schema_required": True, "name": "p"})
    assert not validator.is_valid({"$schema": schema["$id"], "schema_required": "yes"})
    assert not validator.is_valid({"$schema": "", "name": "p"})


@_PUBLISHED
def test_a_policy_naming_this_schema_is_enforced_as_without_it(path) -> None:
    schema_id = json.loads(path.read_text(encoding="utf-8"))["$id"]
    unpinned, unpinned_warnings = load_policy(_BODY)
    pinned, pinned_warnings = load_policy(f"$schema: {json.dumps(schema_id)}\n{_BODY}")

    assert pinned == unpinned
    assert pinned_warnings == unpinned_warnings


def test_the_release_candidate_carries_the_revision_constraints() -> None:
    """Only the identity and the prose differ between rc.2 and 0.1.92."""
    revision = json.loads(_REVISION.read_text(encoding="utf-8"))
    rc2 = json.loads(_RC2.read_text(encoding="utf-8"))
    identity = ("$id", "title", "description")

    parsed = urlparse(rc2["$id"])
    assert (parsed.scheme, parsed.hostname) == ("https", "microsoft.github.io")
    assert parsed.path == "/apm/specs/schemas/policy-1.0.0-rc.2.schema.json"
    assert not (parsed.query or parsed.fragment)
    assert {k: v for k, v in rc2.items() if k not in identity} == {
        k: v for k, v in revision.items() if k not in identity
    }


def test_the_reader_knows_exactly_the_ledgered_major_1_policy_ids() -> None:
    """The digest ledger is the one source of the published major-1 policy ids."""
    from apm_cli.models.openapm_schema_id import SCHEMA_BASE, parse_schema_id, parse_version
    from apm_cli.policy import parser

    ledger = json.loads(_LEDGER.read_text(encoding="utf-8"))["schemas"]
    versions = [parse_schema_id(SCHEMA_BASE + name, "policy") for name in ledger]
    major_1 = {v.text for v in versions if v is not None and v.major >= 1}

    assert major_1 == parser._PUBLISHED_FROM_MAJOR_1
    newest = max(major_1, key=lambda text: parse_version(text).sort_key())
    assert parser._NEWEST_KNOWN[1] == newest
