"""Guard-less semantic registry/delegation analyzers.

These rules run as ordinary rules with an empty ``guard_ids`` tuple -- the
owner-registry guard allocation, and the runner's "every registered guard
executes exactly once" invariant, belong entirely to the six owner-guarded
rules in :mod:`registry_owner_guards`. This module only adds legacy
core-runtime units that never had an owner-registry guard allocated:

=========================================  ===============================
Guard-less semantic rule                   Legacy shell provenance
=========================================  ===============================
host-backend-dispatch                      AC1 core/host_providers.py
native-locator-target-names                AC1 copilot-app / copilot-cowork
experimental-target-hints                  AC1 install/target_hints.py
compile-inventory-authority                AC2 check_compile_inventory_...
agents-source-attribution                  AC2 check_agents_source_attri...
lockfile-version-authority                 AC2 deps/lockfile.py
command-machine-output                     AC5 set_console_stderr
logger-redaction-attachment                AC5 apm_logger.addFilter
root-cli-output-mode                       AC5 detect_output_mode pair
policy-ref-redaction                       AC5 _redact_policy_ref pair
manifest-schema-negotiation                AC6 $schema confinement
lifecycle-docs-aggregate                   AC6 lifecycle.md statement
diagnostic-ascii-owner                     AC12 check_diagnostic_ascii_...
=========================================  ===============================

Exemption behavior is preserved per check: a ported guard honors
``architecture-authority-exempt:`` markers only where its legacy
counterpart piped its hits through the exemption filter.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterable, Sequence

from scripts.architecture_linter.checks import registry_legacy
from scripts.architecture_linter.checks.registry_shared import (
    _SRC,
    GROUP,
    _count_regex_lines,
    _has_regex,
    _python_paths,
    _read_required,
)
from scripts.architecture_linter.checks.tree_index import TreeIndex
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import (
    EXEMPT_MARKER,
    checked_facts,
    line_pattern_violations,
    require_text,
    source_text,
    violation,
)
from scripts.architecture_linter.models import Rule, Violation

_HOST_BACKEND_CONSUMERS: tuple[str, ...] = (
    "src/apm_cli/core/auth.py",
    "src/apm_cli/deps/host_backends.py",
    "src/apm_cli/models/dependency/reference.py",
)


_HOST_BACKEND_PATTERN = r"_BACKEND_BY_KIND|only supports .gitlab.|Supported values: gitlab"


_NATIVE_LOCATOR_CONSUMERS: tuple[str, ...] = (
    "src/apm_cli/install/deployed_paths.py",
    "src/apm_cli/install/manifest_reconcile.py",
)


_NATIVE_LOCATOR_PATTERN = r'name == "copilot-(app|cowork)"|name in \{.*copilot-(app|cowork)'


_EXPERIMENTAL_HINT_OWNER = "src/apm_cli/install/target_hints.py"


_EXPERIMENTAL_HINT_DEF_PATTERN = r"^def emit_disabled_experimental_target_hint\("


_EXPERIMENTAL_HINT_TEXT = "requires an experimental flag"


_COMPILE_INVENTORY_OWNER = "src/apm_cli/compilation/inventory.py"


_COMPILE_OPTIMIZER = "src/apm_cli/compilation/context_optimizer.py"


_COMPILE_DISCOVERY = "src/apm_cli/primitives/discovery.py"


_COMPILE_AGENTS = "src/apm_cli/compilation/agents_compiler.py"


_COMPILE_INVENTORY_CLASS = "class CompileInventory"


_OS_WALK = "os.walk("


_COMPILE_OWNER_FRAGMENTS = (
    'if path != root and (".git" in file_names or ".git" in child_dirs):',
    "nested_repository_roots.add(path)",
    "def nested_repository_root_for(",
)


_COMPILE_REQUIRED_FRAGMENTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        _COMPILE_OPTIMIZER,
        (
            "from .inventory import CompileInventory",
            "inventory = self._inventory or CompileInventory.collect(self.base_dir)",
            "inventory.files_under(self._scan_top_level_roots)",
        ),
    ),
    (
        _COMPILE_DISCOVERY,
        (
            "inventory: CompileInventory | None = None",
            "inventory = CompileInventory.collect(base_path, exclude_patterns=exclude_patterns)",
            "inventory.files_within(base_path)",
            "inventory.nested_repository_root_for(directory)",
        ),
    ),
    (
        registry_legacy.DISTRIBUTED_COMPILER_PATH,
        (
            "source_inventory: CompileInventory | None = None",
            "deploy_inventory: CompileInventory | None = None",
            "deploy_inventory.nested_repository_root_for(directory_path)",
            "for directory_path, (relative_path, files) in sorted(cleanup_directories.items()):",
        ),
    ),
    (
        _COMPILE_AGENTS,
        (
            "self._source_inventory = CompileInventory.collect(",
            "self.source_dir, exclude_patterns=config.exclude",
            "source_inventory=self._source_inventory",
            "deploy_inventory=self._deploy_inventory",
            "deploy_inventory.nested_repository_root_for(agents_path.parent)",
        ),
    ),
)


_COMPILE_FORBIDDEN_FRAGMENTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (_COMPILE_AGENTS, ("_nested_git_repository_root", ' / ".git"')),
    (registry_legacy.DISTRIBUTED_COMPILER_PATH, (' / ".git"',)),
    (_COMPILE_DISCOVERY, (' / ".git"',)),
)


_COMPILE_INVENTORY_PATHS: tuple[str, ...] = (
    _COMPILE_INVENTORY_OWNER,
    _COMPILE_OPTIMIZER,
    _COMPILE_DISCOVERY,
    registry_legacy.DISTRIBUTED_COMPILER_PATH,
    _COMPILE_AGENTS,
)

_ROOT_CONTEXT_OWNER = "src/apm_cli/compilation/agents_compiler.py"

_ROOT_CONTEXT_HELPER = "src/apm_cli/compilation/root_context_protection.py"

_ROOT_CONTEXT_CLI = "src/apm_cli/commands/compile/cli.py"

_USER_ROOT_CONTEXT = "src/apm_cli/compilation/user_root_context.py"

_BUILD_ID_OWNER = "src/apm_cli/compilation/build_id.py"

_INSTRUCTION_PROJECTION_OWNER = "src/apm_cli/integration/instruction_integrator.py"

_ROOT_CONTEXT_PATHS = (
    _ROOT_CONTEXT_OWNER,
    _ROOT_CONTEXT_HELPER,
    _ROOT_CONTEXT_CLI,
    _USER_ROOT_CONTEXT,
    _BUILD_ID_OWNER,
)

# AST statements, not source substrings: comments, imports and unused strings
# cannot stand in for the call, its arguments, or the result-consuming branch.
_USER_ROOT_CONTRACTS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (
        _ROOT_CONTEXT_HELPER,
        "protected_user_root_status",
        (
            "if path.is_symlink():\n    return 'skipped-symlink'",
            "if not content.lstrip().startswith(AGENTS_MD_GENERATED_MARKER):\n"
            "    return 'skipped-hand-authored'",
            "if not has_valid_build_id(content):\n    return 'skipped-modified'",
        ),
    ),
    (
        _ROOT_CONTEXT_HELPER,
        "clean_redundant_user_root",
        (
            "if path.is_symlink():\n    return 'skipped-symlink'",
            "ensure_path_within(path, deploy_root)",
            "existing = read_compiled_root(path)",
            "protected = protected_user_root_status(path, existing)",
            "if protected is not None:\n    return protected",
            "if existing != expected:\n    return 'skipped-modified'",
            "if dry_run:\n    return 'would-remove'",
            "path.unlink()",
        ),
    ),
    (
        _BUILD_ID_OWNER,
        "has_valid_build_id",
        (
            "if len(matches) != 1:\n    return False",
            "template = content[:match.start()] + BUILD_ID_PLACEHOLDER + content[match.end():]",
            "return stabilize_build_id(template) == content",
        ),
    ),
    (
        _USER_ROOT_CONTEXT,
        "compile_user_root_contexts",
        (
            "protected = protected_user_root_status(output_path, existing)",
            "if protected is not None:\n"
            "    results.append(UserRootCompileResult(scoped.name, output_path, protected))\n"
            "    continue",
            "status = clean_redundant_user_root(output_path, deploy_root, "
            "_generate_content(unfiltered_instructions), dry_run=dry_run or not clean)",
        ),
    ),
)

_MCP_INSTALL_FLOW = "src/apm_cli/integration/mcp_integrator_install.py"
_MCP_OWNERSHIP = "src/apm_cli/install/mcp/ownership.py"
_MCP_NATIVE_SELECTION = (
    "protected_clients = native_comparison_clients(target_runtimes, "
    "project_root=project_root, user_scope=user_scope)"
)
_MCP_NATIVE_COMPARISON_CONTRACTS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (_MCP_INSTALL_FLOW, "_install_registry_group", (_MCP_NATIVE_SELECTION,)),
    (_MCP_INSTALL_FLOW, "_install_self_defined_deps", (_MCP_NATIVE_SELECTION,)),
    (
        _MCP_OWNERSHIP,
        "native_comparison_clients",
        ("clients[runtime] = client",),
    ),
)
_MCP_RUNTIME_NAME_GATE = r"""\{\s*["']claude["']\s*,\s*["']codex["']\s*\}"""

# Every merge and cleanup reader of a user-owned hook or MCP config parses
# through integration/user_config_reader.py, which refuses an unparseable file
# by name instead of reading it as empty (#5596).
_USER_CONFIG_PARSE_CONTRACTS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (
        "src/apm_cli/integration/hook_ownership.py",
        "read_merged_hook_config",
        ("return user_config.parse_hook_document(raw, json_path, shown)",),
    ),
    (
        "src/apm_cli/integration/hook_ownership.py",
        "read_hook_object",
        ("return user_config.parse_hook_document(raw, path, shown)",),
    ),
    (
        "src/apm_cli/integration/hook_cursor_preflight.py",
        "_read_config",
        ("data = parse_user_json(text, path, shown=shown, require_object=True)",),
    ),
    (
        "src/apm_cli/adapters/client/base.py",
        "MCPClientAdapter._parse_json_config_for_update",
        ("config = parse_mcp_json_or_warn(raw, config_path, root)",),
    ),
    (
        "src/apm_cli/adapters/client/codex.py",
        "CodexClientAdapter.get_current_config",
        ("return parse_user_toml(text, path, shown=shown, tables=('mcp_servers',))",),
    ),
    (
        "src/apm_cli/adapters/client/claude.py",
        "ClaudeClientAdapter.get_current_config",
        ("data = read_user_json_view(path, None if self._is_user_scope() else self.project_root)",),
    ),
)
# Closed world: modules that read user-owned hook or MCP configs may parse
# JSON or TOML only in these functions; every other read goes through
# user_config_reader, so a new ``json.loads`` with an empty fallback fails.
_USER_CONFIG_READER_PREFIXES = (
    "src/apm_cli/adapters/client/",
    "src/apm_cli/integration/hook_",
    "src/apm_cli/integration/mcp_integrator",
    # The audit's content-integrity reader of deployed (user-shared) hook configs.
    "src/apm_cli/security/file_scanner.py",
)
_USER_CONFIG_RAW_PARSERS = frozenset(
    {
        "json.loads",
        "json.load",
        "tomlkit.parse",
        "tomlkit.load",
        "tomllib.loads",
        "tomllib.load",
    }
)
_USER_CONFIG_PARSER_MODULES = frozenset({"json", "tomlkit", "tomllib"})
# Functions that may parse only the named formats: the audit reader parses TOML
# primitives itself, but its hook branch must go through the owner (#5596).
_USER_CONFIG_PARSE_ONLY = {
    ("src/apm_cli/security/file_scanner.py", "_content_entries"): frozenset({"tomllib.loads"}),
}
_USER_CONFIG_RAW_PARSE_ALLOWED = frozenset(
    {
        # Re-parses APM's own serialized output before writing it.
        ("src/apm_cli/adapters/client/codex.py", "CodexClientAdapter._write_config"),
        # APM's own ownership sidecar and read-only audit projections.
        ("src/apm_cli/integration/hook_ownership.py", "read_merge_sidecar"),
        ("src/apm_cli/integration/hook_ownership.py", "canonicalize_hook_sidecar"),
        ("src/apm_cli/integration/hook_ownership.py", "project_apm_owned_hook_entries"),
        # Package-shipped sources (hook descriptors, package.json module type), not user configs.
        ("src/apm_cli/integration/hook_bundle.py", "is_deployed_hook_module_metadata"),
        ("src/apm_cli/integration/hook_bundle.py", "_hook_module_type"),
        ("src/apm_cli/integration/hook_source_selection.py", "_parse_hook_json"),
    }
)

_DRIFT_OWNER = "src/apm_cli/install/drift.py"
_DRIFT_CLAIMS_OWNER = "src/apm_cli/install/drift_claims.py"
_DRIFT_CLASSIFICATION_CONTRACTS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (
        _DRIFT_OWNER,
        "diff_scratch_against_project",
        ("unmanaged = unmanaged_skill or claims.unclaimed(rel)",),
    ),
    (
        _DRIFT_CLAIMS_OWNER,
        "ReplayClaims.unclaimed",
        (
            "return not (rel in self.tracked or rel.startswith(self.prefixes) "
            "or rel in self.shared)",
        ),
    ),
)

_NATIVE_PROJECTION_CONTRACTS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (
        _INSTRUCTION_PROJECTION_OWNER,
        "InstructionIntegrator.preflight_instructions_for_targets",
        (
            "self._prepared_rule_plans[key] = self._prepare_rule_plan(instruction_files, "
            "deploy_dir, mapping.extension, mapping.format_id, prepared_instructions)",
        ),
    ),
    (
        _INSTRUCTION_PROJECTION_OWNER,
        "InstructionIntegrator.integrate_instructions_for_target",
        (
            "rendered_rules = self._prepare_rule_plan(instruction_files, deploy_dir, "
            "mapping.extension, fmt, prepared_instructions)",
            "skip, adopted = self._check_adopt_or_skip(target_path, source_file, rel_path, "
            "managed_files, force, diagnostics, target_paths, expected_content=new_content)",
        ),
    ),
    (
        _INSTRUCTION_PROJECTION_OWNER,
        "InstructionIntegrator.deployed_rule_matches",
        (
            "mapping = target.primitives.get('instructions')",
            "if mapping is None or not mapping.output_compare:\n    return False",
            "rules_dir = deploy_root / mapping.subdir",
            "ensure_path_within(rules_dir, deploy_root)",
            "plan = self._prepare_rule_plan([source], rules_dir, "
            "mapping.extension, mapping.format_id)",
            "rule_path, expected, _ = plan[source]",
            "ensure_path_within(rule_path, deploy_root)",
            "if has_symlink_component(deploy_root, rule_path):\n    return False",
            "if not rule_path.is_file():\n    return False",
            "return rule_path.read_text(encoding='utf-8') == normalize_crlf_to_lf(expected)",
        ),
    ),
    (
        _USER_ROOT_CONTEXT,
        "compile_user_root_contexts",
        (
            "_, coverage_verdict = CompiledOutputWriter().prepare("
            "{output_path: _generate_content(unfiltered_instructions)})",
            "matched = integrator.deployed_rule_matches(instruction.file_path, scoped, deploy_root)",
            "if not matched:\n    target_instructions.append(instruction)",
        ),
    ),
)

_ROOT_CONTEXT_OWNER_FRAGMENTS = (
    "def _hand_authored_root_context_blocks_write(",
    "return hand_authored_root_context_blocks_write(",
    "for path in claude_result.content_map\n            if self._hand_authored_root_context_blocks_write(path)",
    "and self._hand_authored_root_context_blocks_write(output_file)",
    "and self._hand_authored_root_context_blocks_write(agents_path)",
)

_ROOT_CONTEXT_HELPER_FRAGMENTS = (
    "def hand_authored_root_context_blocks_write(",
    "if not lexical_root and path.name in accepted_markers_by_name:",
    "def catalog_root_context_markers(",
    "for profile in KNOWN_TARGETS.values():",
)

_ROOT_CONTEXT_CLI_FRAGMENTS = (
    'intermediate_result.stats.get("agents_root_context_write_blocked", 0)',
    "if not dry_run and not agents_write_blocked:",
)

_ROOT_CONTEXT_DUPLICATE_PATTERN = (
    r"^\s*def\s+\w*(?:hand_authored.*root_context|root_context.*hand_authored"
    r"|(?:replace|overwrite).*root|root.*(?:replace|overwrite))"
    r"\w*\s*\("
)


_LOCKFILE_OWNER = "src/apm_cli/deps/lockfile.py"


_LOCKFILE_VERSION_PATTERN = r"SUPPORTED_LOCKFILE_VERSIONS|lockfile_version\s+(==|!=|in)"


_COMMANDS_PREFIX = "src/apm_cli/commands/"


_CONSOLE_STDERR_PATTERN = r"set_console_stderr"


_ROOT_CLI = "src/apm_cli/cli.py"


_PACKAGE_LOGGER_FILTER_PATTERN = r'apm_logger\.addFilter|logging\.getLogger\("apm_cli"\)\.addFilter'


_ROOT_CLI_REQUIRED_PATTERNS: tuple[str, ...] = ("detect_output_mode", "handler.addFilter")


_POLICY_DISCOVERY = "src/apm_cli/policy/discovery.py"


_POLICY_REDACTION_REQUIRED: tuple[str, ...] = (
    '"repo_ref": _redact_policy_ref(repo_ref)',
    '"chain_refs": [_redact_policy_ref(ref) for ref in persisted_chain_refs]',
)


_MANIFEST_CONTRACT_OWNER = "src/apm_cli/models/manifest_contract.py"


_MANIFEST_SCHEMA_OWNERS = (
    _MANIFEST_CONTRACT_OWNER,
    "src/apm_cli/agent_plugins/loader.py",
    "src/apm_cli/agent_plugins/validation.py",
    "src/apm_cli/install/primitive_classification.py",
    # The org policy contract pin (#6626): apm-policy.yml's own schema boundary.
    "src/apm_cli/policy/parser.py",
)


_MANIFEST_SCHEMA_PATTERN = r'get\(["\']\$schema["\']\)'


_OPENAPM_SCHEMA_ID_OWNER = "src/apm_cli/models/openapm_schema_id.py"
_OPENAPM_SCHEMA_ID_EXEMPT = (_OPENAPM_SCHEMA_ID_OWNER,)
_OPENAPM_SCHEMA_BASE_PATTERN = r"microsoft\.github\.io/apm/specs/schemas/"

# A link verdict memo is opened only by its one fill owner, which re-checks
# the link's identity before keeping or sharing a verdict (#5838).
_LINK_VERDICT_OWNER = "src/apm_cli/utils/path_security.py"
_LINK_VERDICT_MEMO_PATTERN = (
    r"invocation_memo\(\s*[\"']path-security-(?:user-owned-link|followed-user-link|apm-source)"
)


_LIFECYCLE_DOC = "docs/src/content/docs/concepts/how-apm-works.md"


_LIFECYCLE_DOC_REQUIRED = "does not run aggregate"


def _as_violations(
    rule_id: str, findings: Sequence[registry_legacy.LegacyFinding]
) -> tuple[Violation, ...]:
    """Adapt structural analyzer findings into engine violations."""
    return tuple(
        violation(rule_id, finding.path, finding.message, line=finding.line) for finding in findings
    )


def _check_host_backend_dispatch(provider: FactsProvider) -> Iterable[Violation]:
    """Host backend dispatch must come from ``core/host_providers.py``.

    Ports the AC1 ``check_pattern`` forbidding a parallel backend table
    (``_BACKEND_BY_KIND``) or hard-coded GitLab-only vocabulary in the auth
    resolver, the host-backend module, and the dependency reference model.
    """
    rule_id = "registry_delegation.host_backend_dispatch"
    return line_pattern_violations(
        provider,
        rule_id=rule_id,
        paths=_HOST_BACKEND_CONSUMERS,
        pattern=_HOST_BACKEND_PATTERN,
        message="host backend dispatch must come from core/host_providers.py",
        exempt_marker=EXEMPT_MARKER,
    )


def _check_native_locator_target_names(provider: FactsProvider) -> Iterable[Violation]:
    """Install orchestration must not branch on native locator target names.

    Ports the AC1 ``check_pattern`` forbidding ``name == "copilot-app"`` style
    literal comparisons (and their set-membership form) in the deployed-path
    and manifest-reconcile modules.
    """
    rule_id = "registry_delegation.native_locator_target_names"
    return line_pattern_violations(
        provider,
        rule_id=rule_id,
        paths=_NATIVE_LOCATOR_CONSUMERS,
        pattern=_NATIVE_LOCATOR_PATTERN,
        message="install orchestration must not branch on native locator target names",
        exempt_marker=EXEMPT_MARKER,
    )


def _check_experimental_target_hints(provider: FactsProvider) -> Iterable[Violation]:
    """Experimental target hints must route through ``install/target_hints.py``.

    Ports the AC1 composite guard: the owner defines
    ``emit_disabled_experimental_target_hint`` exactly once, and the hint text
    appears nowhere else under ``src/apm_cli``. The legacy duplicate scan piped
    its hits straight to the guard without an exemption filter, so this rule
    deliberately does not honor ``architecture-authority-exempt:`` markers on
    the duplicate leg either.
    """
    rule_id = "registry_delegation.experimental_target_hints"
    owner, failures = checked_facts(
        provider, _EXPERIMENTAL_HINT_OWNER, rule_id, require_python=True
    )
    if failures:
        return failures

    findings: list[Violation] = []
    if _count_regex_lines(owner, _EXPERIMENTAL_HINT_DEF_PATTERN) != 1:
        findings.append(
            violation(
                rule_id,
                _EXPERIMENTAL_HINT_OWNER,
                "emit_disabled_experimental_target_hint must be defined exactly once "
                "by install/target_hints.py",
            )
        )
    findings.extend(
        line_pattern_violations(
            provider,
            rule_id=rule_id,
            paths=_python_paths(provider, under=_SRC, exclude=(_EXPERIMENTAL_HINT_OWNER,)),
            pattern=re.escape(_EXPERIMENTAL_HINT_TEXT),
            message="experimental target hints must route through install/target_hints.py",
            exempt_marker=None,
        )
    )
    return findings


def _check_compile_inventory_authority(provider: FactsProvider) -> Iterable[Violation]:
    """Compile nested Git boundaries must route through ``compilation/inventory.py``.

    Ports ``scripts/check_compile_inventory_authority.py`` in full: the single
    ``CompileInventory`` class, the single ``os.walk(`` traversal owned by the
    inventory, consumers that must not walk or probe nested repositories
    themselves, and the wiring fragments the optimizer, primitive discovery,
    distributed compiler, and AGENTS compiler must each carry. The retired
    helper printed exactly one message for any combination of defects, so this
    rule reports exactly one violation and names every failing subcondition.
    """
    rule_id = "registry_delegation.compile_inventory_authority"
    facts_by_path, failures = _read_required(provider, rule_id, _COMPILE_INVENTORY_PATHS)
    if failures:
        return failures

    texts = {path: source_text(facts) for path, facts in facts_by_path.items()}
    defects: list[str] = []
    owner_text = texts[_COMPILE_INVENTORY_OWNER]
    if owner_text.count(_COMPILE_INVENTORY_CLASS) != 1:
        defects.append(
            f"{_COMPILE_INVENTORY_OWNER} must declare {_COMPILE_INVENTORY_CLASS} exactly once"
        )
    if owner_text.count(_OS_WALK) != 1:
        defects.append(f"{_COMPILE_INVENTORY_OWNER} must own exactly one {_OS_WALK} traversal")
    missing_owner = tuple(
        fragment for fragment in _COMPILE_OWNER_FRAGMENTS if fragment not in owner_text
    )
    if missing_owner:
        joined = ", ".join(repr(fragment) for fragment in missing_owner)
        defects.append(f"{_COMPILE_INVENTORY_OWNER} is missing: {joined}")
    for path in (
        _COMPILE_OPTIMIZER,
        registry_legacy.DISTRIBUTED_COMPILER_PATH,
        _COMPILE_DISCOVERY,
    ):
        if _OS_WALK in texts[path]:
            defects.append(f"{path} must not call {_OS_WALK} directly")
    for path, fragments in _COMPILE_REQUIRED_FRAGMENTS:
        missing = tuple(fragment for fragment in fragments if fragment not in texts[path])
        if missing:
            joined = ", ".join(repr(fragment) for fragment in missing)
            defects.append(f"{path} is missing: {joined}")
    for path, fragments in _COMPILE_FORBIDDEN_FRAGMENTS:
        present = tuple(fragment for fragment in fragments if fragment in texts[path])
        if present:
            joined = ", ".join(repr(fragment) for fragment in present)
            defects.append(f"{path} must not contain: {joined}")
    if not defects:
        return ()
    return (
        violation(
            rule_id,
            _COMPILE_INVENTORY_OWNER,
            "compile nested Git boundaries must route through compilation/inventory.py; "
            + "; ".join(defects),
        ),
    )


def _function_contract_violations(
    provider: FactsProvider,
    rule_id: str,
    contracts: tuple[tuple[str, str, tuple[str, ...]], ...],
) -> Iterable[Violation]:
    """Check bounded routing statements in their actual function scope."""
    for path, qualname, required in contracts:
        index = provider.tree_index(path)
        function = index.function(qualname) if index is not None else None
        statements = (
            {ast.unparse(node) for node in index.own_scope(function) if isinstance(node, ast.stmt)}
            if function is not None and index is not None
            else set()
        )
        for statement in required:
            if statement not in statements:
                yield violation(
                    rule_id,
                    path,
                    f"{qualname} must retain canonical routing: {statement!r}",
                )


_HIDDEN_FORBIDDEN_CONTRACTS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (
        "src/apm_cli/core/auth.py",
        "AuthResolver.try_with_fallback",
        (
            "routed = route_hidden_forbidden(host_info, path, exc, lambda: operation(None, unauth_env), unauth_env)",
        ),
    ),
    (
        "src/apm_cli/core/listing_route.py",
        "route_hidden_forbidden",
        ("probe = probe_listing_url(effective) if effective else ListingProbe.UNKNOWN",),
    ),
    (
        "src/apm_cli/cache/commit_reachability.py",
        "_throttled_listing",
        ("probe = probe_listing_url(effective) if effective else ListingProbe.UNKNOWN",),
    ),
    (
        "src/apm_cli/core/host_providers.py",
        "classify_host_provider",
        ("normalized_host = bare_host(host)",),
    ),
)


def _check_hidden_forbidden_routing(provider: FactsProvider) -> Iterable[Violation]:
    """A git-hidden GitHub 403 is typed by one anonymous probe before any credential (#5643).

    Host classification normalises through ``bare_host`` so every host form
    ('github.com.', 'GITHUB.COM') reaches the same throttle rules.
    """
    rule_id = "transport-platform-hidden-forbidden-routing"
    paths = tuple(dict.fromkeys(path for path, _, _ in _HIDDEN_FORBIDDEN_CONTRACTS))
    _, failures = _read_required(provider, rule_id, paths)
    if failures:
        return failures
    return list(_function_contract_violations(provider, rule_id, _HIDDEN_FORBIDDEN_CONTRACTS))


_AUTH_PHRASE_OWNER = "src/apm_cli/core/auth_outcome.py"
_THROTTLE_WORDING = ("rate limit", "throttl", "too many requests", "abuse detection")


def _check_auth_phrase_owner(provider: FactsProvider) -> Iterable[Violation]:
    """Throttle wording is classified in one table, ``core/auth_outcome`` (R27/R146, #5643).

    A second table elsewhere drifts from the classifier: a string tuple, list
    or set that names a throttle outside the owner is a finding.
    """
    rule_id = "transport-platform-auth-phrase-owner"
    findings: list[Violation] = []
    for path in _python_paths(provider, under=_SRC, exclude=(_AUTH_PHRASE_OWNER,)):
        index = provider.tree_index(path)
        if index is None or index.root is None:
            continue
        for node in index.walk(index.root):
            if not isinstance(node, (ast.Tuple, ast.List, ast.Set)) or len(node.elts) < 2:
                continue
            texts = [e.value for e in node.elts if isinstance(e, ast.Constant)]
            if len(texts) != len(node.elts) or not all(isinstance(t, str) for t in texts):
                continue
            if any(word in text.lower() for text in texts for word in _THROTTLE_WORDING):
                findings.append(
                    violation(
                        rule_id,
                        path,
                        f"line {node.lineno}: a throttle phrase table belongs in "
                        f"{_AUTH_PHRASE_OWNER}; import it from there",
                    )
                )
    return findings


def _check_mcp_native_comparison(provider: FactsProvider) -> Iterable[Violation]:
    """Same-name MCP connections are compared through one adapter-driven owner (#3681)."""
    rule_id = "install-deployment-mcp-native-comparison"
    _, failures = _read_required(provider, rule_id, (_MCP_INSTALL_FLOW, _MCP_OWNERSHIP))
    if failures:
        return failures
    findings = list(
        _function_contract_violations(provider, rule_id, _MCP_NATIVE_COMPARISON_CONTRACTS)
    )
    findings.extend(
        line_pattern_violations(
            provider,
            rule_id=rule_id,
            paths=(_MCP_INSTALL_FLOW,),
            pattern=_MCP_RUNTIME_NAME_GATE,
            message="native MCP comparison must come from native_comparison_clients",
            exempt_marker=EXEMPT_MARKER,
        )
    )
    findings.extend(_native_comparison_opt_outs(provider, rule_id))
    return findings


_MCP_NATIVE_OPT_OUT = "compares_native_connections"


def _native_comparison_opt_outs(provider: FactsProvider, rule_id: str) -> list[Violation]:
    """No MCP writer may skip the comparison with what APM last wrote (#4792 v3).

    Closed world: no module names an opt-out capability, and
    native_comparison_clients selects every adapter it can create, with no
    condition besides an unsupported runtime.
    """
    findings = [
        violation(
            rule_id,
            path,
            f"an MCP adapter may not opt out of native comparison ({_MCP_NATIVE_OPT_OUT})",
        )
        for path in _python_paths(provider, under=_SRC)
        if _MCP_NATIVE_OPT_OUT in source_text(provider.file_facts(path))
    ]
    index = provider.tree_index(_MCP_OWNERSHIP)
    selector = None if index is None else index.function("native_comparison_clients")
    if selector is not None and any(isinstance(node, ast.If) for node in index.walk(selector)):
        findings.append(
            violation(
                rule_id,
                _MCP_OWNERSHIP,
                "native_comparison_clients may not filter the adapters it compares",
            )
        )
    return findings


def _check_user_config_parse_routing(provider: FactsProvider) -> Iterable[Violation]:
    """User-owned hook and MCP configs parse through the refusal owner (#5596)."""
    rule_id = "install-deployment-user-config-parse-routing"
    paths = tuple(dict.fromkeys(path for path, _, _ in _USER_CONFIG_PARSE_CONTRACTS))
    _, failures = _read_required(provider, rule_id, paths)
    if failures:
        return failures
    findings = list(_function_contract_violations(provider, rule_id, _USER_CONFIG_PARSE_CONTRACTS))
    for prefix in _USER_CONFIG_READER_PREFIXES:
        for path in _python_paths(provider, under=prefix):
            findings.extend(_raw_user_config_parses(provider, rule_id, path))
    return findings


def _parser_aliases(index: TreeIndex) -> tuple[dict[str, str], dict[str, str]]:
    """Local names bound to a parser module or parser function, at any depth."""
    modules = {name: name for name in _USER_CONFIG_PARSER_MODULES}
    functions: dict[str, str] = {}
    for node in index.nodes:
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in _USER_CONFIG_PARSER_MODULES:
                    modules[alias.asname or alias.name] = alias.name
        elif isinstance(node, ast.ImportFrom) and node.module in _USER_CONFIG_PARSER_MODULES:
            for alias in node.names:
                functions[alias.asname or alias.name] = f"{node.module}.{alias.name}"
    return modules, functions


def _parser_called(func: ast.AST, modules: dict[str, str], functions: dict[str, str]) -> str:
    """The canonical parser a call target names (``json.loads``), or ``""``."""
    if isinstance(func, ast.Name):
        resolved = functions.get(func.id, "")
    elif isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        module = modules.get(func.value.id)
        resolved = f"{module}.{func.attr}" if module else ""
    else:
        resolved = ""
    return resolved if resolved in _USER_CONFIG_RAW_PARSERS else ""


def _raw_user_config_parses(
    provider: FactsProvider, rule_id: str, path: str
) -> Iterable[Violation]:
    """Raw JSON/TOML parses in a user-config reader module outside the allowlist.

    Import aliases (``import json as j``, ``from json import loads``) resolve
    to the parser they name, so renaming a call never bypasses the owner.
    """
    index = provider.tree_index(path)
    if index is None:
        return
    modules, functions = _parser_aliases(index)
    for function in index.functions():
        qualname = index.function_qualname(function)
        if (path, qualname) in _USER_CONFIG_RAW_PARSE_ALLOWED:
            continue
        for node in index.own_scope(function):
            parser = (
                _parser_called(node.func, modules, functions) if isinstance(node, ast.Call) else ""
            )
            if parser and parser not in _USER_CONFIG_PARSE_ONLY.get((path, qualname), ()):
                yield violation(
                    rule_id,
                    path,
                    f"{qualname} parses a config with {parser}; read a user-owned hook "
                    "or MCP config through integration/user_config_reader.py",
                )


_RETIRED_RENDERS_OWNER = "src/apm_cli/install/retired_renders.py"
# Every stale-render consumer routes through install/retired_renders.py (#6382).
_RETIRED_RENDER_CONTRACTS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (
        "src/apm_cli/integration/hook_integrator.py",
        "HookIntegrator.integrate_package_hooks",
        (
            "note_render_inputs('copilot', 'hooks', target_path, payload=dict(rewritten), "
            "hooks=hooks, event_map=event_map)",
        ),
    ),
    (_DRIFT_OWNER, "run_replay", ("begin_capture(scratch_root)",)),
    (
        "src/apm_cli/integration/cleanup.py",
        "DeploymentEvidence.render_verdict",
        ("same = same or retired_render_owned(rendered, physical, self._locked, claim)",),
    ),
    (
        "src/apm_cli/policy/ci_checks.py",
        "_check_drift",
        (
            "findings = _group_vcs_findings(mark_stale(_without_pre037_renders(findings, "
            "lockfile, deployment_root), scratch, deployment_root, lockfile, resolved_targets, "
            "user_scope=user_scope, pinned_modules=prepared_replay.modules_root if "
            "prepared_replay is not None else None))",
            "drift, _stale = split_stale(findings)",
        ),
    ),
    (
        "src/apm_cli/commands/audit.py",
        "_audit_ci_gate",
        (
            "drift_findings = stale_renders.add_checks(ci_result, drift_check, drift_findings, "
            "is_user_workspace(cfg.project_root))",
        ),
    ),
    (
        "src/apm_cli/commands/audit.py",
        "_audit_content_scan",
        (
            "drift_findings = stale_renders.warn_stale_files(drift_findings, "
            "is_user_workspace(project_root))",
        ),
    ),
    (
        "src/apm_cli/commands/audit.py",
        "_report_passed",
        ("stale, warned = stale_renders.split_warned(ci_result.checks)",),
    ),
)


def _check_retired_render_routing(provider: FactsProvider) -> Iterable[Violation]:
    """Stale-render capture, proof and reporting route through the one owner (#6382)."""
    rule_id = "install-deployment-retired-render-stale"
    paths = (_RETIRED_RENDERS_OWNER, *{path for path, _, _ in _RETIRED_RENDER_CONTRACTS})
    _, failures = _read_required(provider, rule_id, paths)
    if failures:
        return failures
    return list(_function_contract_violations(provider, rule_id, _RETIRED_RENDER_CONTRACTS))


def _check_drift_unmanaged_classification(provider: FactsProvider) -> Iterable[Violation]:
    """Unclaimed differing files are unmanaged conflicts, never managed edits (#3682)."""
    rule_id = "install-deployment-drift-claim-classification"
    _, failures = _read_required(provider, rule_id, (_DRIFT_OWNER, _DRIFT_CLAIMS_OWNER))
    if failures:
        return failures
    return list(_function_contract_violations(provider, rule_id, _DRIFT_CLASSIFICATION_CONTRACTS))


def _check_native_instruction_projection(provider: FactsProvider) -> Iterable[Violation]:
    """Coverage must consume the install renderer's per-source native projection."""
    rule_id = "hooks-integrations-native-instruction-projection"
    paths = (_INSTRUCTION_PROJECTION_OWNER, _USER_ROOT_CONTEXT)
    _, failures = _read_required(provider, rule_id, paths)
    if failures:
        return failures
    findings = list(_function_contract_violations(provider, rule_id, _NATIVE_PROJECTION_CONTRACTS))
    index = provider.tree_index(_USER_ROOT_CONTEXT)
    function = index.function("compile_user_root_contexts") if index is not None else None
    loops = (
        [
            node
            for node in index.own_scope(function)
            if isinstance(node, ast.For)
            and ast.unparse(node.target) == "instruction"
            and ast.unparse(node.iter) == "unfiltered_instructions"
        ]
        if function is not None and index is not None
        else []
    )
    parent = index.parent(loops[0]) if len(loops) == 1 and index is not None else None
    if not isinstance(parent, ast.If) or ast.unparse(parent.test) != "family == 'claude'":
        findings.append(
            violation(
                rule_id,
                _USER_ROOT_CONTEXT,
                "Native coverage must evaluate every source only for the Claude compile family.",
            )
        )
    if len(loops) == 1 and index is not None:
        handlers = [node for node in index.walk(loops[0]) if isinstance(node, ast.ExceptHandler)]
        if len(handlers) != 1 or not any(
            isinstance(node, ast.Assign) and ast.unparse(node) == "matched = False"
            for node in handlers[0].body
        ):
            findings.append(
                violation(
                    rule_id,
                    _USER_ROOT_CONTEXT,
                    "Native verification errors must retain the compiled fallback.",
                )
            )
    return findings


def _check_root_context_write_eligibility(provider: FactsProvider) -> Iterable[Violation]:
    """Project and user root mutations must route through their protection owner."""
    rule_id = "contracts-tooling-root-context-write-eligibility"
    facts_by_path, failures = _read_required(provider, rule_id, _ROOT_CONTEXT_PATHS)
    if failures:
        return failures

    owner_text = source_text(facts_by_path[_ROOT_CONTEXT_OWNER])
    helper_text = source_text(facts_by_path[_ROOT_CONTEXT_HELPER])
    cli_text = source_text(facts_by_path[_ROOT_CONTEXT_CLI])
    defects: list[str] = []
    if owner_text.count("def _hand_authored_root_context_blocks_write(") != 1:
        defects.append(f"{_ROOT_CONTEXT_OWNER} must define the eligibility owner exactly once")
    for fragment in _ROOT_CONTEXT_OWNER_FRAGMENTS:
        if fragment not in owner_text:
            defects.append(f"{_ROOT_CONTEXT_OWNER} is missing {fragment!r}")
    for fragment in _ROOT_CONTEXT_HELPER_FRAGMENTS:
        if fragment not in helper_text:
            defects.append(f"{_ROOT_CONTEXT_HELPER} is missing {fragment!r}")
    for fragment in _ROOT_CONTEXT_CLI_FRAGMENTS:
        if fragment not in cli_text:
            defects.append(f"{_ROOT_CONTEXT_CLI} is missing {fragment!r}")

    findings = list(
        line_pattern_violations(
            provider,
            rule_id=rule_id,
            paths=_python_paths(
                provider,
                under=_SRC,
                exclude=(_ROOT_CONTEXT_OWNER, _ROOT_CONTEXT_HELPER),
            ),
            pattern=_ROOT_CONTEXT_DUPLICATE_PATTERN,
            message=(
                "hand-authored project root write eligibility belongs in "
                "AgentsCompiler._hand_authored_root_context_blocks_write"
            ),
            exempt_marker=None,
        )
    )
    findings.extend(_function_contract_violations(provider, rule_id, _USER_ROOT_CONTRACTS))
    if defects:
        findings.append(
            violation(
                rule_id,
                _ROOT_CONTEXT_OWNER,
                "project root context write eligibility must route through its canonical owner; "
                + "; ".join(defects),
            )
        )
    return findings


def _check_agents_source_attribution(provider: FactsProvider) -> Iterable[Violation]:
    """AGENTS.md cosmetics must use the canonical ``source_attribution`` boolean.

    Ports ``scripts/check_agents_source_attribution_owner.py``: inside
    ``DistributedAgentsCompiler.compile_distributed`` the manifest boolean must
    be bound from ``config.get("source_attribution")`` and forwarded unchanged
    as ``source_attribution=source_attribution`` to ``_generate_agents_content``
    rather than the placement source map. The structural analysis reads the
    ``(node, parent)`` facts captured by the one shared traversal.
    """
    rule_id = "registry_delegation.agents_source_attribution"
    _facts, failures = checked_facts(
        provider, registry_legacy.DISTRIBUTED_COMPILER_PATH, rule_id, require_python=True
    )
    if failures:
        return failures
    index = provider.tree_index(registry_legacy.DISTRIBUTED_COMPILER_PATH)
    return _as_violations(rule_id, registry_legacy.agents_source_attribution_findings(index))


def _check_lockfile_version_authority(provider: FactsProvider) -> Iterable[Violation]:
    """Lockfile supported-version authority belongs in ``deps/lockfile.py``.

    Ports the AC2 ``check_pattern``: no module under ``src/apm_cli`` other than
    the lockfile owner may name ``SUPPORTED_LOCKFILE_VERSIONS`` or compare a
    ``lockfile_version`` against anything.
    """
    rule_id = "registry_delegation.lockfile_version_authority"
    return line_pattern_violations(
        provider,
        rule_id=rule_id,
        paths=_python_paths(provider, under=_SRC, exclude=(_LOCKFILE_OWNER,)),
        pattern=_LOCKFILE_VERSION_PATTERN,
        message="lockfile supported-version authority belongs in deps/lockfile.py",
        exempt_marker=EXEMPT_MARKER,
    )


def _check_command_machine_output(provider: FactsProvider) -> Iterable[Violation]:
    """Machine-output routing belongs at the root CLI, not in a command.

    Ports the AC5 ``check_pattern`` forbidding ``set_console_stderr`` anywhere
    under ``src/apm_cli/commands``.
    """
    rule_id = "registry_delegation.command_machine_output"
    return line_pattern_violations(
        provider,
        rule_id=rule_id,
        paths=_python_paths(provider, under=_COMMANDS_PREFIX),
        pattern=_CONSOLE_STDERR_PATTERN,
        message="machine-output routing belongs at the root CLI",
        exempt_marker=EXEMPT_MARKER,
    )


def _check_logger_redaction_attachment(provider: FactsProvider) -> Iterable[Violation]:
    """Secret redaction must attach to handlers, not package loggers.

    Ports the AC5 ``check_pattern`` forbidding a filter attached to the
    ``apm_cli`` package logger in the root CLI module.
    """
    rule_id = "registry_delegation.logger_redaction_attachment"
    return line_pattern_violations(
        provider,
        rule_id=rule_id,
        paths=(_ROOT_CLI,),
        pattern=_PACKAGE_LOGGER_FILTER_PATTERN,
        message="secret redaction must attach to handlers, not package loggers",
        exempt_marker=EXEMPT_MARKER,
    )


def _check_root_cli_output_mode(provider: FactsProvider) -> Iterable[Violation]:
    """Root CLI must establish machine mode and handler-level redaction.

    Ports the AC5 paired ``grep -q`` guard: ``cli.py`` must both detect the
    output mode and attach the redaction filter to a handler. The legacy guard
    emitted one message for either omission, so this rule reports one violation
    naming whichever leg is missing.
    """
    rule_id = "registry_delegation.root_cli_output_mode"
    facts, failures = checked_facts(provider, _ROOT_CLI, rule_id, require_python=True)
    if failures:
        return failures
    missing = tuple(
        pattern for pattern in _ROOT_CLI_REQUIRED_PATTERNS if not _has_regex(facts, pattern)
    )
    if not missing:
        return ()
    joined = ", ".join(repr(pattern) for pattern in missing)
    return (
        violation(
            rule_id,
            _ROOT_CLI,
            f"root CLI must establish machine mode and handler-level redaction; missing: {joined}",
        ),
    )


def _check_policy_ref_redaction(provider: FactsProvider) -> Iterable[Violation]:
    """Policy cache metadata must redact URL credentials at its canonical writer.

    Ports the AC5 paired ``grep -q`` guard over ``policy/discovery.py``: both
    the single ``repo_ref`` and the ``chain_refs`` comprehension must pass
    through ``_redact_policy_ref``.
    """
    rule_id = "registry_delegation.policy_ref_redaction"
    return require_text(
        provider,
        rule_id=rule_id,
        path=_POLICY_DISCOVERY,
        needles=_POLICY_REDACTION_REQUIRED,
        message="policy cache metadata must redact URL credentials at its canonical writer",
    )


def _check_manifest_schema_negotiation(provider: FactsProvider) -> Iterable[Violation]:
    """Manifest schema negotiation belongs in ``models/manifest_contract.py``.

    The legacy shell expression was accidentally over-escaped and could not
    match a real ``.get("$schema")`` call.  The semantic rule applies the
    intended expression while allowing the manifest-contract owner, the Agent
    Plugin contract readers and the policy parser, each owning a distinct
    schema boundary.
    """
    rule_id = "registry_delegation.manifest_schema_negotiation"
    return line_pattern_violations(
        provider,
        rule_id=rule_id,
        paths=_python_paths(provider, under=_SRC, exclude=_MANIFEST_SCHEMA_OWNERS),
        pattern=_MANIFEST_SCHEMA_PATTERN,
        message="manifest schema negotiation belongs in models/manifest_contract.py",
        exempt_marker=EXEMPT_MARKER,
    )


def _check_openapm_schema_id_grammar(provider: FactsProvider) -> Iterable[Violation]:
    """The OpenAPM schema ``$id`` grammar belongs in ``models/openapm_schema_id.py``.

    A module that spells the published schema base URL builds or parses
    ``$id`` versions itself instead of calling the shared grammar (#6625).
    """
    rule_id = "registry_delegation.openapm_schema_id_grammar"
    return line_pattern_violations(
        provider,
        rule_id=rule_id,
        paths=_python_paths(provider, under=_SRC, exclude=_OPENAPM_SCHEMA_ID_EXEMPT),
        pattern=_OPENAPM_SCHEMA_BASE_PATTERN,
        message="the OpenAPM schema $id grammar belongs in models/openapm_schema_id.py",
        exempt_marker=EXEMPT_MARKER,
    )


# Every marketplace catalog read judges marketplace.allow first (G-MARKETPLACE-DENY-FETCH):
# these functions read a catalog (network, cache or registration probe) and must call the
# one owner, marketplace/catalog_policy.refuse_denied_catalog, before anything else.
_CATALOG_POLICY_READERS = (
    ("src/apm_cli/marketplace/client.py", "fetch_marketplace"),
    ("src/apm_cli/marketplace/client.py", "_cached_catalog"),
    ("src/apm_cli/marketplace/registration.py", "probe_registration"),
)
# A module outside the client reaching a private catalog reader skips those entries.
_CATALOG_PRIVATE_READ_PATTERN = (
    r"\bclient\._(?:fetch_|auto_detect_path|manifest_from_cache|cached_catalog|"
    r"read_cache|read_stale_cache|http_get|try_proxy)\w*\("
)
_CATALOG_PRIVATE_READ_ALLOWED = ("src/apm_cli/marketplace/registration.py",)


def _calls_named(function: ast.AST, name: str) -> bool:
    return any(
        isinstance(node, ast.Call)
        and (
            (isinstance(node.func, ast.Name) and node.func.id == name)
            or (isinstance(node.func, ast.Attribute) and node.func.attr == name)
        )
        for node in ast.walk(function)
    )


def _check_marketplace_catalog_policy(provider: FactsProvider) -> Iterable[Violation]:
    """Marketplace catalog reads judge ``marketplace.allow`` through one owner first.

    Each catalog reader in ``_CATALOG_POLICY_READERS`` calls
    ``refuse_denied_catalog``; no module other than the registration probe
    reaches a private catalog reader of the client around those entries.
    """
    rule_id = "registry_delegation.marketplace_catalog_policy"
    findings: list[Violation] = []
    for path, name in _CATALOG_POLICY_READERS:
        facts, failures = checked_facts(provider, path, rule_id, require_python=True)
        if failures:
            findings.extend(failures)
            continue
        tree = ast.parse(source_text(facts))
        functions = [
            node
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name
        ]
        if len(functions) != 1 or not _calls_named(functions[0], "refuse_denied_catalog"):
            findings.append(
                violation(
                    rule_id,
                    path,
                    f"{name} reads a marketplace catalog and must call "
                    "marketplace/catalog_policy.refuse_denied_catalog before it",
                )
            )
    findings.extend(
        line_pattern_violations(
            provider,
            rule_id=rule_id,
            paths=_python_paths(
                provider,
                under=_SRC,
                exclude=("src/apm_cli/marketplace/client.py", *_CATALOG_PRIVATE_READ_ALLOWED),
            ),
            pattern=_CATALOG_PRIVATE_READ_PATTERN,
            message=(
                "a private marketplace catalog reader skips the marketplace.allow owner; "
                "read catalogs through fetch_marketplace or cached_catalog"
            ),
            exempt_marker=EXEMPT_MARKER,
        )
    )
    return findings


def _check_link_verdict_fill_owner(provider: FactsProvider) -> Iterable[Violation]:
    """Link verdict memos are filled only through ``path_security._link_verdict``.

    Opening one of those memos directly reads or keeps a verdict without the
    identity re-check that the one fill owner makes before reuse (#5838).
    """
    return line_pattern_violations(
        provider,
        rule_id="registry_delegation.link_verdict_fill_owner",
        paths=_python_paths(provider, under=_SRC),
        pattern=_LINK_VERDICT_MEMO_PATTERN,
        message=(
            "a link verdict memo is filled only through "
            f"{_LINK_VERDICT_OWNER}::_link_verdict, which re-checks the link before reuse"
        ),
        exempt_marker=EXEMPT_MARKER,
    )


def _check_lifecycle_docs_aggregate(provider: FactsProvider) -> Iterable[Violation]:
    """Lifecycle docs must keep aggregate compilation explicit.

    Ports the AC6 ``grep -q`` over the published lifecycle concept page, the
    one legacy guard that reads a documentation file rather than source.
    """
    rule_id = "registry_delegation.lifecycle_docs_aggregate"
    facts, failures = checked_facts(provider, _LIFECYCLE_DOC, rule_id)
    if failures:
        return failures
    if _LIFECYCLE_DOC_REQUIRED in source_text(facts):
        return ()
    return (
        violation(
            rule_id,
            _LIFECYCLE_DOC,
            "lifecycle docs must keep aggregate compilation explicit; missing: "
            f"{_LIFECYCLE_DOC_REQUIRED!r}",
        ),
    )


def _check_diagnostic_ascii_owner(provider: FactsProvider) -> Iterable[Violation]:
    """Agent diagnostic names must use ``utils/diagnostics.py::printable_ascii_text``.

    Ports ``scripts/check_diagnostic_ascii_owner.py`` in full: the single owner
    definition, the direct import in both consumers, the owned identity flow in
    each required diagnostic function, the ban on rendering or storing raw
    ``source.name`` / ``package_name``, the ban on routing either through a
    local normalization call, and the module-wide ban on redefining, shadowing,
    restoring, or reimplementing the normalizer. All structural analysis reads
    the ``(node, parent)`` facts captured by the one shared traversal.
    """
    rule_id = "registry_delegation.diagnostic_ascii_owner"
    facts_by_path, failures = _read_required(
        provider, rule_id, registry_legacy.DIAGNOSTIC_ASCII_PATHS
    )
    if failures:
        return failures
    indexes: dict[str, TreeIndex | None] = {
        path: provider.tree_index(path) for path in facts_by_path
    }
    return _as_violations(rule_id, registry_legacy.diagnostic_ascii_findings(indexes))


RULES: tuple[Rule, ...] = (
    Rule(
        id="registry_delegation.host_backend_dispatch",
        group=GROUP,
        guard_ids=(),
        description="Host backend dispatch must come from core/host_providers.py.",
        check=_check_host_backend_dispatch,
    ),
    Rule(
        id="registry_delegation.native_locator_target_names",
        group=GROUP,
        guard_ids=(),
        description="Install orchestration must not branch on native locator target names.",
        check=_check_native_locator_target_names,
    ),
    Rule(
        id="registry_delegation.experimental_target_hints",
        group=GROUP,
        guard_ids=(),
        description="Experimental target hints must route through install/target_hints.py.",
        check=_check_experimental_target_hints,
    ),
    Rule(
        id="registry_delegation.compile_inventory_authority",
        group=GROUP,
        guard_ids=(
            "contracts-tooling-compile-inventory",
            "contracts-tooling-distributed-agents-output",
        ),
        description=(
            "Compile traversal must route through compilation/inventory.py, including nested Git "
            "boundaries."
        ),
        check=_check_compile_inventory_authority,
    ),
    Rule(
        id="registry_delegation.agents_source_attribution",
        group=GROUP,
        guard_ids=(),
        description="AGENTS.md cosmetics must use the canonical source_attribution boolean.",
        check=_check_agents_source_attribution,
    ),
    Rule(
        id="contracts-tooling-root-context-write-eligibility",
        group=GROUP,
        guard_ids=("contracts-tooling-root-context-write-eligibility",),
        description="Project and user root mutations must retain canonical ownership protection.",
        check=_check_root_context_write_eligibility,
    ),
    Rule(
        id="transport-platform-hidden-forbidden-routing",
        group=GROUP,
        guard_ids=("transport-platform-hidden-forbidden-routing",),
        description="A git-hidden GitHub 403 is typed by one anonymous probe before any credential.",
        check=_check_hidden_forbidden_routing,
    ),
    Rule(
        id="transport-platform-auth-phrase-owner",
        group=GROUP,
        guard_ids=("transport-platform-auth-phrase-owner",),
        description="Throttle wording is classified only in core/auth_outcome.py.",
        check=_check_auth_phrase_owner,
    ),
    Rule(
        id="install-deployment-mcp-native-comparison",
        group=GROUP,
        guard_ids=(
            "install-deployment-mcp-native-comparison",
            "install-deployment-mcp-native-comparison-closed",
        ),
        description="Same-name MCP connections must be compared through native_comparison_clients.",
        check=_check_mcp_native_comparison,
    ),
    Rule(
        id="install-deployment-user-config-parse-routing",
        group=GROUP,
        guard_ids=(
            "install-deployment-user-config-parse-routing",
            "install-deployment-user-config-parse-aliases",
            "install-deployment-user-config-parse-audit",
        ),
        description="User-owned hook and MCP configs must parse through user_config_reader.",
        check=_check_user_config_parse_routing,
    ),
    Rule(
        id="install-deployment-drift-claim-classification",
        group=GROUP,
        guard_ids=("install-deployment-drift-claim-classification",),
        description="Audit drift must classify unclaimed differing files as unmanaged-conflict.",
        check=_check_drift_unmanaged_classification,
    ),
    Rule(
        id="install-deployment-retired-render-stale",
        group=GROUP,
        guard_ids=("install-deployment-retired-render-stale",),
        description="A stale render is proven and reported only through install/retired_renders.py.",
        check=_check_retired_render_routing,
    ),
    Rule(
        id="hooks-integrations-native-instruction-projection",
        group=GROUP,
        guard_ids=("hooks-integrations-native-instruction-projection",),
        description="Native instruction coverage must reuse the per-source install projection.",
        check=_check_native_instruction_projection,
    ),
    Rule(
        id="registry_delegation.lockfile_version_authority",
        group=GROUP,
        guard_ids=(),
        description="Lockfile supported-version authority belongs in deps/lockfile.py.",
        check=_check_lockfile_version_authority,
    ),
    Rule(
        id="registry_delegation.command_machine_output",
        group=GROUP,
        guard_ids=(),
        description="Machine-output routing belongs at the root CLI, not in a command.",
        check=_check_command_machine_output,
    ),
    Rule(
        id="registry_delegation.logger_redaction_attachment",
        group=GROUP,
        guard_ids=(),
        description="Secret redaction must attach to handlers, not package loggers.",
        check=_check_logger_redaction_attachment,
    ),
    Rule(
        id="registry_delegation.root_cli_output_mode",
        group=GROUP,
        guard_ids=(),
        description="Root CLI must establish machine mode and handler-level redaction.",
        check=_check_root_cli_output_mode,
    ),
    Rule(
        id="registry_delegation.policy_ref_redaction",
        group=GROUP,
        guard_ids=(),
        description="Policy cache metadata must redact URL credentials at its writer.",
        check=_check_policy_ref_redaction,
    ),
    Rule(
        id="registry_delegation.manifest_schema_negotiation",
        group=GROUP,
        guard_ids=(),
        description="Manifest schema negotiation belongs in models/manifest_contract.py.",
        check=_check_manifest_schema_negotiation,
    ),
    Rule(
        id="registry_delegation.openapm_schema_id_grammar",
        group=GROUP,
        guard_ids=("registry-delegation-openapm-schema-id-grammar",),
        description="The OpenAPM schema $id grammar belongs in models/openapm_schema_id.py.",
        check=_check_openapm_schema_id_grammar,
    ),
    Rule(
        id="registry_delegation.marketplace_catalog_policy",
        group=GROUP,
        guard_ids=("registry-delegation-marketplace-catalog-policy",),
        description="Marketplace catalog reads judge marketplace.allow through one owner first.",
        check=_check_marketplace_catalog_policy,
    ),
    Rule(
        id="registry_delegation.link_verdict_fill_owner",
        group=GROUP,
        guard_ids=("registry-delegation-link-verdict-fill-owner",),
        description="Link verdict memos are filled only through path_security._link_verdict.",
        check=_check_link_verdict_fill_owner,
    ),
    Rule(
        id="registry_delegation.lifecycle_docs_aggregate",
        group=GROUP,
        guard_ids=(),
        description="Lifecycle docs must keep aggregate compilation explicit.",
        check=_check_lifecycle_docs_aggregate,
    ),
    Rule(
        id="registry_delegation.diagnostic_ascii_owner",
        group=GROUP,
        guard_ids=(),
        description="Agent diagnostic names must use utils/diagnostics printable_ascii_text.",
        check=_check_diagnostic_ascii_owner,
    ),
)


COLLECTORS: tuple[object, ...] = ()


__all__ = ["COLLECTORS", "RULES"]
