"""Pure rules of the published-schema ledger (#6299), on in-memory ledgers."""

from __future__ import annotations

import pytest

from tests.spec_conformance.published_schemas import (
    ID_PREFIX,
    REMEDY,
    ledger_identity_violations,
    ledger_regressions,
    unaccepted_manifest_ids,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-SPEC-schema-bytes-immortal")]

BASE = {
    "manifest-v0.1.schema.json": {"$id": ID_PREFIX + "manifest-v0.1.schema.json", "sha256": "a"},
    "policy-v0.1.schema.json": {"$id": ID_PREFIX + "policy-v0.1.schema.json", "sha256": "b"},
}


def test_adding_an_entry_is_not_a_regression() -> None:
    grown = {**BASE, "manifest-9.9.0.schema.json": {"$id": "x", "sha256": "c"}}

    assert ledger_regressions(BASE, grown) == []


def test_an_edited_digest_is_a_regression() -> None:
    edited = {**BASE, "policy-v0.1.schema.json": {**BASE["policy-v0.1.schema.json"], "sha256": "0"}}

    assert ledger_regressions(BASE, edited) == [
        "policy-v0.1.schema.json: ledger entry edited in "
        "tests/spec_conformance/published_schema_digests.json (was "
        '{"$id": "https://microsoft.github.io/apm/specs/schemas/policy-v0.1.schema.json", '
        f'"sha256": "b"}}). {REMEDY}'
    ]


def test_a_removed_entry_is_a_regression() -> None:
    removed = {"manifest-v0.1.schema.json": BASE["manifest-v0.1.schema.json"]}

    assert ledger_regressions(BASE, removed) == [
        "policy-v0.1.schema.json: ledger entry removed from "
        f"tests/spec_conformance/published_schema_digests.json. {REMEDY}"
    ]


def test_a_ledger_id_must_name_its_own_file() -> None:
    wrong = {**BASE, "manifest-v0.1.schema.json": {"$id": ID_PREFIX + "other.json", "sha256": "a"}}

    assert ledger_identity_violations(BASE) == []
    assert ledger_identity_violations(wrong) == [
        f"manifest-v0.1.schema.json: ledger $id {ID_PREFIX + 'other.json'!r} must be "
        f"{ID_PREFIX + 'manifest-v0.1.schema.json'!r}."
    ]


def test_every_published_manifest_id_must_be_accepted_by_this_apm() -> None:
    accepted = {
        name: {"$id": ID_PREFIX + name}
        for name in (
            "manifest-v0.1.48.schema.json",
            "manifest-1.0.0-rc.1.schema.json",
            # A new later minor of a major this APM reads is accepted, not refused.
            "manifest-1.1.0.schema.json",
        )
    }
    refused = {"manifest-0.9.0.schema.json": {"$id": ID_PREFIX + "manifest-0.9.0.schema.json"}}
    other = {"lockfile-0.9.0.schema.json": {"$id": ID_PREFIX + "lockfile-0.9.0.schema.json"}}

    assert unaccepted_manifest_ids({**accepted, **other}) == []
    assert unaccepted_manifest_ids(refused) == [
        "manifest-0.9.0.schema.json: this APM refuses the published manifest $id "
        f"{ID_PREFIX + 'manifest-0.9.0.schema.json'!r}. Register it in "
        "src/apm_cli/models/manifest_contract.py in the release that publishes it."
    ]
