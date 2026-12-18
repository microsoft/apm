"""Tracking issues of every strict known cell and their recorded GitHub state (#4565).

A strict known cell is a lifecycle known cell (generated obligations, journey,
machine and scenario known cells, table-level machine and scenario rows, rule
cells) or any strict xfail in ``tests/``, whether a ``KnownFailure`` (kind
``bug`` or ``deferred-design``) or a raw mark.
A forward law of the lifecycle ledger (``forward: "#<issue>"``) is held to the
same rule: closing its issue forces a bug reference or its removal.

A strict known cell stays a known failure only while its tracking issue is
open. Reading issue state needs the network, so the gate
(``test_known_cells_cite_open_issues.py``) reads an offline snapshot,
``known_cell_issue_states.json``. Refresh it with gh after a cell or an issue
changes:

    python -m tests.quality.known_cell_issues --write

The snapshot only moves when someone runs ``--write``, so an issue closed on
GitHub would not trip it. ``--check-live`` reads the live state of every cited
issue in one batched GraphQL request (``gh api graphql``: ``GH_TOKEN`` or
``GITHUB_TOKEN`` in CI, the gh login locally)
and fails naming each known cell whose issue is closed:

    python -m tests.quality.known_cell_issues --check-live
"""

from __future__ import annotations

import ast
import functools
import importlib
import json
import pkgutil
import re
import subprocess
import sys
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING

import yaml

if TYPE_CHECKING:
    from tests.lifecycle.harness_ratchet import Ratchet

ROOT = Path(__file__).parents[2]
SNAPSHOT_PATH = Path(__file__).with_name("known_cell_issue_states.json")
GENERATED_PATH = Path(__file__).with_name("generated_obligations.json")
REPO = "microsoft/apm"
# GraphQL query -> the decoded response; tests pass a stub.
Transport = Callable[[str], Mapping]
# KnownFailure itself and the gate that exercises it declare no known cell.
_NOT_CELLS = frozenset(
    {"tests/lifecycle/known.py", "tests/quality/test_known_cells_cite_open_issues.py"}
)


def _machine_cells() -> Iterable[tuple[str, str]]:
    from tests.lifecycle import machines

    for info in pkgutil.iter_modules(machines.__path__):
        if not info.name.startswith(("test_", "_")):
            continue
        module = importlib.import_module(f"{machines.__name__}.{info.name}")
        for cell in getattr(module, "KNOWN_CELLS", ()):
            yield f"machine:{cell.cell_id}", cell.tracking


def _literal(node: ast.AST | None) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _keyword(call: ast.Call, name: str) -> ast.AST | None:
    return next((kw.value for kw in call.keywords if kw.arg == name), None)


def _is_xfail(func: ast.AST) -> bool:
    return (
        isinstance(func, ast.Attribute)
        and func.attr == "xfail"
        and isinstance(func.value, ast.Attribute)
        and func.value.attr == "mark"
    )


# Constructors of a strict known cell -> the positional index of its tracking issue.
# KnownFailure: tables and unit tests; Known / known_defect: scenarios (a scenario
# credit takes its tracking from a Known); KnownCell: machines.
_TRACKING_ARG = {"KnownFailure": 0, "Known": 0, "known_defect": 0, "KnownCell": 2}


def _constants(tree: ast.Module) -> dict[str, str]:
    """Module-level ``NAME = "text"`` constants, so ``Known(_ISSUE, ...)`` resolves.

    Only a name the module binds exactly once: a rebound constant has no one value
    (a cell built before the rebinding cites the first), so it stays unresolved.
    """
    found: dict[str, str] = {}
    for statement in tree.body:
        value = getattr(statement, "value", None)
        targets = statement.targets if isinstance(statement, ast.Assign) else []
        if isinstance(statement, ast.AnnAssign):
            targets = [statement.target]
        for target in targets:
            if isinstance(target, ast.Name) and _literal(value) is not None:
                found[target.id] = _literal(value)
    bound: dict[str, int] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store | ast.Del):
            bound[node.id] = bound.get(node.id, 0) + 1
    return {name: text for name, text in found.items() if bound.get(name) == 1}


def _tracking(call: ast.Call, index: int, constants: dict[str, str]) -> str | None:
    node = call.args[index] if len(call.args) > index else _keyword(call, "tracking")
    if isinstance(node, ast.Name):
        return constants.get(node.id, "")
    if node is None or (isinstance(node, ast.Constant) and node.value is None):
        return None
    return _literal(node) if _literal(node) is not None else ""


def static_cells(root: Path | None = None, base: Path = ROOT) -> dict[str, str]:
    """Strict known cells written in test source, by ``path:line`` (relative to *base*).

    Every constructor in ``_TRACKING_ARG`` and every raw strict xfail. A raw
    xfail's tracking is the ``#<n>`` its reason starts with; a tracking the scan
    cannot resolve to a literal is ``""``, which the gate rejects.
    """
    cells: dict[str, str] = {}
    for path in sorted((base / "tests" if root is None else root).rglob("*.py")):
        where = path.relative_to(base).as_posix()
        if where in _NOT_CELLS:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        constants = _constants(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
            if name in _TRACKING_ARG:
                tracking = _tracking(node, _TRACKING_ARG[name], constants)
                if tracking is not None:
                    cells[f"source:{where}:{node.lineno}"] = tracking
            elif _is_xfail(func):
                strict = _keyword(node, "strict")
                if isinstance(strict, ast.Constant) and strict.value is True:
                    reason = _literal(_keyword(node, "reason")) or ""
                    found = re.match(r"#\d+", reason)
                    cells[f"source:{where}:{node.lineno}"] = found.group(0) if found else ""
    return cells


def known_cells() -> dict[str, str]:
    """``{cell label: "#<issue>"}`` for every strict known cell of the test suite.

    The scan reads only committed files, so one process computes it once; each
    caller gets its own copy.
    """
    return dict(_known_cells())


@functools.cache
def _known_cells() -> dict[str, str]:
    from tests.lifecycle.generator.rules import RULE_CELL_KNOWN
    from tests.lifecycle.journeys.test_journeys import journey_files, load_journey

    cells: dict[str, str] = {}
    generated = json.loads(GENERATED_PATH.read_text(encoding="ascii"))["known_failing"]
    cells.update({f"generated:{key}": tracking for key, tracking in generated.items()})
    for path in journey_files():
        journey = load_journey(path)
        for cell in journey.get("known_cells") or ():
            cells[f"journey:{journey['id']}:{cell['id']}"] = str(cell["tracking"])
    cells.update(_machine_cells())
    cells.update({f"rule:{key}": tracking for key, (tracking, _) in RULE_CELL_KNOWN.items()})
    cells.update(static_cells())
    cells.update(forward_law_cells())
    cells.update(output_cells())
    from tests.lifecycle.harness_ratchet import load_ratchet

    cells.update(harness_cells(load_ratchet()))
    return dict(sorted(cells.items()))


def output_cells() -> dict[str, str]:
    """``{output:<id>: "#<issue>"}`` for every strict known output cell (``KNOWN_OUTPUT_CELLS``)."""
    from tests.utils.lifecycle_evidence import KNOWN_OUTPUT_CELLS

    ids = [cell.id for cell in KNOWN_OUTPUT_CELLS]
    duplicates = sorted({cell_id for cell_id in ids if ids.count(cell_id) > 1})
    if duplicates:
        raise ValueError(f"known output cells repeat an id: {duplicates}")
    return {f"output:{cell.id}": cell.issue for cell in KNOWN_OUTPUT_CELLS}


def forward_law_cells() -> dict[str, str]:
    """``{law:<id>: "#<issue>"}`` for every forward law of the lifecycle ledger.

    A forward law is published before any escaped bug and cites the issue that
    states it; it stays forward only while that issue is open, like a known cell.
    """
    from scripts.lifecycle_ledger import read_ledger

    rows = read_ledger(ROOT)["property_catalog"]
    return {f"law:{row['id']}": str(row["forward"]) for row in rows if "forward" in row}


def harness_cells(harness: Ratchet) -> dict[str, str]:
    """``{"harness:<cell>": "#<issue>"}`` for the strict known cells of a harness ratchet."""
    return {
        f"harness:{key}": tracking
        for section in (harness.known_failing, harness.required_known_failing)
        for key, tracking in section.items()
    }


def _module_value(path: Path, name: str) -> tuple[ast.AST | None, dict[str, str]]:
    """The literal a module binds *name* to at top level, and its string constants.

    :func:`_closed_world` has already refused any other reference shape.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    value = None
    for statement in tree.body:
        targets = statement.targets if isinstance(statement, ast.Assign) else []
        if isinstance(statement, ast.AnnAssign):
            targets = [statement.target]
        if any(isinstance(t, ast.Name) and t.id == name for t in targets):
            value = statement.value
    return value, _constants(tree)


# The cell tables known_cells() imports, and the literal each one is bound to.
_TABLES: dict[str, type[ast.AST]] = {
    "KNOWN_CELLS": ast.Tuple,
    "KNOWN_OUTPUT_CELLS": ast.Tuple,
    "RULE_CELL_KNOWN": ast.Dict,
}
_TABLE_OWNERS = {
    "KNOWN_OUTPUT_CELLS": "tests/utils/lifecycle_evidence.py",
    "RULE_CELL_KNOWN": "tests/lifecycle/generator/rules.py",
}
_READ_METHODS = frozenset({"get", "items", "keys", "values"})
# Code an owner module could build a table with; writes by name are caught as names.
_DYNAMIC = frozenset({"exec", "eval", "compile", "__import__"})


def _owns(where: str, name: str) -> bool:
    if name == "KNOWN_CELLS":
        folder, _, file = where.rpartition("/")
        return folder == "tests/lifecycle/machines" and file.startswith(("test_", "_"))
    return where == _TABLE_OWNERS[name]


def _binding_targets(tree: ast.Module, owned: set[str]) -> set[ast.AST]:
    """The one plain top-level literal binding of each table *tree* owns."""
    accepted: dict[str, ast.AST] = {}
    for statement in tree.body:
        targets = statement.targets if isinstance(statement, ast.Assign) else []
        if isinstance(statement, ast.AnnAssign):
            targets = [statement.target]
        if len(targets) != 1 or not isinstance(targets[0], ast.Name):
            continue
        name = targets[0].id
        if name in owned and name not in accepted:
            if isinstance(statement.value, _TABLES[name]):
                accepted[name] = targets[0]
    return set(accepted.values())


def _read_only(node: ast.AST, name: str, parents: Mapping[ast.AST, ast.AST]) -> bool:
    """Whether a load of table *name* sits in an accepted read-only position."""
    expr, parent = node, parents.get(node)
    while isinstance(parent, ast.IfExp) and parent.test is not expr:
        expr, parent = parent, parents.get(parent)
    if isinstance(parent, ast.For | ast.comprehension) and parent.iter is expr:
        return True
    if isinstance(parent, ast.Attribute) and parent.value is expr:
        call = parents.get(parent)
        return parent.attr in _READ_METHODS and isinstance(call, ast.Call) and call.func is parent
    # A tuple table is immutable: binding it whole to a plain name copies nothing mutable.
    return (
        _TABLES[name] is ast.Tuple
        and isinstance(parent, ast.Assign)
        and parent.value is expr
        and all(isinstance(target, ast.Name) for target in parent.targets)
    )


def _imported_path(statement: ast.ImportFrom, where: str) -> str:
    """The repository path of the module *statement* imports from, relative ones too."""
    if statement.level:
        package = where.split("/")[:-1]
        package = package[: len(package) - (statement.level - 1)]
        parts = [*package, *(statement.module.split(".") if statement.module else [])]
    else:
        parts = (statement.module or "").split(".")
    return "/".join(parts) + ".py"


def _owner_import(node: ast.alias, statement: ast.AST | None, where: str) -> bool:
    """The one accepted import of a table: ``from <its owner> import NAME``, unrenamed."""
    return (
        isinstance(statement, ast.ImportFrom)
        and node.asname in (None, node.name)
        and _owns(_imported_path(statement, where), node.name)
    )


def _reference_problems(tree: ast.Module, where: str) -> list[str]:
    owned = {name for name in _TABLES if _owns(where, name)}
    accepted = _binding_targets(tree, owned)
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    found = []
    for node in ast.walk(tree):
        line = f"{where}:{getattr(node, 'lineno', 0)}"
        if isinstance(node, ast.alias):
            if node.name == "*" and owned:
                found.append(f"{line}: a star import into a cell-table module")
            elif node.name in _TABLES and node.asname not in (None, node.name):
                found.append(f"{line}: {node.name} is imported under another name")
            elif (node.asname or node.name.split(".")[0]) in _TABLES and not _owner_import(
                node, parents.get(node), where
            ):
                bound = node.asname or node.name
                found.append(f"{line}: an import binds {bound} from outside its owner")
            continue
        if owned and isinstance(node, ast.Call) and getattr(node.func, "id", "") in _DYNAMIC:
            found.append(f"{line}: {node.func.id}() in a cell-table module")
            continue
        if owned and isinstance(node, ast.keyword) and node.arg in _TABLES:
            found.append(f"{line}: {node.arg} is passed by name")
            continue
        if isinstance(node, ast.Constant) and node.value in _TABLES:
            parent = parents.get(node)
            call = parent if isinstance(parent, ast.Call) else None
            dynamic = call is not None and getattr(call.func, "id", "") in {"setattr", "delattr"}
            # A dict key writes only in an owner (``globals().update({...})``).
            keyed = owned and isinstance(parent, ast.Dict)
            if dynamic or keyed or isinstance(parent, ast.Subscript):
                found.append(f"{line}: {node.value} is written by name")
            continue
        name = node.id if isinstance(node, ast.Name) else getattr(node, "attr", None)
        if not isinstance(node, ast.Name | ast.Attribute) or name not in _TABLES:
            continue
        if node in accepted:
            continue
        if not isinstance(node.ctx, ast.Load) or not _read_only(node, name, parents):
            found.append(
                f"{line}: {name} is used outside its one literal binding and read-only uses"
            )
    return found


def _closed_world(base: Path) -> None:
    """Refuse a tree whose cell tables only running code could read (fails H4 closed).

    The data reader allowlists shapes: in the owning module, one plain top-level
    literal binding; anywhere under ``tests/``, an unrenamed import from that owner and
    read-only loads (a loop or comprehension iterable, ``get``/``items``/``keys``/
    ``values``, a tuple bound whole to a name). Any other reference (a subscript store, ``+=``, ``update``,
    ``del``, a rebinding, ``globals()``, a star import) could change the table at run
    time, so it is refused rather than guessed.
    """
    problems: list[str] = []
    for path in sorted((base / "tests").rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        where = path.relative_to(base).as_posix()
        # An owner module is always read: a star import alone names no table.
        if any(_owns(where, name) for name in _TABLES) or any(name in text for name in _TABLES):
            problems += _reference_problems(ast.parse(text), where)
    if problems:
        raise ValueError("; ".join(problems[:5]))


def _argument(call: ast.Call, index: int, name: str, constants: dict[str, str]) -> str:
    node = call.args[index] if len(call.args) > index else _keyword(call, name)
    if isinstance(node, ast.Name) and node.id in constants:
        return constants[node.id]
    if _literal(node) is None:
        raise ValueError(f"{name} is not a string literal at line {call.lineno}")
    return _literal(node)


def _constructed(path: Path, name: str, kind: str, fields: tuple) -> list[tuple[str, str]]:
    """``(id, issue)`` of each *kind* call in the tuple a module assigns to *name*; a form
    data alone cannot read fails closed."""
    value, constants = _module_value(path, name)
    if value is None:
        return []
    if not isinstance(value, ast.Tuple):
        raise ValueError(f"{path.name}: {name} is not a literal tuple")
    found = []
    for item in value.elts:
        func = getattr(item, "func", None)
        called = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
        if not isinstance(item, ast.Call) or called != kind:
            raise ValueError(f"{path.name}: {name} holds something other than {kind}(...)")
        found.append(tuple(_argument(item, i, f, constants) for i, f in fields))
    return found


def tree_known_cells(base: Path) -> dict[str, str]:
    """``known_cells()`` for the files under *base*, read as data: nothing in *base* runs.

    The lander judges a tree that has not landed, with credentials, so this code (the
    trusted checkout's) parses that tree's JSON, YAML and Python source (by AST) instead
    of importing it. ``test_known_cell_closing`` holds it equal to
    ``known_cells()`` on every checkout.
    """
    from scripts.lifecycle_ledger import read_ledger
    from tests.lifecycle.harness_ratchet import load_ratchet
    from tests.lifecycle.journeys.test_journeys import PERSONAS

    tests = base / "tests"
    _closed_world(base)
    generated = json.loads((tests / "quality" / GENERATED_PATH.name).read_text(encoding="ascii"))[
        "known_failing"
    ]
    cells = {f"generated:{key}": tracking for key, tracking in generated.items()}
    for persona in PERSONAS:
        for path in sorted((tests / "lifecycle" / "journeys" / persona).glob("*.yaml")):
            journey = yaml.safe_load(path.read_text(encoding="ascii"))
            for cell in journey.get("known_cells") or ():
                cells[f"journey:{journey['id']}:{cell['id']}"] = str(cell["tracking"])
    for path in sorted((tests / "lifecycle" / "machines").glob("*.py")):
        if path.name.startswith(("test_", "_")):
            for cell_id, tracking in _constructed(
                path, "KNOWN_CELLS", "KnownCell", ((0, "cell_id"), (2, "tracking"))
            ):
                cells[f"machine:{cell_id}"] = tracking
    value, _ = _module_value(tests / "lifecycle" / "generator" / "rules.py", "RULE_CELL_KNOWN")
    if value is not None and not isinstance(value, ast.Dict):
        raise ValueError("rules.py: RULE_CELL_KNOWN is not a literal dict")
    rules = ast.literal_eval(value) if value is not None else {}
    cells.update({f"rule:{key}": tracking for key, (tracking, _) in rules.items()})
    cells.update(static_cells(base=base))
    rows = read_ledger(base)["property_catalog"]
    cells.update({f"law:{row['id']}": str(row["forward"]) for row in rows if "forward" in row})
    output = _constructed(
        tests / "utils" / "lifecycle_evidence.py",
        "KNOWN_OUTPUT_CELLS",
        "KnownOutputCell",
        ((0, "id"), (2, "issue")),
    )
    ids = [cell_id for cell_id, _ in output]
    duplicates = sorted({cell_id for cell_id in ids if ids.count(cell_id) > 1})
    if duplicates:
        raise ValueError(f"known output cells repeat an id: {duplicates}")
    cells.update({f"output:{cell_id}": issue for cell_id, issue in output})
    cells.update(harness_cells(load_ratchet(tests / "quality" / "harness_conformance.json")))
    unresolved = sorted(label for label, tracking in cells.items() if not tracking)
    if unresolved:
        raise ValueError(f"known cells whose tracking is no literal: {unresolved[:5]}")
    return dict(sorted(cells.items()))


def cited_issues(cells: dict[str, str] | None = None) -> list[int]:
    cells = known_cells() if cells is None else cells
    return sorted({int(t.lstrip("#")) for t in cells.values() if re.fullmatch(r"#\d+", t)})


def load_snapshot() -> dict[str, str]:
    return json.loads(SNAPSHOT_PATH.read_text(encoding="ascii"))["issues"]


def _fetch_state(number: int) -> str:
    out = subprocess.run(
        ["gh", "issue", "view", str(number), "--repo", REPO, "--json", "state", "-q", ".state"],
        check=True,
        capture_output=True,
        text=True,
    )
    return out.stdout.strip()


def live_query(numbers: Iterable[int], repo: str = REPO) -> str:
    """One GraphQL query that reads the state of every issue (or PR) in *numbers*."""
    owner, name = repo.split("/", 1)
    fields = " ".join(
        f"i{n}: issueOrPullRequest(number: {n}) {{ ... on Issue {{ state }} "
        f"... on PullRequest {{ state }} }}"
        for n in sorted(set(numbers))
    )
    return f'{{ repository(owner: "{owner}", name: "{name}") {{ {fields} }} }}'


def _gh_graphql(query: str) -> Mapping:
    """The decoded ``gh api graphql`` response, even when gh exits nonzero.

    gh exits nonzero for any GraphQL error, including a per-issue ``NOT_FOUND``
    that still returns ``data``; ``live_states`` classifies the errors. Only an
    undecodable reply is a transport failure here.
    """
    try:
        out = subprocess.run(
            ["gh", "api", "graphql", "-f", f"query={query}"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as error:
        raise RuntimeError(f"gh api graphql could not run: {error}") from error
    try:
        payload = json.loads(out.stdout)
    except ValueError as error:
        detail = out.stderr.strip() or out.stdout.strip()
        raise RuntimeError(f"gh api graphql failed ({out.returncode}): {detail}") from error
    if not isinstance(payload, dict):
        raise RuntimeError(f"gh api graphql returned {type(payload).__name__}, not an object")
    return payload


def _issue_not_found(error: object) -> bool:
    """A GraphQL error for one aliased issue lookup that does not exist."""
    if not isinstance(error, dict) or error.get("type") != "NOT_FOUND":
        return False
    path = error.get("path")
    return (
        isinstance(path, list)
        and len(path) == 2
        and path[0] == "repository"
        and re.fullmatch(r"i\d+", str(path[1])) is not None
    )


def live_states(numbers: Iterable[int], transport: Transport = _gh_graphql) -> dict[str, str]:
    """``{"<n>": "OPEN" | "CLOSED" | "MERGED" | "MISSING"}`` read live from GitHub.

    An issue that does not exist is ``MISSING``; any other GraphQL error
    (authorization, rate limit, a missing repository) is a RuntimeError.
    """
    numbers = sorted(set(numbers))
    if not numbers:
        return {}
    payload = transport(live_query(numbers))
    errors = [error for error in payload.get("errors") or () if not _issue_not_found(error)]
    found = (payload.get("data") or {}).get("repository")
    if errors or not isinstance(found, dict):
        raise RuntimeError(f"GitHub GraphQL error: {errors or payload.get('errors') or payload}")
    return {str(n): ((found.get(f"i{n}") or {}).get("state") or "MISSING") for n in numbers}


def closed_cells(cells: Mapping[str, str], states: Mapping[str, str]) -> dict[str, str]:
    """``{cell label: "#<n> (<state>)"}`` for every cell whose issue is not open."""
    return {
        label: f"{tracking} ({states.get(tracking.lstrip('#'), 'MISSING')})"
        for label, tracking in sorted(cells.items())
        if re.fullmatch(r"#\d+", tracking) and states.get(tracking.lstrip("#")) != "OPEN"
    }


def check_live(cells: Mapping[str, str] | None = None, transport: Transport = _gh_graphql) -> int:
    """Fail (1) when a known cell cites an issue that is no longer open on GitHub."""
    cells = known_cells() if cells is None else cells
    try:
        states = live_states(cited_issues(cells), transport)
    except (RuntimeError, OSError, ValueError) as error:
        print(f"[x] could not read issue state: {error}")
        return 2
    closed = closed_cells(cells, states)
    for label, issue in closed.items():
        print(
            f"[x] {label} cites {issue}: rerun the cell; flip it to required if it now "
            "passes (or re-key it to an open issue), then run "
            "'python -m tests.quality.known_cell_issues --write'"
        )
    if not closed:
        print(f"[+] {len(cells)} known cells cite {len(states)} open issues")
    return int(bool(closed))


def main(argv: list[str]) -> int:
    if "--check-live" in argv:
        return check_live()
    issues = {str(n): _fetch_state(n) for n in cited_issues()}
    if "--write" not in argv:
        stale = issues != load_snapshot()
        print("[x] snapshot is stale; run with --write" if stale else "[+] snapshot is current")
        return int(stale)
    data = {
        "description": (
            "GitHub state of every issue a strict known cell cites; regenerate with "
            "'python -m tests.quality.known_cell_issues --write'."
        ),
        "issues": issues,
    }
    SNAPSHOT_PATH.write_text(json.dumps(data, indent=2) + "\n", encoding="ascii")
    print(f"[+] {len(issues)} issues recorded")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
