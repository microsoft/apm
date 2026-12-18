"""Owner check for how credential values are rendered in command output.

Ports the ``credential-value-rendering`` owner decision: one module,
``utils/credential_rendering.py``, decides what a credential-bearing value
looks like when APM prints, logs or exports it.

* The owner defines the mask, the credential-key test, the config value
  renderer, the free-text pattern, URL userinfo stripping and known-value
  masking exactly once.
* No other product module regrows the secret pattern, a URL userinfo
  stripper or a ``[REDACTED]`` replacement loop (closed world).
* ``apm config`` output is closed-world: every argument of an echo, print,
  logger, console, Rich-helper or table call is a fixed literal, a key or
  label name, or a value rendered through the owner (AST check, so no call
  shape such as ``click.echo(body["token"])`` slips past).
* Known consumers (debug log filter, script log, SBOM export, proxy and
  registry diagnostics) delegate to the owner.
"""

from __future__ import annotations

import ast
import re

from scripts.architecture_linter.checks.transport_platform_shared import (
    GROUP,
    _count_checks,
    _forbid_scan,
    _load,
    _require_subs,
    _src_python,
)
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import checked_facts, source_text, violation
from scripts.architecture_linter.models import Rule, Violation

_RULE_ID = "transport-platform-credential-value-rendering"

_OWNER = "src/apm_cli/utils/credential_rendering.py"
_CONFIG_COMMAND = "src/apm_cli/commands/config.py"

_OWNER_DEFINITIONS: tuple[tuple[str, str, int, str], ...] = (
    ("sub", 'CREDENTIAL_MASK = "********"', 1, "eq"),
    ("sub", "SECRET_RE = re.compile(", 1, "eq"),
    ("sub", "def redact_secrets(", 1, "eq"),
    ("sub", "def mask_known_values(", 1, "eq"),
    ("sub", "def redact_url_userinfo(", 1, "eq"),
    ("sub", "def _matches_credential(", 1, "eq"),
    ("sub", "def credential_env_values(", 1, "eq"),
    ("sub", "known = tuple(credential_env_values(os.environ, min_len=_MIN_REDACT_LEN))", 1, "eq"),
    ("sub", "def display_ref(", 1, "eq"),
    ("sub", "def is_credential_key(", 1, "eq"),
    ("sub", "def render_credential_value(", 1, "eq"),
    ("sub", "def render_config_value(", 1, "eq"),
    ("sub", "        return render_credential_value(value)", 1, "eq"),
)

# Redaction mechanisms that must not regrow outside the owner.
_FORBIDDEN_MECHANISMS = re.compile(
    r"^\s*SECRET_RE\s*=\s*re\.compile\("
    r"|^\s*def redact_secrets\("
    r"|^\s*def _?redact_url_userinfo\("
    r"|^\s*def _?matches_credential\("
    r"|\.replace\([^)\n]*,\s*[\"']\[REDACTED\][\"']\)"
)

# Config output paths whose sinks are checked closed-world: every argument of
# an echo, print, logger, console, Rich-helper or table call is a fixed
# literal, a key or label name, or a value rendered through the owner.
_CONFIG_OUTPUT_PATHS = (_CONFIG_COMMAND,)
_SINK_NAMES = frozenset({"print", "echo", "secho"})
_SINK_ATTRS = frozenset(
    {
        "add_row",
        "critical",
        "debug",
        "echo",
        "error",
        "exception",
        "info",
        "log",
        "print",
        "progress",
        "secho",
        "success",
        "verbose_detail",
        "warning",
        "write",
    }
)
_RENDERING_CALLS = frozenset(
    {
        "render_config_value",
        "render_credential_value",
        "redact_secrets",
        "redact_url_userinfo",
        "_valid_config_keys",
        "len",
    }
)
_SAFE_NAMES = frozenset(
    {
        "HIGHLIGHT",
        "RESET",
        "category",
        "config_table",
        "indent",
        "key",
        "label",
        "name",
        "reg_name",
        "scanner",
        "scanner_name",
        "setting",
    }
)
_SAFE_EXPRESSIONS = frozenset(
    {
        "', '.join(SUPPORTED_SCANNERS)",
        "_DEPRECATED_CONFIG_KEYS[key]",
        "config_module.CONFIG_FILE",
    }
)


def _is_sink(func: ast.expr) -> bool:
    if isinstance(func, ast.Name):
        return func.id in _SINK_NAMES or func.id.startswith("_rich_")
    return isinstance(func, ast.Attribute) and func.attr in _SINK_ATTRS


def _is_rendered(node: ast.expr) -> bool:
    """Return whether *node* is a literal, a key name, or owner-rendered."""
    if isinstance(node, ast.Constant):
        return True
    if isinstance(node, ast.Name):
        return node.id in _SAFE_NAMES
    if isinstance(node, ast.JoinedStr):
        return all(_is_rendered(part) for part in node.values)
    if isinstance(node, ast.FormattedValue):
        return _is_rendered(node.value)
    if isinstance(node, ast.IfExp):
        return _is_rendered(node.body) and _is_rendered(node.orelse)
    if isinstance(node, ast.BinOp):
        return _is_rendered(node.left) and _is_rendered(node.right)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        if node.func.id in _RENDERING_CALLS:
            return True
    return _is_remediation_render(node) or ast.unparse(node) in _SAFE_EXPRESSIONS


_REMEDIATION_RENDERS = frozenset({"sentence", "clause", "option"})


def _is_remediation_render(node: ast.expr) -> bool:
    """A core/remediation.py catalog render is static advice (#4090).

    ``ENTRY.sentence()`` is safe; ``ENTRY.bind(...).sentence()`` is safe only
    when every bound value is itself rendered, so a secret cannot ride in.
    """
    if not (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in _REMEDIATION_RENDERS
        and not node.args
        and not node.keywords
    ):
        return False
    receiver = node.func.value
    if (
        isinstance(receiver, ast.Call)
        and isinstance(receiver.func, ast.Attribute)
        and receiver.func.attr == "bind"
        and not receiver.args
    ):
        if not all(_is_rendered(keyword.value) for keyword in receiver.keywords):
            return False
        receiver = receiver.func.value
    return isinstance(receiver, ast.Name) and receiver.id.isupper()


def _raw_output_sinks(provider: FactsProvider, inventory: frozenset[str]) -> list[Violation]:
    findings: list[Violation] = []
    for path in _CONFIG_OUTPUT_PATHS:
        facts, failures = _load(provider, inventory, _RULE_ID, path, parse=True)
        if failures:
            findings.extend(failures)
            continue
        try:
            tree = ast.parse(source_text(facts))
        except SyntaxError as exc:
            findings.append(violation(_RULE_ID, path, f"unparsable source: {exc.msg}"))
            continue
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and _is_sink(node.func)):
                continue
            arguments = [*node.args, *(keyword.value for keyword in node.keywords)]
            raw = [arg for arg in arguments if not _is_rendered(arg)]
            if raw:
                findings.append(
                    violation(
                        _RULE_ID,
                        path,
                        "config output must render values through render_config_value "
                        f"(raw {ast.unparse(raw[0])!r} in {ast.unparse(node.func)})",
                        line=node.lineno,
                        column=node.col_offset + 1,
                    )
                )
    return findings


_DELEGATING_CONSUMERS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        _CONFIG_COMMAND,
        (
            "from ..utils.credential_rendering import redact_secrets, render_config_value",
            'click.echo(f"{indent}{key}: {render_config_value(key, value)}")',
            "table.add_row(category, setting, render_config_value(setting, value))",
            "_echo_setting(key, (get_registry_config(reg_name) or {}).get(field))",
            '_echo_setting(f"registry.{reg_name}.token", body["token"], indent="  ")',
        ),
    ),
    (
        "src/apm_cli/core/auth.py",
        ("from apm_cli.utils.credential_rendering import redact_secrets as _redact_secrets",),
    ),
    (
        "src/apm_cli/core/auth_outcome.py",
        ("from ..utils.credential_rendering import redact_secrets",),
    ),
    (
        "src/apm_cli/core/script_executors.py",
        (
            "known = credential_env_values(os.environ, min_len=_MIN_REDACT_LEN)",
            "return redact_secrets(mask_known_values(text, known))",
            "_redact_url_credentials = redact_url_userinfo",
        ),
    ),
    ("src/apm_cli/export/purl.py", ("return redact_url_userinfo(url, drop_query=True)",)),
    ("src/apm_cli/install/mcp/warnings.py", ("redact_url_userinfo(url)",)),
    ("src/apm_cli/deps/registry_proxy.py", ("redact_url_userinfo(url)!r",)),
    ("src/apm_cli/deps/registry/client.py", ("    url = redact_url_userinfo(url)",)),
    ("src/apm_cli/deps/registry/auth.py", ("{redact_url_userinfo(target_url)}",)),
    ("src/apm_cli/deps/registry/resolver.py", ("redact_url_userinfo(exc.url)",)),
    ("src/apm_cli/deps/registry/url_scheme.py", ("redact_url_userinfo(url)!r",)),
    # MCP validation and usage errors name the setting without its value (#5990).
    (
        "src/apm_cli/models/dependency/mcp.py",
        (
            "redact_url_userinfo(self.url, drop_query=True)",
            'shown = k_str.encode("unicode_escape").decode("ascii")',
            "f\"Invalid MCP url for '{self.name}': ",
            "f\"Invalid MCP command for '{self.name}': must not contain ",
            "  Got:  'command' with {len(rest_tokens)} additional word(s)",
        ),
    ),
    (
        "src/apm_cli/install/mcp/args.py",
        (
            'f"Invalid {flag_name} value: expected KEY=VALUE"',
            'f"Invalid {flag_name} value: key cannot be empty in KEY=VALUE"',
        ),
    ),
    (
        "src/apm_cli/commands/mcp.py",
        (
            'click.echo(f"Repository: {redact_url_userinfo(repository)}")',
            'repo_url = redact_url_userinfo(server_info["repository"].get("url", "Unknown"))',
            'url = redact_url_userinfo(remote.get("url", "unknown"))',
        ),
    ),
    (
        "src/apm_cli/policy/discovery_support.py",
        (
            "return f\"{prefix}{bare_ref.split('#', 1)[0].split('?', 1)[0]}\"",
            'safe_url = urlunsplit((parts.scheme, netloc, parts.path, "", ""))',
        ),
    ),
    # Last-line backstop: process output masks APM's own credential env values.
    ("src/apm_cli/cli.py", ("    mask_process_output()",)),
    # Catalog URLs print without userinfo or query; lock-only refs print masked (#5950).
    (
        "src/apm_cli/marketplace/models.py",
        (
            "return redact_url_userinfo(self.url, drop_query=True)",
            "url = redact_url_userinfo(self.url, drop_query=True)",
        ),
    ),
    (
        "src/apm_cli/marketplace/errors.py",
        (
            "printable_ascii_text(redact_url_userinfo(locked, drop_query=True))",
            "printable_ascii_text(redact_url_userinfo(current, drop_query=True))",
        ),
    ),
    ("src/apm_cli/marketplace/catalog_binding.py", ("redact_url_userinfo(url, drop_query=True)",)),
    ("src/apm_cli/commands/export_patch.py", ("return redact_url_userinfo(url, drop_query=True)",)),
    ("src/apm_cli/commands/view.py", ("{display_ref(locked_ref)}",)),
    ("src/apm_cli/commands/deps/why.py", ("display_ref(target.resolved_ref)",)),
    (
        "src/apm_cli/core/command_logger.py",
        (
            'msg += f" #{display_ref(ref)} @{sha}"',
            'msg += f" #{display_ref(ref)}"',
            '_rich_echo(f"    {key}: pinned to {display_ref(ref)}", color="dim")',
        ),
    ),
)


def _check_credential_value_rendering(provider: FactsProvider) -> tuple[Violation, ...]:
    inventory = frozenset(provider.inventory)
    findings: list[Violation] = []
    findings.extend(
        _count_checks(
            provider,
            inventory,
            _RULE_ID,
            _OWNER,
            _OWNER_DEFINITIONS,
            "Credential value rendering must have one canonical owner",
        )
    )
    findings.extend(
        _forbid_scan(
            provider,
            inventory,
            _RULE_ID,
            _src_python(provider, exclude={_OWNER}),
            _FORBIDDEN_MECHANISMS,
            "Credential redaction mechanisms live only in utils/credential_rendering.py; "
            "import them from the owner",
            exempt=False,
        )
    )
    findings.extend(_raw_output_sinks(provider, inventory))
    for path, needles in _DELEGATING_CONSUMERS:
        findings.extend(
            _require_subs(
                provider,
                inventory,
                _RULE_ID,
                path,
                needles,
                "Credential-bearing output must render through utils/credential_rendering.py",
            )
        )
    return tuple(findings)


_HOOK_DISPLAY_RULE_ID = "transport-platform-hook-command-display"
_HOOK_DISPLAY_OWNER = "src/apm_cli/hook_contract.py"
_HOOK_DISPLAY_FUNCTION = "display_hook_command"
_HOOK_DOCUMENT_WALKER = "display_hook_document.shown"
_HOOK_DISPLAY_STEPS = (
    "redact_embedded_urls",
    "shape_command_line",
    "redact_secrets",
    "printable_ascii_text",
)
# What reading hook command text looks like: the command keys or a command walker.
_HOOK_COMMAND_NAMES = frozenset({"HOOK_COMMAND_KEYS", "_HOOK_COMMAND_KEYS"})
_HOOK_COMMAND_READERS = frozenset(
    {"walk_hook_commands", "_walk_hook_commands", "_entry_commands", "hook_entry_commands"}
)
# Closed world, (path, function): every function that reads hook command text.
# A display site prints it and must render it with display_hook_command; every
# other reader matches, rewrites or claims commands and never prints them. A new
# reader fails until it is listed here, as one or the other.
_HOOK_DISPLAY_SITES: frozenset[tuple[str, str]] = frozenset(
    {
        ("src/apm_cli/hook_contract.py", "summarize_hook_command"),
        ("src/apm_cli/integration/hook_ownership.py", "_commands_suffix"),
        ("src/apm_cli/security/trust.py", "_hook_lines"),
    }
)
_HOOK_COMMAND_NON_DISPLAY: frozenset[tuple[str, str]] = frozenset(
    {
        ("src/apm_cli/bundle/plugin_hooks.py", "PluginHookResources.rewrite"),
        ("src/apm_cli/hook_contract.py", "_command_declarations"),
        ("src/apm_cli/hook_contract.py", "parse_hook_source"),
        ("src/apm_cli/hook_contract.py", "walk_hook_commands"),
        ("src/apm_cli/install/hook_script_refs.py", "_every_command_field"),
        ("src/apm_cli/install/local_bundle_hook_configs.py", "set_aside_running_entries"),
        ("src/apm_cli/install/local_bundle_hook_roots.py", "_frontmatter_plugin_root_command"),
        ("src/apm_cli/install/local_bundle_hook_roots.py", "_unrewritable_handlers"),
        ("src/apm_cli/install/local_bundle_hook_cwd.py", "_handler_cwds"),
        ("src/apm_cli/install/local_bundle_hook_entries.py", "hook_entry_commands"),
        ("src/apm_cli/install/unlocked_hook_entries.py", "_surviving_commands"),
        ("src/apm_cli/integration/hook_candidate_scope.py", "runs_another_owners_script"),
        ("src/apm_cli/integration/hook_exact_twin.py", "_script_words"),
        ("src/apm_cli/integration/hook_integrator.py", "HookIntegrator._iter_hook_entries"),
        ("src/apm_cli/integration/hook_integrator.py", "HookIntegrator._rewrite_hooks_data"),
        ("src/apm_cli/integration/hook_merge_keeps.py", "_adopt_identical_twins.runs_claimed"),
        ("src/apm_cli/integration/hook_merge_keeps.py", "_runs_any"),
        ("src/apm_cli/integration/hook_merge_keeps.py", "kept_script_claims"),
        ("src/apm_cli/integration/hook_native_formats.py", "inspect_native_hooks"),
        ("src/apm_cli/integration/hook_ownership.py", "_same_slot"),
        ("src/apm_cli/integration/hook_ownership.py", "_unrecorded_lines"),
        ("src/apm_cli/integration/hook_ownership.py", "kept_unproven_entries"),
        ("src/apm_cli/integration/hook_shared_scope.py", "_colliding_dependency_keep.keep"),
        ("src/apm_cli/integration/hook_shared_scope.py", "_commands"),
        ("src/apm_cli/integration/hook_shared_scope.py", "_entry_commands"),
        ("src/apm_cli/integration/hook_shared_scope.py", "_shipped_commands"),
        (
            "src/apm_cli/integration/hook_shared_scope.py",
            "retire_user_scope_root_local.earlier_copy",
        ),
        ("src/apm_cli/integration/hook_shared_scope.py", "root_local_keep.keep"),
        ("src/apm_cli/integration/hook_source_selection.py", "_referenced_hook_source_files"),
        ("src/apm_cli/integration/hook_source_selection.py", "_without_refused"),
        ("src/apm_cli/integration/hook_source_selection.py", "deployable_hook_document"),
    }
)


def _called_name(node: ast.AST) -> str | None:
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    return func.attr if isinstance(func, ast.Attribute) else None


def _reads_hook_commands(nodes: tuple[ast.AST, ...]) -> bool:
    for node in nodes:
        if isinstance(node, ast.Name) and node.id in _HOOK_COMMAND_NAMES:
            return True
        if isinstance(node, ast.Attribute) and node.attr in _HOOK_COMMAND_NAMES:
            return True
        if _called_name(node) in _HOOK_COMMAND_READERS:
            return True
    return False


def _hook_command_functions(
    provider: FactsProvider,
) -> tuple[dict[tuple[str, str], tuple[ast.AST, ...]], list[Violation]]:
    """Every function under src/apm_cli that reads hook command text, with its own scope."""
    found: dict[tuple[str, str], tuple[ast.AST, ...]] = {}
    failures: list[Violation] = []
    for path in _src_python(provider):
        facts, errors = checked_facts(provider, path, _HOOK_DISPLAY_RULE_ID, require_python=True)
        if errors:
            failures.extend(errors)
            continue
        index = facts.tree_index
        for function in () if index is None else index.functions():
            scope = index.own_scope(function)
            if _reads_hook_commands(scope):
                found[(path, index.function_qualname(function))] = scope
    return found, failures


def _raw_rendered_hook_documents(provider: FactsProvider) -> list[Violation]:
    """Closed world: every printed hook document (a ``rendered_json`` value) is a
    display copy built by hook_contract.display_hook_document."""
    findings: list[Violation] = []
    for path in _src_python(provider):
        facts, errors = checked_facts(provider, path, _HOOK_DISPLAY_RULE_ID, require_python=True)
        index = None if errors else facts.tree_index
        for node in () if index is None else index.nodes:
            if not isinstance(node, ast.Dict):
                continue
            for key, value in zip(node.keys, node.values, strict=True):
                if not (isinstance(key, ast.Constant) and key.value == "rendered_json"):
                    continue
                if not any(_called_name(n) == "display_hook_document" for n in index.walk(value)):
                    findings.append(
                        violation(
                            _HOOK_DISPLAY_RULE_ID,
                            path,
                            "a printed hook document must be built with "
                            "hook_contract.display_hook_document",
                            line=value.lineno,
                        )
                    )
    return findings


def _check_hook_command_display(provider: FactsProvider) -> tuple[Violation, ...]:
    found, findings = _hook_command_functions(provider)
    owner_facts, errors = checked_facts(
        provider, _HOOK_DISPLAY_OWNER, _HOOK_DISPLAY_RULE_ID, require_python=True
    )
    findings.extend(errors)
    index = owner_facts.tree_index
    owner = None if index is None else index.function(_HOOK_DISPLAY_FUNCTION)
    steps = set() if owner is None else {_called_name(n) for n in index.own_scope(owner)}
    missing = [step for step in _HOOK_DISPLAY_STEPS if step not in steps]
    walker = None if index is None else index.function(_HOOK_DOCUMENT_WALKER)
    if walker is None or not any(
        _called_name(node) == _HOOK_DISPLAY_FUNCTION for node in index.own_scope(walker)
    ):
        findings.append(
            violation(
                _HOOK_DISPLAY_RULE_ID,
                _HOOK_DISPLAY_OWNER,
                f"{_HOOK_DOCUMENT_WALKER} must render every string with {_HOOK_DISPLAY_FUNCTION}",
            )
        )
    if owner is None or missing:
        findings.append(
            violation(
                _HOOK_DISPLAY_RULE_ID,
                _HOOK_DISPLAY_OWNER,
                f"{_HOOK_DISPLAY_FUNCTION} must render through {', '.join(_HOOK_DISPLAY_STEPS)}"
                + (f" (missing: {', '.join(missing)})" if owner is not None else " (not found)"),
            )
        )
    for (path, name), scope in sorted(found.items()):
        if (path, name) in _HOOK_DISPLAY_SITES:
            if not any(_called_name(node) == _HOOK_DISPLAY_FUNCTION for node in scope):
                findings.append(
                    violation(
                        _HOOK_DISPLAY_RULE_ID,
                        path,
                        f"{name} prints hook command text: render it with "
                        f"hook_contract.{_HOOK_DISPLAY_FUNCTION}",
                    )
                )
        elif (path, name) not in _HOOK_COMMAND_NON_DISPLAY:
            findings.append(
                violation(
                    _HOOK_DISPLAY_RULE_ID,
                    path,
                    f"{name} reads hook command text: list it in _HOOK_DISPLAY_SITES (and render "
                    f"with hook_contract.{_HOOK_DISPLAY_FUNCTION}) or _HOOK_COMMAND_NON_DISPLAY",
                )
            )
    findings.extend(_raw_rendered_hook_documents(provider))
    findings.extend(
        violation(_HOOK_DISPLAY_RULE_ID, path, f"{name} is listed but no longer reads commands")
        for path, name in sorted(_HOOK_DISPLAY_SITES | _HOOK_COMMAND_NON_DISPLAY)
        if (path, name) not in found
    )
    return tuple(findings)


_REF_RULE_ID = "transport-platform-resolved-ref-display"

# Functions that read a dependency's resolved_ref for lock I/O, resolution or
# comparison. Any other read must be the direct argument of display_ref, so a
# credential-shaped lock-only ref never reaches output raw (#5950). Closed world:
# a new reader is reviewed and added here.
_RAW_REF_READERS: frozenset[tuple[str, str]] = frozenset(
    {
        ("src/apm_cli/commands/_update_report.py", "lock_rows"),
        ("src/apm_cli/commands/outdated.py", "_check_marketplace_ref"),
        ("src/apm_cli/commands/outdated.py", "_check_selected_dep"),
        ("src/apm_cli/commands/view.py", "_lookup_lockfile_ref"),
        ("src/apm_cli/deps/immutable_requirements.py", "_locked_ref_matches"),
        ("src/apm_cli/deps/immutable_requirements.py", "ImmutableRequirements._resolve_commit"),
        ("src/apm_cli/deps/immutable_requirements.py", "_locked_release"),
        ("src/apm_cli/deps/immutable_requirements.py", "_replays_locked_proxy_archive"),
        ("src/apm_cli/deps/lockfile.py", "LockedDependency.from_dict"),
        ("src/apm_cli/deps/lockfile.py", "LockedDependency.to_dependency_ref"),
        ("src/apm_cli/deps/lockfile.py", "LockedDependency.to_dict"),
        ("src/apm_cli/deps/same_repo_pin.py", "same_repo_child_reference"),
        ("src/apm_cli/drift.py", "build_download_ref"),
        ("src/apm_cli/drift.py", "detect_ref_change"),
        ("src/apm_cli/drift.py", "marketplace_ref_mismatch"),
        ("src/apm_cli/install/diff_apply.py", "_plan_packages"),
        ("src/apm_cli/install/drift.py", "_build_package_info"),
        ("src/apm_cli/install/heals/branch_ref_drift.py", "BranchRefDriftHeal.applies"),
        ("src/apm_cli/install/heals/branch_ref_drift.py", "BranchRefDriftHeal.execute"),
        (
            "src/apm_cli/install/heals/buggy_lockfile_recovery.py",
            "BuggyLockfileRecoveryHeal.applies",
        ),
        ("src/apm_cli/install/hook_retirement_preview.py", "_same_release"),
        ("src/apm_cli/install/locked_skill_set.py", "_rows_at_locked_commit"),
        (
            "src/apm_cli/install/phases/lockfile.py",
            "LockfileBuilder._attach_marketplace_provenance",
        ),
        (
            "src/apm_cli/install/phases/lockfile.py",
            "LockfileBuilder._preserve_existing_revision_pin_tags",
        ),
        ("src/apm_cli/install/phases/resolve.py", "_load_lockfile"),
        ("src/apm_cli/install/plan.py", "_recorded_ref"),
        ("src/apm_cli/install/plan.py", "build_update_plan"),
        ("src/apm_cli/install/sources.py", "CachedDependencySource._materialized_resolved_ref"),
        ("src/apm_cli/install/sources.py", "CachedDependencySource.acquire"),
        ("src/apm_cli/policy/policy_checks.py", "_check_required_package_version"),
    }
)


def _raw_ref_reads(tree: ast.AST) -> list[tuple[str, int]]:
    """``(enclosing qualname, line)`` of each resolved_ref read not wrapped in display_ref."""
    found: list[tuple[str, int]] = []

    def visit(node: ast.AST, scope: tuple[str, ...], wrapped: bool) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            scope = (*scope, node.name)
        if (
            isinstance(node, ast.Attribute)
            and node.attr == "resolved_ref"
            and isinstance(node.ctx, ast.Load)
            and not wrapped
        ):
            found.append((".".join(scope) or "<module>", node.lineno))
        is_display = isinstance(node, ast.Call) and (
            (isinstance(node.func, ast.Name) and node.func.id == "display_ref")
            or (isinstance(node.func, ast.Attribute) and node.func.attr == "display_ref")
        )
        for child in ast.iter_child_nodes(node):
            visit(child, scope, wrapped or (is_display and child in node.args))

    visit(tree, (), False)
    return found


def _may_read_resolved_ref(text: str) -> bool:
    """Whether *text* can read resolved_ref; most of src never names it.

    Python NFKC-normalizes identifiers, so a non-ASCII spelling such as a
    fullwidth letter still reads the field: such a file is always parsed.
    """
    return not text.isascii() or "resolved_ref" in text


def _check_resolved_ref_display(provider: FactsProvider) -> tuple[Violation, ...]:
    findings: list[Violation] = []
    for path in _src_python(provider, exclude={_OWNER}):
        text = source_text(provider.file_facts(path))
        if not _may_read_resolved_ref(text):
            continue
        try:
            tree = ast.parse(text)
        except SyntaxError as exc:
            findings.append(violation(_REF_RULE_ID, path, f"unparsable source: {exc.msg}"))
            continue
        for qualname, line in _raw_ref_reads(tree):
            if (path, qualname) not in _RAW_REF_READERS:
                findings.append(
                    violation(
                        _REF_RULE_ID,
                        path,
                        f"{qualname} reads resolved_ref outside display_ref; render it through "
                        "utils/credential_rendering.display_ref, or register a non-display reader",
                        line=line,
                    )
                )
    return tuple(findings)


RULES: tuple[Rule, ...] = (
    Rule(
        id=_HOOK_DISPLAY_RULE_ID,
        group=GROUP,
        guard_ids=(_HOOK_DISPLAY_RULE_ID,),
        description=(
            "Every printed hook command renders through hook_contract.display_hook_command; "
            "every other reader of hook command text is listed as non-display (closed world)."
        ),
        check=_check_hook_command_display,
    ),
    Rule(
        id=_RULE_ID,
        group=GROUP,
        guard_ids=(_RULE_ID,),
        description=(
            "Credential values reach command output only through "
            "utils/credential_rendering.py; no module regrows its own redaction."
        ),
        check=_check_credential_value_rendering,
    ),
    Rule(
        id=_REF_RULE_ID,
        group=GROUP,
        guard_ids=(_REF_RULE_ID,),
        description=(
            "A dependency's resolved_ref reaches output only through display_ref; other "
            "readers are a closed list of lock, resolution and comparison functions."
        ),
        check=_check_resolved_ref_display,
    ),
)

COLLECTORS: tuple[object, ...] = ()

__all__ = ["COLLECTORS", "RULES"]
