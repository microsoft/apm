"""Static per-module facts for assertion-quality and e2e-drive ratchets.

Only ``scripts/check_test_assertions.py`` and the taxonomy cross-check use
these readers. Module-level ``pytestmark`` stays the behavioral
classification authority; ``module_markers`` reads that same declaration
statically, and ``tests/quality/test_test_taxonomy.py`` verifies it agrees
with pytest collection.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path

OWNER_PACKAGE = "apm_cli"
# Attribute reads that observe user-visible output, exit codes or durable state.
OBSERVABLE_ATTRIBUTES = frozenset(
    {
        "returncode",
        "exit_code",
        "stdout",
        "stderr",
        "output",
        "out",
        "err",
        "readouterr",
        "text",
        "records",
        "messages",
        "exists",
        "is_file",
        "is_dir",
        "is_symlink",
        "read_text",
        "read_bytes",
        "iterdir",
        "glob",
        "rglob",
        "stat",
        "lstat",
        "readlink",
        "open",
    }
)
OBSERVABLE_CALLS = frozenset(
    {"open", "listdir", "walk", "scandir", "exists", "isfile", "isdir", "islink"}
)
OBSERVABLE_FIXTURES = frozenset(
    {"capsys", "capfd", "capsysbinary", "capfdbinary", "caplog", "snapshot"}
)
MOCK_ASSERTIONS = re.compile(r"^assert_(not_)?(any_)?(called|awaited|has_calls|has_awaits)")
HELPER_ASSERTION = re.compile(r"^_?(assert|expect|verify|check)")
# Names that drive the installed CLI. ``lifecycle_world`` and ``lifecycle_template``
# are the lifecycle family's world fixtures: every command a test runs in them goes
# through tests/lifecycle/driver.py, so a module taking them drives the installed CLI
# even when its oracles read the lockfile or the model in process. The upgrade
# lane's ``run_upgrade_cell`` (tests/lifecycle/upgrade/lane.py) and the crash
# grid's ``run_kill_cell`` (tests/lifecycle/crash/seam.py) run every command
# through ApmLifecycleRunner; the edit grid's ``run_edit_cell``
# (tests/lifecycle/crash/edit_seam.py) runs the same installed script. ``TeamWorld`` (tests/lifecycle/team_world.py) runs
# each developer's command through tests/lifecycle/driver.py.
DRIVER_NAMES = frozenset(
    {
        "TeamWorld",
        "apm_binary",
        "apm_binary_path",
        "apm_command",
        # The apm script of a wheel built from the tree (tests/integration/conftest.py).
        "apm_wheel_binary",
        "apm_engine_command",
        "ApmLifecycleRunner",
        "driver",
        "lifecycle_template",
        "lifecycle_world",
        "run_edit_cell",
        "run_kill_cell",
        "run_upgrade_cell",
    }
)
DRIVER_STRINGS = frozenset({"APM_BINARY_PATH", "APM_LIFECYCLE_DRIVER"})


# AQ003 credit for test-kit READ helpers: definitions that read on-disk state or a
# command's output and hand it back, so a test asserting on a call to one observes that
# state. Each entry is (defining module, qualname); a function is credited where the test
# module imports it unrenamed, a method only on an instance the test binds from its class.
# Module-local helpers are never credited. The list is closed: it grows only with a named
# reviewer (the quality-bar owner signs each entry), and read_helper_problems() refuses an
# entry whose definition does not itself observe, so a constant-returning helper fails.
READ_HELPERS: frozenset[tuple[str, str]] = frozenset(
    {
        ("src/apm_cli/utils/yaml_io.py", "load_yaml"),
        ("tests/integration/_dependency_graph_world.py", "World.deployed"),
        ("tests/integration/_dependency_graph_world.py", "World.lock"),
        ("tests/integration/_dependency_graph_world.py", "World.lock_bytes"),
        ("tests/integration/_dependency_graph_world.py", "World.locked"),
        ("tests/integration/_dependency_graph_world.py", "World.modules"),
        ("tests/integration/_marketplace_pack_kit.py", "MarketplacePackWorld.lock"),
        ("tests/integration/_marketplace_pack_kit.py", "tree_bytes"),
        ("tests/integration/_mcp_chain_kit.py", "Chain.lock"),
        ("tests/integration/_mcp_chain_kit.py", "Chain.servers"),
        ("tests/integration/_policy_scope_kit.py", "file_digest"),
        ("tests/integration/_policy_scope_kit.py", "lock_repo_urls"),
        ("tests/integration/_policy_scope_kit.py", "tree_snapshot"),
        ("tests/integration/_target_compile_kit.py", "output"),
    }
)
_FACTORIES = frozenset({"create"})


@dataclass(frozen=True)
class ReadCredit:
    """The READ helpers one test module can call: imported functions, and the methods of
    imported classes (by class name), plus the module's own factories returning them."""

    functions: frozenset[str] = frozenset()
    classes: Mapping[str, frozenset[str]] = field(default_factory=dict)
    factories: Mapping[str, str] = field(default_factory=dict)
    module_path: str = ""


def _imported_path(statement: ast.ImportFrom, module_path: str) -> str:
    """The repository path of the module *statement* imports from."""
    if statement.level:
        package = module_path.split("/")[:-1]
        package = package[: len(package) - (statement.level - 1)]
        parts = [*package, *(statement.module or "").split(".")]
    else:
        parts = (statement.module or "").split(".")
        if parts[0] == "apm_cli":
            parts = ["src", *parts]
    return "/".join(part for part in parts if part) + ".py"


def _bindings(tree: ast.AST, *, nested: bool = True) -> dict[str, int]:
    """How many times each name is bound in *tree* (stores, defs, imports, args).

    With ``nested=False`` only the module's own scope counts: a nested def or class
    binds its name, but its body is another scope.
    """
    counts: dict[str, int] = {}

    def bind(name: str) -> None:
        counts[name] = counts.get(name, 0) + 1

    pending = list(tree.body) if not nested else [tree]
    while pending:
        node = pending.pop()
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store | ast.Del):
            bind(node.id)
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            bind(node.name)
            if not nested and node in tree.body:
                continue
        elif isinstance(node, ast.alias):
            bind(node.asname or node.name.split(".")[0])
        elif isinstance(node, ast.arg):
            bind(node.arg)
        pending.extend(ast.iter_child_nodes(node))
    return counts


def _credit_imports(
    statements: list[ast.AST],
    module_path: str,
    bound: Mapping[str, int],
    functions: set[str],
    classes: dict[str, frozenset[str]],
) -> None:
    """Credit each unrenamed import of a listed helper bound only by that import."""
    for node in statements:
        if not isinstance(node, ast.ImportFrom):
            continue
        source = _imported_path(node, module_path)
        for alias in node.names:
            if alias.asname not in (None, alias.name) or bound.get(alias.name) != 1:
                continue
            if (source, alias.name) in READ_HELPERS:
                functions.add(alias.name)
            methods = frozenset(
                qualname.split(".", 1)[1]
                for path, qualname in READ_HELPERS
                if path == source and qualname.startswith(f"{alias.name}.")
            )
            if methods:
                classes[alias.name] = methods


def read_credit(tree: ast.Module, module_path: str) -> ReadCredit:
    """The module-level :class:`ReadCredit` of test module *tree* at *module_path*.

    Only a module-level, unrenamed import counts, and only while the module's own scope
    binds that name nowhere else (a local def, an assignment or a second import shadows
    it). A test's own imports and rebindings are applied per test (_function_credit).
    """
    functions: set[str] = set()
    classes: dict[str, frozenset[str]] = {}
    bound = _bindings(tree, nested=False)
    _credit_imports(tree.body, module_path, bound, functions, classes)
    factories = {
        node.name: node.returns.id
        for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and isinstance(node.returns, ast.Name)
        and node.returns.id in classes
        and bound.get(node.name) == 1
    }
    return ReadCredit(frozenset(functions), classes, factories, module_path)


def _function_credit(function: ast.AST, credit: ReadCredit) -> ReadCredit:
    """*credit* as one test sees it: a name the test rebinds loses its module credit,
    and an import inside the test credits that test alone."""
    bound = _bindings(function)
    bound.pop(getattr(function, "name", ""), None)
    functions = {name for name in credit.functions if not bound.get(name)}
    classes = {name: methods for name, methods in credit.classes.items() if not bound.get(name)}
    local = [node for node in ast.walk(function) if isinstance(node, ast.ImportFrom)]
    _credit_imports(local, credit.module_path, bound, functions, classes)
    factories = {
        name: cls
        for name, cls in credit.factories.items()
        if cls in classes and not bound.get(name)
    }
    return ReadCredit(frozenset(functions), classes, factories, credit.module_path)


def _instances(function: ast.AST, credit: ReadCredit) -> dict[str, frozenset[str]]:
    """Names *function* binds to an instance of a credited class -> its READ methods."""
    found: dict[str, frozenset[str]] = {}
    arguments = getattr(function, "args", None)
    for arg in [
        *(arguments.args if arguments else ()),
        *(arguments.kwonlyargs if arguments else ()),
    ]:
        if isinstance(arg.annotation, ast.Name) and arg.annotation.id in credit.classes:
            found[arg.arg] = credit.classes[arg.annotation.id]
    for node in ast.walk(function):
        if not (isinstance(node, ast.Assign) and isinstance(node.value, ast.Call)):
            continue
        callee, cls = node.value.func, None
        if isinstance(callee, ast.Name):
            cls = callee.id if callee.id in credit.classes else credit.factories.get(callee.id)
        elif (
            isinstance(callee, ast.Attribute)
            and callee.attr in _FACTORIES
            and isinstance(callee.value, ast.Name)
            and callee.value.id in credit.classes
        ):
            cls = callee.value.id
        if cls is not None:
            for target in node.targets:
                if isinstance(target, ast.Name):
                    found[target.id] = credit.classes[cls]
    # A receiver rebound anywhere in the test (a later MagicMock) is not credited.
    bound = _bindings(function)
    return {name: methods for name, methods in found.items() if bound.get(name) == 1}


def _reads_through_helper(
    node: ast.Call, credit: ReadCredit, instances: Mapping[str, frozenset[str]]
) -> bool:
    func = node.func
    if isinstance(func, ast.Name):
        return func.id in credit.functions
    return (
        isinstance(func, ast.Attribute)
        and isinstance(func.value, ast.Name)
        and func.attr in instances.get(func.value.id, ())
    )


def _definition(tree: ast.Module, qualname: str) -> ast.AST | None:
    scope: list[ast.stmt] = tree.body
    found: ast.AST | None = None
    for part in qualname.split("."):
        found = next(
            (
                node
                for node in scope
                if isinstance(node, ast.FunctionDef | ast.ClassDef) and node.name == part
            ),
            None,
        )
        if found is None:
            return None
        scope = found.body  # type: ignore[union-attr]
    return found


def _delegate(call: ast.Call, owner: str | None, tree: ast.Module, path: str):
    """The (module, qualname) a call inside a listed definition resolves to, else None:
    ``self.m()`` in class *owner*, or a bare name defined or imported (unrenamed) there."""
    func = call.func
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        return (path, f"{owner}.{func.attr}") if func.value.id == "self" and owner else None
    if not isinstance(func, ast.Name):
        return None
    if any(isinstance(node, ast.FunctionDef) and node.name == func.id for node in tree.body):
        return (path, func.id)
    for node in tree.body:
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name == func.id and alias.asname in (None, alias.name):
                    return (_imported_path(node, path), alias.name)
    return None


def _own_nodes(definition: ast.AST) -> Iterator[ast.AST]:
    """The nodes *definition* itself executes: never a nested def, lambda or class body."""
    pending = list(ast.iter_child_nodes(definition))
    while pending:
        node = pending.pop()
        yield node
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda | ast.ClassDef):
            pending.extend(ast.iter_child_nodes(node))


def _helper_body_observes(definition: ast.AST) -> bool:
    """Whether *definition*'s own body reads an observable attribute or call. Unlike a
    test, a helper earns nothing from a variable that happens to share a fixture name."""
    return any(
        (isinstance(node, ast.Attribute) and node.attr in OBSERVABLE_ATTRIBUTES)
        or (isinstance(node, ast.Call) and _call_name(node) in OBSERVABLE_CALLS)
        for node in _own_nodes(definition)
    )


def read_helper_problems(
    root: Path, helpers: frozenset[tuple[str, str]] = READ_HELPERS
) -> list[str]:
    """Each listed READ helper whose definition is missing or reaches no observation.

    A definition is valid when its body observes (an observable attribute or call), or
    when it calls a listed definition that is itself valid, resolved by binding
    (``self.lock()`` to ``Class.lock``, a name to its own def or import), never by name.
    A helper returning a constant, or delegating only to one, is refused.
    """
    problems = []
    direct: set[tuple[str, str]] = set()
    delegates: dict[tuple[str, str], set[tuple[str, str]]] = {}
    for entry in sorted(helpers):
        path, qualname = entry
        source = root / path
        tree = ast.parse(source.read_text(encoding="utf-8")) if source.is_file() else None
        node = _definition(tree, qualname) if tree is not None else None
        if not isinstance(node, ast.FunctionDef):
            problems.append(f"{path}::{qualname}: no such definition")
            continue
        if _helper_body_observes(node):
            direct.add(entry)
        owner = qualname.rsplit(".", 1)[0] if "." in qualname else None
        delegates[entry] = {
            target
            for child in _own_nodes(node)
            if isinstance(child, ast.Call)
            and (target := _delegate(child, owner, tree, path)) in helpers
            and target != entry
        }
    valid = set(direct)
    while True:
        grown = {entry for entry, targets in delegates.items() if targets & valid} - valid
        if not grown:
            break
        valid |= grown
    problems += [
        f"{path}::{qualname}: reads no on-disk state or output"
        for path, qualname in sorted(delegates)
        if (path, qualname) not in valid
    ]
    return sorted(problems)


def module_markers(tree: ast.Module) -> frozenset[str]:
    """Return mark names declared by the module-level ``pytestmark`` assignment."""
    names: set[str] = set()
    for statement in tree.body:
        targets = (
            statement.targets
            if isinstance(statement, ast.Assign)
            else [statement.target]
            if isinstance(statement, ast.AnnAssign)
            else []
        )
        if not any(
            isinstance(target, ast.Name) and target.id == "pytestmark" for target in targets
        ):
            continue
        for node in ast.walk(statement.value or ast.Constant(None)):  # type: ignore[union-attr]
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Attribute)
                and node.value.attr == "mark"
            ):
                names.add(node.attr)
    return frozenset(names)


def _call_name(node: ast.Call) -> str:
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


def _observes(
    node: ast.AST,
    observable: set[str],
    credit: ReadCredit | None = None,
    instances: Mapping[str, frozenset[str]] | None = None,
) -> bool:
    for child in ast.walk(node):
        if isinstance(child, ast.Attribute) and child.attr in OBSERVABLE_ATTRIBUTES:
            return True
        if isinstance(child, ast.Call) and _call_name(child) in OBSERVABLE_CALLS:
            return True
        if (
            credit is not None
            and isinstance(child, ast.Call)
            and _reads_through_helper(child, credit, instances or {})
        ):
            return True
        if isinstance(child, ast.Name) and (
            child.id in observable or child.id in OBSERVABLE_FIXTURES
        ):
            return True
    return False


def _is_unittest_assertion(node: ast.Call) -> bool:
    """Return whether a call is ``self.assert*`` (judged like a bare assert)."""
    func = node.func
    return (
        isinstance(func, ast.Attribute)
        and isinstance(func.value, ast.Name)
        and func.value.id == "self"
        and func.attr.startswith("assert")
    )


def _assigned_names(node: ast.AST) -> set[str]:
    return {child.id for child in ast.walk(node) if isinstance(child, ast.Name)}


def asserts_observable_outcome(
    function: ast.FunctionDef | ast.AsyncFunctionDef, credit: ReadCredit | None = None
) -> bool:
    """Return whether a test asserts output, an exit code or durable state.

    *credit* (the module's :func:`read_credit`) also counts a call to a listed READ
    helper as an observation.
    """
    if credit is not None:
        credit = _function_credit(function, credit)
    instances = _instances(function, credit) if credit is not None else {}
    observable: set[str] = set()
    for _ in range(2):
        for node in ast.walk(function):
            if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)) and node.value:
                if _observes(node.value, observable, credit, instances):
                    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                    for target in targets:
                        observable |= _assigned_names(target)
            elif isinstance(node, (ast.With, ast.AsyncWith)):
                for item in node.items:
                    if item.optional_vars is not None and _observes(
                        item.context_expr, observable, credit, instances
                    ):
                        observable |= _assigned_names(item.optional_vars)
            elif isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)) and _observes(
                node.iter, observable, credit, instances
            ):
                observable |= _assigned_names(node.target)
    for node in ast.walk(function):
        if isinstance(node, ast.Assert) and _observes(node.test, observable, credit, instances):
            return True
        if isinstance(node, ast.Call):
            name = _call_name(node)
            if _is_unittest_assertion(node):
                if any(
                    _observes(arg, observable, credit, instances)
                    for arg in (*node.args, *node.keywords)
                ):
                    return True
            elif name == "raises" or (
                HELPER_ASSERTION.match(name) and not MOCK_ASSERTIONS.match(name)
            ):
                return True
    return False


def _owner_module_path(root: Path, module: str) -> Path | None:
    relative = Path("src", *module.split("."))
    for candidate in (relative.with_suffix(".py"), relative / "__init__.py"):
        if (root / candidate).is_file():
            return root / candidate
    return None


def owner_imports(root: Path, tree: ast.Module) -> tuple[dict[str, str], set[str]]:
    """Return (local name -> owner module or symbol, imported owner modules)."""
    names: dict[str, str] = {}
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".", 1)[0] == OWNER_PACKAGE:
                    modules.add(alias.name)
                    if alias.asname:
                        names[alias.asname] = alias.name
        elif (
            isinstance(node, ast.ImportFrom)
            and node.module
            and node.module.split(".", 1)[0] == OWNER_PACKAGE
            and node.level == 0
        ):
            modules.add(node.module)
            for alias in node.names:
                qualified = f"{node.module}.{alias.name}"
                if _owner_module_path(root, qualified) is not None:
                    modules.add(qualified)
                names[alias.asname or alias.name] = qualified
    return names, modules


def _defined_names(path: Path, cache: dict[Path, frozenset[str]]) -> frozenset[str]:
    if path not in cache:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        defined: set[str] = set()
        for statement in tree.body:
            if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                defined.add(statement.name)
            elif isinstance(statement, (ast.Assign, ast.AnnAssign)):
                targets = (
                    statement.targets if isinstance(statement, ast.Assign) else [statement.target]
                )
                defined |= {
                    child.id
                    for target in targets
                    for child in ast.walk(target)
                    if isinstance(child, ast.Name)
                }
        cache[path] = frozenset(defined)
    return cache[path]


def _patch_target(node: ast.Call, names: dict[str, str]) -> tuple[str, str] | None:
    """Return (module or symbol, attribute) patched by one call, if any."""
    func = node.func
    name = _call_name(node)
    is_object = isinstance(func, ast.Attribute) and func.attr == "object"
    is_patch = name == "patch" or (
        is_object and isinstance(func.value, (ast.Name, ast.Attribute))  # type: ignore[union-attr]
    )
    is_setattr = name == "setattr" and isinstance(func, ast.Attribute)
    if not (is_patch or is_setattr) or not node.args:
        return None
    first = node.args[0]
    if isinstance(first, ast.Constant) and isinstance(first.value, str):
        if is_object or "." not in first.value:
            return None
        module, _sep, attribute = first.value.rpartition(".")
        return module, attribute
    if (
        isinstance(first, ast.Name)
        and first.id in names
        and len(node.args) > 1
        and isinstance(node.args[1], ast.Constant)
        and isinstance(node.args[1].value, str)
    ):
        return names[first.id], node.args[1].value
    return None


def owner_patches(
    root: Path,
    tree: ast.Module,
    cache: dict[Path, frozenset[str]],
    *,
    defined_only: bool,
) -> Iterator[tuple[int, str]]:
    """Yield (line, target) for patches of an owner module the test imports.

    With ``defined_only`` the patched attribute must be defined in that owner
    module (patching an imported collaborator where it is looked up is fine).
    """
    names, modules = owner_imports(root, tree)
    symbols = {value for value in names.values() if value not in modules}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        target = _patch_target(node, names)
        if target is None:
            continue
        owner, attribute = target
        if owner in symbols:
            owner, attribute = owner.rpartition(".")[0], owner.rpartition(".")[2]
        if owner not in modules:
            continue
        if defined_only:
            path = _owner_module_path(root, owner)
            if path is None or attribute not in _defined_names(path, cache):
                continue
        yield node.lineno, f"{owner}.{attribute}"


def uses_cli_runner(tree: ast.Module) -> bool:
    """Return whether the module drives the CLI in-process through CliRunner."""
    return any(
        (isinstance(node, ast.Name) and node.id == "CliRunner")
        or (isinstance(node, ast.alias) and node.name.endswith("CliRunner"))
        for node in ast.walk(tree)
    )


def drives_installed_cli(tree: ast.Module) -> bool:
    """Return whether the module runs the installed ``apm`` executable."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in DRIVER_NAMES:
            return True
        if isinstance(node, ast.arg) and node.arg in DRIVER_NAMES:
            return True
        if isinstance(node, ast.alias) and (node.asname or node.name) in DRIVER_NAMES:
            return True
        if isinstance(node, ast.Constant) and node.value in DRIVER_STRINGS:
            return True
        if (
            isinstance(node, (ast.List, ast.Tuple))
            and node.elts
            and isinstance(node.elts[0], ast.Constant)
            and node.elts[0].value == "apm"
        ):
            return True
        if (
            isinstance(node, ast.Call)
            and _call_name(node) == "which"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and node.args[0].value == "apm"
        ):
            return True
    return False
