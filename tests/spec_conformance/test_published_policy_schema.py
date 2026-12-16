"""The published policy schema revision 0.1.92 documents the contract pin (#6626).

Its ``$id`` is enforced exactly as the same file without ``$schema``.
"""

from __future__ import annotations

import json
import textwrap

import jsonschema
import pytest

from apm_cli.policy.parser import load_policy
from tests.spec_conformance._manifest import PUBLIC_SPEC_DIR

pytestmark = [pytest.mark.component, pytest.mark.promise("P-DOC-policy-schema-pin")]

_SCHEMA_PATH = PUBLIC_SPEC_DIR / "schemas" / "policy-v0.1.92.schema.json"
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


def test_the_schema_names_and_describes_the_contract_pin() -> None:
    schema = json.loads(_SCHEMA_PATH.read_text(encoding="utf-8"))
    validator = jsonschema.Draft202012Validator(schema)

    assert {"$schema", "schema_required"} <= set(schema["properties"])
    assert all(schema["properties"][key]["description"] for key in ("$schema", "schema_required"))
    assert validator.is_valid({"$schema": schema["$id"], "schema_required": True, "name": "p"})
    assert not validator.is_valid({"schema_required": True, "name": "p"})
    assert not validator.is_valid({"$schema": schema["$id"], "schema_required": "yes"})
    assert not validator.is_valid({"$schema": "", "name": "p"})


def test_a_policy_naming_this_schema_is_enforced_as_without_it() -> None:
    schema_id = json.loads(_SCHEMA_PATH.read_text(encoding="utf-8"))["$id"]
    unpinned, unpinned_warnings = load_policy(_BODY)
    pinned, pinned_warnings = load_policy(f"$schema: {json.dumps(schema_id)}\n{_BODY}")

    assert pinned == unpinned
    assert pinned_warnings == unpinned_warnings
