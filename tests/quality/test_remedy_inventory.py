"""Every remedy the CLI prints is inventoried and mapped to the journey step that runs it.

#6277 lane 3 (docs/src/content/docs/contributing/release-proof-design.md,
"Lane 3: remedy execution"). ``scripts/remedy_inventory.py`` walks the AST of
``src/apm_cli/``; ``tests/quality/remedy_inventory.json`` records each row, the
journey step that executes it and the outcome that step asserts. The unmapped
count is a shrink-only ratchet, so a new unmapped remedy fails closed.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

RATCHET_TEST_SCOPE = "repository"

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-remediation-advice")]

ROOT = Path(__file__).resolve().parents[2]
_SPEC = importlib.util.spec_from_file_location(
    "remedy_inventory", ROOT / "scripts" / "remedy_inventory.py"
)
inventory = importlib.util.module_from_spec(_SPEC)
sys.modules.setdefault("remedy_inventory", inventory)
_SPEC.loader.exec_module(inventory)

_NAMES = frozenset({"approve", "init", "install", "run"})
_RUN_HINT = "src/apm_cli/commands/run.py::preview | apm run {script_name} {*...}"


def _package(tmp_path: Path, source: str) -> Path:
    src = tmp_path / "src" / "apm_cli"
    (src / "commands").mkdir(parents=True)
    (src / "commands" / "fixture.py").write_text(source, encoding="utf-8")
    return src


def test_committed_inventory_matches_the_source_and_its_mapping() -> None:
    rows, unrendered = inventory.scan()
    assert inventory.check(inventory.load(), rows, unrendered=unrendered) == []


def test_the_6287_run_hint_is_executed_by_its_journey_step() -> None:
    row = next(r for r in inventory.load()["rows"] if r["id"] == _RUN_HINT)
    assert row["step"] == "J13:3"
    steps = inventory._journey_steps()
    assert inventory._mapping_problems(row, steps) == []
    # Mutating the printed command (one word) leaves the step matching nothing.
    mutated = {**row, "command": row["command"].replace("apm run", "apm runs")}
    assert inventory._mapping_problems(mutated, steps) == [
        "step J13:3 executes no advice matching 'apm runs {script_name} {*...}'"
    ]


def test_rows_come_from_every_emit_shape_whatever_the_lead(tmp_path: Path) -> None:
    src = _package(
        tmp_path,
        '"""Docstring: run apm install to set up (documentation, not output)."""\n'
        "import shlex\n"
        "def approve(names, logger):\n"
        '    _rich_echo(f"    Review: apm approve --pending  |  Approve them: apm approve {names}")\n'
        '    logger.warning("[bold]apm install --frozen[/bold] refused")\n'
        '    logger.info("apm install does not follow links")\n'
        '    _rich_echo("Create one with: apm init, then add it with apm run --list")\n'
        "def hint(script):\n"
        '    return shlex.join(["apm", "run", script, "--param", "x=<value>"])\n',
    )
    rows = {row["id"]: row for row in inventory.collect(src, _NAMES)}
    assert sorted(rows) == [
        "src/apm_cli/commands/fixture.py::approve | apm approve --pending",
        "src/apm_cli/commands/fixture.py::approve | apm approve {names}",
        "src/apm_cli/commands/fixture.py::approve | apm init",
        "src/apm_cli/commands/fixture.py::approve | apm install --frozen",
        "src/apm_cli/commands/fixture.py::approve | apm run --list",
        "src/apm_cli/commands/fixture.py::hint | apm run {script} --param x=<value>",
    ]
    assert rows["src/apm_cli/commands/fixture.py::hint | apm run {script} --param x=<value>"][
        "placeholders"
    ] == ["<value>", "{script}"]


def test_an_unmapped_remedy_above_the_ratchet_is_red(tmp_path: Path) -> None:
    src = _package(tmp_path, 'def f():\n    _rich_info("Run apm install to fix it")\n')
    generated = inventory.collect(src, _NAMES)
    recorded = inventory.merge(generated, {"unmapped_ceiling": 0})
    assert inventory.check(recorded, generated, steps={}) == [
        "1 unmapped remedies exceed the ratchet (0): map each new remedy to the journey "
        "step that executes it"
    ]
    # Unlisted in the committed inventory, it is drift as well.
    assert inventory.check({"unmapped_ceiling": 0, "rows": []}, generated, steps={}) == [
        "new remedy not in the inventory: src/apm_cli/commands/fixture.py::f | apm install "
        "(run --write, then map it)",
    ]


def test_the_ratchet_only_falls(tmp_path: Path) -> None:
    src = _package(tmp_path, 'def f():\n    _rich_info("Run apm install to fix it")\n')
    generated = inventory.collect(src, _NAMES)
    recorded = inventory.merge(generated, {"unmapped_ceiling": 5})
    assert recorded["unmapped_ceiling"] == 1
    assert inventory.check({**recorded, "unmapped_ceiling": 2}, generated, steps={}) == [
        "ratchet: lower unmapped_ceiling from 2 to 1 (run --write)"
    ]
    assert inventory.check(recorded, generated, steps={}, base={"unmapped_ceiling": 0}) == [
        "unmapped_ceiling grew from 0 to 1 at the base ref"
    ]


def test_catalog_ids_sharing_a_command_at_one_site_are_one_row(tmp_path: Path) -> None:
    src = _package(
        tmp_path,
        "from apm_cli.core import remediation as r\n"
        "def refuse(kind):\n"
        "    return (r.HOOKS if kind else r.MCP).clause()\n"
        "def other():\n"
        "    return r.HOOKS.clause()\n"
        "def by_op(op):\n"
        "    return r.BY_OP[op].clause()\n",
    )
    (src / "core").mkdir()
    (src / "core" / "remediation.py").write_text(
        'HOOKS = _entry("hooks-refused", "apm install", "retry")\n'
        'MCP = _entry("mcp-refused", "apm install", "retry")\n'
        'UNUSED = _entry("unused", "apm install", "retry")\n'
        'BY_OP = {"lock": _entry("by-op-lock", "apm run --list", "x"), '
        '"add": _entry("by-op-add", "apm approve", "y")}\n',
        encoding="utf-8",
    )
    rows, unrendered = inventory.scan(src, _NAMES)
    assert [(row["id"], row["catalog"]) for row in rows] == [
        ("src/apm_cli/commands/fixture.py::by_op | apm approve", ["by-op-add"]),
        ("src/apm_cli/commands/fixture.py::by_op | apm run --list", ["by-op-lock"]),
        ("src/apm_cli/commands/fixture.py::other | apm install", ["hooks-refused"]),
        ("src/apm_cli/commands/fixture.py::refuse | apm install", ["hooks-refused", "mcp-refused"]),
    ]
    assert unrendered == ["unused"]


def test_a_mapped_remedy_needs_a_durable_outcome() -> None:
    row = {"id": "x", "command": "apm uninstall {package}", "step": "J1:2", "outcome": "gone"}
    bare = {"J1:2": {"remediate": [{"advice": "apm uninstall a/b"}]}}
    assert inventory._mapping_problems(row, bare) == [
        "step J1:2 asserts no durable outcome of 'apm uninstall {package}'"
    ]
    empty = {"J1:2": {"remediate": [{"advice": "apm uninstall a/b", "outcome": {"lacks": {}}}]}}
    assert inventory._mapping_problems(row, empty) == [
        "step J1:2 asserts no durable outcome of 'apm uninstall {package}'"
    ]
    outcome = {"lacks": {"apm.yml": ["a/b"]}}
    held = {"J1:2": {"remediate": [{"advice": "apm uninstall a/b", "outcome": outcome}]}}
    assert inventory._mapping_problems(row, held) == []
