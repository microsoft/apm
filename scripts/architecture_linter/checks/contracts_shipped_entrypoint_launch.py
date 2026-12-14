"""Test and benchmark harnesses start APM only through the shipped ``apm`` command (#6295).

Users run the console script ``apm = apm_cli.entrypoint:main`` (or a packaged
binary). The entrypoint replays and records install verdicts before the CLI
runs; ``python -m apm_cli.cli`` and ``from apm_cli.cli import main`` skip both,
so a harness launched that way measures a path no user takes.
``tests/utils/apm_launcher.py`` (``apm_command``) is the one launcher.

This closed-world rule parses each candidate file and refuses, in ``tests/``
and ``scripts/``, every code launch form that bypasses it, however the
formatter splits it across lines: an argv list or tuple holding ``"-m"``
followed by ``"apm_cli..."``; a ``-c`` program string that imports the CLI or
entrypoint ``main`` (``...; from apm_cli.cli import main; ...`` anywhere, an
entrypoint import when it is the ``-c`` program: a written console script
that imports the entrypoint is the shipped shape);
``runpy.run_module("apm_cli...")``; and a shell command string holding
``-m apm_cli`` passed to a process call (``subprocess.run``, ``Popen``,
``os.system``, ``shlex.split``...). Prose (a docstring, a message) is not a
launch and is not matched.
"""

import ast
import re

from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import inventory_paths, violation
from scripts.architecture_linter.models import Rule, Violation

RULE_ID = "contracts-tests-shipped-entrypoint-launch"
_LAUNCHER = "tests/utils/apm_launcher.py"

# Files that cannot hold a launch form are not parsed.
_CANDIDATE = re.compile(r"""["']-m["']|run_module|import main\b|-m\s+apm_cli""")
_CLI_PROGRAM = re.compile(r"(?:^|;)\s*from apm_cli\.cli import main\b(?!\s+as\b)", re.M)
_ENTRY_PROGRAM = re.compile(r"(?:^|;)\s*from apm_cli\.entrypoint import main\b", re.M)
_SHELL = re.compile(r"(?:^|[\s'\"])-m\s+apm_cli\b")
_PROCESS_CALLS = frozenset(
    {"Popen", "call", "check_call", "check_output", "getoutput", "popen", "run", "split", "system"}
)
_MESSAGE = (
    "start APM through tests/utils/apm_launcher.py (apm_command), which runs the shipped "
    "apm command; this launch skips apm_cli.entrypoint.main and its verdict replay and record"
)

# Reviewed exceptions: the entrypoint's own tests start it by its entry function,
# and the guard's negative control launches the bypass on purpose to prove it fails.
ALLOWED = frozenset(
    {
        "tests/integration/test_apm_entry_guard.py",
        "tests/integration/test_binary_entry.py",
        "tests/integration/test_cli_startup_import_budget.py",
    }
)


def _text(node: ast.AST) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _call_name(call: ast.Call) -> str:
    func = call.func
    return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")


def _shell_strings(call: ast.Call) -> list[ast.AST]:
    values = [*call.args, *(keyword.value for keyword in call.keywords)]
    return [
        node
        for value in values
        for node in ast.walk(value)
        if (text := _text(node)) is not None and _SHELL.search(text)
    ]


def launch_nodes(tree: ast.AST) -> list[ast.AST]:
    """Every node of *tree* that starts APM around the shipped entrypoint."""
    prose = {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    }
    found: list[ast.AST] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.List, ast.Tuple)):
            for first, second in zip(node.elts, node.elts[1:], strict=False):
                flag, value = _text(first), _text(second) or ""
                if (flag == "-m" and value.startswith("apm_cli")) or (
                    flag == "-c" and _ENTRY_PROGRAM.search(value)
                ):
                    found.append(second)
        elif isinstance(node, ast.Call):
            name = _call_name(node)
            if (
                name == "run_module"
                and node.args
                and (_text(node.args[0]) or "").startswith("apm_cli")
            ):
                found.append(node)
            elif name in _PROCESS_CALLS:
                found.extend(_shell_strings(node))
        elif id(node) not in prose and _CLI_PROGRAM.search(_text(node) or ""):
            found.append(node)
    unique = {(node.lineno, node.col_offset): node for node in found}
    return [unique[key] for key in sorted(unique)]


def _check(provider: FactsProvider) -> tuple[Violation, ...]:
    """Refuse every APM launch in tests/ and scripts/ that bypasses the launcher."""
    findings: list[Violation] = []
    exempt = ALLOWED | {_LAUNCHER}
    paths = inventory_paths(
        provider,
        prefixes=("tests/", "scripts/"),
        excluded_prefixes=("scripts/architecture_linter/",),
    )
    for path in paths:
        if not path.endswith(".py") or path in exempt:
            continue
        text, read_error = provider.source_cache.read(path)
        if text is None:
            findings.append(violation(RULE_ID, path, f"required source unavailable: {read_error}"))
            continue
        if "apm_cli" not in text or _CANDIDATE.search(text) is None:
            continue
        try:
            tree = ast.parse(text, filename=path)
        except (SyntaxError, ValueError) as exc:
            findings.append(violation(RULE_ID, path, f"cannot parse: {exc}"))
            continue
        findings.extend(
            violation(RULE_ID, path, _MESSAGE, line=node.lineno, column=node.col_offset + 1)
            for node in launch_nodes(tree)
        )
    return tuple(findings)


RULES = (
    Rule(
        RULE_ID,
        "contracts_tests",
        (RULE_ID,),
        "Test and benchmark harnesses start APM only through the shipped apm command.",
        _check,
    ),
)
