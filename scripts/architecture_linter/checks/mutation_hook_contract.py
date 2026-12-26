"""Neutral-hook-contract and hook-command-vocabulary mutation analyzers.

Ports the owner guards recorded in
``.apm/architecture/owners/hooks-integrations.json``:

* ``hooks-integrations-copilot-cli-mcp-paths`` -- AC1 Copilot CLI MCP paths
  owner.
* ``hooks-integrations-claude-mcp-paths`` -- Claude user MCP path owner.
* ``hooks-integrations-neutral-hook-contract`` -- AC2/AC6/AC15c/AC4 hook
  grammar, per-target shape, validate-before-write ordering, drift
  projection (incl. ``check_hook_file_routing_owner`` and
  ``check_hook_config_write_owner`` ported semantically).
* ``hooks-integrations-hook-command-vocabulary`` -- AC15d plugin-root hook
  command parsing owner.

The two semantic (non-lexical) legacy helpers in this domain --
``check_hook_config_write_owner.py`` (write-mutating calls to merge-hook
config paths, with one-hop alias resolution) and the drift-projection
membership check -- are ported here as private ``_nhc_*`` helper functions
consumed only by :func:`_check_neutral_hook_contract`.

Sibling module :mod:`mutation_write_shared` carries the generic span/grep/
scan helpers every mutation-write check family shares.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from scripts.architecture_linter.checks.mutation_write_shared import (
    _SRC,
    GROUP,
    _count_regex_lines,
    _duplicate_scan,
    _has_fixed,
    _has_regex,
    _python_paths,
    _read_required,
    _require,
)
from scripts.architecture_linter.checks.tree_index import FUNCTION_NODES, TreeIndex
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import (
    EXEMPT_MARKER,
    checked_facts,
    forbid_text,
    line_pattern_violations,
    violation,
)
from scripts.architecture_linter.models import FileFacts, Rule, Violation

_INTEGRATION = "src/apm_cli/integration/"


_COPILOT_OWNER = "src/apm_cli/adapters/client/copilot.py"
_COPILOT_PROJECT_OWNER = "src/apm_cli/adapters/client/copilot_project.py"
_RETIRED_MCP_OWNER = "src/apm_cli/install/mcp/retired_destinations.py"
_CLIENT_FACTORY = "src/apm_cli/factory.py"
_MCP_OWNERSHIP = "src/apm_cli/install/mcp/ownership.py"
_MCP_INTEGRATION = "src/apm_cli/install/mcp/integration.py"
_SERVICE_INTEGRATION = "src/apm_cli/install/service_integration.py"
_UPDATE_COMMAND = "src/apm_cli/commands/update.py"
_MCP_ENTRY = "src/apm_cli/install/mcp/entry_integration.py"
_UNINSTALL_ENGINE = "src/apm_cli/commands/uninstall/engine.py"


_MCP_INTEGRATOR = "src/apm_cli/integration/mcp_integrator.py"


_HOOK_INTEGRATOR = "src/apm_cli/integration/hook_integrator.py"


_KIRO_HOOK_INTEGRATOR = "src/apm_cli/integration/kiro_hook_integrator.py"


_HOOK_CONTRACT = "src/apm_cli/hook_contract.py"


_HOOK_OWNERSHIP = "src/apm_cli/integration/hook_ownership.py"

_HOOK_SOURCE_MARKERS = "src/apm_cli/integration/hook_source_markers.py"


_HOOK_COMMAND_PATHS = "src/apm_cli/integration/hook_command_paths.py"

_HOOK_SOURCE_SELECTION = "src/apm_cli/integration/hook_source_selection.py"

_PLUGIN_HOOK_RESOURCES = "src/apm_cli/bundle/plugin_hooks.py"


_AGENT_PLUGIN_LOADER = "src/apm_cli/agent_plugins/loader.py"


_INSTALL_DRIFT = "src/apm_cli/install/drift.py"

_DRIFT_REPLAY_SUPPORT = "src/apm_cli/install/drift_replay_support.py"

_LOCAL_BUNDLE_HOOKS = "src/apm_cli/install/local_bundle_hooks.py"


_DEPLOYABLE_SOURCE_PLAN = "src/apm_cli/install/deployable_source_plan.py"


_HOOK_FILE_ROUTING_TARGETS: tuple[str, ...] = (_HOOK_INTEGRATOR, _KIRO_HOOK_INTEGRATOR)


_MERGE_HOOK_ROOT_DIRS: frozenset[str] = frozenset(
    {".claude", ".codex", ".cursor", ".gemini", ".windsurf", ".antigravity"}
)


_MERGE_HOOK_FILENAMES: frozenset[str] = frozenset({"hooks.json", "settings.json"})


_SIDECAR_FILENAME_FRAGMENT = "apm-hooks.json"


_MUTATING_OPEN_MODE_CHARS: frozenset[str] = frozenset("waX+")


_WRITE_METHOD_NAMES: frozenset[str] = frozenset({"write_text", "write_bytes", "unlink"})


_MODULE_SCOPE = "<module>"


@dataclass(frozen=True)
class _HookConfigWrite:
    """A write-mutating call to a merge-hook config or sidecar path."""

    line: int
    qualname: str


@dataclass(frozen=True)
class _HookRouting:
    """A ``dep_targets_active`` gate wrapping ``_filter_hook_files_for_target``."""

    line: int


def _string_constants(index: TreeIndex, node: ast.AST) -> set[str]:
    """Collect every string-constant fragment in `node`'s subtree."""
    return {
        descendant.value
        for descendant in index.walk(node)
        if isinstance(descendant, ast.Constant) and isinstance(descendant.value, str)
    }


def _mode_is_mutating(mode: ast.AST | None) -> bool:
    """Return whether an ``open`` mode argument (or its absence) mutates."""
    if mode is None:
        return False
    if isinstance(mode, ast.Constant) and isinstance(mode.value, str):
        return any(char in _MUTATING_OPEN_MODE_CHARS for char in mode.value)
    return True


def _open_call_mode_arg(node: ast.Call, *, mode_positional_index: int) -> ast.AST | None:
    """Return the mode argument of an ``open``-shaped call, positional or kw."""
    if len(node.args) > mode_positional_index:
        return node.args[mode_positional_index]
    for keyword in node.keywords:
        if keyword.arg == "mode":
            return keyword.value
    return None


def _mutating_path_operand(node: ast.AST) -> ast.AST | None:
    """Return the path operand of a write-mutating call, or ``None``."""
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    if isinstance(func, ast.Name) and func.id == "open":
        if not node.args:
            return None
        if not _mode_is_mutating(_open_call_mode_arg(node, mode_positional_index=1)):
            return None
        return node.args[0]
    if isinstance(func, ast.Attribute):
        if func.attr == "open":
            if not _mode_is_mutating(_open_call_mode_arg(node, mode_positional_index=0)):
                return None
            return func.value
        if func.attr in _WRITE_METHOD_NAMES:
            return func.value
    return None


def _path_alias_fragments(index: TreeIndex, scope_nodes: Sequence[ast.AST]) -> dict[str, set[str]]:
    """Map ``name = <path-expr>`` locals to their string fragments (one hop)."""
    aliases: dict[str, set[str]] = {}
    for node in scope_nodes:
        if not (isinstance(node, ast.Assign) and len(node.targets) == 1):
            continue
        target = node.targets[0]
        if isinstance(target, ast.Name):
            aliases[target.id] = _string_constants(index, node.value)
    return aliases


def _resolve_operand_fragments(
    index: TreeIndex, operand: ast.AST, aliases: dict[str, set[str]]
) -> set[str]:
    """Resolve a call's path operand to its string-constant fragments."""
    if isinstance(operand, ast.Name) and operand.id in aliases:
        return aliases[operand.id]
    return _string_constants(index, operand)


def _is_hook_config_path(fragments: set[str]) -> bool:
    """Return whether fragments identify a merge-hook config or sidecar path."""
    if any(_SIDECAR_FILENAME_FRAGMENT in fragment for fragment in fragments):
        return True
    has_root_dir = any(fragment in _MERGE_HOOK_ROOT_DIRS for fragment in fragments)
    has_filename = any(fragment in _MERGE_HOOK_FILENAMES for fragment in fragments)
    return has_root_dir and has_filename


def _references_name(index: TreeIndex, node: ast.AST, name: str) -> bool:
    """Return whether `node`'s subtree references an ``ast.Name`` `name`."""
    return any(isinstance(child, ast.Name) and child.id == name for child in index.walk(node))


def _calls_named_function(index: TreeIndex, node: ast.AST, name: str) -> bool:
    """Return whether `node`'s subtree calls a bare function `name`."""
    return any(
        isinstance(child, ast.Call) and isinstance(child.func, ast.Name) and child.func.id == name
        for child in index.walk(node)
    )


def _is_dependency_gated_routing(index: TreeIndex, node: ast.If) -> bool:
    """Return whether an ``if`` gates hook-file routing on dep targets."""
    return _references_name(index, node.test, "dep_targets_active") and _calls_named_function(
        index, node, "_filter_hook_files_for_target"
    )


def _scope_qualname(index: TreeIndex, node: ast.AST) -> str:
    """Return a function's ``Enclosing.name`` qualname, module scope aside.

    Mirrors the composite traversal's scope stack: the immediately enclosing
    ``def``/``class`` name is the prefix, and a module-level definition is
    reported bare.
    """
    anchor = index.definition_anchor(node)
    return node.name if anchor is None else f"{anchor.name}.{node.name}"


def _scope_writes(
    index: TreeIndex, scope_nodes: Sequence[ast.AST], qualname: str
) -> list[_HookConfigWrite]:
    """Detect merge-hook config writes within one own-scope."""
    aliases = _path_alias_fragments(index, scope_nodes)
    findings: list[_HookConfigWrite] = []
    for node in scope_nodes:
        operand = _mutating_path_operand(node)
        if operand is None:
            continue
        fragments = _resolve_operand_fragments(index, operand, aliases)
        if _is_hook_config_path(fragments):
            findings.append(_HookConfigWrite(line=node.lineno, qualname=qualname))
    return findings


def _hook_findings(index: TreeIndex | None) -> tuple[object, ...]:
    """Derive hook write and routing findings for one file, after traversal.

    Emission order matches the pre-order the shared traversal itself would
    have produced: module-scope writes first (module statements are judged on
    the module's direct children only, exactly as the legacy helper's implicit
    module scope was), then each definition's own-scope writes and each
    dependency-gated routing branch in source order.
    """
    if index is None or index.root is None:
        return ()
    findings: list[object] = []
    for node in index.nodes:
        if isinstance(node, ast.Module):
            findings.extend(_scope_writes(index, index.children(node), _MODULE_SCOPE))
        elif isinstance(node, FUNCTION_NODES):
            findings.extend(
                _scope_writes(index, index.own_scope(node), _scope_qualname(index, node))
            )
        if isinstance(node, ast.If) and _is_dependency_gated_routing(index, node):
            findings.append(_HookRouting(line=node.lineno))
    return tuple(findings)


def _count_fixed_lines(facts: FileFacts, needle: str) -> int:
    """Count lexical lines containing `needle` (mirrors ``grep -Fc``)."""
    return sum(1 for line in facts.lines if needle in line)


def _last_line_matching(facts: FileFacts, needle: str) -> int | None:
    """Return the last 1-based line containing fixed `needle`, or ``None``."""
    found: int | None = None
    for number, text in enumerate(facts.lines, start=1):
        if needle in text:
            found = number
    return found


def _first_line_after(facts: FileFacts, needle: str, *, after: int) -> int | None:
    """Return the first 1-based line > `after` containing `needle`."""
    for number, text in enumerate(facts.lines, start=1):
        if number > after and needle in text:
            return number
    return None


def _check_copilot_cli_mcp_paths(provider: FactsProvider) -> Iterable[Violation]:
    """Copilot MCP config paths and destinations come from the Copilot adapters.

    Ports the AC1 guard: the Copilot adapter owns ``mcp-config.json`` under the
    user root that ``integration/targets.py`` selects (``COPILOT_HOME``), the MCP
    integrator constructs clients through ``ClientFactory.create_client``, and
    no other module hard-codes ``.github/mcp.json`` / ``mcp-config.json``.

    The project destination decision (#3866): ``ClientFactory`` routes project
    ``copilot`` to ``CopilotProjectClientAdapter``, which writes workspace-root
    ``.mcp.json`` shared with Claude Code (``SHARED_PROJECT_MCP_DESTINATIONS``);
    only the retired-destination heal names ``.github/mcp.json``. Heal
    eligibility reads the pre-install lock, because the package phase may
    already have rewritten the lock with the running version. Every reader of
    lock MCP claims (install, ``install --mcp``, bundles, uninstall and prune)
    splits retired-file claims off through ``split_mcp_claims`` first, so no
    retired claim acts as live ``.mcp.json`` ownership.
    """
    rule_id = "mutation_writes.copilot_cli_mcp_paths"
    facts_by_path, failures = _read_required(
        provider,
        rule_id,
        (
            _COPILOT_OWNER,
            _MCP_INTEGRATOR,
            _COPILOT_PROJECT_OWNER,
            _CLIENT_FACTORY,
            _MCP_OWNERSHIP,
            _MCP_INTEGRATION,
            _SERVICE_INTEGRATION,
            _UPDATE_COMMAND,
            _MCP_ENTRY,
            _UNINSTALL_ENGINE,
        ),
    )
    findings: list[Violation] = list(failures)
    if not failures:
        for path, needle, message in (
            (
                _CLIENT_FACTORY,
                'if key == "copilot" and not user_scope:',
                "ClientFactory must route project-scope copilot to its project adapter",
            ),
            (
                _CLIENT_FACTORY,
                "return CopilotProjectClientAdapter(project_root=project_root)",
                "ClientFactory must build project copilot clients as CopilotProjectClientAdapter",
            ),
            (
                _COPILOT_PROJECT_OWNER,
                'PROJECT_MCP_JSON = ".mcp.json"',
                "Copilot project MCP servers belong in workspace-root .mcp.json",
            ),
            (
                _COPILOT_PROJECT_OWNER,
                "return self.project_root / PROJECT_MCP_JSON",
                "CopilotProjectClientAdapter must write the workspace-root .mcp.json",
            ),
            (
                _COPILOT_PROJECT_OWNER,
                "class CopilotProjectClientAdapter(ClaudeClientAdapter):",
                "Copilot and Claude Code must render one shared .mcp.json shape",
            ),
            (
                _MCP_OWNERSHIP,
                'frozenset({"claude", "copilot"})',
                "Claude Code and Copilot must share ownership of .mcp.json entries",
            ),
            (
                _MCP_INTEGRATION,
                "heal_basis = pre_install_lock if pre_install_lock is not None else previous_lock",
                "retired-destination heal eligibility must read the pre-install lock",
            ),
            (
                _MCP_INTEGRATION,
                "            apm_version=heal_basis.apm_version,",
                "retired-destination heal eligibility must read the pre-install lock",
            ),
            (
                _MCP_INTEGRATION,
                "        split_mcp_claims(\n            old_mcp_target_servers,",
                "install must split retired MCP claims off before acting on them",
            ),
            (
                _MCP_INTEGRATION,
                "    retired = split_mcp_claims(\n        previous_targets,",
                "bundle MCP reconciliation must split retired MCP claims off first",
            ),
            (
                _MCP_ENTRY,
                "retired = split_mcp_claims(",
                "install --mcp must split retired MCP claims off before acting on them",
            ),
            (
                _UNINSTALL_ENGINE,
                "retired = split_mcp_claims(",
                "uninstall and prune must split retired MCP claims off before cleanup",
            ),
            (
                _SERVICE_INTEGRATION,
                "pre_install_lock=existing_lock,",
                "install must pass the pre-install lock to the MCP heal",
            ),
            (
                _UPDATE_COMMAND,
                "pre_install_lock=existing_lock,",
                "update must pass the pre-install lock to the MCP heal",
            ),
        ):
            findings.extend(
                _require(_has_fixed(facts_by_path[path], needle), rule_id, path, message)
            )
    if not failures:
        findings.extend(
            _require(
                _has_fixed(
                    facts_by_path[_COPILOT_OWNER],
                    'resolve_user_root("copilot") / "mcp-config.json"',
                ),
                rule_id,
                _COPILOT_OWNER,
                "Copilot adapter must place mcp-config.json under the owner-selected user root",
            )
        )
        findings.extend(
            _require(
                _has_fixed(facts_by_path[_MCP_INTEGRATOR], "ClientFactory.create_client("),
                rule_id,
                _MCP_INTEGRATOR,
                "MCP integrator must build Copilot clients via ClientFactory.create_client",
            )
        )
    findings.extend(
        _duplicate_scan(
            provider,
            rule_id=rule_id,
            paths=_python_paths(
                provider,
                under=_SRC,
                exclude=(_COPILOT_OWNER, _COPILOT_PROJECT_OWNER, _RETIRED_MCP_OWNER),
            ),
            pattern=r"\.github/mcp\.json|mcp-config\.json",
            message="Copilot CLI MCP paths must come from the Copilot adapter",
            exempt=True,
        )
    )
    return findings


def _check_claude_mcp_paths(provider: FactsProvider) -> Iterable[Violation]:
    """Claude user cleanup must check the adapter's path before normalization."""
    rule_id = "mutation_writes.claude_mcp_paths"
    owner = "src/apm_cli/adapters/client/claude.py"
    facts_by_path, failures = _read_required(provider, rule_id, (owner, _MCP_INTEGRATOR))
    if failures:
        return failures
    consumer = facts_by_path[_MCP_INTEGRATOR]
    calls = [call for call in consumer.calls if call.scope == "remove_stale"]
    raw = [
        call.line
        for call in calls
        if call.qualname == "ClaudeClientAdapter.resolve_user_claude_unresolved_path"
    ]
    resolved = [
        call.line
        for call in calls
        if call.qualname == "ClaudeClientAdapter.resolve_user_claude_json_path"
    ]
    guarded = len(raw) == len(resolved) == 1 and any(
        call.qualname == "_reject_symlink_config" and raw[0] < call.line < resolved[0]
        for call in calls
    )
    hardcoded = any(
        literal.scope == "remove_stale"
        and literal.value_repr in {repr(".claude.json"), repr("CLAUDE_CONFIG_DIR")}
        for literal in consumer.literals
    )
    return (
        *_require(
            _has_fixed(facts_by_path[owner], 'configured_user_root("claude")'),
            rule_id,
            owner,
            "Claude adapter must select .claude.json under the owner-selected user root",
        ),
        *_require(
            guarded and not hardcoded,
            rule_id,
            _MCP_INTEGRATOR,
            "Claude user cleanup must check the adapter-selected path before normalization",
        ),
    )


def _check_neutral_hook_contract(provider: FactsProvider) -> Iterable[Violation]:
    """Neutral hook source grammar, per-target shape, and drift projection.

    Combines every ``HookIntegrator``/``hook_contract``/``hook_ownership``
    authority the shell enforced under AC2, AC6, AC15, AC15c, and AC4 into
    the single canonical owner guard: validation must precede the native
    write, rewrite scope and Claude project-dir and event-map ownership stay
    single-owner, the neutral IR carries no target vocabulary, hook command
    keys route through ``hook_contract``, per-file routing is not gated by
    dependency targets, merge-hook config writes stay owned by
    ``HookIntegrator``, ownership markers route through ``hook_ownership``,
    shared drift projection routes through ``hook_ownership``, and Cursor
    import preflight stays unconditional at every native-write call site
    (#3129: a cached "already preflighted" flag on the plan object must
    never gate the re-check, because a plan can be reused across projects
    or after a Claude import file is added mid-install).
    """
    rule_id = "mutation_writes.neutral_hook_contract"
    return (
        *_nhc_validation_before_write(provider, rule_id),
        *_nhc_rewrite_scope(provider, rule_id),
        *_nhc_claude_project_dir(provider, rule_id),
        *_nhc_event_map(provider, rule_id),
        *_nhc_cursor_edge(provider, rule_id),
        *_nhc_cursor_preflight_unconditional(provider, rule_id),
        *_nhc_contract_vocabulary(provider, rule_id),
        *_nhc_command_keys(provider, rule_id),
        *_nhc_legacy_native_shapes(provider, rule_id),
        *_nhc_file_routing(provider, rule_id),
        *_nhc_config_writes(provider, rule_id),
        *_nhc_ownership_markers(provider, rule_id),
        *_nhc_drift_projection(provider, rule_id),
        *_nhc_source_retirement(provider, rule_id),
        *_nhc_native_metadata_thaw(provider, rule_id),
    )


def _nhc_validation_before_write(provider: FactsProvider, rule_id: str) -> tuple[Violation, ...]:
    """Hook payload validation must continue before the native payload write."""
    facts, failures = checked_facts(provider, _HOOK_INTEGRATOR, rule_id, require_python=True)
    if failures:
        return failures
    validation_line = _last_line_matching(facts, "if not validation.valid:")
    write_line = _last_line_matching(
        facts, "write_text_if_changed(target_path, json.dumps(rewritten"
    )
    continue_line = (
        _first_line_after(facts, "continue", after=validation_line)
        if validation_line is not None
        else None
    )
    if (
        validation_line is None
        or continue_line is None
        or write_line is None
        or continue_line > write_line
    ):
        return (
            violation(
                rule_id,
                _HOOK_INTEGRATOR,
                "hook payload validation must continue before the native payload write",
            ),
        )
    return ()


def _nhc_rewrite_scope(provider: FactsProvider, rule_id: str) -> tuple[Violation, ...]:
    """Hook rewrite scope must route through ``HookIntegrator``."""
    facts_by_path, failures = _read_required(
        provider, rule_id, (_HOOK_INTEGRATOR, _KIRO_HOOK_INTEGRATOR)
    )
    findings: list[Violation] = list(failures)
    if not failures:
        owner = facts_by_path[_HOOK_INTEGRATOR]
        findings.extend(
            _require(
                _count_regex_lines(owner, r"^    def _deploy_root_for_hook_rewrite\(") == 1,
                rule_id,
                _HOOK_INTEGRATOR,
                "_deploy_root_for_hook_rewrite must be owned once by HookIntegrator",
            )
        )
        findings.extend(
            _require(
                _has_fixed(
                    facts_by_path[_KIRO_HOOK_INTEGRATOR],
                    "deploy_root_for_rewrite = integrator._deploy_root_for_hook_rewrite",
                ),
                rule_id,
                _KIRO_HOOK_INTEGRATOR,
                "Kiro hook integrator must delegate rewrite scope to HookIntegrator",
            )
        )
    dup_paths = tuple(
        path
        for path in _python_paths(provider, under=_INTEGRATION, exclude=(_HOOK_INTEGRATOR,))
        if path.endswith("hook_integrator.py")
    )
    findings.extend(
        _duplicate_scan(
            provider,
            rule_id=rule_id,
            paths=dup_paths,
            pattern=r"deploy_root_for_rewrite\s*=.*user_scope",
            message="hook rewrite scope must route through HookIntegrator",
            exempt=False,
            exclude_line_pattern=r"integrator\._deploy_root_for_hook_rewrite",
        )
    )
    return tuple(findings)


def _nhc_claude_project_dir(provider: FactsProvider, rule_id: str) -> tuple[Violation, ...]:
    """Claude project hook paths must be owned once by ``HookIntegrator``."""
    facts, failures = checked_facts(provider, _HOOK_INTEGRATOR, rule_id, require_python=True)
    findings: list[Violation] = list(failures)
    if not failures:
        findings.extend(
            _require(
                _count_fixed_lines(facts, '"CLAUDE_PROJECT_DIR"') == 1,
                rule_id,
                _HOOK_INTEGRATOR,
                "CLAUDE_PROJECT_DIR must be owned exactly once by HookIntegrator",
            )
        )
    findings.extend(
        _duplicate_scan(
            provider,
            rule_id=rule_id,
            paths=_python_paths(provider, under=_SRC, exclude=(_HOOK_INTEGRATOR,)),
            pattern=r'"CLAUDE_PROJECT_DIR"',
            message="Claude project hook paths must be owned by HookIntegrator",
            exempt=True,
        )
    )
    return tuple(findings)


def _nhc_event_map(provider: FactsProvider, rule_id: str) -> tuple[Violation, ...]:
    """Native hook event mapping must have one ``HookIntegrator`` owner."""
    facts, failures = checked_facts(provider, _HOOK_INTEGRATOR, rule_id, require_python=True)
    findings: list[Violation] = list(failures)
    if not failures:
        findings.extend(
            _require(
                _count_regex_lines(facts, r"^_HOOK_EVENT_MAP\s*[:=]") == 1,
                rule_id,
                _HOOK_INTEGRATOR,
                "_HOOK_EVENT_MAP must be defined exactly once by HookIntegrator",
            )
        )
    findings.extend(
        _duplicate_scan(
            provider,
            rule_id=rule_id,
            paths=_python_paths(provider, under=_SRC, exclude=(_HOOK_INTEGRATOR,)),
            pattern=r"^_HOOK_EVENT_MAP\s*[:=]",
            message="native hook event mapping must have one HookIntegrator owner",
            exempt=False,
        )
    )
    return tuple(findings)


def _nhc_contract_vocabulary(provider: FactsProvider, rule_id: str) -> tuple[Violation, ...]:
    """Neutral hook IR must not carry target-renderer vocabulary."""
    return tuple(
        line_pattern_violations(
            provider,
            rule_id=rule_id,
            paths=(_HOOK_CONTRACT,),
            pattern=r"copilot|gemini|antigravity",
            message="neutral hook IR must not contain target-renderer vocabulary",
            exempt_marker=EXEMPT_MARKER,
        )
    )


def _nhc_native_metadata_thaw(provider: FactsProvider, rule_id: str) -> tuple[Violation, ...]:
    """Native renderers must thaw frozen hook metadata through ``hook_contract._thaw``.

    The IR freezes nested metadata, so a shallow ``dict(...)`` copy or a raw
    ``raw_entry`` passthrough leaves nested mappings frozen and breaks JSON
    serialization (#3167).
    """
    renderer = "src/apm_cli/integration/hook_native_formats.py"
    facts_by_path, failures = _read_required(provider, rule_id, (_HOOK_CONTRACT, renderer))
    findings: list[Violation] = list(failures)
    if not failures:
        findings.extend(
            _require(
                _count_regex_lines(facts_by_path[_HOOK_CONTRACT], r"^def _thaw\(") == 1,
                rule_id,
                _HOOK_CONTRACT,
                "_thaw must be defined exactly once by hook_contract",
            )
        )
        for required in ("_thaw(handler.metadata)", "_thaw(binding.metadata)"):
            findings.extend(
                _require(
                    _has_fixed(facts_by_path[renderer], required),
                    rule_id,
                    renderer,
                    f"native hook renderers must call {required}",
                )
            )
        findings.extend(
            line_pattern_violations(
                provider,
                rule_id=rule_id,
                paths=(renderer,),
                pattern=r'dict\((?:handler|binding)\.metadata\)|append\(binding\.metadata\["raw_entry"\]\)',
                message="native hook renderers must thaw frozen metadata with hook_contract._thaw",
                exempt_marker=EXEMPT_MARKER,
            )
        )
    return tuple(findings)


def _nhc_cursor_edge(provider: FactsProvider, rule_id: str) -> tuple[Violation, ...]:
    """Keep Cursor rendering and import preflight on the canonical native edge."""
    renderer = "src/apm_cli/integration/hook_native_formats.py"
    preflight = "src/apm_cli/integration/hook_cursor_preflight.py"
    services = "src/apm_cli/install/services.py"
    facts, failures = _read_required(
        provider, rule_id, (renderer, preflight, _HOOK_INTEGRATOR, services)
    )
    findings: list[Violation] = list(failures)
    if not failures:
        for path, required in (
            (_HOOK_INTEGRATOR, "entries = _to_cursor_hook_entries("),
            (_HOOK_INTEGRATOR, "preflight_cursor_hooks("),
            (preflight, "_to_cursor_hook_entries("),
            (preflight, "validate_cursor_config(candidate)"),
            (renderer, "_check_cursor_field_types(raw)"),
            (renderer, "_check_cursor_field_types(entry)"),
            (services, '"preflight_hooks_for_targets"'),
            (services, "preflight_hooks("),
        ):
            findings.extend(
                _require(
                    _has_fixed(facts[path], required),
                    rule_id,
                    path,
                    "Cursor hooks must use canonical rendering and import preflight before writes",
                )
            )
    findings.extend(
        _duplicate_scan(
            provider,
            rule_id=rule_id,
            paths=_python_paths(provider, under=_SRC, exclude=(renderer,)),
            pattern=r"^(CURSOR_NATIVE_EVENTS\s*[:=]|def _to_cursor_hook_entries\()",
            message="Cursor native hook contract must have one renderer owner",
            exempt=False,
        )
    )
    return tuple(findings)


def _nhc_cursor_preflight_unconditional(
    provider: FactsProvider, rule_id: str
) -> tuple[Violation, ...]:
    """Cursor/Claude import preflight must never be gated by a cached flag.

    Two independent sub-checks close the gap a purely lexical "preflight
    call is present somewhere in the file" check (see ``_nhc_cursor_edge``)
    cannot see:

    * A token ban on ``cursor_preflight_done`` across the owner files, so a
      plan-level cache field can never reintroduce the reused-plan bypass
      fixed for #3129 under that name.
    * A structural, per-call-site check that the native-write preflight
      call at the per-target write boundary in ``_integrate_merged_hooks``
      survives as a direct (unconditional) statement of its owning
      ``if config.target_key in {...}:`` block -- not removed, and not
      re-wrapped in a *second*, nested conditional (any cache predicate,
      regardless of its name, would have to be such a nested ``if``). A
      file-wide substring check cannot tell a removed/re-gated call at one
      write boundary from an unrelated surviving call at another (for
      example the separate upfront ``preflight_hooks_for_targets`` call),
      because deleting or re-gating one occurrence still leaves the
      ``preflight_cursor_hooks(`` substring present elsewhere in the file.
    """
    findings: list[Violation] = []
    for path in (_HOOK_INTEGRATOR, _DEPLOYABLE_SOURCE_PLAN):
        findings.extend(
            forbid_text(
                provider,
                rule_id=rule_id,
                path=path,
                needles=("cursor_preflight_done",),
                message=(
                    "Cursor import preflight must stay unconditional; "
                    "a cached cursor_preflight_done flag must never gate it"
                ),
            )
        )
    findings.extend(_nhc_cursor_preflight_call_site(provider, rule_id))
    return tuple(findings)


def _nhc_cursor_preflight_call_site(provider: FactsProvider, rule_id: str) -> tuple[Violation, ...]:
    """Guard the exact per-write preflight call site structurally.

    Looks up ``HookIntegrator._integrate_merged_hooks``, finds its direct
    ``if config.target_key in {'cursor', 'claude'}:`` statement (the only
    legitimate conditional around the call -- preflight only applies to
    those two targets), and requires the ``preflight_cursor_hooks(...)``
    call to be a direct statement of that ``if`` body. A removed call, or
    one re-wrapped in any further nested conditional (a cache gate under
    any name), fails this check even though the ``preflight_cursor_hooks(``
    substring would still appear elsewhere in the file.
    """
    message = (
        "HookIntegrator._integrate_merged_hooks must call "
        "preflight_cursor_hooks(...) as a direct, unconditional statement "
        "of its 'if config.target_key in {cursor, claude}' block -- not "
        "removed and not re-wrapped in a further (cache) conditional"
    )
    index = provider.tree_index(_HOOK_INTEGRATOR)
    if index is None:
        return (violation(rule_id, _HOOK_INTEGRATOR, message),)
    function = index.function("HookIntegrator._integrate_merged_hooks")
    if function is None:
        return (violation(rule_id, _HOOK_INTEGRATOR, message),)
    target_key_if = next(
        (
            stmt
            for stmt in function.body
            if isinstance(stmt, ast.If)
            and ast.unparse(stmt.test) == "config.target_key in {'cursor', 'claude'}"
        ),
        None,
    )
    if target_key_if is None:
        return (violation(rule_id, _HOOK_INTEGRATOR, message),)
    has_direct_call = any(
        isinstance(stmt, ast.Expr)
        and isinstance(stmt.value, ast.Call)
        and ast.unparse(stmt.value.func) == "preflight_cursor_hooks"
        for stmt in target_key_if.body
    )
    if has_direct_call:
        return ()
    return (violation(rule_id, _HOOK_INTEGRATOR, message),)


def _nhc_command_keys(provider: FactsProvider, rule_id: str) -> tuple[Violation, ...]:
    """Neutral hook source grammar must route through ``hook_contract.py``."""
    owner_count = sum(
        1
        for path in _python_paths(provider, under=_SRC)
        if _has_regex(provider.file_facts(path), r"^HOOK_COMMAND_KEYS: tuple")
    )
    facts_by_path, failures = _read_required(
        provider, rule_id, (_HOOK_CONTRACT, _AGENT_PLUGIN_LOADER)
    )
    findings: list[Violation] = list(failures)
    findings.extend(
        _require(
            owner_count == 1,
            rule_id,
            _HOOK_CONTRACT,
            "HOOK_COMMAND_KEYS must be declared by exactly one owner",
        )
    )
    if not failures:
        findings.extend(
            _require(
                _has_regex(facts_by_path[_HOOK_CONTRACT], r"^HOOK_COMMAND_KEYS: tuple"),
                rule_id,
                _HOOK_CONTRACT,
                "hook_contract.py must declare HOOK_COMMAND_KEYS",
            )
        )
        findings.extend(
            _require(
                not _has_fixed(facts_by_path[_AGENT_PLUGIN_LOADER], "integration.hook_integrator"),
                rule_id,
                _AGENT_PLUGIN_LOADER,
                "agent plugin loader must not import integration.hook_integrator",
            )
        )
    return tuple(findings)


def _nhc_legacy_native_shapes(provider: FactsProvider, rule_id: str) -> tuple[Violation, ...]:
    """Ownership matching must obtain legacy shapes from the native renderer."""
    facts, failures = checked_facts(provider, _HOOK_INTEGRATOR, rule_id, require_python=True)
    if failures:
        return failures
    return _require(
        any(
            call.scope == "_integrate_merged_hooks" and call.qualname == "_legacy_hook_entries"
            for call in facts.calls
        ),
        rule_id,
        _HOOK_INTEGRATOR,
        "legacy hook shapes must route through _legacy_hook_entries",
    )


def _nhc_file_routing(provider: FactsProvider, rule_id: str) -> tuple[Violation, ...]:
    """Per-file hook routing must not be gated by ``dep_targets_active``."""
    findings: list[Violation] = []
    for path in _HOOK_FILE_ROUTING_TARGETS:
        facts, failures = checked_facts(provider, path, rule_id, require_python=True)
        findings.extend(failures)
        if failures:
            continue
        for finding in _hook_findings(provider.tree_index(path)):
            if not isinstance(finding, _HookRouting):
                continue
            if _exempt_line(facts, finding.line):
                continue
            findings.append(
                violation(
                    rule_id,
                    path,
                    "dep_targets_active must not gate _filter_hook_files_for_target",
                    line=finding.line,
                )
            )
    return tuple(findings)


def _nhc_config_writes(provider: FactsProvider, rule_id: str) -> tuple[Violation, ...]:
    """Merge-hook config/sidecar writes must stay owned by ``HookIntegrator``."""
    findings: list[Violation] = []
    for path in _python_paths(provider, under=_SRC, exclude=(_HOOK_INTEGRATOR,)):
        _facts, failures = checked_facts(provider, path, rule_id, require_python=True)
        findings.extend(failures)
        if failures:
            continue
        for finding in _hook_findings(provider.tree_index(path)):
            if not isinstance(finding, _HookConfigWrite):
                continue
            findings.append(
                violation(
                    rule_id,
                    path,
                    f"{finding.qualname} writes/deletes a merge-hook config or sidecar path "
                    "directly; this must stay owned by HookIntegrator "
                    "(src/apm_cli/integration/hook_integrator.py)",
                    line=finding.line,
                )
            )
    return tuple(findings)


def _nhc_ownership_markers(provider: FactsProvider, rule_id: str) -> tuple[Violation, ...]:
    """Merged-hook ownership markers must route through ``hook_ownership.py``."""
    facts_by_path, failures = _read_required(
        provider,
        rule_id,
        (_HOOK_OWNERSHIP, _HOOK_SOURCE_MARKERS, _HOOK_INTEGRATOR, _DRIFT_REPLAY_SUPPORT),
    )
    if failures:
        return failures
    owner = facts_by_path[_HOOK_OWNERSHIP]
    source_markers = facts_by_path[_HOOK_SOURCE_MARKERS]
    consumer = facts_by_path[_HOOK_INTEGRATOR]
    replay = facts_by_path[_DRIFT_REPLAY_SUPPORT]
    findings: list[Violation] = []
    findings.extend(
        _require(
            _has_regex(owner, r"^def dependency_hook_source_marker\("),
            rule_id,
            _HOOK_OWNERSHIP,
            "hook_ownership.py must define dependency_hook_source_marker",
        )
    )
    findings.extend(
        _require(
            _has_regex(owner, r"^def dependency_hook_sources\("),
            rule_id,
            _HOOK_OWNERSHIP,
            "hook_ownership.py must define dependency_hook_sources",
        )
    )
    findings.extend(
        _require(
            _count_regex_lines(source_markers, r"^def resolve_hook_source_markers\(") == 1,
            rule_id,
            _HOOK_SOURCE_MARKERS,
            "hook_source_markers.py must define resolve_hook_source_markers exactly once",
        )
    )
    findings.extend(
        _require(
            _has_fixed(consumer, "from apm_cli.integration.hook_ownership import ("),
            rule_id,
            _HOOK_INTEGRATOR,
            "HookIntegrator must import ownership markers from hook_ownership.py",
        )
    )
    findings.extend(
        _require(
            _has_fixed(consumer, "resolve_hook_source_markers("),
            rule_id,
            _HOOK_INTEGRATOR,
            "HookIntegrator must resolve hook source markers through hook_source_markers.py",
        )
    )
    findings.extend(
        _require(
            _has_fixed(replay, "resolve_hook_source_markers("),
            rule_id,
            _DRIFT_REPLAY_SUPPORT,
            "HookRecordReplay must resolve hook source markers through hook_source_markers.py",
        )
    )
    findings.extend(
        _require(
            not _has_regex(replay, r"\b(_leaf_identities|_no_lock)\b"),
            rule_id,
            _DRIFT_REPLAY_SUPPORT,
            "HookRecordReplay must not reimplement legacy marker disambiguation locally",
        )
    )
    findings.extend(
        _require(
            not _has_regex(consumer, r"^    def _dependency_hook_source"),
            rule_id,
            _HOOK_INTEGRATOR,
            "HookIntegrator must not reimplement a local dependency hook source marker",
        )
    )
    findings.extend(_nhc_local_bundle_markers(provider, rule_id, owner, consumer))
    return tuple(findings)


def _nhc_local_bundle_markers(
    provider: FactsProvider, rule_id: str, owner: FileFacts, consumer: FileFacts
) -> tuple[Violation, ...]:
    """Local-bundle hooks use the owner's marker and register via HookIntegrator (#3700)."""
    facts_by_path, failures = _read_required(provider, rule_id, (_LOCAL_BUNDLE_HOOKS,))
    findings: list[Violation] = list(failures)
    findings.extend(
        _require(
            _count_regex_lines(owner, r"^def local_bundle_hook_source_marker\(") == 1,
            rule_id,
            _HOOK_OWNERSHIP,
            "hook_ownership.py must define local_bundle_hook_source_marker exactly once",
        )
    )
    findings.extend(
        _require(
            _has_fixed(
                consumer,
                "return local_bundle_hook_source_marker(bundle_id, package_info.local_bundle_approval)",
            ),
            rule_id,
            _HOOK_INTEGRATOR,
            "HookIntegrator must mark local-bundle hooks through hook_ownership.py",
        )
    )
    if not failures:
        findings.extend(
            _require(
                _has_fixed(facts_by_path[_LOCAL_BUNDLE_HOOKS], ".integrate_hooks_for_target("),
                rule_id,
                _LOCAL_BUNDLE_HOOKS,
                "local bundle hooks must register through HookIntegrator.integrate_hooks_for_target",
            )
        )
    findings.extend(
        _duplicate_scan(
            provider,
            rule_id=rule_id,
            paths=_python_paths(provider, under=_SRC, exclude=(_HOOK_OWNERSHIP,)),
            pattern=r"[\"']local-bundle::",
            message="local-bundle hook source markers must route through hook_ownership.py",
            exempt=False,
        )
    )
    return tuple(findings)


def _nhc_drift_projection(provider: FactsProvider, rule_id: str) -> tuple[Violation, ...]:
    """Shared hook drift comparisons must route through ``hook_ownership.py``."""
    facts_by_path, failures = _read_required(provider, rule_id, (_HOOK_OWNERSHIP, _INSTALL_DRIFT))
    findings: list[Violation] = list(failures)
    scan_paths = _python_paths(provider, under=_SRC, exclude=(_HOOK_OWNERSHIP,))
    for helper in ("project_apm_owned_hook_entries", "canonicalize_hook_sidecar"):
        if not failures:
            findings.extend(
                _require(
                    _count_regex_lines(facts_by_path[_HOOK_OWNERSHIP], rf"^def {helper}\(") == 1,
                    rule_id,
                    _HOOK_OWNERSHIP,
                    f"{helper} must be defined exactly once",
                )
            )
            findings.extend(
                _require(
                    _count_fixed_lines(facts_by_path[_INSTALL_DRIFT], f"{helper}(") == 2,
                    rule_id,
                    _INSTALL_DRIFT,
                    f"install drift must call {helper} exactly twice",
                )
            )
        findings.extend(
            _duplicate_scan(
                provider,
                rule_id=rule_id,
                paths=scan_paths,
                pattern=rf"^def {helper}\(",
                message="shared hook drift comparisons must route through hook_ownership.py",
                exempt=False,
            )
        )
    return tuple(findings)


def _nhc_source_retirement(provider: FactsProvider, rule_id: str) -> tuple[Violation, ...]:
    """Merged-hook source retirement must route through ``drop_source_entries`` (#3665)."""
    facts_by_path, failures = _read_required(provider, rule_id, (_HOOK_OWNERSHIP, _HOOK_INTEGRATOR))
    findings: list[Violation] = list(failures)
    if not failures:
        findings.extend(
            _require(
                _count_regex_lines(facts_by_path[_HOOK_OWNERSHIP], r"^def drop_source_entries\(")
                == 1,
                rule_id,
                _HOOK_OWNERSHIP,
                "drop_source_entries must be defined exactly once",
            )
        )
        findings.extend(
            _require(
                _count_fixed_lines(facts_by_path[_HOOK_INTEGRATOR], "drop_source_entries(") == 2,
                rule_id,
                _HOOK_INTEGRATOR,
                "merged hooks must retire Cursor and undeclared source events through "
                "drop_source_entries",
            )
        )
        findings.extend(
            _require(
                _count_fixed_lines(
                    facts_by_path[_HOOK_INTEGRATOR],
                    "drop_source_entries(json_config[container], owned_markers",
                )
                == 2,
                rule_id,
                _HOOK_INTEGRATOR,
                "both retirement passes must include safe legacy source markers (owned_markers)",
            )
        )
    findings.extend(
        _duplicate_scan(
            provider,
            rule_id=rule_id,
            paths=_python_paths(provider, under=_SRC, exclude=(_HOOK_OWNERSHIP,)),
            pattern=r"^\s*def drop_source_entries\(",
            message="merged hook source retirement must route through hook_ownership.py",
            exempt=False,
        )
    )
    return tuple(findings)


def _exempt_line(facts: FileFacts, line: int) -> bool:
    """Return whether a 1-based line carries the authority exemption marker."""
    return 0 < line <= len(facts.lines) and EXEMPT_MARKER in facts.lines[line - 1]


def _check_hook_command_vocabulary(provider: FactsProvider) -> Iterable[Violation]:
    """Plugin-root hook command parsing must route through the owner.

    Ports the AC15d guard: ``hook_command_paths.py`` owns
    ``PLUGIN_ROOT_NAMES`` and the ``HookIntegrator`` consumer must not
    hard-code per-target plugin-root constants or the ``"PLUGIN_ROOT"``
    literal.
    """
    rule_id = "mutation_writes.hook_command_vocabulary"
    facts_by_path, failures = _read_required(
        provider,
        rule_id,
        (_HOOK_COMMAND_PATHS, _HOOK_INTEGRATOR, _HOOK_SOURCE_SELECTION, _PLUGIN_HOOK_RESOURCES),
    )
    if failures:
        return failures
    owner = facts_by_path[_HOOK_COMMAND_PATHS]
    consumer = facts_by_path[_HOOK_INTEGRATOR]
    findings: list[Violation] = []
    findings.extend(
        _require(
            _has_regex(owner, r"^PLUGIN_ROOT_NAMES = \("),
            rule_id,
            _HOOK_COMMAND_PATHS,
            "hook_command_paths.py must own PLUGIN_ROOT_NAMES",
        )
    )
    findings.extend(
        _require(
            not _has_regex(consumer, r"CLAUDE_PLUGIN_ROOT|CURSOR_PLUGIN_ROOT|KIRO_PLUGIN_ROOT"),
            rule_id,
            _HOOK_INTEGRATOR,
            "HookIntegrator must not hard-code per-target plugin-root constants",
        )
    )
    findings.extend(
        _require(
            not _has_fixed(consumer, '"PLUGIN_ROOT"'),
            rule_id,
            _HOOK_INTEGRATOR,
            "HookIntegrator must not hard-code the PLUGIN_ROOT literal",
        )
    )
    for path in (_HOOK_INTEGRATOR, _PLUGIN_HOOK_RESOURCES):
        facts = facts_by_path[path]
        for required in ("iter_plugin_root_paths(", "resolve_plugin_root_hook_script("):
            findings.extend(
                _require(
                    _has_fixed(facts, required),
                    rule_id,
                    path,
                    f"Hook consumers must route through {required[:-1]}",
                )
            )
    producer = facts_by_path[_PLUGIN_HOOK_RESOURCES]
    for required in ("walk_hook_commands(", "iter_deployable_hook_bundle_files("):
        findings.extend(
            _require(
                _has_fixed(producer, required),
                rule_id,
                _PLUGIN_HOOK_RESOURCES,
                f"Hook packing must route through {required[:-1]}",
            )
        )
    findings.extend(
        _duplicate_scan(
            provider,
            rule_id=rule_id,
            paths=[
                path
                for path in _python_paths(provider, under=_SRC)
                if path != _HOOK_SOURCE_SELECTION
            ],
            pattern=r"^\s*def resolve_plugin_root_hook_script\(",
            message="Plugin-root hook resource resolution belongs to hook_source_selection.py",
            exempt=False,
        )
    )
    return findings


RULES: tuple[Rule, ...] = (
    Rule(
        id="mutation_writes.claude_mcp_paths",
        group=GROUP,
        guard_ids=("hooks-integrations-claude-mcp-paths",),
        description="Claude user MCP config paths must come from the Claude adapter.",
        check=_check_claude_mcp_paths,
    ),
    Rule(
        id="mutation_writes.copilot_cli_mcp_paths",
        group=GROUP,
        guard_ids=("hooks-integrations-copilot-cli-mcp-paths",),
        description="Copilot CLI MCP config paths must come from the Copilot adapter.",
        check=_check_copilot_cli_mcp_paths,
    ),
    Rule(
        id="mutation_writes.neutral_hook_contract",
        group=GROUP,
        guard_ids=("hooks-integrations-neutral-hook-contract",),
        description="Neutral hook grammar, per-target shape, and drift projection stay owned.",
        check=_check_neutral_hook_contract,
    ),
    Rule(
        id="mutation_writes.hook_command_vocabulary",
        group=GROUP,
        guard_ids=("hooks-integrations-hook-command-vocabulary",),
        description="Plugin-root hook command parsing must route through hook_command_paths.py.",
        check=_check_hook_command_vocabulary,
    ),
)


COLLECTORS: tuple[object, ...] = ()


__all__ = ["COLLECTORS", "RULES"]
