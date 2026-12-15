"""Quality contract for the APMLifecycle escaped-defect learning ledger."""

from __future__ import annotations

import ast
import copy
import re
from pathlib import Path

import pytest

from scripts.lifecycle_ledger import read_ledger
from tests.lifecycle import fault_credit

_REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
_FAILURE_MODES = frozenset(
    {
        "auth",
        "cache",
        "cleanup",
        "idempotency",
        "observation",
        "outcome",
        "ownership",
        "portability",
        "reference",
        "routing",
        "transaction",
    }
)
RATCHET_TEST_SCOPE = "repository"


def _load_ledger() -> dict[str, object]:
    payload = read_ledger(_REPOSITORY_ROOT)
    assert isinstance(payload, dict)
    return payload


def _cites_issue(source: object) -> bool:
    return isinstance(source, str) and source.startswith("#") and source[1:].isdigit()


# Families a forward law may belong to; another family needs a QL ruling first.
_FORWARD_FAMILIES = ("list.", "outcome.format_", "consent.")


def _forward_problems(rows: list[dict]) -> list[str]:
    problems = []
    for row in rows:
        if "forward" not in row:
            continue
        if not _cites_issue(row["forward"]):
            problems.append(f"{row['id']}: forward must cite '#<issue>', not {row['forward']!r}")
        if not row["id"].startswith(_FORWARD_FAMILIES):
            problems.append(
                f"{row['id']}: a forward law outside {_FORWARD_FAMILIES} needs a ruling"
            )
    return problems


def _credit_problems(rows: list[dict], evidence: dict | None = None) -> list[str]:
    """Every credited law must carry executed fault evidence (#6315), never a forward too."""
    evidence = fault_credit.load_evidence() if evidence is None else evidence
    faults = fault_credit.load_faults()
    mutations = fault_credit.load_mutations()
    problems = []
    for row in rows:
        if "credit" not in row:
            continue
        law = row["id"]
        if "forward" in row:
            problems.append(f"{law}: a credited law cannot stay forward")
        problems += fault_credit.credit_problems(
            law, row["credit"], faults.get(law), evidence["laws"].get(law), mutations
        )
    return problems


def _defined_test_names(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith(
            "test_"
        ):
            names.add(node.name)
    return names


def test_lifecycle_bug_ledger_has_valid_taxonomy_and_unique_references() -> None:
    ledger = _load_ledger()

    assert ledger["schema_version"] == 1
    assert "not an issue-count census" in str(ledger["scope"])
    property_rows = ledger["property_catalog"]
    bug_rows = ledger["bugs"]
    known_gaps = ledger["known_gaps"]
    assert isinstance(property_rows, list)
    assert isinstance(bug_rows, list)
    assert isinstance(known_gaps, list)
    property_ids = [row["id"] for row in property_rows]
    assert len(property_ids) == len(set(property_ids))
    assert all(row["law"] for row in property_rows)
    phases = {row["phase"] for row in property_rows}
    assert phases
    assert phases <= {0, 1}
    assert {row["oracle_tier"] for row in property_rows} == {
        "open-world",
        "outcome",
        "semantic",
    }

    issues = [row["issue"] for row in bug_rows]
    assert issues == sorted(issues)
    assert len(issues) == len(set(issues))
    referenced_properties: set[str] = set()
    for row in bug_rows:
        assert row["summary"]
        assert set(row["failure_modes"]) <= _FAILURE_MODES
        assert row["failure_modes"]
        assert row["properties"]
        assert set(row["properties"]) <= set(property_ids)
        assert row["regression_tests"]
        referenced_properties.update(row["properties"])

    # A forward law is published before any escaped bug: it cites the issue that
    # states it and drops the field once a bug row references it.
    forward = {row["id"]: row["forward"] for row in property_rows if "forward" in row}
    assert _forward_problems(property_rows) == []
    assert not referenced_properties & set(forward), sorted(referenced_properties & set(forward))
    # A list law retires its forward on executed fault evidence instead of a bug row.
    credited = {row["id"] for row in property_rows if "credit" in row}
    assert _credit_problems(property_rows) == []
    assert not referenced_properties & credited, sorted(referenced_properties & credited)
    assert referenced_properties == set(property_ids) - set(forward) - credited
    gap_ids = [gap["id"] for gap in known_gaps]
    assert gap_ids
    assert len(gap_ids) == len(set(gap_ids))
    for gap in known_gaps:
        assert set(gap["properties"]) <= set(property_ids)
        assert gap["bounded_by"]
        assert gap["next_decision"]


def test_lifecycle_bug_ledger_regression_nodeids_exist() -> None:
    ledger = _load_ledger()
    defined_by_path: dict[Path, set[str]] = {}

    for row in ledger["bugs"]:
        for nodeid in row["regression_tests"]:
            path_text, separator, test_name = nodeid.partition("::")
            leaf_name = test_name.split("::")[-1]
            assert separator and leaf_name.startswith("test_"), f"Invalid test nodeid: {nodeid}"
            path = _REPOSITORY_ROOT / path_text
            assert path.is_file(), f"Missing regression test file: {path_text}"
            names = defined_by_path.setdefault(path, _defined_test_names(path))
            assert leaf_name in names, f"Missing regression test: {nodeid}"

    credits = [row["credit"]["test"] for row in ledger["property_catalog"] if "credit" in row]
    for nodeid in credits:
        path_text, separator, test_name = nodeid.partition("::")
        assert separator and test_name.startswith("test_"), f"Invalid credit nodeid: {nodeid}"
        assert test_name in _defined_test_names(_REPOSITORY_ROOT / path_text), nodeid

    for gap in ledger["known_gaps"]:
        path_text, separator, test_name = gap["bounded_by"].partition("::")
        assert separator and test_name.startswith("test_")
        path = _REPOSITORY_ROOT / path_text
        assert path.is_file()
        assert test_name in _defined_test_names(path)


def test_a_forward_law_must_cite_an_issue() -> None:
    assert _cites_issue("#5745")
    assert not any(map(_cites_issue, ("5745", "#", "#57a", "", None)))


def test_a_forward_law_outside_the_list_family_fails() -> None:
    """Mutation: a forward row on another family, or without an issue, is refused."""
    assert _forward_problems([{"id": "list.read_only", "forward": "#5745"}]) == []
    assert _forward_problems([{"id": "cache.new_law", "forward": "#5745"}]) == [
        f"cache.new_law: a forward law outside {_FORWARD_FAMILIES} needs a ruling"
    ]
    assert _forward_problems([{"id": "list.x", "forward": "5745"}]) == [
        "list.x: forward must cite '#<issue>', not '5745'"
    ]


# -- fault credits (#6315) ---------------------------------------------------------

_CREDITED_LAW = "list.target_is_filter"


def _credited_row() -> dict:
    rows = read_ledger(_REPOSITORY_ROOT)["property_catalog"]
    return copy.deepcopy(next(row for row in rows if row["id"] == _CREDITED_LAW))


def _evidence_with(change) -> dict:
    evidence = copy.deepcopy(fault_credit.load_evidence())
    change(evidence["laws"][_CREDITED_LAW])
    return evidence


def test_a_credit_with_executed_fault_evidence_is_accepted() -> None:
    row = _credited_row()
    assert "credit" in row and "forward" not in row, "precondition: the law is credited"
    assert _credit_problems([row]) == []


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (lambda law: law["result"].update(outcome="skipped"), "not red"),
        (
            lambda law: law["control"]["tests"].update(
                dict.fromkeys(law["control"]["tests"], "skipped")
            ),
            "was skipped",
        ),
        (lambda law: law["result"]["tests"].update({"x[skipped-case]": "skipped"}), "was skipped"),
        (lambda law: law["result"].update(tests={}), "recorded no test"),
        (lambda law: law["control"].update(outcome="failed"), "clean control did not pass"),
        (lambda law: law["result"]["red"].append("tests/x.py::test_other"), "unrelated red test"),
        (lambda law: law["result"]["red_at"].update(line="assert True"), "not at the step"),
        (lambda law: law["artifact"].update(kind="source", name="src/apm_cli"), "source-only"),
        (lambda law: law["fault"].update(applied=False), "never applied"),
        (
            # --maxfail=1: the control ran a later case the mutant never reached.
            lambda law: law["control"]["tests"].update({"x[later-case]": "passed"}),
            "never ran control case",
        ),
    ],
    ids=[
        "mutant-skipped",
        "control-skipped",
        "mutant-case-skipped",
        "mutant-no-tests",
        "control-red",
        "unrelated-test",
        "unrelated-step",
        "source-only",
        "unapplied",
        "mutant-stopped-early",
    ],
)
def test_a_credit_on_weak_evidence_is_refused(change, expected: str) -> None:
    problems = _credit_problems([_credited_row()], _evidence_with(change))
    assert any(expected in problem for problem in problems), problems


def test_a_credit_without_executed_evidence_is_refused() -> None:
    evidence = copy.deepcopy(fault_credit.load_evidence())
    del evidence["laws"][_CREDITED_LAW]
    problems = _credit_problems([_credited_row()], evidence)
    assert problems == [f"{_CREDITED_LAW}: no executed fault evidence (planned)"]


def test_a_credit_on_a_planned_mutation_is_refused() -> None:
    fault = fault_credit.load_faults()[_CREDITED_LAW]
    mutations = copy.deepcopy(fault_credit.load_mutations())
    mutations[fault["mutation"]]["status"] = "planned"
    record = fault_credit.load_evidence()["laws"][_CREDITED_LAW]
    credit = _credited_row()["credit"]
    problems = fault_credit.credit_problems(_CREDITED_LAW, credit, fault, record, mutations)
    assert problems == [f"{_CREDITED_LAW}: mutation {fault['mutation']} is planned, not live"]


@pytest.mark.parametrize("law", ["list.extra_files", "cache.new_law"])
def test_a_credit_outside_the_creditable_list_laws_is_refused(law: str) -> None:
    row = {**_credited_row(), "id": law}
    assert _credit_problems([row]) == [f"{law}: a fault credit cannot retire this law"]


def test_a_credited_law_cannot_stay_forward() -> None:
    row = {**_credited_row(), "forward": "#6315"}
    assert _credit_problems([row]) == [f"{_CREDITED_LAW}: a credited law cannot stay forward"]


# -- A bug fix names the promise it missed (BUG = PROMISE GAP) ---------------------
#
# Every changelog.d/<PR>.fixed.md has a bug row keyed by that PR (``issue`` or ``pr``)
# that says why the promise or oracle missed the case and how its negative control
# goes red. The one escape, for a CI or test-infra fix, is a closing
# ``<!-- ledger: n/a test-infra: <why> -->`` line.

_FRAGMENTS = _REPOSITORY_ROOT / "changelog.d"
_NOT_APPLICABLE = re.compile(r"^<!-- ledger: n/a(?: (.*?))? -->$", re.MULTILINE)
_REASONS = re.compile(r"test-infra: \S.*")
_PROMISE_FIELDS = ("why_missed", "negative_control")


def _row_problems(row: dict) -> list[str]:
    """Type problems of the promise-gap fields a bug row may carry."""
    problems = []
    if "pr" in row:
        prs = row["pr"] if isinstance(row["pr"], list) else [row["pr"]]
        if not prs or not all(type(pr) is int and pr > 0 for pr in prs):
            problems.append(f"{row['issue']}: pr must be a PR number or a list of them")
    for field in _PROMISE_FIELDS:
        if field in row and not (isinstance(row[field], str) and row[field].strip()):
            problems.append(f"{row['issue']}: {field} must be a non-empty string")
    return problems


def _unledgered_fixes(fragments: dict[str, str], rows: list[dict]) -> list[str]:
    """Each fixed fragment whose PR has no bug row naming the promise it missed."""
    rows_by_number: dict[int, list[dict]] = {}
    for row in rows:
        prs = row.get("pr", [])
        for number in {row["issue"], *(prs if isinstance(prs, list) else [prs])}:
            rows_by_number.setdefault(number, []).append(row)
    problems = []
    for name, text in sorted(fragments.items()):
        marker = _NOT_APPLICABLE.search(text)
        if marker is not None:
            if not _REASONS.fullmatch(marker.group(1) or ""):
                problems.append(f"{name}: 'ledger: n/a' needs 'test-infra: <why>'")
            continue
        pr = int(name.split(".", 1)[0])
        rows_for_pr = rows_by_number.get(pr, [])
        if not rows_for_pr:
            problems.append(f"{name}: no bug-ledger row has issue or pr {pr}")
        elif not any(all(row.get(field) for field in _PROMISE_FIELDS) for row in rows_for_pr):
            problems.append(f"{name}: the row for {pr} needs why_missed and negative_control")
    return problems


def test_bug_rows_type_their_promise_gap_fields() -> None:
    problems = [problem for row in _load_ledger()["bugs"] for problem in _row_problems(row)]
    assert problems == []


def test_every_fixed_fragment_names_the_promise_it_missed() -> None:
    fragments = {
        path.name: path.read_text(encoding="ascii") for path in _FRAGMENTS.glob("*.fixed.md")
    }
    problems = _unledgered_fixes(fragments, _load_ledger()["bugs"])
    assert problems == [], (
        "Add tests/fixtures/lifecycle_bug_ledger/bugs/<issue>.json with pr, why_missed and "
        "negative_control, or a '<!-- ledger: n/a test-infra: <why> -->' line: "
        f"{problems}"
    )


_FIX = "- A fix. (#7001)\n"
_ROW = {"issue": 7000, "pr": 7001, "why_missed": "the oracle", "negative_control": "mutation"}


def test_a_fixed_fragment_without_a_row_is_refused() -> None:
    assert _unledgered_fixes({"7001.fixed.md": _FIX}, []) == [
        "7001.fixed.md: no bug-ledger row has issue or pr 7001"
    ]
    assert _unledgered_fixes({"7001.fixed.md": _FIX}, [_ROW]) == []
    assert _unledgered_fixes({"7001.fixed.md": _FIX}, [{**_ROW, "issue": 7001}]) == []
    assert _unledgered_fixes({"7001.fixed.md": _FIX}, [{**_ROW, "pr": [6999, 7001]}]) == []


def test_a_row_missing_its_promise_gap_is_refused() -> None:
    for field in _PROMISE_FIELDS:
        row = {key: value for key, value in _ROW.items() if key != field}
        assert _unledgered_fixes({"7001.fixed.md": _FIX}, [row]) == [
            "7001.fixed.md: the row for 7001 needs why_missed and negative_control"
        ]
        assert _row_problems({**_ROW, field: " "}) == [f"7000: {field} must be a non-empty string"]
    assert _row_problems({**_ROW, "pr": "7001"}) == [
        "7000: pr must be a PR number or a list of them"
    ]
    assert _row_problems({**_ROW, "pr": []}) == ["7000: pr must be a PR number or a list of them"]
    assert _row_problems(_ROW) == []


def test_ledger_not_applicable_needs_an_accepted_reason() -> None:
    fragment = f"{_FIX}<!-- ledger: n/a test-infra: a flaky shard timeout -->\n"
    assert _unledgered_fixes({"7001.fixed.md": fragment}, []) == []
    for reason in ("", " a flake", " test-infra:", " because", " QL-held"):
        fragment = f"{_FIX}<!-- ledger: n/a{reason} -->\n"
        assert _unledgered_fixes({"7001.fixed.md": fragment}, []) == [
            "7001.fixed.md: 'ledger: n/a' needs 'test-infra: <why>'"
        ]
    bare = f"{_FIX}ledger: n/a test-infra: a flake\n"
    assert _unledgered_fixes({"7001.fixed.md": bare}, []) == [
        "7001.fixed.md: no bug-ledger row has issue or pr 7001"
    ]
