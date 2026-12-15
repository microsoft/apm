"""``apm outdated --format json`` exit and coverage semantics (#2070)."""

from __future__ import annotations

import json

import pytest

from apm_cli.deps.lockfile import LockedDependency
from apm_cli.deps.outdated_report import build_outdated_report
from apm_cli.deps.outdated_row import OutdatedRow

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-DOC-json-output-shapes")]


def _dep(name: str) -> LockedDependency:
    return LockedDependency(
        repo_url=f"acme/{name}", resolved_ref="v1.0.0", resolved_commit="a" * 40
    )


def _report(*rows: OutdatedRow, skipped=()):
    deps = [_dep(row.package.split("/")[-1]) for row in rows]
    return build_outdated_report(
        scope="project",
        locked=deps + [dep for dep, _ in skipped],
        skipped=list(skipped),
        checked=list(zip(deps, rows, strict=True)),
    )


def test_unknown_entries_exit_zero_and_mark_coverage_incomplete() -> None:
    doc, code = _report(
        OutdatedRow("acme/a", "v1.0.0", "v2.0.0", "outdated", basis="tag"),
        OutdatedRow("acme/b", "(none)", "-", "unknown"),
    )
    assert code == 0 and doc["ok"] is True and "errors" not in doc
    assert doc["data"]["coverage"] == {
        "locked": 2,
        "compared": 1,
        "not_compared": 1,
        "complete": False,
    }
    unknown = doc["data"]["packages"][1]
    assert (unknown["current"], unknown["latest"], unknown["basis"]) == (None, None, None)


def test_failed_marketplace_rows_exit_one_with_sanitized_errors() -> None:
    doc, code = _report(
        OutdatedRow(
            "acme/a",
            "abc",
            "-",
            "access-denied",
            error="denied for https://x:tok@host.example/cat.json",
        )
    )
    assert code == 1 and doc["ok"] is False
    (error,) = doc["errors"]
    assert error["code"] == "access-denied" and "tok" not in error["message"]
    assert doc["data"]["packages"][0]["reason"] == error["message"]


def test_all_compared_is_complete_and_versions_stay_apart_from_refs() -> None:
    doc, _ = _report(OutdatedRow("acme/a", "main", "abcd1234", "up-to-date", basis="branch"))
    row = doc["data"]["packages"][0]
    assert doc["data"]["coverage"]["complete"] is True
    assert row["locked"] == {"version": None, "ref": "v1.0.0", "commit": "a" * 40}


def test_locked_commit_is_sanitized_like_other_pin_fields() -> None:
    dep = LockedDependency(repo_url="acme/a", resolved_commit="https://u:tok@h.example/x")
    doc, _ = build_outdated_report(
        scope="project",
        locked=[dep],
        skipped=[],
        checked=[(dep, OutdatedRow("acme/a", "main", "-", "unknown"))],
    )
    assert "tok" not in doc["data"]["packages"][0]["locked"]["commit"]


class _LocalKeyDep:
    """A skipped local dependency whose canonical key is an absolute local: slot."""

    def __init__(self, key: str, local_path: str | None = None) -> None:
        self._key = key
        self.local_path = local_path
        self.version = None
        self.resolved_ref = None
        self.resolved_commit = None
        self.replacement = None

    def get_unique_key(self) -> str:
        return self._key


@pytest.mark.parametrize(
    "key", ["local:/home/alice/private/tool", "local:C:/Users/alice/private/tool"]
)
def test_skipped_local_keys_never_expose_absolute_paths(key: str) -> None:
    dep = _LocalKeyDep(key)
    doc, _ = build_outdated_report(
        scope="project", locked=[dep], skipped=[(dep, "local-source")], checked=[]
    )
    row = doc["data"]["packages"][0]
    assert "alice" not in row["package"] and "alice" not in row["lock_key"]


_SPACED = ["/home/Alice Smith/Client-One/tool", "C:\\Users\\Alice Smith\\Client-One\\tool"]


@pytest.mark.parametrize("path", _SPACED)
def test_a_local_path_with_spaces_is_replaced_whole_in_every_field(path: str) -> None:
    """An absolute path with spaces never leaks its suffix (``[local-path] Smith\\...``)
    through package, lock_key, a replacement source or an error message."""
    key = f"local:{path}"
    replaced = _LocalKeyDep(key, local_path=path)
    denied = _LocalKeyDep(key, local_path=path)
    skipped = _LocalKeyDep(key, local_path=path)
    doc, code = build_outdated_report(
        scope="project",
        locked=[replaced, denied, skipped],
        skipped=[(skipped, "local-source")],
        checked=[
            (
                replaced,
                OutdatedRow(key, "local", "-", "not-comparable", source=f"replacement: {path}"),
            ),
            (denied, OutdatedRow(key, "-", "-", "access-denied")),
        ],
    )
    text = json.dumps(doc)
    assert code == 1
    assert "Smith" not in text and "Client-One" not in text, text
    for row in doc["data"]["packages"]:
        assert row["package"] == row["lock_key"] == "local:[local-path]", row
    assert doc["data"]["packages"][0]["source"] == "replacement: [local-path]"
    assert doc["errors"][0]["package"] == "local:[local-path]"
    assert doc["errors"][0]["message"] == "local:[local-path]: access-denied"
