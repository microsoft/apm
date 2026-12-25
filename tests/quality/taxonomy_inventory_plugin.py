"""Emit one repository-wide module/node behavioral-marker inventory."""

from __future__ import annotations

import ast
import json
import os
from collections.abc import Callable
from pathlib import Path

import pytest

BEHAVIORAL_MARKERS = frozenset({"unit", "component", "e2e"})
PROMISE_MARKER = "promise"
OUTPUT_ENV = "APM_TAXONOMY_INVENTORY"
# Process-spawning call surfaces: module -> attribute names (or prefixes ending in "*").
SPAWN_SURFACES: dict[str, frozenset[str]] = {
    "subprocess": frozenset(
        {"run", "Popen", "call", "check_call", "check_output", "getoutput", "getstatusoutput"}
    ),
    "os": frozenset({"system", "popen", "fork", "forkpty", "exec*", "spawn*", "posix_spawn*"}),
    "asyncio": frozenset({"create_subprocess_exec", "create_subprocess_shell"}),
    "asyncio.subprocess": frozenset({"create_subprocess_exec", "create_subprocess_shell"}),
    "pexpect": frozenset({"spawn", "run"}),
}
# Filesystem and CLI-runner surfaces that a ``unit`` module ("pure logic with no
# filesystem and no CLI") should not reach directly.
FILESYSTEM_FIXTURES = frozenset({"tmp_path", "tmp_path_factory", "tmpdir", "tmpdir_factory"})
FILESYSTEM_MODULES = frozenset({"tempfile"})
CLI_RUNNERS = frozenset(
    {
        "click.testing.CliRunner",
        "typer.testing.CliRunner",
        "tests.utils.terminal_cli_runner.TerminalCliRunner",
    }
)


def _module_marks(item: pytest.Item) -> list[object]:
    """Return the marks declared by the collected item's module-level pytestmark."""
    module = getattr(item, "module", None)
    raw_markers = getattr(module, "pytestmark", ())
    if not isinstance(raw_markers, (list, tuple)):
        raw_markers = (raw_markers,)
    return [getattr(marker, "mark", marker) for marker in raw_markers]


def _module_behavioral_markers(item: pytest.Item) -> list[str]:
    """Return behavioral marker names declared by the collected item's module."""
    return sorted(
        name
        for mark in _module_marks(item)
        if (name := getattr(mark, "name", None)) in BEHAVIORAL_MARKERS
    )


def _module_promises(item: pytest.Item) -> list[str]:
    """Return promise ids named by the module-level ``pytest.mark.promise`` marks."""
    return sorted(
        {
            str(arg)
            for mark in _module_marks(item)
            if getattr(mark, "name", None) == PROMISE_MARKER
            for arg in getattr(mark, "args", ())
        }
    )


def _is_spawn_target(qualified: str) -> bool:
    module, _sep, attribute = qualified.rpartition(".")
    for allowed in SPAWN_SURFACES.get(module, ()):
        if allowed.endswith("*") and attribute.startswith(allowed[:-1]):
            return True
        if attribute == allowed:
            return True
    return False


def _bind_imports(node: ast.stmt, scope: dict[str, str]) -> None:
    if isinstance(node, ast.Import):
        for alias in node.names:
            if alias.asname:
                scope[alias.asname] = alias.name
            else:
                root = alias.name.split(".", 1)[0]
                scope[root] = root
    elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
        for alias in node.names:
            scope[alias.asname or alias.name] = f"{node.module}.{alias.name}"


def _qualified(func: ast.expr, scope: dict[str, str]) -> str | None:
    parts: list[str] = []
    while isinstance(func, ast.Attribute):
        parts.append(func.attr)
        func = func.value
    if not isinstance(func, ast.Name) or func.id not in scope:
        return None
    return ".".join([scope[func.id], *reversed(parts)])


def _scope_matches(
    body: list[ast.stmt],
    outer: dict[str, str],
    matches: Callable[[ast.AST, dict[str, str]], bool],
) -> bool:
    """Check one lexical scope; imports inside a function stay in that function."""
    scope = dict(outer)
    for statement in body:
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        for node in _walk_outside_scopes(statement):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                _bind_imports(node, scope)
    for statement in body:
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if _definition_matches(statement, scope, matches):
                return True
            continue
        for node in _walk_outside_scopes(statement):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                # A definition guarded by ``if``/``try``/``with`` is still in this scope.
                if node is not statement and _definition_matches(node, scope, matches):
                    return True
            elif matches(node, scope):
                return True
    return False


def _definition_matches(
    statement: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef,
    scope: dict[str, str],
    matches: Callable[[ast.AST, dict[str, str]], bool],
) -> bool:
    if matches(statement, scope) or _scope_matches(statement.body, scope, matches):
        return True
    nested = [*statement.decorator_list]
    if not isinstance(statement, ast.ClassDef):
        nested += [*statement.args.defaults, *statement.args.kw_defaults]
    return any(
        matches(child, scope) for item in nested if item is not None for child in ast.walk(item)
    )


def _calls_spawn(node: ast.AST, scope: dict[str, str]) -> bool:
    if not isinstance(node, ast.Call):
        return False
    qualified = _qualified(node.func, scope)
    return qualified is not None and _is_spawn_target(qualified)


def _is_test_or_fixture(
    node: ast.FunctionDef | ast.AsyncFunctionDef, scope: dict[str, str]
) -> bool:
    """Only tests and fixtures receive pytest fixtures by argument name."""
    if node.name.startswith("test"):
        return True
    for decorator in node.decorator_list:
        target = decorator.func if isinstance(decorator, ast.Call) else decorator
        name = target.attr if isinstance(target, ast.Attribute) else getattr(target, "id", None)
        qualified = _qualified(target, scope) or ""
        if name == "fixture" or qualified.rpartition(".")[2] == "fixture":
            return True
    return False


def _reaches_filesystem_or_cli(node: ast.AST, scope: dict[str, str]) -> bool:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        if not _is_test_or_fixture(node, scope):
            return False
        arguments = [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]
        return any(argument.arg in FILESYSTEM_FIXTURES for argument in arguments)
    if not isinstance(node, (ast.Name, ast.Attribute)):
        return False
    qualified = _qualified(node, scope)
    if qualified is None:
        return False
    return qualified in CLI_RUNNERS or qualified.split(".", 1)[0] in FILESYSTEM_MODULES


def _walk_outside_scopes(node: ast.AST):
    """Yield nodes under ``node`` without entering nested function or class bodies.

    A nested definition is yielded itself, so the caller can check it as a scope
    of its own, but nothing inside it is.
    """
    yield node
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            yield child
            continue
        yield from _walk_outside_scopes(child)


def spawns_processes(source: str) -> bool:
    """Return whether module source calls a process-spawning API directly."""
    return _scope_matches(ast.parse(source).body, {}, _calls_spawn)


def touches_filesystem_or_cli(source: str) -> bool:
    """Return whether module source reaches the filesystem or a CLI runner directly.

    That is a test or fixture taking ``tmp_path``/``tmpdir`` (or their factories),
    any use of ``tempfile``, or a click/typer ``CliRunner``. Files reached only
    through a shared fixture or helper are not seen.
    """
    return _scope_matches(ast.parse(source).body, {}, _reaches_filesystem_or_cli)


def pytest_collection_finish(session: pytest.Session) -> None:
    """Write deterministic module declarations and effective node markers."""
    output = os.environ.get(OUTPUT_ENV)
    if output is None:
        raise pytest.UsageError(f"{OUTPUT_ENV} must name the inventory output")
    nodes = {
        item.nodeid: sorted(
            [marker.name for marker in item.iter_markers() if marker.name in BEHAVIORAL_MARKERS]
        )
        for item in session.items
    }
    module_items = sorted({item.nodeid.split("::", 1)[0]: item for item in session.items}.items())
    modules = {module_path: _module_behavioral_markers(item) for module_path, item in module_items}
    promises = {module_path: _module_promises(item) for module_path, item in module_items}
    sources = {
        module_path: Path(item.path).read_text(encoding="utf-8")
        for module_path, item in module_items
    }
    spawning = [module_path for module_path, source in sources.items() if spawns_processes(source)]
    filesystem_or_cli = [
        module_path for module_path, source in sources.items() if touches_filesystem_or_cli(source)
    ]
    Path(output).write_text(
        json.dumps(
            {
                "modules": modules,
                "nodes": nodes,
                "promises": promises,
                "spawning": spawning,
                "filesystem_or_cli": filesystem_or_cli,
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
