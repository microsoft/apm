"""The published-schema byte guard, driven through its entry point (#6299).

Each case runs ``python -m tests.spec_conformance.published_schemas`` (its
``main``) against a git repository holding the published schemas and ledger,
and asserts the exit code and the printed diagnostics. Pure ledger rules are
in ``test_published_schema_ledger.py``.
"""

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
    ledger_entry,
    main,
)

pytestmark = [pytest.mark.component, pytest.mark.promise("P-SPEC-schema-bytes-immortal")]


LF_RULE = f"{SCHEMA_DIR.as_posix()}/*.json text eol=lf"


def _git(root: Path, *args: str) -> str:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_CONFIG")}
    env |= {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
    return subprocess.run(
        ["git", "-C", str(root), *identity, *args],
        check=True,
        capture_output=True,
        env=env,
        text=True,
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A git repository whose ``main`` holds the current schemas and ledger."""
    root = tmp_path / "repo"
    shutil.copytree(REPO_ROOT / SCHEMA_DIR, root / SCHEMA_DIR)
    (root / LEDGER).parent.mkdir(parents=True)
    shutil.copy(REPO_ROOT / LEDGER, root / LEDGER)
    shutil.copy(REPO_ROOT / ".gitattributes", root / ".gitattributes")
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "publish")
    _git(root, "checkout", "-q", "-b", "change")
    return root


def _run(root: Path, capsys: pytest.CaptureFixture[str], base_ref: str = "main"):
    code = main(["--root", str(root), "--base-ref", base_ref])
    return code, capsys.readouterr()


def _append_to_ledger(root: Path, schema: Path) -> None:
    ledger = json.loads((root / LEDGER).read_text(encoding="utf-8"))
    ledger["schemas"].update(json.loads(ledger_entry(schema)))
    (root / LEDGER).write_text(json.dumps(ledger, indent=2) + "\n", encoding="utf-8")


def test_the_repository_schemas_match_the_ledger(capsys: pytest.CaptureFixture[str]) -> None:
    code, out = _run(REPO_ROOT, capsys, base_ref="HEAD")

    assert (code, out.err) == (0, "")
    assert (
        out.out == f"[+] published schemas match {LEDGER_NAME}, and no entry changed since HEAD\n"
    )


def test_one_changed_byte_fails_with_the_remedy(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = repo / SCHEMA_DIR / "manifest-v0.1.schema.json"
    data = bytearray(target.read_bytes())
    data[data.index(b" ")] = ord("\t")
    target.write_bytes(bytes(data))

    code, out = _run(repo, capsys)

    assert code == 1
    assert out.err == f"[x] manifest-v0.1.schema.json: published schema bytes changed. {REMEDY}\n"


def test_a_deleted_schema_fails(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (repo / SCHEMA_DIR / "policy-v0.1.schema.json").unlink()

    code, out = _run(repo, capsys)

    assert code == 1
    assert out.err == f"[x] policy-v0.1.schema.json: published schema is missing. {REMEDY}\n"


def test_an_unlisted_schema_fails_and_prints_the_entry_to_add(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    schemas = repo / SCHEMA_DIR
    source = json.loads((schemas / "manifest-v0.1.schema.json").read_text(encoding="utf-8"))
    source["$id"] = "https://microsoft.github.io/apm/specs/schemas/manifest-v9.9.schema.json"
    added = schemas / "manifest-v9.9.schema.json"
    added.write_text(json.dumps(source), encoding="utf-8")

    code, out = _run(repo, capsys)

    assert code == 1
    assert out.err == (
        f"[x] manifest-v9.9.schema.json: schema is not listed in {LEDGER_NAME}. A new resource "
        f"is published when it merges; add this entry: {ledger_entry(added)}\n"
    )


def test_an_unlisted_plain_json_resource_fails_as_an_unsupported_name(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    schemas = repo / SCHEMA_DIR
    source = json.loads((schemas / "manifest-v0.1.schema.json").read_text(encoding="utf-8"))
    source["$id"] = "https://microsoft.github.io/apm/specs/schemas/manifest-1.0.0.json"
    (schemas / "manifest-1.0.0.json").write_text(json.dumps(source), encoding="utf-8")

    code, out = _run(repo, capsys)

    assert code == 1
    assert out.err == (
        "[x] manifest-1.0.0.json: unsupported resource name; every file under "
        "docs/public/specs/schemas/ is a published schema named <name>.schema.json "
        f"and listed in {LEDGER_NAME}.\n"
    )


def test_a_copy_reusing_a_published_id_fails(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    schemas = repo / SCHEMA_DIR
    shutil.copy(schemas / "lockfile-v0.1.schema.json", schemas / "lockfile-copy.schema.json")

    code, out = _run(repo, capsys)

    assert code == 1
    assert "[x] $id 'https://microsoft.github.io/apm/specs/schemas/lockfile-v0.1.schema.json' " in (
        out.err
    )
    assert "is shared by lockfile-copy.schema.json, lockfile-v0.1.schema.json" in out.err


def test_a_crlf_checkout_keeps_the_published_bytes(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = repo / SCHEMA_DIR / "lockfile-v0.1.schema.json"
    target.unlink()
    _git(repo, "-c", "core.autocrlf=true", "-c", "core.eol=crlf", "checkout", "--", ".")

    code, out = _run(repo, capsys)

    assert b"\r" not in target.read_bytes()
    assert (code, out.err) == (0, "")


def test_without_the_shipped_eol_rule_a_crlf_checkout_changes_the_bytes(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    attributes = repo / ".gitattributes"
    lines = attributes.read_text(encoding="utf-8").splitlines(keepends=True)
    attributes.write_text("".join(line for line in lines if line.strip() != LF_RULE), "utf-8")
    _git(repo, "commit", "-q", "-am", "drop the eol rule")
    target = repo / SCHEMA_DIR / "lockfile-v0.1.schema.json"
    target.unlink()
    _git(repo, "-c", "core.autocrlf=true", "-c", "core.eol=crlf", "checkout", "--", ".")

    code, out = _run(repo, capsys)

    assert LF_RULE in "".join(lines)
    assert b"\r\n" in target.read_bytes()
    assert code == 1
    assert out.err == f"[x] lockfile-v0.1.schema.json: published schema bytes changed. {REMEDY}\n"


def test_a_committed_crlf_schema_fails_as_a_byte_change(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    relative = (SCHEMA_DIR / "lockfile-v0.1.schema.json").as_posix()
    target = repo / relative
    target.write_bytes(target.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    blob = _git(repo, "hash-object", "-w", "--no-filters", relative)
    _git(repo, "update-index", "--cacheinfo", f"100644,{blob},{relative}")
    _git(repo, "commit", "-q", "-m", "commit CRLF past the eol rule")

    code, out = _run(repo, capsys)

    assert code == 1
    assert out.err == f"[x] lockfile-v0.1.schema.json: published schema bytes changed. {REMEDY}\n"


def test_editing_a_schema_and_its_digest_together_fails_against_the_merge_base(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = repo / SCHEMA_DIR / "manifest-v0.1.schema.json"
    target.write_text(target.read_text(encoding="utf-8").replace("minItems", "minimum"), "utf-8")
    _append_to_ledger(repo, target)
    _git(repo, "commit", "-q", "-am", "edit in place")

    code, out = _run(repo, capsys)

    assert code == 1
    assert out.err.startswith("[x] manifest-v0.1.schema.json: ledger entry edited in ")
    assert out.err.endswith(f"{REMEDY}\n")
    assert out.err.count("[x]") == 1


def test_a_new_versioned_resource_passes_against_the_merge_base(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    schemas = repo / SCHEMA_DIR
    source = json.loads((schemas / "lockfile-v0.1.68.schema.json").read_text(encoding="utf-8"))
    source["$id"] = "https://microsoft.github.io/apm/specs/schemas/lockfile-v9.9.schema.json"
    added = schemas / "lockfile-v9.9.schema.json"
    added.write_text(json.dumps(source, indent=2) + "\n", encoding="utf-8")
    _append_to_ledger(repo, added)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "publish lockfile v9.9")

    code, out = _run(repo, capsys)

    assert (code, out.err) == (0, "")
    assert out.out.startswith("[+] published schemas match ")


def test_an_unresolvable_merge_base_fails_closed(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out = _run(repo, capsys, base_ref="no-such-ref")

    assert code == 2
    assert out.err.startswith("[x] cannot resolve the merge base of HEAD and 'no-such-ref'")
    assert out.out == ""
