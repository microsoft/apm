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
Agent config for ~/src/payments (project + user + system scope)
Harnesses: alpha, beta, gamma

  NAME           SCOPE    SOURCE                HARNESSES  STATE
Skills (2)
  pr-review      project  apm acme/team-skills  all        ok
  test-writer    project  apm acme/team-skills  all        modified
MCP servers (1)
  search         user     unrecorded: ~/.x.json  alpha      -

3 items in 3 locations: 2 managed by APM (1 ok, 1 modified), 1 not installed by APM
[>] Inspect the edit: apm view --file .agents/skills/test-writer/SKILL.md
[i] Not visible to APM: alpha cloud-managed requirements (apm list -v)
"""


def _result(stdout: str, stderr: str = "", code: int = 0) -> CommandResult:
    return CommandResult(("list",), code, stdout, stderr, Path("."))


def _json(name: str = "clean") -> str:
    return (_FIXTURES / f"{name}.json").read_text(encoding="utf-8")


def test_rows_are_cut_at_the_header_columns() -> None:
    assert list_oracle.header(TEXT) == ("NAME", "SCOPE", "SOURCE", "HARNESSES", "STATE")
    assert list_oracle.rows(TEXT) == [
        ("Skills", "pr-review", "project", "apm acme/team-skills", "all", "ok"),
        ("Skills", "test-writer", "project", "apm acme/team-skills", "all", "modified"),
        ("MCP servers", "search", "user", "unrecorded: ~/.x.json", "alpha", "-"),
    ]


def test_the_summary_line_parses_to_the_json_summary_shape() -> None:
    assert list_oracle.summary(TEXT) == {
        "items": 3,
        "locations": 3,
        "apm": {"ok": 1, "modified": 1, "missing": 0, "orphaned": 0, "unverifiable": 0},
        "not_apm": 1,
        "not_checked": 0,
    }
    all_ok = "2 items in 4 locations: 2 managed by APM (all ok)"
    assert list_oracle.summary(all_ok)["apm"]["ok"] == 2


def test_the_footer_is_every_line_after_the_summary_exact() -> None:
    assert list_oracle.footer(TEXT) == [
        "[>] Inspect the edit: apm view --file .agents/skills/test-writer/SKILL.md",
        "[i] Not visible to APM: alpha cloud-managed requirements (apm list -v)",
    ]
    assert list_oracle.footer(TEXT.replace("\n", "\r\n")) == list_oracle.footer(TEXT)


@pytest.mark.parametrize(
    "broken",
    [
        TEXT.replace("Skills (2)", "Skills (3)"),
        TEXT.replace("Skills (2)", "Skillz (2)"),
        TEXT.replace("  NAME ", "  NOM  "),
        TEXT.replace("(1 ok, 1 modified)", "(1 ok, 1 changed)"),
        TEXT.replace("(1 ok, 1 modified)", "(2 ok, 1 modified)"),
        TEXT.replace("1 not installed by APM", "1 foreign"),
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


VERBOSE = """\
  NAME           SCOPE    SOURCE                HARNESSES  STATE
Commands (1)
  review         project  apm acme/team-skills  alpha      ok
      .alpha/commands/review.md
      v1.4.0 @3f9c2ab1
Skills (1)
  pr-review      project  apm acme/team-skills  all        modified
      .agents/skills/pr-review/ differs from recorded hash

2 items in 2 locations: 2 managed by APM (1 ok, 1 modified)
"""


def test_verbose_details_attach_to_the_row_above() -> None:
    assert list_oracle.details(VERBOSE) == [
        (
            ("Commands", "review", "project", "apm acme/team-skills", "alpha", "ok"),
            (".alpha/commands/review.md", "v1.4.0 @3f9c2ab1"),
        ),
        (
            ("Skills", "pr-review", "project", "apm acme/team-skills", "all", "modified"),
            (".agents/skills/pr-review/ differs from recorded hash",),
        ),
    ]


def test_rows_refuse_a_verbose_detail_line() -> None:
    with pytest.raises(list_oracle.ListOutputError, match="use details"):
        list_oracle.rows(VERBOSE)


def test_an_empty_inventory_summary_has_no_clause() -> None:
    assert list_oracle.summary("0 items in 0 locations\n") == {
        "items": 0,
        "locations": 0,
        "apm": dict.fromkeys(list_oracle.APM_STATES, 0),
        "not_apm": 0,
        "not_checked": 0,
    }
    with pytest.raises(list_oracle.ListOutputError, match="has no clause"):
        list_oracle.summary("3 items in 3 locations\n")
