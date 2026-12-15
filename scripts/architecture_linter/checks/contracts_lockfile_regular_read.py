"""Config, lock, hook and context files are read only as regular files (#5619, #5626, #5627).

The one owner of "never block on a non-regular file" is
``utils/path_security.open_regular_file`` (non-blocking open, judged on the
descriptor). Closed world, one guard per seam:

* lockfile reader -- ``read_lockfile_text`` opens only through it, following links;
* lockfile routes -- every function that reads a lockfile from disk (``LockFile.read``,
  the entry gate, the write authority, install transactions, uninstall and prune
  snapshots, bundle readers) goes through ``read_lockfile_text`` or
  ``read_lockfile_bytes`` and never reads the path itself (#5666);
* lockfile writer -- ``ensure_lockfile_writable`` refuses a non-regular lockfile;
* per-file hook targets -- ``read_per_file_hook`` opens only through it, and the
  Kiro, Copilot and hook-bundle writers read targets only through it; the
  integrators' byte-compare reader ``_read_bytes_no_follow`` opens only through it;
* compiled root context -- ``read_compiled_root`` opens only through it, and the
  user-root compile and cleanup read only through it.
"""

from __future__ import annotations

import ast
from collections.abc import Sequence

from scripts.architecture_linter.checks.lexical_shared import python_paths
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import checked_facts, source_text, violation
from scripts.architecture_linter.models import Rule, Violation

RULE_ID = "contracts-tooling-lockfile-regular-read"
# One guard per seam, each with exactly one mutation case.
READER_GUARD = RULE_ID
ROUTES_GUARD = "contracts-tooling-lockfile-regular-routes"
SCAN_GUARD = "contracts-tooling-lockfile-regular-scan"
WRITER_GUARD = "contracts-tooling-lockfile-regular-write"
HOOK_GUARD = "contracts-tooling-hook-target-regular-read"
ROOT_CONTEXT_GUARD = "contracts-tooling-root-context-regular-read"
GROUP = "contracts_tests"

_READER = "src/apm_cli/deps/lockfile_regular.py"
_LOCKFILE = "src/apm_cli/deps/lockfile.py"
_HOOK_OWNER = "src/apm_cli/integration/hook_ownership.py"
_HOOK_IO = "src/apm_cli/integration/hook_config_io.py"
_BASE_INTEGRATOR = "src/apm_cli/integration/base_integrator.py"
_ROOT_CONTEXT = "src/apm_cli/compilation/root_context_protection.py"
_TEXT = "read_lockfile_text"
_BYTES = "read_lockfile_bytes"
# (file, function, reader): every function that reads a lockfile from disk (#5666).
_READ_ROUTES = (
    (_READER, _TEXT, _BYTES),
    (_LOCKFILE, "LockFile._read_document", _TEXT),
    ("src/apm_cli/deps/lockfile_generator.py", "_read", _TEXT),
    ("src/apm_cli/deps/lockfile_write_authority.py", "_disk_text", _TEXT),
    ("src/apm_cli/deps/lockfile_write_authority.py", "_disk_bytes", _BYTES),
    ("src/apm_cli/install/transaction.py", "_committed_lockfile", _TEXT),
    ("src/apm_cli/install/manifest_journal.py", "_lock_identity", _TEXT),
    (
        "src/apm_cli/install/transaction.py",
        "InstallTransaction.undo_lockfile_migration_on_rollback",
        _BYTES,
    ),
    ("src/apm_cli/install/transaction.py", "InstallTransaction._lock_keeps_legacy_keys", _BYTES),
    ("src/apm_cli/install/transaction.py", "InstallTransaction._undo_lockfile_migration", _BYTES),
    ("src/apm_cli/install/bundle_admission.py", "locked_package_refs", _TEXT),
    ("src/apm_cli/install/phases/claude_plugins.py", "run", _BYTES),
    ("src/apm_cli/commands/uninstall/cli.py", "_native_ownership_before", _BYTES),
    ("src/apm_cli/commands/prune.py", "_decide_before_any_change", _BYTES),
    ("src/apm_cli/commands/prune.py", "prune", _BYTES),
    ("src/apm_cli/commands/prune.py", "_native_ownership", _BYTES),
    ("src/apm_cli/bundle/local_bundle.py", "_read_bundle_lockfile", _TEXT),
    ("src/apm_cli/bundle/unpacker.py", "unpack_bundle", _TEXT),
)
# Per-file hook targets (#5626): every reader of a target APM writes one per
# package and event goes through read_per_file_hook. (file, function, raw reads
# forbidden in the whole scope)
_HOOK_ROUTES = (
    ("src/apm_cli/integration/kiro_hook_integrator.py", "_write_kiro_hook_docs", True),
    ("src/apm_cli/integration/hook_bundle.py", "_same_text", True),
    ("src/apm_cli/integration/hook_integrator.py", "HookIntegrator.integrate_package_hooks", False),
)
# Compiled root-context files (#5627): every reader goes through read_compiled_root.
_ROOT_CONTEXT_ROUTES = (
    (_ROOT_CONTEXT, "clean_redundant_user_root", True),
    ("src/apm_cli/compilation/user_root_context.py", "compile_user_root_contexts", False),
)
_DIRECT_READS = frozenset({"read_text", "read_bytes", "open"})
# SCAN_GUARD (#5666): outside the owner, no raw read of an expression that names
# a lockfile -- a lockfile path helper, ``<dir> / "apm.lock.yaml"`` (or its
# constant), a name bound to either, or a conventional lockfile-path name.
_SCAN_ROOT = "src/apm_cli/"
_LOCK_PATH_CALLS = frozenset({"get_lockfile_path", "resolve_lockfile_path_for_read"})
_LOCK_FILE_NAMES = frozenset({"apm.lock.yaml", "apm.lock"})
_LOCK_NAME_CONSTANTS = frozenset({"LOCKFILE_NAME", "LEGACY_LOCKFILE_NAME"})
_LOCK_PATH_NAMES = frozenset({"lockfile_path", "lf_path"})
_SCAN_TRIGGERS = (*_LOCK_PATH_CALLS, *_LOCK_FILE_NAMES, *_LOCK_NAME_CONSTANTS, *_LOCK_PATH_NAMES)
_RAW_READ_FUNCTIONS = frozenset({"open", "load_yaml"})


def _called_name(func: ast.expr) -> str | None:
    if isinstance(func, ast.Name):
        return func.id
    return func.attr if isinstance(func, ast.Attribute) else None


def _names_lockfile(node: ast.expr, bound: frozenset[str]) -> bool:
    """Whether *node* evaluates to a lockfile path (lexically, within one scope)."""
    if isinstance(node, ast.Name):
        return node.id in bound or node.id in _LOCK_PATH_NAMES
    if isinstance(node, ast.Call):
        name = _called_name(node.func)
        if name in _LOCK_PATH_CALLS:
            return True
        return name == "Path" and len(node.args) == 1 and _names_lockfile(node.args[0], bound)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        right = node.right
        if isinstance(right, ast.Constant):
            return right.value in _LOCK_FILE_NAMES
        return _called_name(right) in _LOCK_NAME_CONSTANTS
    return False


_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)


def _own_nodes(scope: ast.AST) -> list[ast.AST]:
    """Nodes of *scope* itself, not of the functions or classes nested in it."""
    nodes: list[ast.AST] = []
    stack = list(ast.iter_child_nodes(scope))
    while stack:
        node = stack.pop()
        nodes.append(node)
        if not isinstance(node, _SCOPES):
            stack.extend(ast.iter_child_nodes(node))
    return nodes


def _bound_lock_names(nodes: list[ast.AST]) -> frozenset[str]:
    bound: set[str] = set()
    for node in sorted(
        (n for n in nodes if isinstance(n, ast.Assign | ast.AnnAssign | ast.NamedExpr)),
        key=lambda n: (n.lineno, n.col_offset),
    ):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        if node.value is not None and _names_lockfile(node.value, frozenset(bound)):
            bound.update(t.id for t in targets if isinstance(t, ast.Name))
    return frozenset(bound)


def _raw_lockfile_reads(tree: ast.Module) -> list[ast.Call]:
    """Raw reads (``.read_text()``, ``open(...)``, ``load_yaml(...)``) of a lockfile path."""
    found: list[ast.Call] = []
    for scope in (tree, *(n for n in ast.walk(tree) if isinstance(n, _SCOPES))):
        nodes = _own_nodes(scope)
        bound = _bound_lock_names(nodes)
        for node in nodes:
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            direct = (
                isinstance(func, ast.Attribute)
                and func.attr in _DIRECT_READS
                and _names_lockfile(func.value, bound)
            )
            passed = (
                _called_name(func) in _RAW_READ_FUNCTIONS
                and bool(node.args)
                and _names_lockfile(node.args[0], bound)
            )
            if direct or passed:
                found.append(node)
    return sorted(found, key=lambda call: (call.lineno, call.col_offset))


def _scan_raw_lockfile_reads(provider: FactsProvider, findings: list[Violation]) -> None:
    for path in python_paths(provider, under=_SCAN_ROOT):
        if path == _READER:
            continue
        facts, failures = checked_facts(provider, path, RULE_ID, require_python=True)
        findings.extend(failures)
        if failures:
            continue
        text = source_text(facts)
        if not any(token in text for token in _SCAN_TRIGGERS):
            continue
        for call in _raw_lockfile_reads(ast.parse(text, filename=path)):
            findings.append(
                violation(
                    RULE_ID,
                    path,
                    f"line {call.lineno}: a lockfile is read raw; read it through "
                    "deps/lockfile_regular.py (read_lockfile_text / read_lockfile_bytes), "
                    "which never blocks on a FIFO (#5666)",
                )
            )


def _calls(nodes: Sequence[ast.AST], name: str) -> list[ast.Call]:
    return [
        node
        for node in nodes
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == name
    ]


def _reads_directly(nodes: Sequence[ast.AST]) -> bool:
    """Whether the scope reads a file itself (``path.read_text()``, ``open(...)``)."""
    return any(
        isinstance(node, ast.Call)
        and (
            (isinstance(node.func, ast.Attribute) and node.func.attr in _DIRECT_READS)
            or (isinstance(node.func, ast.Name) and node.func.id == "open")
        )
        for node in nodes
    )


def _scope(provider: FactsProvider, path: str, function: str, findings: list[Violation]):
    facts, failures = checked_facts(provider, path, RULE_ID, require_python=True)
    findings.extend(failures)
    if failures or facts.tree_index is None:
        return None
    node = facts.tree_index.function(function)
    if node is None:
        findings.append(violation(RULE_ID, path, f"{function} must exist"))
        return None
    return facts.tree_index.own_scope(node)


def _follows_links(call: ast.Call) -> bool:
    return any(
        keyword.arg == "follow_links"
        and isinstance(keyword.value, ast.Constant)
        and keyword.value.value is True
        for keyword in call.keywords
    )


def _single_opener(
    provider: FactsProvider,
    path: str,
    function: str,
    findings: list[Violation],
    *,
    follow_links: bool,
    one_call: bool = True,
) -> None:
    """*function* opens only through ``open_regular_file`` (one call) and never reads raw."""
    scope = _scope(provider, path, function, findings)
    if scope is None:
        return
    opens = _calls(scope, "open_regular_file")
    ok = (len(opens) == 1 if one_call else bool(opens)) and not _reads_directly(scope)
    if ok and follow_links:
        ok = _follows_links(opens[0])
    if not ok:
        findings.append(
            violation(
                RULE_ID,
                path,
                f"{function} must open only through open_regular_file"
                + ("(path, follow_links=True)" if follow_links else "")
                + ", never block on a FIFO",
            )
        )


def _routes(
    provider: FactsProvider,
    routes: Sequence[tuple[str, str, bool]],
    reader: str,
    findings: list[Violation],
) -> None:
    for path, function, no_raw in routes:
        scope = _scope(provider, path, function, findings)
        if scope is None:
            continue
        if not _calls(scope, reader) or (no_raw and _reads_directly(scope)):
            findings.append(violation(RULE_ID, path, f"{function} must read through {reader} only"))


def check_lockfile_regular_read(provider: FactsProvider) -> tuple[Violation, ...]:
    """Every lockfile, per-file hook target and compiled root-context read never blocks."""
    findings: list[Violation] = []
    # READER_GUARD: read_lockfile_bytes is the one non-blocking lockfile opener.
    _single_opener(provider, _READER, _BYTES, findings, follow_links=True)
    # ROUTES_GUARD: each lockfile disk read goes through that reader, exactly once.
    for path, function, reader in _READ_ROUTES:
        scope = _scope(provider, path, function, findings)
        if scope is None:
            continue
        if len(_calls(scope, reader)) != 1 or _reads_directly(scope):
            findings.append(
                violation(
                    RULE_ID,
                    path,
                    f"{function} must read the lockfile through {reader} only",
                )
            )
    # SCAN_GUARD: no raw read of a lockfile anywhere else in the product.
    _scan_raw_lockfile_reads(provider, findings)
    # WRITER_GUARD: the writer refuses a non-regular lockfile.
    writable = _scope(provider, _LOCKFILE, "ensure_lockfile_writable", findings)
    if writable is not None and len(_calls(writable, "refuse_non_regular")) != 1:
        findings.append(
            violation(
                RULE_ID,
                _LOCKFILE,
                "ensure_lockfile_writable must refuse a non-regular lockfile (refuse_non_regular)",
            )
        )
    # HOOK_GUARD: per-file hook targets.
    _single_opener(provider, _HOOK_IO, "read_per_file_hook", findings, follow_links=True)
    # R125 picks the opener's link mode per caller, so the shared config reader has two calls.
    _single_opener(
        provider, _HOOK_OWNER, "read_hook_object", findings, follow_links=False, one_call=False
    )
    _routes(provider, _HOOK_ROUTES, "read_per_file_hook", findings)
    _single_opener(
        provider, _BASE_INTEGRATOR, "_read_bytes_no_follow", findings, follow_links=False
    )
    # ROOT_CONTEXT_GUARD: compiled root-context files.
    _single_opener(provider, _ROOT_CONTEXT, "read_compiled_root", findings, follow_links=False)
    _routes(provider, _ROOT_CONTEXT_ROUTES, "read_compiled_root", findings)
    return tuple(findings)


RULES = (
    Rule(
        id=RULE_ID,
        group=GROUP,
        guard_ids=(
            READER_GUARD,
            ROUTES_GUARD,
            SCAN_GUARD,
            WRITER_GUARD,
            HOOK_GUARD,
            ROOT_CONTEXT_GUARD,
        ),
        description=(
            "Lockfiles, per-file hook targets and compiled root-context files are read "
            "only through the non-blocking regular-file opener."
        ),
        check=check_lockfile_regular_read,
    ),
)
