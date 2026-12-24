"""Harness knowledge stays in the target registry.

``registry_delegation.harness_name_literals``: a harness (target) is declared
as data in ``core/target_catalog.py`` and ``integration/targets.py``, with its
MCP env reference row in ``mcp_env_reference.py``, its reader record in
``lens/readers/records.py`` and its user-root variable in
``integration/user_root_paths.py``. Outside
those registry files, no ``src/apm_cli`` string literal may equal the name, an
alias, or the root directory (with or without a trailing ``/``) of a target
that is not in the frozen legacy allowlist ``HARNESS_LITERAL_LEGACY_PATH``.
Matching is exact, never a substring. Targets registered before the guard keep
their literals; every later harness is registry data only. The allowlist only
shrinks: an entry that is no longer a catalog target or deprecated alias is
stale.

``registry_delegation.native_settings_writer``: the documented native plugin
activation keys and the shared settings writer belong to the native plugin
registration owners; no other module spells those keys or writes through
``write_settings_document``.
"""

from __future__ import annotations

import ast
import json
from collections.abc import Iterable

from scripts.architecture_linter.checks.registry_shared import GROUP, _python_paths
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import checked_facts, violation
from scripts.architecture_linter.models import Rule, Violation

RULE_HARNESS_LITERALS = "registry_delegation.harness_name_literals"
GUARD_HARNESS_LITERALS = "registry-delegation-harness-name-literals"
RULE_MCP_JSON_VALUES = "registry_delegation.mcp_json_value_encoding"
GUARD_MCP_JSON_VALUES = "registry-delegation-mcp-json-value-encoding"
RULE_NATIVE_SETTINGS = "registry_delegation.native_settings_writer"
GUARD_NATIVE_SETTINGS = "registry-delegation-native-settings-writer"

HARNESS_LITERAL_LEGACY_PATH = ".apm/architecture/harness-literal-legacy.json"
_CATALOG = "src/apm_cli/core/target_catalog.py"
_PROFILES = "src/apm_cli/integration/targets.py"
_ENV_REFERENCES = "src/apm_cli/mcp_env_reference.py"
# Per-harness reader records (what each harness documents reading) are registry
# data keyed like KNOWN_TARGETS, pinned to it by tests/unit/lens/readers.
_READERS = "src/apm_cli/lens/readers/records.py"
# The harness user-root variables (USER_ROOT_VARIABLES) are registry data keyed like
# KNOWN_TARGETS; their owner is an import-light leaf that integration/targets.py
# re-exports (#6824).
_USER_ROOTS = "src/apm_cli/integration/user_root_paths.py"
_REGISTRY_FILES = frozenset({_CATALOG, _PROFILES, _ENV_REFERENCES, _READERS, _USER_ROOTS})
# Import-light mirror of the registry roots, pinned to KNOWN_TARGETS by the
# coverage cell in tests/integration/test_verdict_record.py.
_LITERAL_MIRRORS = frozenset({"src/apm_cli/install/verdict_record.py"})
_SRC = "src/apm_cli/"

_NATIVE_SETTINGS_KEYS = frozenset({"extraKnownMarketplaces", "enabledPlugins"})
_NATIVE_SETTINGS_OWNERS = (
    "src/apm_cli/native_plugins/",
    "src/apm_cli/claude_plugins/registrar.py",
    "src/apm_cli/copilot_plugins/registrar.py",
)


def _str(node: ast.AST | None) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _keyword(call: ast.Call, name: str) -> ast.AST | None:
    return next((kw.value for kw in call.keywords if kw.arg == name), None)


def _catalog_targets(provider: FactsProvider) -> dict[str, tuple[str, ...]]:
    """Catalog name -> aliases, read from the ``_capability(...)`` declarations."""
    index = provider.tree_index(_CATALOG)
    targets: dict[str, tuple[str, ...]] = {}
    for node in index.nodes if index is not None else ():
        if not (isinstance(node, ast.Call) and getattr(node.func, "id", None) == "_capability"):
            continue
        name = _str(node.args[0]) if node.args else None
        aliases = _keyword(node, "aliases")
        if name is not None:
            elts = aliases.elts if isinstance(aliases, ast.Tuple) else ()
            targets[name] = tuple(value for value in map(_str, elts) if value)
    return targets


def _profile_roots(provider: FactsProvider) -> dict[str, str]:
    """Profile name -> ``root_dir``, read from the ``KNOWN_TARGETS`` declarations."""
    index = provider.tree_index(_PROFILES)
    roots: dict[str, str] = {}
    for node in index.nodes if index is not None else ():
        if not isinstance(node, ast.Dict):
            continue
        for key, value in zip(node.keys, node.values, strict=True):
            name = _str(key)
            if name is not None and isinstance(value, ast.Call):
                root = _str(_keyword(value, "root_dir"))
                if root is not None:
                    roots[name] = root
    return roots


def _load_legacy(provider: FactsProvider) -> tuple[list[str] | None, Violation | None]:
    text, error = provider.source_cache.read(HARNESS_LITERAL_LEGACY_PATH)
    if text is None:
        return None, violation(RULE_HARNESS_LITERALS, HARNESS_LITERAL_LEGACY_PATH, f"{error}")
    try:
        document = json.loads(text)
    except json.JSONDecodeError as exc:
        return None, violation(RULE_HARNESS_LITERALS, HARNESS_LITERAL_LEGACY_PATH, exc.msg)
    names = document.get("targets") if isinstance(document, dict) else None
    if set(document) != {"version", "targets"} or not isinstance(names, list):
        return None, violation(
            RULE_HARNESS_LITERALS,
            HARNESS_LITERAL_LEGACY_PATH,
            'allowlist must be {"version": 1, "targets": [<name>, ...]}',
        )
    return names, None


def _forbidden_tokens(
    targets: dict[str, tuple[str, ...]], roots: dict[str, str], legacy: set[str]
) -> dict[str, str]:
    """Literal -> owning target, for every target outside the legacy allowlist."""
    legacy_tokens = {
        token for name in legacy for token in (name, *targets.get(name, ()), roots.get(name, name))
    }
    forbidden: dict[str, str] = {}
    for name, aliases in targets.items():
        if name in legacy:
            continue
        root = roots.get(name)
        candidates = (name, *aliases, *((root, f"{root}/") if root else ()))
        for token in candidates:
            if token.rstrip("/") not in legacy_tokens:
                forbidden[token] = name
    return forbidden


def check_harness_name_literals(provider: FactsProvider) -> tuple[Violation, ...]:
    """No harness literal of a post-guard target outside the registry files."""
    legacy, failure = _load_legacy(provider)
    if legacy is None:
        return (failure,) if failure is not None else ()
    targets = _catalog_targets(provider)
    findings: list[Violation] = []
    known = set(targets) | {"vscode"}
    if legacy != sorted(set(legacy)):
        findings.append(
            violation(RULE_HARNESS_LITERALS, HARNESS_LITERAL_LEGACY_PATH, "must be sorted, unique")
        )
    findings.extend(
        violation(
            RULE_HARNESS_LITERALS,
            HARNESS_LITERAL_LEGACY_PATH,
            f"stale legacy entry {name}: not a catalog target; remove it",
        )
        for name in legacy
        if name not in known
    )
    forbidden = _forbidden_tokens(targets, _profile_roots(provider), set(legacy))
    for path in _python_paths(provider, under=_SRC):
        if path in _REGISTRY_FILES or path in _LITERAL_MIRRORS:
            continue
        facts, read_failures = checked_facts(provider, path, RULE_HARNESS_LITERALS)
        findings.extend(read_failures)
        for literal in facts.literals:
            try:
                value = ast.literal_eval(literal.value_repr)
            except (ValueError, SyntaxError):
                continue
            if isinstance(value, str) and value in forbidden:
                findings.append(
                    violation(
                        RULE_HARNESS_LITERALS,
                        path,
                        f"harness literal {value!r} of target '{forbidden[value]}' outside "
                        "the target registry; declare it as registry data",
                        line=literal.line,
                    )
                )
    return tuple(findings)


def check_native_settings_writer(provider: FactsProvider) -> Iterable[Violation]:
    """Native activation keys and the settings writer stay with their owners."""
    findings: list[Violation] = []
    for path in _python_paths(provider, under=_SRC):
        if path.startswith(_NATIVE_SETTINGS_OWNERS):
            continue
        facts, read_failures = checked_facts(provider, path, RULE_NATIVE_SETTINGS)
        findings.extend(read_failures)
        findings.extend(
            violation(
                RULE_NATIVE_SETTINGS,
                path,
                "write_settings_document is owned by native plugin registration",
                line=call.line,
            )
            for call in facts.calls
            if call.qualname.split(".")[-1] == "write_settings_document"
        )
        findings.extend(
            violation(
                RULE_NATIVE_SETTINGS,
                path,
                "native activation keys are owned by native_plugins/settings.py",
                line=literal.line,
            )
            for literal in facts.literals
            if literal.value_repr.strip("'\"") in _NATIVE_SETTINGS_KEYS
        )
    return tuple(findings)


_MCP_JSON_OWNER = "src/apm_cli/adapters/client/mcp_json_values.py"
_MCP_JSON_WRITER = "src/apm_cli/adapters/client/kiro.py"
_MCP_JSON_DEFS = ("encode_mcp_server", "declared_refusal", "name_collision")


def check_mcp_json_value_encoding(provider: FactsProvider) -> tuple[Violation, ...]:
    """One owner encodes registry-declared MCP JSON values; the shared writer applies it."""
    findings: list[Violation] = []
    for path in _python_paths(provider, under=_SRC):
        facts, read_failures = checked_facts(provider, path, RULE_MCP_JSON_VALUES)
        findings.extend(read_failures)
        findings.extend(
            violation(RULE_MCP_JSON_VALUES, path, f"{d.name} is owned by {_MCP_JSON_OWNER}")
            for d in facts.definitions
            if d.name in _MCP_JSON_DEFS and path != _MCP_JSON_OWNER
        )
    writer, read_failures = checked_facts(provider, _MCP_JSON_WRITER, RULE_MCP_JSON_VALUES)
    called = {call.qualname.split(".")[-1] for call in writer.calls}
    # The formatter itself encodes, so writes and comparisons render one entry.
    formatted = {
        call.qualname.split(".")[-1]
        for call in writer.calls
        if call.scope == "_format_server_config"
    }
    findings.extend(read_failures)
    findings.extend(
        violation(RULE_MCP_JSON_VALUES, _MCP_JSON_WRITER, f"the MCP JSON writer must call {name}")
        for name in _MCP_JSON_DEFS
        if name not in called
    )
    if "encode_mcp_server" not in formatted:
        findings.append(
            violation(
                RULE_MCP_JSON_VALUES,
                _MCP_JSON_WRITER,
                "the MCP JSON formatter must apply encode_mcp_server",
            )
        )
    return tuple(findings)


RULES: tuple[Rule, ...] = (
    Rule(
        id=RULE_MCP_JSON_VALUES,
        group=GROUP,
        guard_ids=(GUARD_MCP_JSON_VALUES,),
        description="MCP JSON value encoding has one owner and the shared writer applies it.",
        check=check_mcp_json_value_encoding,
    ),
    Rule(
        id=RULE_HARNESS_LITERALS,
        group=GROUP,
        guard_ids=(GUARD_HARNESS_LITERALS,),
        description="Harness names and roots of new targets live only in the target registry.",
        check=check_harness_name_literals,
    ),
    Rule(
        id=RULE_NATIVE_SETTINGS,
        group=GROUP,
        guard_ids=(GUARD_NATIVE_SETTINGS,),
        description="Native plugin settings keys and writes stay with their registration owners.",
        check=check_native_settings_writer,
    ),
)
