"""Guards for published OpenAPM schema bytes (#6299); see ``published_schemas``."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.spec_conformance.published_schemas import (
    LEDGER,
    LEDGER_NAME,
    REMEDY,
    REPO_ROOT,
    SCHEMA_DIR,
    check,
    ledger_entry,
    ledger_regressions,
    load_ledger,
    schema_violations,
)

pytestmark = [pytest.mark.component, pytest.mark.promise("P-SPEC-schema-bytes-immortal")]


def _copy_schemas(tmp_path: Path) -> Path:
    copy = tmp_path / "schemas"
    shutil.copytree(REPO_ROOT / SCHEMA_DIR, copy)
    return copy


def test_published_schemas_keep_their_bytes() -> None:
    violations = schema_violations(REPO_ROOT / SCHEMA_DIR, load_ledger())
    assert not violations, "\n".join(f"[x] {violation}" for violation in violations)


def test_every_ledger_entry_names_its_file_by_its_id() -> None:
    published = load_ledger()
    assert published, f"{LEDGER_NAME} lists no schema"
    for name, entry in published.items():
        assert entry["$id"] == f"https://microsoft.github.io/apm/specs/schemas/{name}"


def test_one_changed_byte_in_a_published_schema_fails_with_the_remedy(tmp_path: Path) -> None:
    schemas = _copy_schemas(tmp_path)
    target = schemas / "manifest-v0.1.schema.json"
    data = bytearray(target.read_bytes())
    data[data.index(b" ")] = ord("\t")
    target.write_bytes(bytes(data))

    violations = schema_violations(schemas, load_ledger())

    assert violations == [f"manifest-v0.1.schema.json: published schema bytes changed. {REMEDY}"]


def test_a_deleted_published_schema_fails(tmp_path: Path) -> None:
    schemas = _copy_schemas(tmp_path)
    (schemas / "policy-v0.1.schema.json").unlink()

    violations = schema_violations(schemas, load_ledger())

    assert violations == [f"policy-v0.1.schema.json: published schema is missing. {REMEDY}"]


def test_an_unlisted_schema_fails_and_names_the_entry_to_add(tmp_path: Path) -> None:
    schemas = _copy_schemas(tmp_path)
    source = json.loads((schemas / "manifest-v0.1.schema.json").read_text(encoding="utf-8"))
    source["$id"] = "https://microsoft.github.io/apm/specs/schemas/manifest-v9.9.schema.json"
    added = schemas / "manifest-v9.9.schema.json"
    added.write_text(json.dumps(source), encoding="utf-8")

    violations = schema_violations(schemas, load_ledger())

    assert violations == [
        f"manifest-v9.9.schema.json: schema is not listed in {LEDGER_NAME}. A new resource "
        f"is published when it merges; add this entry: {ledger_entry(added)}"
    ]


def test_a_new_file_reusing_a_published_id_fails(tmp_path: Path) -> None:
    schemas = _copy_schemas(tmp_path)
    shutil.copy(schemas / "lockfile-v0.1.schema.json", schemas / "lockfile-copy.schema.json")
    published = load_ledger()
    published["lockfile-copy.schema.json"] = published["lockfile-v0.1.schema.json"]

    violations = schema_violations(schemas, published)

    assert len(violations) == 1
    assert "is shared by lockfile-copy.schema.json, lockfile-v0.1.schema.json" in violations[0]


def test_a_windows_checkout_reads_the_published_bytes(tmp_path: Path) -> None:
    schemas = _copy_schemas(tmp_path)
    target = schemas / "lockfile-v0.1.schema.json"
    target.write_bytes(target.read_bytes().replace(b"\n", b"\r\n"))

    assert schema_violations(schemas, load_ledger()) == []


def test_the_ledger_only_grows() -> None:
    base = load_ledger()
    head = {**base, "manifest-v9.9.schema.json": {"$id": "x", "sha256": "y"}}
    edited = {**base, "policy-v0.1.schema.json": {**base["policy-v0.1.schema.json"], "sha256": "0"}}
    removed = {name: entry for name, entry in base.items() if name != "policy-v0.1.schema.json"}

    assert ledger_regressions(base, head) == []
    assert [v.split(":")[0] for v in ledger_regressions(base, edited)] == [
        "policy-v0.1.schema.json"
    ]
    assert "entry edited" in ledger_regressions(base, edited)[0]
    assert "entry removed" in ledger_regressions(base, removed)[0]


def _git(root: Path, *args: str) -> None:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_CONFIG")}
    env |= {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
    subprocess.run(
        ["git", "-C", str(root), *identity, *args], check=True, capture_output=True, env=env
    )


@pytest.fixture
def published_repo(tmp_path: Path) -> Path:
    """A git repository whose ``main`` holds the current schemas and ledger."""
    root = tmp_path / "repo"
    shutil.copytree(REPO_ROOT / SCHEMA_DIR, root / SCHEMA_DIR)
    (root / LEDGER).parent.mkdir(parents=True)
    shutil.copy(REPO_ROOT / LEDGER, root / LEDGER)
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "publish")
    _git(root, "checkout", "-q", "-b", "change")
    return root


def test_editing_a_schema_and_its_digest_together_fails_against_the_merge_base(
    published_repo: Path,
) -> None:
    target = published_repo / SCHEMA_DIR / "manifest-v0.1.schema.json"
    target.write_text(target.read_text(encoding="utf-8").replace("minItems", "minimum"), "utf-8")
    ledger = json.loads((published_repo / LEDGER).read_text(encoding="utf-8"))
    ledger["schemas"].update(json.loads(ledger_entry(target)))
    (published_repo / LEDGER).write_text(json.dumps(ledger, indent=2) + "\n", encoding="utf-8")
    _git(published_repo, "commit", "-q", "-am", "edit in place")

    violations = check(published_repo, "main")

    assert len(violations) == 1
    assert violations[0].startswith("manifest-v0.1.schema.json: ledger entry edited in ")
    assert violations[0].endswith(REMEDY)


def test_adding_a_new_versioned_resource_passes_against_the_merge_base(
    published_repo: Path,
) -> None:
    schemas = published_repo / SCHEMA_DIR
    source = json.loads((schemas / "manifest-v0.1.48.schema.json").read_text(encoding="utf-8"))
    source["$id"] = "https://microsoft.github.io/apm/specs/schemas/manifest-v9.9.schema.json"
    added = schemas / "manifest-v9.9.schema.json"
    added.write_text(json.dumps(source, indent=2) + "\n", encoding="utf-8")
    ledger = json.loads((published_repo / LEDGER).read_text(encoding="utf-8"))
    ledger["schemas"].update(json.loads(ledger_entry(added)))
    (published_repo / LEDGER).write_text(json.dumps(ledger, indent=2) + "\n", encoding="utf-8")
    _git(published_repo, "add", "-A")
    _git(published_repo, "commit", "-q", "-m", "publish v9.9")

    assert check(published_repo, "main") == []


def test_an_unresolvable_merge_base_fails_closed(published_repo: Path) -> None:
    with pytest.raises(LookupError, match="cannot resolve the merge base"):
        check(published_repo, "no-such-ref")
