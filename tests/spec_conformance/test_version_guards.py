"""#6299 guards T2, T3, T4, T6 (pure part), T7 and T8: mutation cells plus the repository.

Each mutation cell breaks one property in a small in-memory world and asserts
the guard names it; the ``repository`` cells hold the real ledger, docs config
and editor's draft.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from apm_cli.core.deprecations import DEPRECATIONS
from apm_cli.utils.content_hash import same_package_digest
from tests.spec_conformance.release_ledger import REPO_ROOT, load_ledger
from tests.spec_conformance.version_guards import (
    amendment_class_violations,
    coverage_violations,
    requirement_id_violations,
    schema_compat_violations,
    statement_texts,
    url_violations,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-SPEC-release-file-set-immutable")]

PROSE = "docs/src/content/docs/specs/openapm-v1.0.0.md"
CONFIG = """
  redirects: {
    '/spec/v1.0.0': '/apm/specs/openapm-v100/',
  },
  { label: 'OpenAPM 1.0.0', slug: 'specs/openapm-v100' },
"""


def _cut(version: str, files: list[tuple[str, str]]) -> dict:
    return {"version": version, "cut": True, "files": [{"path": p, "role": r} for p, r in files]}


def test_a_cut_with_its_slug_and_alias_has_no_url_violation() -> None:
    assert url_violations(CONFIG, [_cut("1.0.0", [(PROSE, "prose")])]) == []


def test_a_moved_version_alias_is_named() -> None:
    moved = CONFIG.replace("'/apm/specs/openapm-v100/'", "'/apm/specs/openapm-v110/'")

    assert url_violations(moved, [_cut("1.0.0", [(PROSE, "prose")])]) == [
        "1.0.0: '/spec/v1.0.0' must redirect to '/apm/specs/openapm-v100/', "
        "found /apm/specs/openapm-v110/."
    ]


def test_a_cut_missing_from_the_sidebar_is_named() -> None:
    assert url_violations(
        CONFIG.replace("slug: 'specs/openapm-v100'", ""), [_cut("1.0.0", [(PROSE, "prose")])]
    ) == ["1.0.0: the docs sidebar does not link 'specs/openapm-v100'."]


def _schema_world(tmp_path: Path, later_required: list[str]) -> list[dict]:
    schemas = tmp_path / "docs/public/specs/schemas"
    schemas.mkdir(parents=True)
    for name, required in (("manifest-1.0.0", ["name"]), ("manifest-1.1.0", later_required)):
        document = {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "$id": f"https://example.invalid/{name}.schema.json",
            "type": "object",
            "required": required,
        }
        (schemas / f"{name}.schema.json").write_text(json.dumps(document), encoding="utf-8")
    fixtures = tmp_path / "fx/manifest"
    fixtures.mkdir(parents=True)
    (fixtures / "valid-minimal.yml").write_text("name: a\n", encoding="utf-8")
    (fixtures / "invalid-missing-name.yml").write_text("version: 1\n", encoding="utf-8")
    seeds = [
        ("fx/manifest/valid-minimal.yml", "seed-fixture"),
        ("fx/manifest/invalid-missing-name.yml", "seed-fixture"),
    ]
    return [
        _cut("1.0.0", [("docs/public/specs/schemas/manifest-1.0.0.schema.json", "schema"), *seeds]),
        _cut("1.1.0", [("docs/public/specs/schemas/manifest-1.1.0.schema.json", "schema"), *seeds]),
    ]


def test_a_later_minor_schema_that_keeps_the_domain_has_no_violation(tmp_path: Path) -> None:
    assert schema_compat_violations(tmp_path, _schema_world(tmp_path, ["name"])) == []


def test_a_later_minor_schema_that_rejects_a_guaranteed_positive_is_named(tmp_path: Path) -> None:
    violations = schema_compat_violations(tmp_path, _schema_world(tmp_path, ["name", "version"]))

    assert violations == [
        "1.1.0: its manifest schema rejects fx/manifest/valid-minimal.yml, which 1.0.0 accepted.",
        "1.1.0: its manifest schema rejects its own fx/manifest/valid-minimal.yml.",
    ]


def test_a_later_minor_schema_that_admits_a_protected_negative_is_named(tmp_path: Path) -> None:
    violations = schema_compat_violations(tmp_path, _schema_world(tmp_path, []))

    assert violations == [
        "1.1.0: its manifest schema accepts fx/manifest/invalid-missing-name.yml, which 1.0.0 rejected."
    ]


def _requirements_world(tmp_path: Path, manifests: dict[str, list[dict]]) -> list[dict]:
    releases = []
    for version, entries in manifests.items():
        path = f"m/{version}.yml"
        (tmp_path / "m").mkdir(exist_ok=True)
        (tmp_path / path).write_text(yaml.safe_dump({"requirements": entries}), encoding="utf-8")
        releases.append(_cut(version, [(path, "requirements-manifest")]))
    return releases


A = {"id": "req-mf-001", "keyword": "MUST", "conformance_class": "producer"}
B = {"id": "req-mf-002", "keyword": "MUST", "conformance_class": "consumer"}


def test_requirement_ids_carried_within_a_major_have_no_violation(tmp_path: Path) -> None:
    world = _requirements_world(tmp_path, {"1.0.0": [A], "1.1.0": [A, B]})

    assert requirement_id_violations(tmp_path, world) == []


def test_a_keyword_change_within_a_major_is_named(tmp_path: Path) -> None:
    world = _requirements_world(tmp_path, {"1.0.0": [A], "1.1.0": [{**A, "keyword": "SHOULD"}]})

    assert requirement_id_violations(tmp_path, world) == [
        "1.1.0: req-mf-001 keyword changed from 'MUST' to 'SHOULD' within major 1."
    ]


def test_a_removed_id_within_a_major_is_named(tmp_path: Path) -> None:
    world = _requirements_world(tmp_path, {"1.0.0": [A, B], "1.1.0": [A]})

    assert requirement_id_violations(tmp_path, world) == [
        "1.1.0: req-mf-002 is removed within major 1."
    ]


def test_a_retired_id_is_never_reused(tmp_path: Path) -> None:
    world = _requirements_world(tmp_path, {"1.0.0": [A, B], "2.0.0": [A], "3.0.0": [A, B]})

    assert requirement_id_violations(tmp_path, world) == [
        "3.0.0: req-mf-002 was retired in 2.0.0 and is reused."
    ]


def test_a_maintenance_cut_after_a_later_major_is_checked_against_its_own_major(
    tmp_path: Path,
) -> None:
    world = _requirements_world(
        tmp_path, {"1.0.0": [A, B], "2.0.0": [A, B], "1.1.0": [{**A, "keyword": "SHOULD"}, B]}
    )

    assert requirement_id_violations(tmp_path, world) == [
        "1.1.0: req-mf-001 keyword changed from 'MUST' to 'SHOULD' within major 1."
    ]


def test_an_id_retired_two_cuts_earlier_is_never_reused(tmp_path: Path) -> None:
    world = _requirements_world(
        tmp_path, {"1.0.0": [A, B], "2.0.0": [A], "3.0.0": [A], "3.1.0": [A, B]}
    )

    assert requirement_id_violations(tmp_path, world) == [
        "3.1.0: req-mf-002 was retired in 2.0.0 and is reused."
    ]


def test_a_maintenance_cut_may_keep_an_id_a_later_major_retires(tmp_path: Path) -> None:
    world = _requirements_world(tmp_path, {"1.0.0": [A, B], "2.0.0": [A], "1.1.0": [A, B]})

    assert requirement_id_violations(tmp_path, world) == []


TABLE = """## Proposed for OpenAPM 1.1

| Number | Issue | Class | Requirement IDs affected | Status |
|---|---|---|---|---|
| 1.1-01 | #1 | {cls} | {ids} | Proposed |

### 1.1-01 (proposed): example

{body}
"""


def _draft(cls: str, ids: str, body: str) -> str:
    return TABLE.format(cls=cls, ids=ids, body=body)


ANCHOR = '<a id="req-mf-031"></a>\n**[req-mf-031]** A consumer MUST do it.'


def test_a_minor_that_adds_what_it_declares_has_no_violation() -> None:
    draft = _draft("Minor: verdict class changed: x", "New req-mf-031; +1 MUST", ANCHOR)

    assert amendment_class_violations(draft, "## Proposed for OpenAPM 1.1", {"req-mf-001"}) == []


def test_a_patch_that_adds_a_requirement_is_named() -> None:
    draft = _draft("Patch (errata)", "+1 MUST", ANCHOR)

    assert amendment_class_violations(draft, "## Proposed for OpenAPM 1.1", set()) == [
        "1.1-01: a patch adds no requirement, but it adds req-mf-031."
    ]


def test_a_declared_count_that_differs_from_the_text_is_named() -> None:
    draft = _draft("Minor: verdict class changed: x", "no count change", ANCHOR)

    assert amendment_class_violations(draft, "## Proposed for OpenAPM 1.1", set()) == [
        "1.1-01: declares +0 statements, its text adds 1."
    ]


def test_a_minor_that_redefines_a_published_id_is_named() -> None:
    draft = _draft("Minor: verdict class changed: x", "+1 MUST", ANCHOR)

    assert amendment_class_violations(draft, "## Proposed for OpenAPM 1.1", {"req-mf-031"}) == [
        "1.1-01: a minor cannot redefine published req-mf-031."
    ]


def test_a_minor_that_names_no_verdict_class_is_named() -> None:
    draft = _draft("Minor: accepts more", "+1 MUST", ANCHOR)

    assert amendment_class_violations(draft, "## Proposed for OpenAPM 1.1", set()) == [
        "1.1-01: a minor names the verdict classes it changes (Section 9.1)."
    ]


V1_MANIFEST = "docs/public/specs/manifests/openapm-v1.0.0.requirements.yml"
V1 = _cut("1.0.0", [(PROSE, "prose"), (V1_MANIFEST, "requirements-manifest")])


V1_RUN = (PROSE, V1_MANIFEST, "OpenAPM 1.0.0")
V11 = _cut("1.1.0", [("s/openapm-v1.1.0.md", "prose"), ("m/1.1.0.yml", "requirements-manifest")])
V11_RUN = ("s/openapm-v1.1.0.md", "m/1.1.0.yml", "OpenAPM 1.1.0")


def test_the_run_of_the_one_published_version_covers_it() -> None:
    assert coverage_violations([V1], {"1.0.0": V1_RUN}) == []


def test_two_cuts_of_a_major_pass_with_a_run_each() -> None:
    assert coverage_violations([V1, V11], {"1.0.0": V1_RUN, "1.1.0": V11_RUN}) == []


def test_a_published_version_without_its_own_run_is_named() -> None:
    assert coverage_violations([V1, V11], {"1.0.0": V1_RUN}) == [
        "1.1.0: published in major 1, but no version-qualified run covers it "
        f"(expected {V11_RUN}, found None)."
    ]


def test_a_statement_attesting_another_version_is_named() -> None:
    assert coverage_violations([V1], {"1.0.0": (PROSE, V1_MANIFEST, "OpenAPM v0.1")}) != []


# T6, pure checks: the 1.0.0 deprecated forms keep their meaning and horizon.


def test_a_bare_hex_content_hash_still_reads_as_sha256() -> None:
    """Parse only: the Section 9.5 deprecation warning for bare hex is not implemented (#7144)."""
    digest = "a" * 64

    assert same_package_digest(digest, f"sha256:{digest}")
    assert not same_package_digest(digest, f"sha256:{'b' * 64}")


@pytest.mark.parametrize("key", ["manifest-target-key", "target-alias-vscode"])
def test_a_deprecated_spec_form_is_not_scheduled_before_the_next_major(key: str) -> None:
    removal = DEPRECATIONS[key].removal

    assert removal is None or int(removal.split(".", 1)[0]) >= 2


PUBLISHED_MF_001 = {"req-mf-001": " A producer MUST emit it."}


def test_a_patch_that_weakens_a_must_to_a_should_is_named() -> None:
    draft = _draft(
        "Patch (errata)", "no count change", "**[req-mf-001]** A producer SHOULD emit it."
    )

    assert amendment_class_violations(
        draft, "## Proposed for OpenAPM 1.1", {"req-mf-001"}, PUBLISHED_MF_001
    ) == [
        "1.1-01: revises req-mf-001 from MUST to SHOULD; a keyword change is a major change "
        "(Section 9.2)."
    ]


def test_a_patch_that_adds_a_keyword_clause_is_named() -> None:
    body = "**[req-mf-001]** A producer MUST emit it and MAY log it."
    draft = _draft("Patch (errata)", "no count change", body)

    assert amendment_class_violations(
        draft, "## Proposed for OpenAPM 1.1", {"req-mf-001"}, PUBLISHED_MF_001
    ) == ["1.1-01: a patch changes the normative keywords of req-mf-001."]


def test_a_patch_that_restates_with_the_same_keywords_passes() -> None:
    draft = _draft(
        "Patch (errata)", "no count change", "**[req-mf-001]** A producer MUST emit it, typo fixed."
    )

    assert (
        amendment_class_violations(
            draft, "## Proposed for OpenAPM 1.1", {"req-mf-001"}, PUBLISHED_MF_001
        )
        == []
    )


@pytest.fixture(scope="module")
def ledger() -> list[dict]:
    return load_ledger(REPO_ROOT)


def test_the_repository_urls_match_the_ledger(ledger: list[dict]) -> None:
    config = (REPO_ROOT / "docs" / "astro.config.mjs").read_text(encoding="utf-8")

    assert url_violations(config, ledger) == []


def test_the_repository_schemas_keep_their_domain(ledger: list[dict]) -> None:
    assert schema_compat_violations(REPO_ROOT, ledger) == []


def test_the_repository_requirement_ids_are_stable(ledger: list[dict]) -> None:
    assert requirement_id_violations(REPO_ROOT, ledger) == []


def test_the_repository_amendments_declare_their_class() -> None:
    draft = (REPO_ROOT / "docs/src/content/docs/specs/openapm-editors-draft.md").read_text(
        encoding="utf-8"
    )
    manifest = REPO_ROOT / "docs/public/specs/manifests/openapm-v1.0.0.requirements.yml"
    published = {
        entry["id"]
        for entry in yaml.safe_load(manifest.read_text(encoding="utf-8"))["requirements"]
    }

    prose = (REPO_ROOT / "docs/src/content/docs/specs/openapm-v1.0.0.md").read_text(
        encoding="utf-8"
    )

    assert (
        amendment_class_violations(
            draft, "## Proposed for OpenAPM 1.1", published, statement_texts(prose)
        )
        == []
    )


def test_the_repository_suite_runs_every_published_version_of_its_major(ledger: list[dict]) -> None:
    from tests.spec_conformance._manifest import MANIFEST_PATH, SPEC_PATH

    attested = json.loads((REPO_ROOT / "CONFORMANCE.json").read_text(encoding="utf-8"))[
        "spec_version"
    ]
    run = (
        SPEC_PATH.relative_to(REPO_ROOT).as_posix(),
        MANIFEST_PATH.relative_to(REPO_ROOT).as_posix(),
        attested,
    )

    assert coverage_violations(ledger, {attested.removeprefix("OpenAPM "): run}) == []
