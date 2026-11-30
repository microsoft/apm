"""A failure cell that claims the transaction promise must observe the whole state.

PROMISE: P-INV-I7 / P-LAW-transaction.failed_command_preserves_state -- a
command that fails or is refused preserves apm.yml, the lockfile and the
deployed files. A test module that marks either promise earns that credit only
when every test asserting a non-zero exit also observes full state through a
full-state helper (directly or through a module helper it calls), or drives the
command through ``Scenario.run`` (which applies I1-I9 on every step).

Why: #5579 and #5593 shipped inside the 0.39.3 train under modules that marked
the promise but compared apm.lock.yaml only, or no state at all
(PROMISE-GAPS-0393 section 2 item 3). Static (AST only), so it costs no CI time.

Ratchet: tests that already broke the rule when the gate landed are listed in
transaction_full_state_baseline.json. A new failure cell must comply; a listed
test that now complies must be removed from the baseline.
"""

from __future__ import annotations

import ast
import json
from collections.abc import Iterator
from pathlib import Path

import pytest

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-INV-I7", "P-LAW-transaction.failed_command_preserves_state"),
]

RATCHET_TEST_SCOPE = "repository"

REPO_ROOT = Path(__file__).resolve().parents[2]
BASELINE = Path(__file__).with_name("transaction_full_state_baseline.json")
SCANNED = ("tests/integration", "tests/lifecycle")
GUARDED = frozenset({"P-INV-I7", "P-LAW-transaction.failed_command_preserves_state"})
# Calls that CAPTURE full state (apm.yml, the lockfile and the deployed tree).
CAPTURES = frozenset(
    {
        "LifecycleStateSnapshot",
        "tree_bytes",
        "durable_tree",
        "ArtifactSnapshot",
        "ArtifactSnapshotSet",
        "capture_surfaces",
    }
)
# Calls that COMPARE full state before and after a step and raise on any difference.
COMPARERS = frozenset(
    {
        "_assert_same_lifecycle_state",
        "assert_unchanged",
        "assert_snapshot_set_unchanged",
        "check_cross_cutting",
        "run_failure_preserves_state",
    }
)
_EXIT_ATTRS = frozenset({"returncode", "exit_code"})


def _promises(nodes: list[ast.expr]) -> set[str]:
    ids: set[str] = set()
    for node in nodes:
        for sub in ast.walk(node):
            if (
                isinstance(sub, ast.Call)
                and isinstance(sub.func, ast.Attribute)
                and sub.func.attr == "promise"
            ):
                ids |= {
                    a.value
                    for a in sub.args
                    if isinstance(a, ast.Constant) and isinstance(a.value, str)
                }
    return ids


def _module_marks(tree: ast.Module) -> list[ast.expr]:
    return [
        n.value
        for n in tree.body
        if isinstance(n, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in n.targets)
    ]


def _is_exit(node: ast.expr) -> bool:
    if isinstance(node, ast.Attribute):
        return node.attr in _EXIT_ATTRS
    return isinstance(node, ast.Name) and node.id in _EXIT_ATTRS


def _nonzero(op: ast.cmpop, right: ast.expr) -> bool:
    if isinstance(right, ast.Constant) and type(right.value) is int:
        value = right.value
        return (
            (isinstance(op, ast.Eq) and value != 0)
            or (isinstance(op, ast.NotEq) and value == 0)
            or (isinstance(op, ast.Gt) and value >= 0)
            or (isinstance(op, ast.GtE) and value >= 1)
        )
    if isinstance(op, ast.In) and isinstance(right, (ast.Tuple, ast.Set, ast.List)):
        return any(isinstance(e, ast.Constant) and e.value != 0 for e in right.elts)
    return False


def asserts_nonzero_exit(func: ast.AST) -> bool:
    """True when *func* asserts that some command exits non-zero."""
    for node in ast.walk(func):
        if isinstance(node, ast.Compare) and _is_exit(node.left):
            if any(_nonzero(op, r) for op, r in zip(node.ops, node.comparators, strict=True)):
                return True
    return False


def _call_name(call: ast.Call) -> str | None:
    func = call.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        base = func.value
        if isinstance(base, ast.Name) and base.id in CAPTURES:
            return base.id
        return func.attr
    return None


def _calls(node: ast.AST) -> set[str]:
    return {name for n in ast.walk(node) if isinstance(n, ast.Call) and (name := _call_name(n))}


def _scenario_run(func: ast.AST) -> bool:
    """``scenario.run(...)`` / ``<x>.run(..., exit=N)``: Scenario.run applies I1-I9 on the step."""
    return any(
        isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "run"
        and (
            any(k.arg == "exit" for k in n.keywords)
            or (isinstance(n.func.value, ast.Name) and "scenario" in n.func.value.id)
        )
        for n in ast.walk(func)
    )


class _Module:
    """Which module helpers capture full state and which compare it (transitively)."""

    def __init__(self, helpers: dict[str, ast.AST]) -> None:
        self.helpers = helpers
        self._capturer: dict[str, bool] = {}
        self._comparer: dict[str, bool] = {}

    def captures(self, node: ast.AST) -> bool:
        names = _calls(node)
        return bool(names & CAPTURES) or any(
            self._helper(n, self._capturer, self.captures) for n in names
        )

    def compares(self, func: ast.AST) -> bool:
        names = _calls(func)
        if names & COMPARERS or _scenario_run(func):
            return True
        if any(self._helper(n, self._comparer, self.compares) for n in names):
            return True
        return self._asserted_compare(func)

    def _helper(self, name: str, memo: dict[str, bool], check) -> bool:
        if name not in self.helpers:
            return False
        if name not in memo:
            memo[name] = False  # recursion guard
            memo[name] = check(self.helpers[name])
        return memo[name]

    def _asserted_compare(self, func: ast.AST) -> bool:
        """An ``assert`` whose comparison involves a full-state capture (call or variable)."""
        captured: set[str] = set()
        for node in ast.walk(func):
            if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
                if self.captures(node.value):
                    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                    for target in targets:
                        captured |= {n.id for n in ast.walk(target) if isinstance(n, ast.Name)}
        for node in ast.walk(func):
            if not isinstance(node, ast.Assert):
                continue
            for comp in (n for n in ast.walk(node.test) if isinstance(n, ast.Compare)):
                if not any(isinstance(op, (ast.Eq, ast.NotEq)) for op in comp.ops):
                    continue
                operands = [comp.left, *comp.comparators]
                for operand in operands:
                    used = {n.id for n in ast.walk(operand) if isinstance(n, ast.Name)}
                    if used & captured or self.captures(operand):
                        return True
        return False


def _tests(tree: ast.Module) -> Iterator[tuple[str, ast.FunctionDef, list[ast.expr]]]:
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith(
            "test"
        ):
            yield node.name, node, node.decorator_list
        elif isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(
                    item, (ast.FunctionDef, ast.AsyncFunctionDef)
                ) and item.name.startswith("test"):
                    yield (
                        f"{node.name}::{item.name}",
                        item,
                        [*node.decorator_list, *item.decorator_list],
                    )


def violations_in(source: str, relpath: str) -> list[str]:
    """Each test of *source* that claims a guarded promise without full-state proof."""
    tree = ast.parse(source)
    module_ids = _promises(_module_marks(tree))
    helpers = {
        n.name: n
        for n in tree.body
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and not n.name.startswith("test")
    }
    module = _Module(helpers)
    found = []
    for name, func, decorators in _tests(tree):
        claimed = (module_ids | _promises(decorators)) & GUARDED
        if not claimed or not asserts_nonzero_exit(func):
            continue
        if not module.compares(func):
            found.append(
                f"{relpath}::{name} | marks {sorted(claimed)} and asserts a non-zero exit "
                "but never asserts full state unchanged. Fix: capture apm.yml, the "
                "lockfile and the deployed tree before and after (LifecycleStateSnapshot, "
                "durable_tree) and ASSERT them equal, or run the step through "
                "run_failure_preserves_state or Scenario.run."
            )
    return found


def _modules() -> Iterator[Path]:
    for root in SCANNED:
        yield from sorted((REPO_ROOT / root).rglob("test_*.py"))


def _violations() -> dict[str, str]:
    found: dict[str, str] = {}
    for path in _modules():
        relpath = path.relative_to(REPO_ROOT).as_posix()
        for line in violations_in(path.read_text(encoding="utf-8"), relpath):
            key, _, detail = line.partition(" | ")
            found[key] = detail
    return found


def test_transaction_promise_needs_a_full_state_oracle_on_every_failure_cell() -> None:
    grandfathered = set(json.loads(BASELINE.read_text(encoding="utf-8"))["grandfathered"])
    found = _violations()
    new = [f"[x] {key} {found[key]}" for key in sorted(set(found) - grandfathered)]
    stale = [
        f"[x] {key} now observes full state. Fix: remove it from {BASELINE.name}."
        for key in sorted(grandfathered - set(found))
    ]
    assert not new + stale, "\n".join(new + stale)


_MARKED = 'import pytest\n\npytestmark = [pytest.mark.promise("P-INV-I7")]\n\n'


@pytest.mark.parametrize(
    ("body", "flagged"),
    [
        pytest.param(
            "def test_x(r, lock):\n    assert r.returncode == 1\n    assert lock.read_bytes() == b''\n",
            True,
            id="lock-bytes-only",
        ),
        pytest.param("def test_x(r):\n    assert r.returncode != 0\n", True, id="no-state-at-all"),
        pytest.param(
            "def test_x(r, root):\n    before = tree_bytes(root)\n"
            "    assert r.returncode == 1\n    assert tree_bytes(root) == before\n",
            False,
            id="tree-bytes",
        ),
        pytest.param(
            "def _state(root):\n    return LifecycleStateSnapshot.capture(root)\n\n"
            "def _same(root, before):\n    assert _state(root) == before\n\n"
            "def test_x(r, root):\n    before = _state(root)\n"
            "    assert r.returncode == 1\n    _same(root, before)\n",
            False,
            id="through-module-helpers",
        ),
        pytest.param(
            "def _state(root):\n    return LifecycleStateSnapshot.capture(root)\n\n"
            "def test_x(r, root):\n    _state(root)\n    assert r.returncode == 1\n",
            True,
            id="helper-captures-only",
        ),
        pytest.param(
            "def test_x(scenario):\n    scenario.run('install', exit=1)\n",
            False,
            id="scenario-run",
        ),
        pytest.param("def test_x(r):\n    assert r.returncode == 0\n", False, id="success-only"),
        pytest.param(
            "def test_x(r, root):\n    before = LifecycleStateSnapshot.capture(root)\n"
            "    assert r.returncode == 1\n",
            True,
            id="capture-without-compare",
        ),
        pytest.param(
            "def test_x(r, root):\n    before = tree_bytes(root)\n"
            "    assert r.returncode == 1\n    same = tree_bytes(root) == before\n",
            True,
            id="compare-not-asserted",
        ),
        pytest.param(
            "def test_x(r, root):\n    import_only = LifecycleStateSnapshot\n"
            "    assert r.returncode == 1\n",
            True,
            id="name-only",
        ),
        pytest.param(
            "def test_x(r, root):\n    run_failure_preserves_state(r, 'install')\n"
            "    assert r.returncode == 1\n",
            False,
            id="raising-helper",
        ),
    ],
)
def test_the_gate_flags_only_failure_cells_without_full_state(body: str, flagged: bool) -> None:
    assert bool(violations_in(_MARKED + body, "t.py")) is flagged


def test_the_gate_ignores_modules_that_do_not_claim_the_promise() -> None:
    source = 'import pytest\n\npytestmark = [pytest.mark.promise("P-INV-I2")]\n\n'
    assert not violations_in(source + "def test_x(r):\n    assert r.returncode == 1\n", "t.py")
