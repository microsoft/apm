"""Package manifests are read only through the sealed readers (#5838).

``models/manifest_io.read_manifest_text`` and ``utils/yaml_io.load_yaml`` /
``load_yaml_roundtrip`` are the manifest readers: each serves the verified bytes
of a sealed local plugin image (``utils/sealed_files``), so a manifest swapped
into the image after it was verified is never read. Closed world over install
and every module that reads a package image's manifest: no raw read
(``.read_text()`` / ``.read_bytes()`` / ``.open()``, ``open(...)``,
``yaml.safe_load(...)``) of an expression that names a manifest -- a manifest
path helper, ``<dir> / "apm.yml"``, a name bound to either, or a conventional
manifest-path name. Each allowed exception is listed with its reason.
"""

from __future__ import annotations

import ast

from scripts.architecture_linter.checks.contracts_lockfile_regular_read import (
    _SCOPES,
    _own_nodes,
)
from scripts.architecture_linter.checks.lexical_shared import python_paths
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import checked_facts, source_text, violation
from scripts.architecture_linter.models import Violation

GUARD_MANIFEST_TEXT_READ = "install-deployment-manifest-text-read"
_SCAN_ROOT = "src/apm_cli/install/"
# Package-image manifest readers outside install (#5838 F1).
_SCAN_FILES = (
    "src/apm_cli/models/validation.py",
    "src/apm_cli/deps/plugin_parser.py",
    "src/apm_cli/deps/package_validator.py",
    "src/apm_cli/agent_plugins/loader.py",
    "src/apm_cli/deps/_shared.py",
)
_PATH_CALLS = frozenset({"manifest_file", "get_manifest_path", "scope_manifest_path"})
_PATH_NAMES = frozenset({"apm_yml", "apm_yml_path", "manifest_path", "manifest_yml"})
_FILE_NAMES = frozenset({"apm.yml"})
_DIRECT_READS = frozenset({"read_text", "read_bytes", "open"})
# load_yaml / load_yaml_roundtrip are sealed readers themselves; these are not.
_RAW_READ_FUNCTIONS = frozenset({"open", "safe_load", "load"})
_TRIGGERS = (*_PATH_CALLS, *_PATH_NAMES, *_FILE_NAMES)
# (file, function) -> why a raw read there never reads a sealed image's manifest.
_ALLOWED = {
    ("src/apm_cli/install/transaction.py", "__init__"): "project manifest rollback snapshot",
    ("src/apm_cli/install/transaction.py", "_manifest_restored"): "project manifest rollback",
    ("src/apm_cli/install/manifest_journal.py", "seal"): "project manifest journal digest",
    ("src/apm_cli/install/manifest_journal.py", "rollback_manifest"): "project manifest rollback",
    ("src/apm_cli/deps/_shared.py", "_is_generated_marketplace_manifest"): (
        "marketplace catalog manifest; a sealed image never carries one"
    ),
    ("src/apm_cli/deps/_shared.py", "materialize_marketplace_manifest"): (
        "marketplace catalog manifest; a sealed image never carries one"
    ),
    ("src/apm_cli/deps/plugin_parser.py", "expected_skills_only_normalization"): (
        "reads its own private scratch synthesis, never an image"
    ),
}


def _called_name(func: ast.expr) -> str | None:
    if isinstance(func, ast.Name):
        return func.id
    return func.attr if isinstance(func, ast.Attribute) else None


def _names_manifest(node: ast.expr, bound: frozenset[str]) -> bool:
    """Whether *node* evaluates to a manifest path (lexically, within one scope)."""
    if isinstance(node, ast.Name):
        return node.id in bound or node.id in _PATH_NAMES
    if isinstance(node, ast.Attribute):
        return node.attr in _PATH_NAMES
    if isinstance(node, ast.Call):
        name = _called_name(node.func)
        if name in _PATH_CALLS:
            return True
        return name == "Path" and len(node.args) == 1 and _names_manifest(node.args[0], bound)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        return isinstance(node.right, ast.Constant) and node.right.value in _FILE_NAMES
    return False


def _bound_names(nodes: list[ast.AST]) -> frozenset[str]:
    """Names this scope binds to a manifest path, in source order."""
    bindings = [n for n in nodes if isinstance(n, ast.Assign | ast.AnnAssign | ast.NamedExpr)]
    bound: set[str] = set()
    for node in sorted(bindings, key=lambda n: (n.lineno, n.col_offset)):
        value = node.value
        if value is None or not _names_manifest(value, frozenset(bound)):
            continue
        for target in node.targets if isinstance(node, ast.Assign) else (node.target,):
            if isinstance(target, ast.Name):
                bound.add(target.id)
    return frozenset(bound)


def _raw_manifest_reads(tree: ast.Module) -> list[tuple[ast.Call, str]]:
    found: list[tuple[ast.Call, str]] = []
    for scope in (tree, *(n for n in ast.walk(tree) if isinstance(n, _SCOPES))):
        nodes = _own_nodes(scope)
        bound = _bound_names(nodes)
        name = getattr(scope, "name", "<module>")
        for node in nodes:
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            direct = (
                isinstance(func, ast.Attribute)
                and func.attr in _DIRECT_READS
                and _names_manifest(func.value, bound)
            )
            passed = (
                _called_name(func) in _RAW_READ_FUNCTIONS
                and bool(node.args)
                and _names_manifest(node.args[0], bound)
            )
            if direct or passed:
                found.append((node, name))
    return sorted(found, key=lambda item: (item[0].lineno, item[0].col_offset))


def check_manifest_text_read(provider: FactsProvider) -> tuple[Violation, ...]:
    """No package-manifest reader bypasses the sealed readers."""
    rule = GUARD_MANIFEST_TEXT_READ
    findings: list[Violation] = []
    paths = (*python_paths(provider, under=_SCAN_ROOT), *_SCAN_FILES)
    for path in paths:
        facts, failures = checked_facts(provider, path, rule, require_python=True)
        findings.extend(failures)
        if failures:
            continue
        text = source_text(facts)
        if not any(token in text for token in _TRIGGERS):
            continue
        for call, scope in _raw_manifest_reads(ast.parse(text, filename=path)):
            if (path, scope) in _ALLOWED:
                continue
            findings.append(
                violation(
                    rule,
                    path,
                    f"line {call.lineno}: apm.yml is read raw; read it through "
                    "models/manifest_io.read_manifest_text or utils/yaml_io.load_yaml, which "
                    "serve a sealed image's verified manifest (#5838)",
                )
            )
    return tuple(findings)
