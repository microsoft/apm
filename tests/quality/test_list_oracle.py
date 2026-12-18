"""Parsed apm list oracles: views and Evidence json_equal / rows_equal (#5754).

PROMISE: P-LAW-list.text_json_agree -- the text summary and rows are compared to
the JSON as parsed structures (source: tests/lifecycle/list_oracle.py; QL Q-F).

Every Evidence field gets a negative cell: a mismatch, or output that does not
parse, fails ``check_obligation`` and emits no receipt (QL C1).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from tests.lifecycle import list_oracle, oracles, receipts
from tests.utils.apm_lifecycle_runner import CommandResult

RATCHET_TEST_SCOPE = "repository"

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-LAW-list.text_json_agree", "P-LAW-list.json_contract"),
]

_FIXTURES = Path(__file__).resolve().parents[1] / "lifecycle/list_contract/fixtures"
_CELL = "LIST-ORACLE-UNIT|t|project"

TEXT = """\
Agent config for ~/src/payments (project scope) and ~ (user scope)
Harnesses: alpha, beta, gamma
One harness, e.g.: apm list -t alpha   One name, e.g.: apm list pr-review

./.agents/skills (2 copies)
  NAME         KIND   SCOPE    STATUS                              PACKAGE@PIN
  pr-review    skill  project  locked                       team-skills@v1.4.0
  test-writer  skill  project  modified                     team-skills@v1.4.0

~/.x.json (1 copy)
  NAME    KIND        SCOPE  STATUS                                  PACKAGE@PIN
  search  MCP server  user   untracked                            no APM package
    runs: a local program (stdio)

[+] 2 copies from APM packages checked: 1 locked, 1 modified, 0 missing.
    1 untracked (no APM package).
[>] One name, e.g.:             apm list pr-review
[i] Some agent config is not visible to APM: microsoft.github.io/apm/not-visible
"""


def _result(stdout: str, stderr: str = "", code: int = 0) -> CommandResult:
    return CommandResult(("list",), code, stdout, stderr, Path("."))


def _json(name: str = "clean") -> str:
    return (_FIXTURES / f"{name}.json").read_text(encoding="utf-8")


def test_rows_are_one_copy_each_under_its_folder() -> None:
    assert list_oracle.header(TEXT) == ("NAME", "KIND", "SCOPE", "STATUS", "PACKAGE@PIN")
    assert list_oracle.rows(TEXT) == [
        ("./.agents/skills", "pr-review", "skill", "project", "locked", "team-skills@v1.4.0"),
        ("./.agents/skills", "test-writer", "skill", "project", "modified", "team-skills@v1.4.0"),
        ("~/.x.json", "search", "MCP server", "user", "untracked", "no APM package"),
    ]


def test_a_wrapped_package_is_read_from_the_next_line() -> None:
    wrapped = TEXT.replace(
        "  pr-review    skill  project  locked                       team-skills@v1.4.0",
        "  pr-review    skill  project  locked\n" + "./packages/team-skills@0.1.0".rjust(80),
    )
    assert list_oracle.rows(wrapped)[0][-2:] == ("locked", "./packages/team-skills@0.1.0")


def test_the_summary_block_parses_to_the_json_copies_shape() -> None:
    assert list_oracle.summary(TEXT) == {
        "total": 3,
        "locked": 1,
        "personal": 0,
        "modified": 1,
        "missing": 0,
        "orphaned": 0,
        "edits_not_tracked": 0,
        "untracked": 1,
        "kept": 0,
        "not_checked": 0,
        "project_scope": 2,
        "user_scope": 1,
    }
    edits = TEXT.replace(
        "    1 untracked (no APM package).\n",
        "    1 untracked (no APM package).\n"
        "    Edits not tracked (user-scope skills): genesis, pdf (2 copies)\n",
    )
    assert list_oracle.summary(edits)["edits_not_tracked"] == 3


def test_the_footer_is_every_line_after_the_summary_exact() -> None:
    assert list_oracle.footer(TEXT) == [
        "    1 untracked (no APM package).",
        "[>] One name, e.g.:             apm list pr-review",
        "[i] Some agent config is not visible to APM: microsoft.github.io/apm/not-visible",
    ]
    assert list_oracle.footer(TEXT.replace("\n", "\r\n")) == list_oracle.footer(TEXT)


@pytest.mark.parametrize(
    "broken",
    [
        TEXT.replace("(2 copies)", "(3 copies)"),
        TEXT.replace("  NAME         KIND", "  NOM          KIND"),
        TEXT.replace("project  locked ", "project  lockd  "),
        TEXT.replace("1 locked, 1 modified", "1 locked, 1 changed"),
        TEXT.replace("1 untracked (no APM package).", "1 foreign."),
    ],
)
def test_a_malformed_text_output_raises(broken: str) -> None:
    with pytest.raises(list_oracle.ListOutputError):
        list_oracle.rows(broken)
        list_oracle.summary(broken)


def test_json_views_key_items_and_locations() -> None:
    result = _result(_json())
    assert list_oracle.json_view(result, "summary.apm.ok") == 2
    assert list_oracle.json_view(result, "@items") == {
        ("skill", "pr-review", "project", "apm-project", "acme/team-skills"): "ok",
        ("mcp", "github", "project", "apm-project", None): "ok",
        ("skill", "notes", "user", "unrecorded", None): "found",
    }
    project = os.path.realpath("/home/mona/src/payments")
    assert list_oracle.json_view(result, "@apm_paths") == {
        f"{project}/.agents/skills/pr-review": "ok",
        f"{project}/.cursor/mcp.json#mcpServers.github": "ok",
    }
    assert list_oracle.json_view(result, "@foreign_locations") == {
        ("skill", "notes", "user", "/home/mona/.agents/skills/notes", None): (
            "unrecorded",
            "none",
            "found",
        )
    }


def test_a_duplicate_location_is_an_error() -> None:
    doc = json.loads(_json())
    doc["items"].append(doc["items"][0])
    doc["summary"]["items"] += 1
    with pytest.raises(list_oracle.ListOutputError, match="duplicate key"):
        list_oracle.json_view(_result(json.dumps(doc)), "@items")


# -- Evidence: credit only through the parsed path (Q-F), negative cell per field --


def _check(result: CommandResult, evidence: oracles.Evidence) -> None:
    oracles.check_obligation(_CELL, strength="e2e", result=result, evidence=evidence)


def test_matching_parsed_facts_earn_one_receipt() -> None:
    start = len(receipts.earned())
    _check(_result(_json()), oracles.Evidence(json_equal={"summary.items": 3}))
    _check(_result(TEXT), oracles.Evidence(rows_equal={"summary": list_oracle.summary(TEXT)}))
    assert len(receipts.earned()) == start + 2


@pytest.mark.parametrize(
    ("result", "evidence", "message"),
    [
        (_result(_json()), oracles.Evidence(json_equal={"summary.items": 4}), "observed 3"),
        (
            _result(_json()),
            oracles.Evidence(json_equal={"@apm_paths": {}}),
            "@apm_paths: observed",
        ),
        (_result("not json"), oracles.Evidence(json_equal={"ok": True}), "unparseable"),
        (
            _result(_json().replace('"schema_version": 1', '"schema_version": 2')),
            oracles.Evidence(json_equal={"ok": True}),
            "unparseable: schema",
        ),
        (_result(_json()), oracles.Evidence(json_equal={"@nope": 1}), "unknown JSON view"),
        (_result(TEXT), oracles.Evidence(rows_equal={"rows": []}), "rows: observed"),
        (_result(TEXT), oracles.Evidence(rows_equal={"footer": []}), "footer: observed"),
        (
            _result(TEXT, stderr="[i] one\n[i] one\n"),
            oracles.Evidence(rows_equal={"stderr": ["[i] one"]}),
            "stderr: observed",
        ),
        (_result("no table"), oracles.Evidence(rows_equal={"rows": []}), "unparseable"),
        (_result(TEXT), oracles.Evidence(rows_equal={"nope": 1}), "unknown text view"),
    ],
)
def test_a_parsed_mismatch_fails_with_no_receipt(result, evidence, message: str) -> None:
    start = len(receipts.earned())
    with pytest.raises(AssertionError, match=message):
        _check(result, evidence)
    assert len(receipts.earned()) == start


def test_parsed_facts_need_a_cli_result() -> None:
    start = len(receipts.earned())
    with pytest.raises(AssertionError, match="parsed facts need a CLI result"):
        oracles.check_obligation(
            _CELL,
            strength="unit",
            evidence=oracles.Evidence(json_equal={"ok": True}, expected=1, observed=1),
        )
    assert len(receipts.earned()) == start


VERBOSE = TEXT.replace(
    "team-skills@v1.4.0\n  test-writer",
    "team-skills@v1.4.0\n    files: as installed\n  test-writer",
)


def test_sub_lines_attach_to_the_row_above() -> None:
    assert list_oracle.details(VERBOSE) == [
        (
            ("./.agents/skills", "pr-review", "skill", "project", "locked", "team-skills@v1.4.0"),
            ("files: as installed",),
        ),
        (
            (
                "./.agents/skills",
                "test-writer",
                "skill",
                "project",
                "modified",
                "team-skills@v1.4.0",
            ),
            (),
        ),
        (
            ("~/.x.json", "search", "MCP server", "user", "untracked", "no APM package"),
            ("runs: a local program (stdio)",),
        ),
    ]
    assert list_oracle.rows(VERBOSE) == list_oracle.rows(TEXT)


def test_an_empty_inventory_summary_has_only_zeros() -> None:
    empty = "[i] No copies from APM packages here.\n    0 untracked (no APM package).\n"
    assert set(list_oracle.summary(empty).values()) == {0}
    with pytest.raises(list_oracle.ListOutputError, match="bad summary clause"):
        list_oracle.summary("[+] 3 copies from APM packages checked: \n")


def test_apm_list_classifies_as_the_read_only_list_op() -> None:
    """The engine op table: apm list is op list (read-only); apm run --list is not."""
    from tests.lifecycle.oracles import operation_for

    for args in (("list",), ("list", "-f", "json"), ("list", "pdf", "-t", "copilot")):
        op = operation_for(args)
        assert (op.name, op.family, op.read_only, op.mutating) == ("list", "list", True, False)
    scripts = operation_for(("run", "--list"))
    assert (scripts.name, scripts.read_only) == ("run", False)


def test_i2_flags_a_repeated_list_that_prints_different_bytes(tmp_path: Path) -> None:
    """Negative control for the read-only I2 half: same tree and argv, other stdout."""
    from tests.lifecycle.oracles import Observation, _i2_read_only, operation_for
    from tests.utils.artifact_snapshot import ArtifactSnapshotSet

    (tmp_path / "f.md").write_text("x", encoding="utf-8")
    tree = ArtifactSnapshotSet.capture({"project": tmp_path})
    seen = Observation(None, tree, frozenset(), tmp_path, None)
    op = operation_for(("list",))
    argv = ("apm", "list", f"--probe-{tmp_path.name}")
    first = CommandResult(argv, 0, "one\n", "", tmp_path)
    assert _i2_read_only(seen, seen, first, op) is None
    assert _i2_read_only(seen, seen, first, op) == []
    other = CommandResult(argv, 0, "two\n", "", tmp_path)
    found = _i2_read_only(seen, seen, other, op)
    assert [(v.law, v.message) for v in found] == [("I2", "repeated list printed different output")]


def test_the_kept_status_is_an_additive_contract_row() -> None:
    """QL (#6985): `kept` joins the list JSON contract ADDITIVELY. Every schema-1 status
    word and copy count stays, in order, and only `kept` is added (schema_version 1)."""
    schema = json.loads((_FIXTURES.parent / "list.schema.json").read_text(encoding="utf-8"))
    status = schema["$defs"]["location"]["properties"]["status"]["enum"]
    before = ["locked", "personal", "modified", "missing", "orphaned"]
    before += ["edits not tracked", "untracked", "not checked"]
    assert [word for word in status if word != "kept"] == before
    assert status.count("kept") == 1
    counts = schema["$defs"]["copy_counts"]
    old_keys = ["total", "locked", "personal", "modified", "missing", "orphaned"]
    old_keys += ["edits_not_tracked", "untracked", "not_checked", "project_scope", "user_scope"]
    assert [key for key in counts["required"] if key != "kept"] == old_keys
    assert set(counts["properties"]) == {*old_keys, "kept"}
    assert all(counts["properties"][key] == {"type": "integer", "minimum": 0} for key in old_keys)
