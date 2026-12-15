"""Test and benchmark harnesses start APM only through the shipped ``apm`` command (#6295).

Users run the console script ``apm = apm_cli.entrypoint:main`` (or a packaged
binary). The entrypoint replays and records install verdicts before the CLI
runs; ``python -m apm_cli.cli`` and ``from apm_cli.cli import main`` skip both,
so a harness launched that way measures a path no user takes.
``tests/utils/apm_launcher.py`` (``apm_command``) is the one launcher.

This closed-world rule parses each candidate file and refuses, in ``tests/``
and ``scripts/``, every code launch form that bypasses it, however the
formatter splits it across lines: an argv list or tuple holding ``"-m"``
followed by ``"apm_cli..."``; the engine command misused as an interpreter;
a ``-c`` program (including a named, appended or ``textwrap.dedent``-wrapped
string) that invokes Click, a command's ``main`` or the entrypoint ``main``
(``...; from apm_cli.cli import main; ...`` anywhere, an entrypoint import when
it is the ``-c`` program: a written console script that imports the entrypoint
is the shipped shape); a ``uv run [options] apm`` argv, which selects whatever
console script uv's environment holds instead of the launcher's checked one;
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
_CANDIDATE = re.compile(
    r"""["'](?:-[cm]|uv|apm(?:\.exe)?)["']|run_module|import main\b|-m\s+apm_cli"""
)
_APM_TEXT = re.compile(r"""apm_cli|apm_engine_command|["']apm["']""")
_CLI_PROGRAM = re.compile(r"(?:^|;)\s*from apm_cli\.cli import main\b(?!\s+as\b)", re.M)
_ENTRY_PROGRAM = re.compile(r"(?:^|;)\s*from apm_cli\.entrypoint import main\b", re.M)
_CLICK_PROGRAM = re.compile(
    r"\bfrom apm_cli\.cli import cli\b.*?(?:\bcli(?:\.main)?\s*\(|\.invoke\(\s*cli\b)", re.S
)
_ALIASED_MAIN = re.compile(
    r"\bimport apm_cli\.(?:cli|entrypoint) as (\w+)\b.*?\b\1\.main\s*\(", re.S
)
_COMMAND_MAIN = re.compile(
    r"\bfrom apm_cli\.commands(?:\.\w+)+ import (\w+)\b.*?\b\1\.main\s*\(", re.S
)
_DOTTED_MAIN = re.compile(
    r"\bimport apm_cli\.(cli|entrypoint)\b(?!\s+as\b).*?\bapm_cli\.\1\.main\s*\(", re.S
)
_RENAMED_MAIN = re.compile(
    r"\bfrom apm_cli\.(?:cli|entrypoint) import main as (\w+)\b.*?\b\1\s*\(", re.S
)
_PROGRAMS = (
    _ENTRY_PROGRAM,
    _CLICK_PROGRAM,
    _ALIASED_MAIN,
    _COMMAND_MAIN,
    _DOTTED_MAIN,
    _RENAMED_MAIN,
)
# A bare ``apm`` argv picks whatever PATH holds, not the launcher's checked command.
_BARE_CONSOLES = frozenset({"apm", "apm.exe"})
# Functions that only reshape a literal program, so the literal is the program.
_LITERAL_WRAPPERS = frozenset({"cleandoc", "dedent"})
# ``uv run`` options whose value may itself be the word ``apm`` (``--with apm``).
_UV_RUN_VALUE_OPTIONS = frozenset(
    {
        "--directory",
        "--env-file",
        "--extra",
        "--group",
        "--index",
        "--package",
        "--project",
        "--python",
        "--with",
        "--with-editable",
        "--with-requirements",
        "-p",
        "-w",
    }
)
_SHELL = re.compile(r"(?:^|[\s'\"])-m\s+apm_cli\b")
_PROCESS_CALLS = frozenset(
    {"Popen", "call", "check_call", "check_output", "getoutput", "popen", "run", "split", "system"}
)
_MESSAGE = (
    "start APM through tests/utils/apm_launcher.py (apm_command), which runs the shipped "
    "apm command; this launch skips apm_cli.entrypoint.main and its verdict replay and record"
)

# Reviewed exceptions, each with its reason: the entrypoint's own tests start it
# by its entry function, the guard's negative control launches the bypass on
# purpose to prove it fails, and two unit contracts probe a function below the
# entrypoint in a fresh process because the property only exists there.
ALLOWED: dict[str, str] = {
    "tests/integration/test_apm_entry_guard.py": "negative control of the in-child entry guard",
    "tests/integration/test_binary_entry.py": "the entrypoint's own tests",
    "tests/integration/test_cli_startup_import_budget.py": "the entrypoint's own import budget",
    "tests/integration/test_noop_hit_path_imports.py": (
        "the entrypoint's no-op fast-path import budget; it runs apm_cli.entrypoint.main itself"
    ),
    "tests/unit/test_auth_command.py": (
        "auth --export stdout isolation needs a real fd 1 under a patched command; "
        "no verb, verdict or install path runs"
    ),
    "tests/quality/test_promise_obligations.py": (
        "an argv tuple is data for the scope parser; nothing is launched"
    ),
    "tests/unit/test_cli_sigterm.py": (
        "apm_cli.cli.main signal and argv contract (#3676, #4407) with a fake cli; "
        "no verb, verdict or install path runs"
    ),
}


def _text(node: ast.AST) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


class _ArgvVisitor(ast.NodeVisitor):
    """Track literal fragments of programs used as argv, without executing harness code."""

    def __init__(self) -> None:
        self.programs: dict[str, str] = {}
        self.found: list[ast.AST] = []

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        outer = self.programs
        self.programs = outer.copy()
        self.generic_visit(node)
        self.programs = outer

    visit_AsyncFunctionDef = visit_FunctionDef

    def _value(self, node: ast.AST) -> str:
        if isinstance(node, ast.Name):
            return self.programs.get(node.id, "")
        if isinstance(node, ast.JoinedStr):
            return "".join(_text(part) or "{}" for part in node.values)
        if (
            isinstance(node, ast.Call)
            and _call_name(node) in _LITERAL_WRAPPERS
            and len(node.args) == 1
            and not node.keywords
        ):
            return self._value(node.args[0])
        return _text(node) or ""

    def visit_Assign(self, node: ast.Assign) -> None:
        for target in node.targets:
            if isinstance(target, ast.Name):
                self.programs[target.id] = self._value(node.value)
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if isinstance(node.target, ast.Name) and node.value is not None:
            self.programs[node.target.id] = self._value(node.value)
        self.generic_visit(node)

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        if isinstance(node.target, ast.Name) and isinstance(node.op, ast.Add):
            self.programs[node.target.id] = self._value(node.target) + self._value(node.value)
        self.generic_visit(node)

    def _uv_console(self, elts: list[ast.expr]) -> ast.AST | None:
        """The ``"apm"`` element of a ``uv run [options] apm ...`` argv, if any.

        Any option, listed or not, and any non-literal element (``*flags``, a
        path) may still precede the command, so the scan only stops at a
        literal positional that follows another positional: that one is the
        command, and an ``apm`` after it is that command's argument.
        """
        if len(elts) < 3 or _text(elts[0]) != "uv" or _text(elts[1]) != "run":
            return None
        previous: str | None = "run"
        for element in elts[2:]:
            text = _text(element)
            if text == "apm" and previous not in _UV_RUN_VALUE_OPTIONS:
                return element
            if text is not None and not text.startswith("-"):
                if previous is not None and not previous.startswith("-"):
                    return None
            previous = text
        return None

    def visit_List(self, node: ast.List | ast.Tuple) -> None:
        if (console := self._uv_console(node.elts)) is not None:
            self.found.append(console)
        for index, first in enumerate(node.elts):
            flag = _text(first)
            if flag not in ("-m", "-c"):
                continue
            if index and isinstance(previous := node.elts[index - 1], (ast.Subscript, ast.Starred)):
                if (
                    isinstance(previous.value, ast.Name)
                    and previous.value.id == "apm_engine_command"
                ):
                    self.found.append(first)
                    continue
            if index + 1 == len(node.elts):
                continue
            second = node.elts[index + 1]
            value = self._value(second)
            if (flag == "-m" and value.startswith("apm_cli")) or (
                flag == "-c" and any(pattern.search(value) for pattern in _PROGRAMS)
            ):
                self.found.append(second)
        self.generic_visit(node)

    visit_Tuple = visit_List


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


def _subprocess_calls(tree: ast.AST) -> tuple[set[str], set[str]]:
    """Names bound to the ``subprocess`` module, and process functions imported from it."""
    modules, functions = set(), set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(a.asname or a.name for a in node.names if a.name == "subprocess")
        elif isinstance(node, ast.ImportFrom) and node.module == "subprocess":
            functions.update(a.asname or a.name for a in node.names if a.name in _PROCESS_CALLS)
    return modules, functions


def _bare_console(call: ast.Call, modules: set[str], functions: set[str]) -> ast.AST | None:
    """The ``"apm"`` of ``subprocess.run(["apm", ...])``: a PATH-selected console."""
    func = call.func
    spawns = (
        isinstance(func, ast.Attribute)
        and isinstance(func.value, ast.Name)
        and func.value.id in modules
        and func.attr in _PROCESS_CALLS
    ) or (isinstance(func, ast.Name) and func.id in functions)
    if not spawns or not call.args or not isinstance(call.args[0], (ast.List, ast.Tuple)):
        return None
    elts = call.args[0].elts
    return elts[0] if elts and _text(elts[0]) in _BARE_CONSOLES else None


def launch_nodes(tree: ast.AST) -> list[ast.AST]:
    """Every node of *tree* that starts APM around the shipped entrypoint."""
    prose = {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    }
    argv = _ArgvVisitor()
    argv.visit(tree)
    found = argv.found
    modules, functions = _subprocess_calls(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            if (console := _bare_console(node, modules, functions)) is not None:
                found.append(console)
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
    exempt = {*ALLOWED, _LAUNCHER}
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
        if not _APM_TEXT.search(text) or not _CANDIDATE.search(text):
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
