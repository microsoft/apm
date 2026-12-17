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

_NAMES = frozenset({"approve", "init", "install", "run", "--version"})
_RUN_HINT = "src/apm_cli/commands/run.py::preview | apm run {script_name} {*...}"


def _package(tmp_path: Path, source: str) -> Path:
    src = tmp_path / "src" / "apm_cli"
    (src / "commands").mkdir(parents=True)
    (src / "commands" / "fixture.py").write_text(source, encoding="utf-8")
    return src


def test_committed_inventory_matches_the_source_and_its_mapping() -> None:
    rows, unrendered, unresolved = inventory.scan()
    assert unresolved == []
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
        '    logger.error("apm install failed; diagnostics were written to stderr")\n'
        '    logger.error("apm install produced no report")\n'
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
        "    return r.BY_OP[op].clause()\n"
        "def then():\n"
        "    return r.THEN.clause()\n",
    )
    (src / "core").mkdir()
    (src / "core" / "remediation.py").write_text(
        'HOOKS = _entry("hooks-refused", "apm install", "retry")\n'
        'MCP = _entry("mcp-refused", "apm install", "retry")\n'
        'UNUSED = _entry("unused", "apm install", "retry")\n'
        'BY_OP = {"lock": _entry("by-op-lock", "apm run --list", "x"), '
        '"add": _entry("by-op-add", "apm approve", "y")}\n'
        'THEN = _entry("then-id", "apm approve", "z", then="run \'apm run --list\' again")\n',
        encoding="utf-8",
    )
    rows, unrendered, _ = inventory.scan(src, _NAMES)
    assert [(row["id"], row["catalog"]) for row in rows] == [
        ("src/apm_cli/commands/fixture.py::by_op | apm approve", ["by-op-add"]),
        ("src/apm_cli/commands/fixture.py::by_op | apm run --list", ["by-op-lock"]),
        ("src/apm_cli/commands/fixture.py::other | apm install", ["hooks-refused"]),
        ("src/apm_cli/commands/fixture.py::refuse | apm install", ["hooks-refused", "mcp-refused"]),
        # A follow-up step's command is printed where the entry is rendered.
        ("src/apm_cli/commands/fixture.py::then | apm approve", ["then-id"]),
        ("src/apm_cli/commands/fixture.py::then | apm run --list", ["then-id"]),
    ]
    assert unrendered == ["unused"]


def test_a_mapped_remedy_needs_a_durable_outcome() -> None:
    row = {"id": "x", "command": "apm uninstall {package}", "step": "J1:2", "outcome": "gone"}
    red = {"run": ["apm install"], "exit": 1, "_oracles": frozenset({"O8a"})}
    bare = {"J1:2": {**red, "remediate": [{"advice": "apm uninstall a/b"}]}}
    assert inventory._mapping_problems(row, bare) == [
        "step J1:2 asserts no durable outcome of 'apm uninstall {package}'"
    ]
    empty = {
        "J1:2": {**red, "remediate": [{"advice": "apm uninstall a/b", "outcome": {"lacks": {}}}]}
    }
    assert inventory._mapping_problems(row, empty) == [
        "step J1:2 asserts no durable outcome of 'apm uninstall {package}'"
    ]
    outcome = {"lacks": {"apm.yml": ["a/b"]}}
    held = {"J1:2": {**red, "remediate": [{"advice": "apm uninstall a/b", "outcome": outcome}]}}
    assert inventory._mapping_problems(row, held) == []


def test_advice_the_runner_never_executes_earns_no_credit() -> None:
    """O8a runs only on a red step that selects it; ``files`` counts only under O9."""
    row = {"id": "x", "command": "apm uninstall {package}", "step": "J1:2", "outcome": "gone"}
    remediate = [{"advice": "apm uninstall a/b", "outcome": {"lacks": {"apm.yml": ["a/b"]}}}]
    never = "step J1:2 executes no advice matching 'apm uninstall {package}'"
    green = {
        "run": ["apm install"],
        "exit": 0,
        "_oracles": frozenset({"O8a"}),
        "remediate": remediate,
    }
    assert inventory._mapping_problems(row, {"J1:2": green}) == [never]
    unselected = {
        "run": ["apm install"],
        "exit": 1,
        "_oracles": frozenset({"O5"}),
        "remediate": remediate,
    }
    assert inventory._mapping_problems(row, {"J1:2": unselected}) == [never]
    in_place = {**green, "_in_place": True}  # a later step's remediate_from runs it
    assert inventory._mapping_problems(row, {"J1:2": in_place}) == []

    hint = {"hint": {"from": 1, "advice": "apm uninstall a/b"}, "files": ["apm.yml"]}
    assert inventory._mapping_problems(row, {"J1:2": {**hint, "_oracles": frozenset()}}) == [
        "step J1:2 asserts no durable outcome of 'apm uninstall {package}'"
    ]
    assert inventory._mapping_problems(row, {"J1:2": {**hint, "_oracles": {"O9"}}}) == []


def test_an_unresolved_command_word_fails_the_scan(tmp_path: Path) -> None:
    src = _package(tmp_path, 'def deny(verb):\n    return f"apm {verb} --user pkg"\n')
    rows, _, unresolved = inventory.scan(src, _NAMES, resolutions={})
    assert rows == []
    assert unresolved == [
        "unresolved command word in src/apm_cli/commands/fixture.py::deny: 'apm {verb} --user pkg'"
    ]
    site = "src/apm_cli/commands/fixture.py::deny"
    rows, _, unresolved = inventory.scan(src, _NAMES, resolutions={(site, "{verb}"): ("deny",)})
    assert [row["command"] for row in rows] == ["apm deny --user pkg"]
    assert unresolved == []
    stale = {(site, "{verb}"): ("deny",), (site, "{other}"): ("x",)}
    assert inventory.scan(src, _NAMES, resolutions=stale)[2] == [
        f"stale resolution {(site, '{other}')!r}"
    ]


def test_root_options_quoted_arguments_and_path_placeholders_are_kept(tmp_path: Path) -> None:
    src = _package(
        tmp_path,
        "def f(name):\n"
        '    _rich_info("Check with apm --version, then upgrade.")\n'
        "    _rich_info(f'Search: apm install \"{name}\" --dry-run  |  or not')\n"
        "    _rich_info(\"Run 'apm install -g <org/repo>' or apm init --target <target,...>\")\n",
    )
    rows = {row["command"]: row for row in inventory.collect(src, _NAMES)}
    assert sorted(rows) == [
        "apm --version",
        "apm init --target <target,...>",
        'apm install "{name}" --dry-run',
        "apm install -g <org/repo>",
    ]
    assert rows["apm install -g <org/repo>"]["placeholders"] == ["<org/repo>"]
    assert rows["apm init --target <target,...>"]["placeholders"] == ["<target,...>"]
    # A concrete execution maps the placeholder row.
    assert inventory._pattern("apm install -g <org/repo>").fullmatch("apm install -g a/b")


def test_logging_substitutions_and_grown_argv_lists_are_placeholders(tmp_path: Path) -> None:
    src = _package(
        tmp_path,
        "def warn(logger, path):\n"
        '    logger.warning("Run apm install --file %s to retry", path)\n'
        "def hint(name, yes, extra):\n"
        '    args = ["apm", "init", name]\n'
        "    if yes:\n"
        '        args.append("--yes")\n'
        '    args += ["--target", "claude"]\n'
        "    args.extend(extra)\n"
        '    return " ".join(args)\n',
    )
    rows = {row["command"]: row for row in inventory.collect(src, _NAMES)}
    tail = "apm init {name} {+--yes+--target+claude+*extra}"
    assert sorted(rows) == [tail, "apm install --file %s"]
    assert rows["apm install --file %s"]["placeholders"] == ["%s"]
    assert inventory._pattern("apm install --file %s").fullmatch("apm install --file /p/x")
    # The full printed command matches, and changing an appended word changes the row.
    assert inventory._pattern(tail).fullmatch("apm init demo --yes --target claude")
    mutated = inventory.collect(
        _package(
            tmp_path / "m",
            src.joinpath("commands/fixture.py").read_text().replace('"--yes"', '"--bogus"'),
        ),
        _NAMES,
    )
    assert tail not in {row["command"] for row in mutated}


def test_a_logging_slot_maps_a_concrete_value_and_an_escaped_percent_does_not() -> None:
    """#6462: ``%s`` is a slot; ``%%`` prints one literal percent, never a slot."""
    slot = inventory._pattern("apm audit --file %s")
    assert slot.fullmatch("apm audit --file /home/u/.codex/AGENTS.md")
    literal = inventory._pattern("apm audit --file /tmp/%%safe")
    assert not literal.fullmatch("apm audit --file /tmp/%wrongafe")


def test_a_known_exemption_counts_as_unmapped_and_fails(tmp_path: Path) -> None:
    """No issue-state owner reads ``known`` yet, so ``#0`` must not exempt a remedy."""
    src = _package(tmp_path, 'def f():\n    _rich_info("Run apm install to fix it")\n')
    generated = inventory.collect(src, _NAMES)
    recorded = {"unmapped_ceiling": 0, "rows": [{**generated[0], "known": "#0"}]}
    assert inventory.check(recorded, generated, steps={}) == [
        "src/apm_cli/commands/fixture.py::f | apm install: known '#0' exempts no remedy: "
        "map it to a journey step",
        "1 unmapped remedies exceed the ratchet (0): map each new remedy to the journey "
        "step that executes it",
    ]


def test_a_shell_only_failure_runs_no_remediation_and_maps_nothing() -> None:
    """The runner's red step needs a failing apm command; a failing shell line is not one."""
    advice = {"advice": "apm install", "outcome": {"absent": ["stale"]}}
    base = {"_oracles": frozenset({"O8a"}), "remediate": [advice]}
    shell_only = {**base, "run": ["apm list", "false"], "exit": [0, 1]}
    assert inventory.step_advice(shell_only) == []
    apm_failed = {**base, "run": ["apm list", "false"], "exit": [1, 0]}
    assert inventory.step_advice(apm_failed) == [("apm install", True)]
    scalar = {**base, "run": ["apm install --frozen"], "exit": 1}
    assert inventory.step_advice(scalar) == [("apm install", True)]


def test_an_absent_outcome_sees_a_dangling_symlink(tmp_path: Path) -> None:
    """``absent`` proves the entry is gone: a symlink to nothing is still there."""
    from types import SimpleNamespace

    from tests.lifecycle.journeys.test_journeys import _outcome_problems

    link = tmp_path / ".github" / "hooks" / "deny.json"
    link.parent.mkdir(parents=True)
    try:
        link.symlink_to(tmp_path / "missing.json")
    except OSError:
        pytest.skip("symlinks unavailable")
    world = SimpleNamespace(project=tmp_path, apm_home=tmp_path / "apm-home")
    outcome = {"absent": [".github/hooks/deny.json"]}
    assert _outcome_problems(world, outcome, "apm install") == [
        "after 'apm install' .github/hooks/deny.json still exists"
    ]
    link.unlink()
    assert _outcome_problems(world, outcome, "apm install") == []


def test_an_unknown_command_word_fails_the_scan(tmp_path: Path) -> None:
    """A remedy naming no command (``apm runs review``) fails closed; prose never does."""
    src = _package(
        tmp_path,
        "def f():\n"
        '    _rich_info("Repair with: apm runs review")\n'
        '    _rich_info("Another apm is running on this project")\n',
    )
    rows, _unrendered, problems = inventory.scan(src, _NAMES, resolutions={})
    assert rows == []
    assert problems == ["unknown command word in src/apm_cli/commands/fixture.py::f: 'apm runs'"]


def test_an_unknown_command_word_in_a_catalog_step_fails_the_scan(tmp_path: Path) -> None:
    """A catalog command or follow-up naming no command (``apm runs review``) fails closed."""
    src = _package(
        tmp_path,
        "from apm_cli.core import remediation as r\ndef refuse():\n    return r.BROKEN.clause()\n",
    )
    (src / "core").mkdir()
    (src / "core" / "remediation.py").write_text(
        'BROKEN = _entry("broken-then", "apm install", "fix", then="run \'apm runs review\'")\n'
        'TYPO = _entry("broken-command", "apm runs review", "retry")\n',
        encoding="utf-8",
    )
    _rows, _unrendered, problems = inventory.scan(src, _NAMES, resolutions={})
    assert problems == [
        "unknown command word in src/apm_cli/core/remediation.py::broken-command: 'apm runs'",
        "unknown command word in src/apm_cli/core/remediation.py::broken-then: 'apm runs'",
    ]


def test_a_command_word_with_digits_or_underscores_is_read_whole(tmp_path: Path) -> None:
    """``apm install2`` is no ``apm install``: the whole word is checked (#6620 review)."""
    src = _package(
        tmp_path,
        'def f():\n    _rich_info("Run apm install2 now")\n    _rich_info("Run apm install_extra")\n',
    )
    rows, _unrendered, problems = inventory.scan(src, _NAMES, resolutions={})
    assert rows == []
    assert problems == [
        "unknown command word in src/apm_cli/commands/fixture.py::f: 'apm install2'",
        "unknown command word in src/apm_cli/commands/fixture.py::f: 'apm install_extra'",
    ]


def test_a_logging_template_matches_the_percent_it_prints() -> None:
    """``%%`` in a logging template prints one ``%``: the printed command maps (#6620 review)."""
    pattern = inventory._pattern("apm audit --file /tmp/%%safe/%s")
    assert pattern.fullmatch("apm audit --file /tmp/%safe/AGENTS.md")
    assert not pattern.fullmatch("apm audit --file /tmp/%%safe/AGENTS.md")


def test_an_interpolated_catalog_command_resolves_or_fails(tmp_path: Path) -> None:
    """``_entry("retry", "apm {verb}", ...)`` maps nothing until RESOLUTIONS names it (#6417)."""
    src = _package(
        tmp_path,
        "from apm_cli.core import remediation as r\ndef refuse():\n    return r.RETRY.clause()\n",
    )
    (src / "core").mkdir()
    (src / "core" / "remediation.py").write_text(
        'RETRY = _entry("retry", "apm {verb}", "retry")\n', encoding="utf-8"
    )
    rows, _unrendered, problems = inventory.scan(src, _NAMES, resolutions={})
    assert rows == []
    assert problems == [
        "unresolved command word in src/apm_cli/core/remediation.py::retry: 'apm {verb}'"
    ]
    resolved = {("src/apm_cli/core/remediation.py::retry", "{verb}"): ("install",)}
    rows, _unrendered, problems = inventory.scan(src, _NAMES, resolutions=resolved)
    assert problems == []
    assert [(row["id"], row["catalog"]) for row in rows] == [
        ("src/apm_cli/commands/fixture.py::refuse | apm install", ["retry"])
    ]


def test_prose_that_names_a_command_is_not_advice(monkeypatch) -> None:
    """#6617: a NOT_ADVICE row is a real emit site, dropped by its exact id."""
    exempt = set(inventory.NOT_ADVICE)
    assert exempt
    assert not exempt & {row["id"] for row in inventory.collect()}
    monkeypatch.setattr(inventory, "NOT_ADVICE", {})
    assert exempt <= {row["id"] for row in inventory.collect()}


def test_a_stale_not_advice_entry_fails_the_scan(monkeypatch) -> None:
    """Negative control: an exemption naming no emitted row is reported, never kept."""
    ghost = "src/apm_cli/cli.py::cli | apm ghost-command"
    monkeypatch.setattr(inventory, "NOT_ADVICE", {**inventory.NOT_ADVICE, ghost: "gone"})
    assert f"stale NOT_ADVICE entry {ghost!r}" in inventory.scan()[2]


def test_not_advice_holds_exactly_one_named_exemption() -> None:
    """NOT_ADVICE stays at one entry: the refused 'apm self-update --check' forward.

    An exemption hides a printed command from the journey mapping, so adding,
    removing or rewording one needs a QL naming first; a message that can name a
    real remedy is reworded and mapped to a journey step instead.
    """
    assert len(inventory.NOT_ADVICE) == 1, sorted(inventory.NOT_ADVICE)
    assert set(inventory.NOT_ADVICE) == {
        "src/apm_cli/commands/_update_json.py::_resolve_scope | apm self-update --check"
    }


def test_a_double_delimited_remedy_is_inventoried(tmp_path: Path) -> None:
    """A printed command that holds a single quote is wrapped in double quotes
    (Remediation.option, #6713); the scan still reads it as a remedy, the same row as
    its single-delimited form, so no quoted remedy drops out of the inventory."""
    src = _package(
        tmp_path,
        "def f():\n"
        '    _rich_info("then run \\"apm install --root \'/a b\'\\" to restore it")\n'
        "    _rich_info(\"then run 'apm install -g' to restore it\")\n",
    )
    rows = sorted(row["command"] for row in inventory.collect(src, _NAMES))
    assert rows == ["apm install --root '/a b'", "apm install -g"]


def test_a_quoted_command_named_as_deprecated_is_no_remedy() -> None:
    """QL (#6612): "'apm config set target' is deprecated" names the deprecated surface,
    not advice, so it is no remedy; the replacement advice on the same line still is."""
    names = _NAMES | {"targets", "config"}
    line = (
        "'apm config set target' is deprecated; use 'apm targets add <harness> --local' "
        "(just you) or 'apm targets add <harness>' (the team)."
    )
    assert inventory.commands_in(line, names) == [
        "apm targets add <harness> --local",
        "apm targets add <harness>",
    ]
    # Negative controls: only a quoted command immediately followed by "is deprecated".
    assert inventory.commands_in("run 'apm install' (is deprecated in 2.0)", names) == [
        "apm install"
    ]
    assert inventory.commands_in("'apm install' is the fix", names) == ["apm install"]
