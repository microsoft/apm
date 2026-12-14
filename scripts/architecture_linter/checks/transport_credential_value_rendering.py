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
from scripts.architecture_linter.groups.common import source_text, violation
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
    ("sub", "known = tuple(credential_env_values(os.environ))", 1, "eq"),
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
            "return mask_known_values(text, credential_env_values(os.environ))",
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


_REF_RULE_ID = "transport-platform-resolved-ref-display"

# Functions that read a dependency's resolved_ref for lock I/O, resolution or
# comparison. Any other read must be the direct argument of display_ref, so a
# credential-shaped lock-only ref never reaches output raw (#5950). Closed world:
# a new reader is reviewed and added here.
_RAW_REF_READERS: frozenset[tuple[str, str]] = frozenset(
    {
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
