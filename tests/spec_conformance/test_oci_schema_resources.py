"""The OCI source schema resources of amendment 1.1-02 (Appendix A, #6989).

``lockfile-oci-v1`` types the ``source: oci`` entry over the lockfile-v0.1.68
contract and ``policy-oci-v1`` types the top-level ``oci`` policy block over
policy-1.0.0-rc.2. Both are new resources: the published ones keep their bytes.
"""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator
from referencing import Registry, Resource

from apm_cli.policy.parser import PolicyValidationError, load_policy_text
from tests.spec_conformance._helpers import fixture_path, load_schema, load_yaml_fixture
from tests.spec_conformance._manifest import REPO_ROOT

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-SPEC-oci-schema-resources")]

_BASES = (
    "lockfile-v0.1.46.schema.json",
    "lockfile-v0.1.68.schema.json",
    "policy-1.0.0-rc.2.schema.json",
)
DIGEST = "sha256:00a7cce11baaea7b0153285d570aac4462117cda21b35a073b1a6901ab6f6a81"


def _validator(name: str) -> Draft202012Validator:
    schemas = [load_schema(n) for n in (*_BASES, name)]
    registry = Registry().with_resources(
        (schema["$id"], Resource.from_contents(schema)) for schema in schemas
    )
    Draft202012Validator.check_schema(schemas[-1])
    return Draft202012Validator(schemas[-1], registry=registry)


def _errors(name: str, doc: object) -> list[str]:
    return [error.message for error in _validator(name).iter_errors(doc)]


def _minimal() -> dict:
    return load_yaml_fixture("lockfile", "oci-v5-minimal.yml")


def test_the_minimal_v5_oci_entry_is_accepted() -> None:
    assert _errors("lockfile-oci-v1.schema.json", _minimal()) == []


def test_an_oci_entry_without_resolved_hash_is_rejected() -> None:
    doc = load_yaml_fixture("lockfile", "oci-v5-missing-resolved-hash.yml")

    errors = _errors("lockfile-oci-v1.schema.json", doc)

    assert any("'resolved_hash' is a required property" in e for e in errors), errors
    assert _errors("lockfile-oci-v1.schema.json", _minimal()) == []


def _lockfile_seeds() -> list[Path]:
    seeds = sorted(fixture_path("lockfile").glob("*.yml"))
    seeds += sorted((REPO_ROOT / "tests" / "fixtures").rglob("apm.lock.yaml"))
    return [seed for seed in seeds if not seed.name.startswith("oci-")]


def test_every_lockfile_the_v0_1_68_schema_accepts_is_accepted() -> None:
    """Accept-more: the OCI resource never narrows the published lockfile contract."""
    accepted = []
    for seed in _lockfile_seeds():
        doc = yaml.safe_load(seed.read_text(encoding="utf-8"))
        if _errors("lockfile-v0.1.68.schema.json", doc):
            continue
        accepted.append(seed)
        errors = _errors("lockfile-oci-v1.schema.json", doc)
        assert errors == [], (seed, errors)
    assert len(accepted) >= 20, accepted


def _mutated(path: str, value: object) -> dict:
    doc = deepcopy(_minimal())
    entry = doc["dependencies"][0]
    if path == "lockfile_version":
        doc["lockfile_version"] = value
    elif value is None:
        entry.pop(path)
    else:
        entry[path] = value
    return doc


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("lockfile_version", "4"),
        ("content_hash", "sha256:" + "1" * 64),
        ("resolved_commit", "a" * 40),
        ("repo_url", "nvidia/Skills/openfold3-nim"),
        ("host", "NVCR.io"),
        ("host", "nvcr.io:443"),
        ("host", None),
        ("resolved_url", "oci://nvcr.io/nvidia/skills/openfold3-nim:0.1.0"),
        ("resolved_hash", "sha512:" + "0" * 128),
        ("evidence", None),
        ("evidence", {"class": "content-only"}),
        ("evidence", {"class": "content-only", "payload_digests": [DIGEST]}),
        ("evidence", {"class": "manifest-signature", "payload_digests": [DIGEST]}),
        ("evidence", {"class": "manifest-signature", "signed_content_digest": DIGEST}),
        ("evidence", {"class": "self-asserted"}),
        ("port", 443),
        ("resolved_url", f"oci://nvcr.io:443/nvidia/skills/openfold3-nim@{DIGEST}"),
        ("resolved_url", f"oci://nvcr.io:0443/nvidia/skills/openfold3-nim@{DIGEST}"),
        ("host", "[::1]"),
        ("resolved_url", f"oci://[::1]:5000/nvidia/skills/openfold3-nim@{DIGEST}"),
    ],
)
def test_an_oci_entry_outside_the_amendment_is_rejected(field: str, value: object) -> None:
    errors = _errors("lockfile-oci-v1.schema.json", _mutated(field, value))

    assert errors, (field, value)


def test_an_oci_entry_without_evidence_is_rejected() -> None:
    """Spec round 2 F44: evidence is required on every source: oci entry."""
    doc = load_yaml_fixture("lockfile", "oci-v5-missing-evidence.yml")

    errors = _errors("lockfile-oci-v1.schema.json", doc)

    assert "'evidence' is a required property" in errors, errors


def test_the_minimal_entry_names_its_signed_content_digest() -> None:
    """Spec round 2 F36: content-only evidence records the signed content digest."""
    evidence = _minimal()["dependencies"][0]["evidence"]

    assert (
        evidence["signed_content_digest"]
        == "sha256:01f6bc18bd29ff0fbd2f992710ea9d149f86d5da9c4be79bf05bd6b243132782"
    )
    assert _errors("lockfile-oci-v1.schema.json", _mutated("evidence", {**evidence})) == []
    evidence.pop("signed_content_digest")
    assert _errors("lockfile-oci-v1.schema.json", _mutated("evidence", evidence))


def test_one_repository_on_two_hosts_is_accepted() -> None:
    doc = load_yaml_fixture("lockfile", "oci-v5-one-repository-two-hosts.yml")

    assert _errors("lockfile-oci-v1.schema.json", doc) == []


def test_a_resolved_hash_mismatch_is_left_to_the_consumer() -> None:
    """req-oci-005: JSON Schema cannot compare two fields; APM's reader refuses it."""
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.deps.lockfile_fields import oci_row_inconsistency

    path = fixture_path("lockfile", "oci-v5-resolved-hash-mismatch.yml")
    minimal = fixture_path("lockfile", "oci-v5-minimal.yml")

    problem = oci_row_inconsistency(LockFile.from_yaml(path.read_text(encoding="utf-8")))

    assert _errors("lockfile-oci-v1.schema.json", yaml.safe_load(path.read_text())) == []
    assert problem is not None and "differs from the digest in its resolved_url" in problem
    assert oci_row_inconsistency(LockFile.from_yaml(minimal.read_text(encoding="utf-8"))) is None


def test_a_non_default_port_is_kept_in_the_identity() -> None:
    doc = _mutated("repo_url", "cosign/hello")
    doc["dependencies"][0].update(host="localhost", port=5000)
    doc["dependencies"][0]["resolved_url"] = f"oci://localhost:5000/cosign/hello@{DIGEST}"

    assert _errors("lockfile-oci-v1.schema.json", doc) == []


def test_the_oci_policy_fixture_validates_and_apm_reads_its_pin() -> None:
    """req-oci-013: a policy pinned to policy-oci-v1 is read, not refused as unpublished."""
    text = fixture_path("policy", "oci-trust.yml").read_text(encoding="utf-8")

    policy, warnings = load_policy_text(text)

    assert _errors("policy-oci-v1.schema.json", yaml.safe_load(text)) == []
    assert warnings == []
    assert [rule.path for rule in policy.oci.trust] == ["nvcr.io/nvidia/**"]
    assert policy.oci.status.on_unknown == "block"


@pytest.mark.parametrize(
    ("change", "apm_error"),
    [
        ({"evidence": "self-asserted"}, "evidence must be one of"),
        ({"keys": []}, "at least one pinned key or root"),
        ({"keys": ["md5:abc"]}, "fingerprints must be sha256"),
    ],
)
def test_a_trust_rule_the_schema_rejects_apm_also_refuses(change: dict, apm_error: str) -> None:
    doc = yaml.safe_load(fixture_path("policy", "oci-trust.yml").read_text(encoding="utf-8"))
    doc["oci"]["trust"][0].update(change)

    schema_errors = _errors("policy-oci-v1.schema.json", doc)

    assert schema_errors, change
    with pytest.raises(PolicyValidationError, match=apm_error):
        load_policy_text(yaml.safe_dump(doc, sort_keys=False))


def test_an_unknown_status_source_key_validates_and_apm_warns() -> None:
    """Spec round 2 F42: like every other oci object, an unknown nested key warns."""
    doc = yaml.safe_load(fixture_path("policy", "oci-trust.yml").read_text(encoding="utf-8"))
    doc.pop("schema_required")
    doc["oci"]["status"]["sources"][0]["note"] = "mirror of the NGC feed"

    _policy, warnings = load_policy_text(yaml.safe_dump(doc, sort_keys=False))

    assert _errors("policy-oci-v1.schema.json", doc) == []
    assert "Unknown policy key: 'oci.status.sources[0].note' (ignored)" in warnings


def test_a_status_source_without_a_digest_placeholder_is_rejected_by_both() -> None:
    doc = yaml.safe_load(fixture_path("policy", "oci-trust.yml").read_text(encoding="utf-8"))
    doc["oci"]["status"]["sources"][0]["url"] = "https://status.example.com/v1/all"

    assert _errors("policy-oci-v1.schema.json", doc)
    with pytest.raises(PolicyValidationError, match=r"url' containing \{digest\}"):
        load_policy_text(yaml.safe_dump(doc, sort_keys=False))
