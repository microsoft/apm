"""The OpenAPM release ledger (#6299): every published file set keeps its bytes.

Each mutation cell breaks one property of a small ledger and asserts the
guard names it; the last cell holds the repository's own ledger.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path

import pytest

from tests.spec_conformance.published_schemas import load_ledger as load_schema_ledger
from tests.spec_conformance.release_ledger import (
    LEDGER_NAME,
    REPO_ROOT,
    check,
    eol_violations,
    file_violations,
    ledger_regressions,
    membership_violations,
    named_members,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-SPEC-release-file-set-immutable")]

PROSE = """# OpenAPM 9.0.0

## Appendix A

| Manifest | [`schemas/manifest-9.0.0.schema.json`](/apm/specs/schemas/manifest-9.0.0.schema.json) |
| Plugin (informational) | `tests/fixtures/schemas/plugin.schema.json` |

### 12.4 Fixture layout (informative)

```
tests/fixtures/spec-conformance/
  README.md
  manifest/
    valid-minimal.yml
```

### 12.6 Machine-readable conformance manifest

The manifest is [`openapm-v9.0.0.requirements.yml`](/apm/specs/manifests/openapm-v9.0.0.requirements.yml).

The older companion,
[`openapm-v8.requirements.yml`](/apm/specs/manifests/openapm-v8.requirements.yml),
is not part of this version's file set.

## Citing this specification
"""

FILES = {
    "docs/spec.md": PROSE,
    "docs/public/specs/schemas/manifest-9.0.0.schema.json": '{"$id": "m"}\n',
    "docs/public/specs/manifests/openapm-v9.0.0.requirements.yml": "requirements: []\n",
    "tests/fixtures/spec-conformance/README.md": "seed\n",
    "tests/fixtures/spec-conformance/manifest/valid-minimal.yml": "name: a\n",
}
ROLES = {
    "docs/spec.md": "prose",
    "docs/public/specs/schemas/manifest-9.0.0.schema.json": "schema",
    "docs/public/specs/manifests/openapm-v9.0.0.requirements.yml": "requirements-manifest",
    "tests/fixtures/spec-conformance/README.md": "seed-fixture",
    "tests/fixtures/spec-conformance/manifest/valid-minimal.yml": "seed-fixture",
}


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _world(tmp_path: Path) -> tuple[list[dict], dict]:
    for path, text in FILES.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text, encoding="utf-8", newline="\n")
    release = {
        "version": "9.0.0",
        "cut": True,
        "files": [{"path": p, "role": ROLES[p], "sha256": _sha(t)} for p, t in FILES.items()],
    }
    schemas = {
        "manifest-9.0.0.schema.json": {
            "sha256": _sha(FILES["docs/public/specs/schemas/manifest-9.0.0.schema.json"])
        }
    }
    return [release], schemas


def test_an_intact_file_set_has_no_violation(tmp_path: Path) -> None:
    releases, schemas = _world(tmp_path)

    assert file_violations(tmp_path, releases, schemas) == []
    assert membership_violations(tmp_path, releases) == []


def test_a_changed_member_byte_is_named(tmp_path: Path) -> None:
    releases, schemas = _world(tmp_path)
    (tmp_path / "tests/fixtures/spec-conformance/README.md").write_text("seed!\n", encoding="utf-8")

    assert file_violations(tmp_path, releases, schemas) == [
        "9.0.0: tests/fixtures/spec-conformance/README.md: published member bytes changed. "
        "A published version never changes: publish the corrected file set as a new version "
        f"and append its entry to {LEDGER_NAME}."
    ]


def test_a_missing_member_is_named(tmp_path: Path) -> None:
    releases, schemas = _world(tmp_path)
    (tmp_path / "docs/spec.md").unlink()

    violations = file_violations(tmp_path, releases, schemas)

    assert len(violations) == 1
    assert violations[0].startswith("9.0.0: docs/spec.md: published member is missing.")


def test_a_missing_prose_file_is_named_once_without_a_traceback(tmp_path: Path) -> None:
    releases, schemas = _world(tmp_path)
    (tmp_path / "docs/spec.md").unlink()

    violations = file_violations(tmp_path, releases, schemas) + membership_violations(
        tmp_path, releases
    )

    assert violations == [
        "9.0.0: docs/spec.md: published member is missing. A published version never changes: "
        f"publish the corrected file set as a new version and append its entry to {LEDGER_NAME}."
    ]


def _git_world(tmp_path: Path, attributes: str) -> list[dict]:
    releases, _ = _world(tmp_path)
    (tmp_path / ".gitattributes").write_text(attributes, encoding="utf-8")
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env |= {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, env=env)
    return releases


def test_a_member_without_an_lf_rule_is_named(tmp_path: Path) -> None:
    releases = _git_world(
        tmp_path, "docs/spec.md text eol=lf\n*.json text eol=lf\n*.yml text eol=lf\n"
    )

    assert eol_violations(tmp_path, releases) == [
        "tests/fixtures/spec-conformance/README.md: resolves to eol=unspecified in .gitattributes; "
        "a published member is hashed byte for byte, so add a 'text eol=lf' rule that covers it."
    ]


def test_members_with_lf_rules_have_no_eol_violation(tmp_path: Path) -> None:
    releases = _git_world(tmp_path, "* text eol=lf\n")

    assert eol_violations(tmp_path, releases) == []


def test_a_schema_digest_must_match_the_schema_ledger(tmp_path: Path) -> None:
    releases, _ = _world(tmp_path)

    assert file_violations(tmp_path, releases, {"manifest-9.0.0.schema.json": {"sha256": "0"}}) == [
        "9.0.0: docs/public/specs/schemas/manifest-9.0.0.schema.json: digest differs from "
        "tests/spec_conformance/published_schema_digests.json."
    ]


def test_a_member_the_prose_names_cannot_be_left_out(tmp_path: Path) -> None:
    releases, _ = _world(tmp_path)
    releases[0]["files"] = [
        f for f in releases[0]["files"] if not f["path"].endswith("valid-minimal.yml")
    ]

    assert membership_violations(tmp_path, releases) == [
        "9.0.0: tests/fixtures/spec-conformance/manifest/valid-minimal.yml (seed-fixture) "
        "is named by its prose but not listed."
    ]


def test_a_member_the_prose_does_not_name_cannot_be_added(tmp_path: Path) -> None:
    releases, _ = _world(tmp_path)
    releases[0]["files"].append(
        {
            "path": "docs/public/specs/manifests/openapm-v8.requirements.yml",
            "role": "requirements-manifest",
            "sha256": "x",
        }
    )

    assert membership_violations(tmp_path, releases) == [
        "9.0.0: docs/public/specs/manifests/openapm-v8.requirements.yml (requirements-manifest) "
        "is listed but its prose does not name it."
    ]


def test_the_prose_names_its_appendix_a_schemas_manifest_and_seed_tree() -> None:
    assert named_members(PROSE) == {
        "schema": {"docs/public/specs/schemas/manifest-9.0.0.schema.json"},
        "requirements-manifest": {"docs/public/specs/manifests/openapm-v9.0.0.requirements.yml"},
        "seed-fixture": {
            "tests/fixtures/spec-conformance/README.md",
            "tests/fixtures/spec-conformance/manifest/valid-minimal.yml",
        },
    }


def test_the_ledger_is_append_only() -> None:
    base = [{"version": "1.0.0", "files": []}, {"version": "1.1.0", "files": []}]
    edited = {"version": "1.0.0", "files": [{"path": "x"}]}

    assert ledger_regressions(base, [*base, {"version": "1.2.0", "files": []}]) == []
    assert ledger_regressions(base, [edited, base[1]]) == [
        f"1.0.0: release entry edited in {LEDGER_NAME}. A published version never changes: "
        f"publish the corrected file set as a new version and append its entry to {LEDGER_NAME}."
    ]
    assert ledger_regressions(base, base[:1]) == [
        f"1.1.0: release removed from {LEDGER_NAME}. A published version never changes: "
        f"publish the corrected file set as a new version and append its entry to {LEDGER_NAME}."
    ]


def test_a_reordered_or_inserted_release_is_named() -> None:
    base = [{"version": "1.0.0", "files": []}, {"version": "1.1.0", "files": []}]

    assert ledger_regressions(base, [base[1], base[0]]) == [
        f"1.0.0: release moved from position 1 to 2 in {LEDGER_NAME}; a new release is "
        "appended after every published one. A published version never changes: publish the "
        f"corrected file set as a new version and append its entry to {LEDGER_NAME}.",
        f"1.1.0: release moved from position 2 to 1 in {LEDGER_NAME}; a new release is "
        "appended after every published one. A published version never changes: publish the "
        f"corrected file set as a new version and append its entry to {LEDGER_NAME}.",
    ]
    inserted = [{"version": "0.9.0", "files": []}, *base]
    assert [line.split(":", 1)[0] for line in ledger_regressions(base, inserted)] == [
        "1.0.0",
        "1.1.0",
    ]


def test_the_repository_release_ledger_holds() -> None:
    ledger = json.loads((REPO_ROOT / LEDGER_NAME).read_text(encoding="utf-8"))["releases"]
    versions = [release["version"] for release in ledger]

    assert check(REPO_ROOT, None) == []
    assert versions[-1] == "1.0.0"
    assert {f["path"] for f in ledger[-1]["files"] if f["role"] == "schema"} <= {
        f"docs/public/specs/schemas/{name}" for name in load_schema_ledger(REPO_ROOT)
    }
