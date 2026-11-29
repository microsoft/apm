"""Every #5549 lockfile-compatibility promise is bound to a proving test.

The ``P-COMPAT`` family of ``tests/quality/promise-catalog.json`` encodes the
user promises of #5549 (section 3 promises 1-9, the CEO rulings D1/D2 and the
section 10 bot contract). An id is bound when a test module names it in a
``pytest.mark.promise(...)`` call (module ``pytestmark``, a decorator or a
``pytest.param`` mark) or a journey step lists it under ``promises:`` in
``tests/lifecycle/journeys/{consumer,producer,enterprise}/*.yaml``. Bindings
are derived from the sources on every run, never from a hand list.
"""

from __future__ import annotations

import ast
import json
from collections.abc import Iterable
from pathlib import Path

import pytest
import yaml

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-OWN-behavioral-test-taxonomy-classification"),
]

REPO_ROOT = Path(__file__).resolve().parents[2]
CATALOG = REPO_ROOT / "tests" / "quality" / "promise-catalog.json"
FAMILY = "P-COMPAT-"
JOURNEY_PERSONAS = ("consumer", "producer", "enterprise")


def _is_promise_mark(func: ast.expr) -> bool:
    return (
        isinstance(func, ast.Attribute)
        and func.attr == "promise"
        and isinstance(func.value, ast.Attribute)
        and func.value.attr == "mark"
    )


def module_bindings(source: str) -> set[str]:
    """String ids named by any ``pytest.mark.promise(...)`` call in *source*."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call) and _is_promise_mark(node.func):
            found.update(
                arg.value
                for arg in node.args
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str)
            )
    return found


def journey_bindings(document: object) -> set[str]:
    """String ids listed under step-level ``promises:`` of a journey document."""
    steps = document.get("steps") if isinstance(document, dict) else None
    found: set[str] = set()
    for step in steps or ():
        promises = step.get("promises") if isinstance(step, dict) else None
        if isinstance(promises, list):
            found.update(item for item in promises if isinstance(item, str))
    return found


def _test_modules(root: Path) -> Iterable[Path]:
    own = Path(__file__).resolve()
    for path in sorted((root / "tests").rglob("*.py")):
        if path.resolve() != own and "__pycache__" not in path.parts:
            yield path


def bindings(root: Path) -> dict[str, set[str]]:
    """Promise id -> the test modules and journey files that bind it."""
    bound: dict[str, set[str]] = {}
    for path in _test_modules(root):
        source = path.read_text(encoding="utf-8")
        if ".promise(" not in source:
            continue
        for promise in module_bindings(source):
            bound.setdefault(promise, set()).add(path.relative_to(root).as_posix())
    journeys = root / "tests" / "lifecycle" / "journeys"
    for persona in JOURNEY_PERSONAS:
        for path in sorted((journeys / persona).glob("*.yaml")):
            document = yaml.safe_load(path.read_text(encoding="utf-8"))
            for promise in journey_bindings(document):
                bound.setdefault(promise, set()).add(path.relative_to(root).as_posix())
    return bound


def compat_ids(catalog: dict) -> list[str]:
    return sorted(pid for pid in catalog["promises"] if pid.startswith(FAMILY))


def unbound(catalog: dict, bound: dict[str, set[str]]) -> list[str]:
    return [pid for pid in compat_ids(catalog) if not bound.get(pid)]


def _catalog() -> dict:
    return json.loads(CATALOG.read_text(encoding="utf-8"))


def test_every_compat_promise_is_bound_to_a_proving_test() -> None:
    catalog = _catalog()
    assert "P-COMPAT" in catalog["families"]
    assert compat_ids(catalog), "the catalog declares no P-COMPAT promise"
    missing = unbound(catalog, bindings(REPO_ROOT))
    assert not missing, "\n".join(
        f"[x] {pid} is bound by no test. Fix: name it in the pytest.mark.promise(...) of "
        "the module whose tests prove it, or under promises: of the journey step that does."
        for pid in missing
    )


def test_an_unbound_seeded_compat_promise_fails_the_gate() -> None:
    """Negative control: the gate reports an id no test names."""
    catalog = _catalog()
    bound = bindings(REPO_ROOT)
    seeded = {**catalog, "promises": {**catalog["promises"], "P-COMPAT-seeded-unbound": "x"}}
    assert set(unbound(seeded, bound)) == {*unbound(catalog, bound), "P-COMPAT-seeded-unbound"}


def test_bindings_are_read_from_marks_and_journey_steps() -> None:
    source = (
        "import pytest\n"
        'pytestmark = [pytest.mark.unit, pytest.mark.promise("P-COMPAT-a", "req-lk-014")]\n'
        '@pytest.mark.promise("P-COMPAT-b")\n'
        "def test_x(): ...\n"
        '@pytest.mark.parametrize("v", [pytest.param(1, marks=pytest.mark.promise("P-COMPAT-c"))])\n'
        "def test_y(v): ...\n"
        'NOT_A_MARK = "P-COMPAT-d"\n'
    )
    assert module_bindings(source) == {"P-COMPAT-a", "P-COMPAT-b", "P-COMPAT-c", "req-lk-014"}
    document = {
        "steps": [
            {"n": 1, "promises": ["P-COMPAT-e"]},
            {"n": 2, "diagnose": {"advice": "apm list", "promises": ["P-COMPAT-f"]}},
        ]
    }
    assert journey_bindings(document) == {"P-COMPAT-e"}
