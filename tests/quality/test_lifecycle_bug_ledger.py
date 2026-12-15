"""Quality contract for the APMLifecycle escaped-defect learning ledger."""

from __future__ import annotations

import ast
import re
from collections.abc import Iterable
from pathlib import Path

import pytest

from scripts.lifecycle_ledger import read_ledger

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
# ``team.`` (QL ruling on #6601, Refs #5955): each such law must be bounded by a
# live strict known-failure cell (see the bounded-family test below).
_FORWARD_FAMILIES = ("list.", "outcome.format_", "consent.", "team.")
_BOUNDED_FORWARD_FAMILIES = ("team.",)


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
    assert referenced_properties == set(property_ids) - set(forward)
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
    assert _forward_problems([{"id": "team.harness_receives", "forward": "#5955"}]) == []
    assert _forward_problems([{"id": "cache.new_law", "forward": "#5745"}]) == [
        f"cache.new_law: a forward law outside {_FORWARD_FAMILIES} needs a ruling"
    ]
    assert _forward_problems([{"id": "list.x", "forward": "5745"}]) == [
        "list.x: forward must cite '#<issue>', not '5745'"
    ]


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


def _is_known_failure(node: ast.AST | None) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "KnownFailure"
    )


def _known_failure_names(nodes: Iterable[ast.AST]) -> set[str]:
    """Names bound to ``KnownFailure(...)`` by plain assignments among *nodes*."""
    return {
        target.id
        for node in nodes
        if isinstance(node, ast.Assign) and _is_known_failure(node.value)
        for target in node.targets
        if isinstance(target, ast.Name)
    }


def _is_strict_mark(
    node: ast.AST | None,
    known: set[str],
    helpers: dict[str, ast.FunctionDef],
) -> bool:
    """Whether *node* evaluates to a strict known-failure mark:
    ``pytest.mark.xfail(strict=True)``, ``KnownFailure(...).mark()`` (always strict,
    tests/lifecycle/known.py), ``NAME.mark()`` on a KnownFailure, or a call to a
    helper whose every ``return`` is one of those."""
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Attribute) and func.attr == "xfail":
        return any(
            k.arg == "strict" and isinstance(k.value, ast.Constant) and k.value.value is True
            for k in node.keywords
        )
    if isinstance(func, ast.Attribute) and func.attr == "mark" and not node.args:
        owner = func.value
        return _is_known_failure(owner) or (isinstance(owner, ast.Name) and owner.id in known)
    if isinstance(func, ast.Name) and func.id in helpers:
        helper = helpers[func.id]
        local = known | _known_failure_names(ast.walk(helper))
        returns = [n for n in ast.walk(helper) if isinstance(n, ast.Return)]
        return bool(returns) and all(_is_strict_mark(n.value, local, {}) for n in returns)
    return False


def _bounded_by_strict_known_failure(nodeid: str, source: str | None = None) -> bool:
    path_text, _, test_name = nodeid.partition("::")
    path = _REPOSITORY_ROOT / path_text
    if source is None:
        if not path.is_file():
            return False
        source = path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(path))
    functions = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
    known = _known_failure_names(tree.body)
    test = functions.get(test_name.split("::")[-1])
    if test is None or _skipped_module(tree.body):
        return False
    decorators = test.decorator_list
    return not any(map(_is_unconditional_skip, decorators)) and any(
        _is_strict_mark(decorator, known, functions) for decorator in decorators
    )


def _is_unconditional_skip(node: ast.AST) -> bool:
    """``pytest.mark.skip``, ``pytest.mark.skip(...)`` or ``pytest.mark.skipif(True, ...)``:
    a cell that never runs never turns loud, whatever other mark it carries."""
    call = node if isinstance(node, ast.Call) else None
    func = call.func if call is not None else node
    if not isinstance(func, ast.Attribute):
        return False
    if func.attr == "skip":
        return True
    return (
        func.attr == "skipif"
        and call is not None
        and bool(call.args)
        and isinstance(call.args[0], ast.Constant)
        and call.args[0].value is True
    )


def _skipped_module(body: list[ast.stmt]) -> bool:
    """A module-wide ``pytestmark`` that skips unconditionally voids every cell."""
    return any(
        _is_unconditional_skip(node)
        for statement in body
        if isinstance(statement, ast.Assign | ast.AnnAssign)
        and any(
            isinstance(t, ast.Name) and t.id == "pytestmark"
            for t in (
                statement.targets if isinstance(statement, ast.Assign) else [statement.target]
            )
        )
        and statement.value is not None
        for node in ast.walk(statement.value)
    )


def test_every_bounded_forward_law_has_a_live_strict_known_failure() -> None:
    """A team.* forward law is never unbound: a strict-xfail cell turns loud when it ships."""
    ledger = _load_ledger()
    laws = {
        row["id"]
        for row in ledger["property_catalog"]
        if "forward" in row and row["id"].startswith(_BOUNDED_FORWARD_FAMILIES)
    }
    cells: dict[str, list[str]] = {}
    for gap in ledger["known_gaps"]:
        for law in gap["properties"]:
            cells.setdefault(law, []).append(gap["bounded_by"])

    unbound = sorted(
        law for law in laws if not any(map(_bounded_by_strict_known_failure, cells.get(law, [])))
    )
    assert unbound == []
    # Negative control: a cell without a strict xfail never bounds a law.
    this_cell = "tests/quality/test_lifecycle_bug_ledger.py::" + (
        test_every_bounded_forward_law_has_a_live_strict_known_failure.__name__
    )
    assert not _bounded_by_strict_known_failure(this_cell)


_HELPER_CELL = """
import pytest
from tests.lifecycle.known import KnownFailure

_MODULE_KNOWN = KnownFailure("#1", "r", "m")


def _breaks(m):
    known = KnownFailure("#1", "r", m)
    {ret}


@{decorator}
def test_cell():
    pass
"""


@pytest.mark.parametrize(
    ("ret", "decorator", "bounded"),
    [
        ("return known.mark()", '_breaks("m")', True),
        ("return KnownFailure('#1', 'r', m).mark()", '_breaks("m")', True),
        ("return pytest.mark.xfail(strict=True)", '_breaks("m")', True),
        ("return known.mark()", "_MODULE_KNOWN.mark()", True),
        ("return pytest.mark.skip(reason=m)", '_breaks("m")', False),
        ("return pytest.mark.xfail(reason=m)", '_breaks("m")', False),
        ("return lambda f: f", '_breaks("m")', False),
        ("pass", '_breaks("m")', False),
        ("return known.mark()", "pytest.mark.skip", False),
        ("return known.mark()", '_breaks("m")\n@pytest.mark.skip(reason="x")', False),
        ("return known.mark()", "_MODULE_KNOWN.mark()\n@pytest.mark.skip", False),
        ("return known.mark()", '_breaks("m")\n@pytest.mark.skipif(True, reason="x")', False),
        ("return known.mark()", '_breaks("m")\n@pytest.mark.skipif(False, reason="x")', True),
    ],
)
def test_a_helper_bounds_a_law_only_when_every_return_is_a_strict_mark(
    ret: str, decorator: str, bounded: bool
) -> None:
    """A helper that builds a KnownFailure but returns a skip or no-op never bounds."""
    source = _HELPER_CELL.format(ret=ret, decorator=decorator)
    assert _bounded_by_strict_known_failure("cell.py::test_cell", source) is bounded


def test_a_module_wide_skip_voids_every_strict_mark() -> None:
    source = _HELPER_CELL.format(ret="return known.mark()", decorator='_breaks("m")')
    assert _bounded_by_strict_known_failure("cell.py::test_cell", source)
    skipped = source + '\npytestmark = [pytest.mark.integration, pytest.mark.skip(reason="x")]\n'
    assert not _bounded_by_strict_known_failure("cell.py::test_cell", skipped)
