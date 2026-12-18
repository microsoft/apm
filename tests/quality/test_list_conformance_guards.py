"""Static gates of the apm list conformance witnesses (#5754; QL C1, C6; rule S137).

PROMISE: P-LAW-list.json_contract -- every apm list -f json outcome validates
against the published schema (source: tests/lifecycle/list_contract/list.schema.json).

- S137: no test bound to an HC-LIST or P-LAW-list promise asserts a pattern or a
  substring over CLI output; positive oracles go through ``Evidence(json_equal=...,
  rows_equal=...)``. Only absence checks (``not in``) are allowed.
- C6: a cloned registry entry gets its LIST cells and its witness parameters from
  data alone, with no test edit.
- Every LIST promise and law names a mutation in ``tests/lifecycle/mutations/list.yaml``.
- The published schema accepts the four outcome fixtures and refuses drift.
"""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
import yaml

from apm_cli.integration.targets import KNOWN_TARGETS
from tests.lifecycle import harness_contract as contract
from tests.lifecycle import list_oracle
from tests.quality.test_harness_conformance import _harness_literals

RATCHET_TEST_SCOPE = "repository"

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-LAW-list.json_contract", "P-COMPAT-harness-conformance"),
]

_ROOT = Path(__file__).resolve().parents[2]
_WITNESS_MODULE = "tests/lifecycle/scenarios/test_list_conformance.py"
# Every module that holds HC-LIST witnesses (the reader promises live in the second).
_WITNESS_MODULES = (_WITNESS_MODULE, "tests/lifecycle/scenarios/test_list_readers_conformance.py")
_MUTATIONS = _ROOT / "tests/lifecycle/mutations/list.yaml"
_FIXTURES = _ROOT / "tests/lifecycle/list_contract/fixtures"
_BOUND_MARKERS = ("HC-LIST-", "P-LAW-list.")
_OUTPUT_ATTRS = frozenset({"stdout", "stderr", "output"})
_SUBSTRING_CALLS = frozenset({"find", "index", "count", "startswith", "endswith"})


# -- S137: structured oracles only ---------------------------------------------


def _is_output(node: ast.AST) -> bool:
    """``x.stdout`` / ``x.stderr`` / ``x.output``, also behind ``.lower()`` and similar calls.

    ``x.stdout.splitlines()`` yields the exact lines, so ``line in`` it is a full-line
    comparison (S137 item 1). That holds only on the raw stream, optionally after the
    CRLF normalization ``.replace("\\r\\n", "\\n")``; any other transform (case
    folding, stripping) before ``.splitlines()`` stays a red.
    """
    if _is_exact_lines(node):
        return False
    while isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        node = node.func.value
    return isinstance(node, ast.Attribute) and node.attr in _OUTPUT_ATTRS


def _is_stream(node: ast.AST) -> bool:
    return isinstance(node, ast.Attribute) and node.attr in _OUTPUT_ATTRS


def _is_crlf_normalized(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "replace"
        and [ast.literal_eval(arg) for arg in node.args if isinstance(arg, ast.Constant)]
        == ["\r\n", "\n"]
        and _is_stream(node.func.value)
    )


def _is_exact_lines(node: ast.AST) -> bool:
    """``<stream>.splitlines()``, or after the CRLF normalization only."""
    if not (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "splitlines"
    ):
        return False
    inner = node.func.value
    return _is_stream(inner) or _is_crlf_normalized(inner)


def oracle_violations(source: str, name: str) -> list[str]:
    """S137 hits in one module: regex use, output_matches, positive substring tests on output."""
    hits: list[str] = []
    for node in ast.walk(ast.parse(source)):
        where = f"{name}:{getattr(node, 'lineno', 0)}"
        if isinstance(node, ast.Import) and any(alias.name == "re" for alias in node.names):
            hits.append(f"{where}: imports re")
        elif isinstance(node, ast.ImportFrom) and node.module == "re":
            hits.append(f"{where}: imports from re")
        elif isinstance(node, ast.keyword) and node.arg == "output_matches":
            hits.append(f"{where}: Evidence(output_matches=...)")
        elif isinstance(node, ast.Compare):
            for op, right in zip(node.ops, node.comparators, strict=True):
                if isinstance(op, ast.In) and _is_output(right):
                    hits.append(f"{where}: positive substring test on CLI output")
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in _SUBSTRING_CALLS
            and _is_output(node.func.value)
        ):
            hits.append(f"{where}: .{node.func.attr}() on CLI output")
    return hits


def _bound_modules() -> dict[str, str]:
    """Every tests/ Python module that names an HC-LIST or P-LAW-list promise."""
    out: dict[str, str] = {}
    for path in sorted((_ROOT / "tests").rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if any(marker in text for marker in _BOUND_MARKERS):
            out[path.relative_to(_ROOT).as_posix()] = text
    return out


def test_list_witnesses_use_structured_oracles_only() -> None:
    modules = _bound_modules()
    assert _WITNESS_MODULE in modules, "precondition: the witness module is scanned"
    hits = [hit for name, text in modules.items() for hit in oracle_violations(text, name)]
    assert hits == [], "S137: compare parsed structures (list_oracle views):\n" + "\n".join(hits)


@pytest.mark.parametrize(
    "planted",
    [
        "import re\nassert re.search(r'ok', result.stdout)\n",
        "from re import search\n",
        "check(evidence=Evidence(output_matches=('ok',)))\n",
        "assert 'ok' in result.stdout\n",
        "assert 'ok' in result.stderr.lower()\n",
        "assert result.output.count('ok') == 1\n",
        "assert '[i] one' in result.stderr.lower().splitlines()\n",
        "assert '[i] one' in result.stdout.strip().splitlines()\n",
        "assert '[i] one' in result.stdout.replace('x', 'y').splitlines()\n",
    ],
)
def test_the_static_guard_is_red_on_a_planted_pattern_oracle(planted: str) -> None:
    assert oracle_violations(planted, "planted.py"), planted


@pytest.mark.parametrize(
    "allowed",
    [
        "assert canary not in result.stdout\n",
        "assert '[!] exact line' in result.stdout.splitlines()\n",
        "assert '[i] one' in result.stderr.replace('\\r\\n', '\\n').splitlines()\n",
    ],
)
def test_the_static_guard_allows_absence_and_exact_line_checks(allowed: str) -> None:
    assert oracle_violations(allowed, "ok.py") == []


@pytest.mark.parametrize(
    "module",
    [
        "tests/lifecycle/list_oracle.py",
        "tests/lifecycle/scenarios/_list_kit.py",
        "tests/lifecycle/scenarios/test_list_laws.py",
        "tests/lifecycle/scenarios/test_list_readers_conformance.py",
        "tests/lifecycle/machines/_list_observation.py",
        _WITNESS_MODULE,
    ],
)
def test_list_code_names_no_harness(module: str) -> None:
    tree = ast.parse((_ROOT / module).read_text(encoding="utf-8"))
    literals = _harness_literals()
    hits = sorted(
        f"{module}:{node.lineno}: {node.value!r}"
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in literals
    )
    assert not hits, "list witnesses read the registry, never a harness name:\n" + "\n".join(hits)


# -- C6: a cloned target gets LIST cells and witness parameters from data alone --

_NAME_KEYED = frozenset(
    {
        contract.REGISTRY_MCP_ADAPTER,
        contract.REGISTRY_NATIVE_PLUGIN_HARNESS,
        contract.REGISTRY_AGENT_PLUGIN_HOST,
    }
)


def _pure(item: contract.Promise) -> bool:
    """The predicate reads only the profile and the reader record, both cloned here."""
    return not set(item.fields) & _NAME_KEYED


# The clone joins the registry as data in a child process: the target table and,
# when present, the reader-record table (read-only mappings in-process).
_REGISTER_CLONE = """
import dataclasses, sys, types
from apm_cli.integration import targets
source, clone = sys.argv[1:3]
profile = targets.KNOWN_TARGETS[source]
capability = dataclasses.replace(profile.capability, name=clone)
targets.KNOWN_TARGETS[clone] = dataclasses.replace(profile, capability=capability)
import pathlib
import apm_cli
# Absent before the readers land; once the module exists, an import error fails loud.
if (pathlib.Path(apm_cli.__file__).parent / "lens" / "readers" / "records.py").is_file():
    from apm_cli.lens.readers import records
    assert source in records.READERS, f"no reader record for {source}"
    records.READERS = types.MappingProxyType({**records.READERS, clone: records.READERS[source]})
"""

_CELLS = _REGISTER_CLONE + textwrap.dedent(
    """
    import json
    from tests.lifecycle import harness_contract as contract
    def cells(target):
        return sorted(
            [item.id, scope]
            for item in contract.LIST_PROMISES
            for scope in contract.SCOPES
            if contract.applies(item, targets.KNOWN_TARGETS[target], scope)[0]
            is contract.Verdict.APPLIES
        )
    print(json.dumps({"source": cells(source), "clone": cells(clone)}))
    """
)


def _child(script: str, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-c", script, *args],
        cwd=_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )


def test_a_cloned_target_gets_every_list_cell_from_data() -> None:
    """C6 (a): the clone's LIST cells equal the source's, from registry data alone."""
    source = sorted(KNOWN_TARGETS)[0]
    child = _child(_CELLS, source, f"{source}-clone")
    assert child.returncode == 0, child.stderr[-2000:]
    cells = {
        side: [cell for cell in found if _pure(contract.promise(cell[0]))]
        for side, found in json.loads(child.stdout.splitlines()[-1]).items()
    }
    assert cells["source"], "precondition: the source target has LIST cells"
    assert cells["clone"] == cells["source"]


_COLLECT = _REGISTER_CLONE + textwrap.dedent(
    """
    import pytest
    sys.exit(pytest.main(["--collect-only", "-q", "-p", "no:cacheprovider", "-p", "no:xdist",
                          "-p", "no:randomly", *sys.argv[3:]]))
    """
)


def _witness_functions() -> dict[str, str]:
    """HC-LIST promise id -> ``<module>::<witness function>`` across the witness modules."""
    out = {}
    for module in _WITNESS_MODULES:
        tree = ast.parse((_ROOT / module).read_text(encoding="utf-8"))
        names = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
        for item in contract.LIST_PROMISES:
            function = "test_" + item.id.lower().replace("-", "_").replace(".", "_")
            if function in names:
                assert item.id not in out, f"{item.id} has witnesses in two modules"
                out[item.id] = f"{module}::{function}"
    return out


def test_every_live_list_promise_has_a_witness() -> None:
    witnessed = _witness_functions()
    live = [p.id for p in contract.LIST_PROMISES if p.status == contract.LIVE]
    assert [p for p in live if p not in witnessed] == []


def test_a_cloned_target_parametrizes_every_list_witness() -> None:
    """C6 (b): collection parametrizes each witness over the clone, with no source edit."""
    source = sorted(KNOWN_TARGETS)[0]
    clone = f"{source}-clone"
    env = {**os.environ, "HC_DISCOVER": "1"}
    collected = _child(_COLLECT, source, clone, *_WITNESS_MODULES, env=env)
    assert collected.returncode == 0, collected.stdout[-2000:] + collected.stderr[-2000:]
    nodes = {line.strip() for line in collected.stdout.splitlines()}
    witnessed = _witness_functions()
    assert witnessed, "precondition: at least one LIST witness"
    expected = {
        f"{witnessed[item.id]}[{clone}-{scope}]"
        for item in contract.LIST_PROMISES
        if item.id in witnessed
        for scope in item.scopes
        if contract.applies(item, KNOWN_TARGETS[source], scope)[0] is contract.Verdict.APPLIES
    }
    assert expected, "precondition: the clone applies to a witnessed promise"
    assert sorted(expected - nodes) == []


# -- mutations ---------------------------------------------------------------------


def _mutations() -> list[dict]:
    data = yaml.safe_load(_MUTATIONS.read_text(encoding="utf-8"))
    assert data["schema_version"] == 1
    return data["mutations"]


def _list_laws() -> set[str]:
    catalog = json.loads((_ROOT / "tests/quality/promise-catalog.json").read_text("utf-8"))
    return {key for key in catalog["promises"] if key.startswith("P-LAW-list.")}


def test_every_list_promise_and_law_names_a_mutation() -> None:
    rows = _mutations()
    ids = [row["id"] for row in rows]
    assert len(ids) == len(set(ids))
    wanted = {p.id for p in contract.LIST_PROMISES} | _list_laws()
    assert sorted(wanted - {row["promise"] for row in rows}) == []
    assert sorted({row["promise"] for row in rows} - wanted) == []
    for row in rows:
        assert set(row) == {"id", "promise", "owner", "breaks", "red", "red_cells", "status"}, row
        assert row["red_cells"] in ("every-applicable", "canary-pair"), row
        assert row["status"] in ("planned", "live"), row
        path, _, symbol = row["owner"].partition("::")
        assert path.startswith("src/apm_cli/") and path.endswith(".py") and symbol, row
        assert all(str(value).isascii() and str(value).strip() for value in row.values()), row


def test_a_live_mutation_names_an_existing_owner_symbol() -> None:
    for row in _mutations():
        # A law row is a fault target (#6315): its owner must resolve even while planned.
        if row["status"] != "live" and not row["promise"].startswith("P-LAW-list."):
            continue
        path, _, symbol = row["owner"].partition("::")
        tree = ast.parse((_ROOT / path).read_text(encoding="utf-8"))
        defined = {
            node.name
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        }
        assert symbol in defined, row


# -- the published schema ----------------------------------------------------------


def _fixture(name: str) -> dict:
    return json.loads((_FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", ["clean", "drift-unknown", "no-match", "error"])
def test_the_schema_accepts_every_outcome_fixture(name: str) -> None:
    doc = _fixture(name)
    list_oracle.validate(doc)
    if doc["ok"]:
        summary = doc["summary"]
        assert summary["items"] == len(doc["items"])
        assert summary["locations"] == sum(len(item["locations"]) for item in doc["items"])
        assert summary["items"] == (
            sum(summary["apm"].values()) + summary["not_apm"] + summary["not_checked"]
        )


@pytest.mark.parametrize(
    ("mutate", "where"),
    [
        (lambda d: d.pop("schema_version"), "<root>"),
        (lambda d: d.update(ok=False), "<root>"),
        (lambda d: d["items"][0].update(state="active"), "items/0/state"),
        (lambda d: d["items"][1]["mcp"].update(command="node"), "items/1/mcp"),
        (lambda d: d["items"][0]["source"].update(layer="apm"), "items/0/source/layer"),
        (lambda d: d["summary"]["apm"].pop("ok"), "summary/apm"),
        (lambda d: d.update(generated_at="2026-12-02"), "<root>"),
    ],
)
def test_the_schema_refuses_drift(mutate, where: str) -> None:
    doc = _fixture("clean")
    mutate(doc)
    with pytest.raises(list_oracle.ListOutputError) as caught:
        list_oracle.validate(doc)
    assert str(caught.value).startswith(f"schema: {where}:"), str(caught.value)


_BANNED = frozenset(
    [
        "loaded",
        "active",
        "allowed",
        "blocked",
        "enforced",
        "effective",
        "safe",
        "verified",
        "healthy",
        "trusted",
        "wins",
    ]
)


def _schema_words(node: object) -> set[str]:
    if isinstance(node, dict):
        words = set(node)
        for key, value in node.items():
            if key not in ("description", "title"):
                words |= _schema_words(value)
        return words
    if isinstance(node, list):
        return set().union(*map(_schema_words, node)) if node else set()
    return {node} if isinstance(node, str) else set()


def test_the_schema_uses_no_banned_word() -> None:
    tokens = {
        token
        for word in _schema_words(list_oracle.schema())
        for token in word.replace("-", "_").split("_")
    }
    assert sorted(tokens & _BANNED) == []
