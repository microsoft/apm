"""Frozen-mutation, MCP-ownership, uninstall-reachability, and audit-replay
install analyzers.

Ports four owner guards recorded in
``.apm/architecture/owners/install-deployment.json``:
``install-deployment-frozen-mutation-eligibility``,
``install-deployment-mcp-ownership-migration``,
``install-deployment-uninstall-reachability``, and
``install-deployment-audit-replay``.
"""

from __future__ import annotations

import ast
import re

from scripts.architecture_linter.checks.contracts_dependency_policy import _unique_definitions
from scripts.architecture_linter.checks.install_deployment_shared import (
    _INSTALL_ADAPTER,
    _SRC_PREFIX,
    _awk_body,
    _body_has,
    _duplicate_definition_lines,
    _facts_for,
    _lines,
    _name_calls_in,
    _present,
    _present_re,
    _python_paths,
    _summary,
)
from scripts.architecture_linter.checks.install_lifecycle_serialization import (
    SERIALIZED_LIFECYCLE_ROUTES,
)
from scripts.architecture_linter.checks.python_semantics import dotted_name
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import EXEMPT_MARKER, violation
from scripts.architecture_linter.models import Violation

_GUARD_MCP_OWNERSHIP = "install-deployment-mcp-ownership-migration"


_GUARD_FROZEN = "install-deployment-frozen-mutation-eligibility"
_GUARD_FROZEN_FLAG_READER = "install-deployment-frozen-flag-reader"


_GUARD_UNINSTALL_REACHABILITY = "install-deployment-uninstall-reachability"


_GUARD_AUDIT_REPLAY = "install-deployment-audit-replay"
# The replay selects through the owner with the locked dependency's ref only,
# never the install ctx (its CLI --skill overlay, #3760); the package root that
# translates selectors is the one extra argument allowed (#5990).
_AUDIT_REPLAY_SELECTION = re.compile(
    r"effective_dependency_selection\(\s*package_info\.dependency_ref\s*"
    r"(?:,\s*package_root\s*=\s*install_path\s*)?\)"
)
_INSTALL_SERVICES = "src/apm_cli/install/services.py"
_PROJECT_PACKAGE_OWNER = "src/apm_cli/install/project_package.py"
_GUARD_LIFECYCLE_SERIALIZATION = "install-deployment-lifecycle-serialization"
GUARD_LIFECYCLE_LOCK_HOLDER_MARKER = "install-deployment-lifecycle-lock-holder-marker"


def _first_line(facts: object, needle: str) -> int | None:
    """Return the 1-based line number of the first literal match, else None."""
    for number, line in enumerate(_lines(facts), start=1):
        if needle in line:
            return number
    return None


def _last_line_re(facts: object, pattern: re.Pattern[str]) -> int | None:
    """Return the 1-based line number of the last regex match, else None."""
    found: int | None = None
    for number, line in enumerate(_lines(facts), start=1):
        if pattern.search(line) is not None:
            found = number
    return found


_FROZEN_OWNER = "src/apm_cli/install/service.py"
# req-lk-017: frozen install and audit share one deployed-file presence
# verifier (#4043) and one content-integrity hash verifier.
_DEPLOYED_HASH_VERIFIER = "src/apm_cli/policy/ci_checks.py"
_DRIFT_DIFF = "src/apm_cli/install/drift.py"
_DEPLOYED_HASH_FRAGMENTS = (
    (_FROZEN_OWNER, "resolve_audit_scope(lockfile_path.parent, committed)"),
    (_DEPLOYED_HASH_VERIFIER, "def find_missing_deployed_files("),
    (
        _DEPLOYED_HASH_VERIFIER,
        "find_missing_deployed_files(\n"
        "        project_root, lock, targets, include_recorded_skill_files=True\n"
        "    )",
    ),
    (_DEPLOYED_HASH_VERIFIER, "skill_pairs = missing_skill_files(project_root, lock, targets)"),
    (_FROZEN_OWNER, "= verify_deployed_file_hashes(deploy_root, committed, targets)"),
    (_DEPLOYED_HASH_VERIFIER, "def verify_deployed_file_hashes("),
    (
        _DEPLOYED_HASH_VERIFIER,
        "hash_mismatches, unresolved_hash_paths = verify_deployed_file_hashes(",
    ),
    (_DEPLOYED_HASH_VERIFIER, "= resolve_audit_scope(project_root, lock)"),
    # Plain audit's drift row reads local-bundle hashes through the same
    # verifier, so it never disagrees with --ci (#3989).
    (_DRIFT_DIFF, "= verify_deployed_file_hashes(project_root, lockfile, targets)"),
)

# I7-X1 (#4043): a failed frozen install may only have retired executables
# the gate now withholds. The refusal names them through the exec gate owner,
# and the GATE oracle's exception stays closed: the lockfile never changes,
# no allowed surface goes, and no file changes beyond the retired ones.
_FROZEN_RETIREMENT = "src/apm_cli/install/frozen_retirement.py"
_GATE_ORACLE = "tests/lifecycle/oracles.py"
_RETIREMENT_FRAGMENTS = (
    (_FROZEN_OWNER, "enforce_frozen_presence(request, committed, withheld,"),
    (_FROZEN_RETIREMENT, "= find_missing_deployed_files(deploy_root, committed, targets)"),
    (_FROZEN_RETIREMENT, "raise frozen_missing_files_error("),
    (_FROZEN_RETIREMENT, "return withheld_executables("),
    (_GATE_ORACLE, "if after.state.lockfile_bytes != before.state.lockfile_bytes:"),
    (_GATE_ORACLE, "if after.deployed - before.deployed or retired & model.allowed_surfaces():"),
    (_GATE_ORACLE, "and not _within_retirement(path, retirement)"),
    (_GATE_ORACLE, "and not (retirement and _RETIREMENT_BOOKKEEPING in path)"),
    (_GATE_ORACLE, "retirement = _i7_x1_retirement(before, after, model)"),
    (
        _GATE_ORACLE,
        'return path in retirement or any(retired.startswith(path + "/") for retired in retirement)',
    ),
    (_GATE_ORACLE, '_RETIREMENT_BOOKKEEPING = "deployment-receipts/"'),
)


# #4053: frozen and audit ask the exec_status staleness owner (the one
# apm update uses) and never re-derive the gate's decision themselves.
_EXEC_STATUS_OWNER = "src/apm_cli/install/exec_gate.py"
_AUDIT_COMMAND = "src/apm_cli/commands/audit.py"
_EXEC_STATUS_FRAGMENTS = (
    (_EXEC_STATUS_OWNER, "def stale_exec_decisions("),
    (_EXEC_STATUS_OWNER, "stale, indeterminate = stale_exec_decisions("),
    (_FROZEN_RETIREMENT, "stale, _indeterminate = stale_exec_decisions("),
    (_DEPLOYED_HASH_VERIFIER, "stale, indeterminate = stale_exec_decisions("),
    # Audit's provider reports an unresolvable org policy as indeterminate.
    (_AUDIT_COMMAND, "else lambda: exec_policy_from_discovery(fetch_policy)"),
)
_EXEC_STATUS_REDERIVATION = (
    "recorded_exec_status_is_stale(",
    "current_exec_decision(",
    "exec_trust_context_for_project(",
)


def check_frozen(provider: FactsProvider) -> tuple[Violation, ...]:
    """Frozen install decisions must route through InstallService before mutation."""
    rule_id = _GUARD_FROZEN
    owner, owner_fail = _facts_for(provider, _FROZEN_OWNER, rule_id)
    adapter, adapter_fail = _facts_for(provider, _INSTALL_ADAPTER, rule_id)
    services, services_fail = _facts_for(
        provider, "src/apm_cli/install/service_integration.py", rule_id
    )
    integration, integration_fail = _facts_for(
        provider, "src/apm_cli/install/phases/integrate.py", rule_id
    )
    outcome, outcome_fail = _facts_for(provider, "src/apm_cli/install/outcome.py", rule_id)
    mcp, mcp_fail = _facts_for(provider, "src/apm_cli/install/mcp/integration.py", rule_id)
    audit, audit_fail = _facts_for(provider, _DEPLOYED_HASH_VERIFIER, rule_id)
    retirement, retirement_fail = _facts_for(provider, _FROZEN_RETIREMENT, rule_id)
    oracle, oracle_fail = _facts_for(provider, _GATE_ORACLE, rule_id)
    drift, drift_fail = _facts_for(provider, _DRIFT_DIFF, rule_id)
    exec_status, exec_status_fail = _facts_for(provider, _EXEC_STATUS_OWNER, rule_id)
    audit_command, audit_command_fail = _facts_for(provider, _AUDIT_COMMAND, rule_id)
    failures = (
        drift_fail
        + owner_fail
        + adapter_fail
        + services_fail
        + integration_fail
        + outcome_fail
        + mcp_fail
        + audit_fail
        + retirement_fail
        + oracle_fail
        + exec_status_fail
        + audit_command_fail
    )
    if failures:
        return tuple(failures)
    mcp_prepare_body = _awk_body(
        mcp, re.compile(r"^def prepare_mcp_integration\("), re.compile(r"^def ")
    )

    preflight = _first_line(adapter, "InstallService.enforce_frozen(")
    migration = _first_line(adapter, "migrate_lockfile_if_needed(ctx.apm_dir)")
    add_guard = _first_line(adapter, "InstallService.reject_frozen_mutation(")
    root_guard = _first_line(adapter, "InstallService.reject_missing_frozen_root(")
    root_redirect = _first_line(adapter, "_root_redirect = install_root_redirect(")
    dedicated_mcp = _last_line_re(adapter, re.compile(r"^[ \t]*_handle_mcp_install\("))
    local_bundle = _first_line(adapter, "if len(packages) == 1 and not mcp_name")
    acquisition = _first_line(integration, "prepare_integration_materialization(source)")
    hydrated_check = _first_line(integration, "InstallService.enforce_hydrated_mcp(")
    deployment = _first_line(integration, "run_integration_template(")

    duplicates = _duplicate_definition_lines(
        provider,
        rule_id=rule_id,
        prefix=_SRC_PREFIX,
        pattern=re.compile(r"raise FrozenInstallError"),
        owner=_FROZEN_OWNER,
        message="Frozen install decisions must route through InstallService before mutation",
        respect_exempt=True,
    )
    owner_methods = (
        _present_re(owner, re.compile(r"^    def enforce_frozen\("))
        and _present_re(owner, re.compile(r"^    def reject_frozen_mutation\("))
        and _present_re(owner, re.compile(r"^    def reject_missing_frozen_root\("))
        and _present_re(owner, re.compile(r"^    def frozen_writes\("))
        and _present_re(owner, re.compile(r"^    def enforce_frozen_services\("))
        and _present(owner, "current_mcp.diff(lockfile.mcp_configs)")
        and _present_re(owner, re.compile(r"^    def enforce_hydrated_mcp\("))
        and _present(owner, "current.pending_servers(lockfile)")
        and _present(owner, "current.diff(lockfile.mcp_configs)")
        and _present(owner, "allow_pending=False,")
        and _present(owner, "active_package_keys=active_package_keys,")
        and _first_line(owner, "project_dir = get_lockfile_dir(request.scope)") is not None
    )
    enforce_body = _awk_body(
        owner, re.compile(r"^    def enforce_frozen\("), re.compile(r"^    def ")
    )
    replacement_preflight = all(
        _body_has(enforce_body, needle)
        for needle in (
            "lockfile_satisfies_replacements(",
            "if not replacements_satisfied:",
            "project_manifest_dependencies(request.apm_package,",
            "InstallService._verify_frozen_local_content(request, lockfile, manifest_deps, modules_dir)",
        )
    )

    def _before(first: int | None, second: int | None) -> bool:
        return first is not None and second is not None and first < second

    failed = (
        not owner_methods
        or not replacement_preflight
        or preflight is None
        or migration is None
        or not _before(preflight, migration)
        or add_guard is None
        or root_guard is None
        or root_redirect is None
        or not _before(root_guard, root_redirect)
        or dedicated_mcp is None
        or local_bundle is None
        or not _before(add_guard, dedicated_mcp)
        or not _before(add_guard, local_bundle)
        or not _before(
            _first_line(adapter, "ctx.with_resource(InstallService.frozen_writes(frozen))"),
            root_redirect,
        )
        or not _before(
            _first_line(services, "prepared_mcp = prepare_mcp_integration("),
            _first_line(services, "InstallService.enforce_frozen_services("),
        )
        or not _before(
            _first_line(services, "prepared_lsp = prepare_lsp_integration("),
            _first_line(services, "InstallService.enforce_frozen_services("),
        )
        or not _before(
            _first_line(services, "InstallService.enforce_frozen_services("),
            _first_line(services, "mcp_count, mcp_apm_config = run_mcp_integration("),
        )
        or not _before(
            _first_line(services, "InstallService.enforce_frozen_services("),
            _first_line(services, "lsp_count = run_lsp_integration("),
        )
        or not _present(services, "prepared=prepared_mcp,")
        or not _present(services, "prepared=prepared_lsp,")
        or not _present(services, "current_mcp=prepared_mcp.current_view,")
        or not _present(
            outcome, 'complete_dep_keys = getattr(ctx, "update_plan_complete_dep_keys", None)'
        )
        or not _present(
            outcome, "frozenset(complete_dep_keys) if complete_dep_keys is not None else None"
        )
        or not _present(
            adapter, "install_result.active_package_keys if install_result is not None else None"
        )
        or not _present(services, "active_package_keys=active_package_keys,")
        or not _present(services, "allow_pending=False,")
        or not _body_has(mcp_prepare_body, "active_package_keys=active_package_keys,")
        or not _body_has(mcp_prepare_body, "allow_pending=allow_pending,")
        or not _present(adapter, "allow_pending_mcp=ctx.install_mode != InstallMode.MCP,")
        or not _present(
            integration,
            "if InstallService.frozen_disposition(ctx).replay and ctx.existing_lockfile is not None:",
        )
        or not _present(
            integration, "active_package_keys=frozenset(ctx.update_plan_complete_dep_keys),"
        )
        or not _before(acquisition, hydrated_check)
        or not _before(hydrated_check, deployment)
        or not all(
            needle in "\n".join(_lines({_FROZEN_OWNER: owner, _DRIFT_DIFF: drift}.get(path, audit)))
            for path, needle in _DEPLOYED_HASH_FRAGMENTS
        )
        or not all(
            _present(
                {_FROZEN_OWNER: owner, _FROZEN_RETIREMENT: retirement}.get(path, oracle), needle
            )
            for path, needle in _RETIREMENT_FRAGMENTS
        )
        or not all(
            _present(
                {
                    _FROZEN_RETIREMENT: retirement,
                    _EXEC_STATUS_OWNER: exec_status,
                    _AUDIT_COMMAND: audit_command,
                }.get(path, audit),
                needle,
            )
            for path, needle in _EXEC_STATUS_FRAGMENTS
        )
        or any(
            _present(facts, token)
            for facts in (owner, retirement, audit)
            for token in _EXEC_STATUS_REDERIVATION
        )
        or bool(duplicates)
    )
    if not failed:
        return ()
    findings = [
        _summary(
            rule_id,
            _FROZEN_OWNER,
            "Frozen install decisions must route through InstallService before mutation",
        )
    ]
    findings.extend(duplicates)
    return tuple(findings)


# ``sys.frozen`` is PyInstaller's bundled-executable marker, not the install flag.
_FOREIGN_FROZEN_RECEIVERS = frozenset({"sys"})
_FROZEN_FLAG = "frozen"
# Phase seams that take the disposition: keyword-only and required, never a
# default that fails open when a caller omits it.
_FROZEN_DISPOSITION_CONSUMERS = (
    ("src/apm_cli/install/phases/cleanup.py", "_run_cleanup"),
    ("src/apm_cli/install/service_integration.py", "run_service_integrations"),
)


# The only non-owner functions that take a bare ``frozen`` boolean: the Click
# option origin and the parameters the owner's disposition is passed into.
_FROZEN_PARAMETER_SITES = frozenset(
    {
        ("src/apm_cli/commands/install.py", "install"),
        ("src/apm_cli/deps/apm_resolver.py", "__init__"),
        ("src/apm_cli/deps/immutable_requirements.py", "__init__"),
        ("src/apm_cli/install/dry_run_plan.py", "with_resolved_dependencies"),
        ("src/apm_cli/install/fast_entry.py", "_run"),
        ("src/apm_cli/install/fast_entry.py", "run"),
        ("src/apm_cli/install/mcp/integration.py", "run_mcp_integration"),
        ("src/apm_cli/install/pipeline.py", "run_install_pipeline"),
    }
)


def _frozen_parameter(node: ast.AST, path: str) -> str | None:
    """Describe a new bare ``frozen`` parameter outside the known sites, else None."""
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
        return None
    arguments = node.args
    names = [
        arg.arg
        for arg in (
            *arguments.posonlyargs,
            *arguments.args,
            *arguments.kwonlyargs,
            arguments.vararg,
            arguments.kwarg,
        )
        if arg is not None
    ]
    name = getattr(node, "name", "<lambda>")
    if _FROZEN_FLAG in names and (path, name) not in _FROZEN_PARAMETER_SITES:
        return f"new frozen parameter on {name}"
    return None


def _is_frozen_flag(node: ast.AST | None) -> bool:
    return isinstance(node, ast.Constant) and node.value == _FROZEN_FLAG


def _is_frozen_target(node: ast.AST) -> bool:
    """Return whether *node* names the install flag as an attribute or key."""
    if isinstance(node, ast.Attribute):
        return node.attr == _FROZEN_FLAG and (
            dotted_name(node.value) not in _FOREIGN_FROZEN_RECEIVERS
        )
    return isinstance(node, ast.Subscript) and _is_frozen_flag(node.slice)


def _frozen_flag_read(node: ast.AST) -> str | None:
    """Describe one read of an install ``frozen`` flag, else None.

    Plain writes and deletes (``options["frozen"] = False``) are not reads;
    an augmented assignment reads the previous value first.
    """
    if isinstance(node, ast.Call):
        return _frozen_call_read(node)
    if isinstance(node, ast.AugAssign) and _is_frozen_target(node.target):
        return "augmented frozen read"
    if (
        isinstance(node, (ast.Attribute, ast.Subscript))
        and isinstance(node.ctx, ast.Load)
        and _is_frozen_target(node)
    ):
        return "raw .frozen read" if isinstance(node, ast.Attribute) else "raw ['frozen'] read"
    if isinstance(node, ast.MatchClass) and _FROZEN_FLAG in node.kwd_attrs:
        return "frozen= class pattern read"
    if isinstance(node, ast.MatchMapping) and any(_is_frozen_flag(key) for key in node.keys):
        return "{'frozen': ...} mapping pattern read"
    return None


def _frozen_call_read(node: ast.Call) -> str | None:
    """Describe a call that reads the install ``frozen`` flag by name, else None."""
    name = dotted_name(node.func).rsplit(".", 1)[-1]
    if (
        name in {"getattr", "hasattr"}
        and len(node.args) >= 2
        and _is_frozen_flag(node.args[1])
        and dotted_name(node.args[0]) not in _FOREIGN_FROZEN_RECEIVERS
    ):
        return f"{name}(..., 'frozen') read"
    if name == "attrgetter" and any(_is_frozen_flag(arg) for arg in node.args):
        return "attrgetter('frozen') read"
    # Only the first argument of get/pop is the key; later ones are defaults.
    if name in {"get", "pop"} and node.args and _is_frozen_flag(node.args[0]):
        return f"{name}('frozen') read"
    return None


def _requires_disposition(index: object, function: str) -> bool:
    """Return whether *function* takes ``frozen_disposition`` keyword-only, no default."""
    for node in getattr(index, "nodes", ()):
        if isinstance(node, ast.FunctionDef) and node.name == function:
            arguments = node.args
            return any(
                arg.arg == "frozen_disposition" and default is None
                for arg, default in zip(arguments.kwonlyargs, arguments.kw_defaults, strict=True)
            )
    return False


# req-lk-018 (a truthy CI freezes the lockfile): one predicate owner, and both of its
# writers ask it, so the rule cannot drift between install and the init pin (#6550).
_CI_FREEZE_OWNER = "src/apm_cli/install/ci_frozen.py"
_CI_FREEZE_EDGES = (
    ("src/apm_cli/install/service.py", "resolve_frozen"),
    ("src/apm_cli/deps/lockfile_pins.py", "pin_local_skills"),
)


def _ci_freeze_delegation(provider: FactsProvider, rule_id: str) -> list[Violation]:
    owner, failures = _facts_for(provider, _CI_FREEZE_OWNER, rule_id)
    findings: list[Violation] = list(failures)
    if not failures and not (
        _present_re(owner, re.compile(r"^def ci_selects_frozen\("))
        and _present_re(owner, re.compile(r"^def ci_freezes_lockfile\("))
    ):
        findings.append(
            _summary(rule_id, _CI_FREEZE_OWNER, "ci_frozen.py must own the CI-freeze predicates")
        )
    for path, function in _CI_FREEZE_EDGES:
        facts, edge_failures = _facts_for(provider, path, rule_id)
        findings.extend(edge_failures)
        if edge_failures:
            continue
        body = _awk_body(facts, re.compile(rf"^def {function}\("), re.compile(r"^def "))
        if not _body_has(body, "ci_freezes_lockfile("):
            findings.append(
                _summary(
                    rule_id,
                    path,
                    f"{function} must delegate the CI freeze to ci_frozen.ci_freezes_lockfile",
                )
            )
    return findings


def check_frozen_flag_reader(provider: FactsProvider) -> tuple[Violation, ...]:
    """Only InstallService reads the install ``frozen`` flag (closed world, #4012).

    Every other module consumes ``InstallService.frozen_disposition``. There is
    no exemption marker: a new reader must route through the owner.
    """
    rule_id = _GUARD_FROZEN_FLAG_READER
    owner, failures = _facts_for(provider, _FROZEN_OWNER, rule_id)
    if failures:
        return tuple(failures)
    findings: list[Violation] = []
    if not _present_re(owner, re.compile(r"^    def frozen_disposition\(")):
        findings.append(
            _summary(rule_id, _FROZEN_OWNER, "InstallService must own frozen_disposition")
        )
    findings.extend(_ci_freeze_delegation(provider, rule_id))
    for path, function in _FROZEN_DISPOSITION_CONSUMERS:
        _, consumer_failures = _facts_for(provider, path, rule_id)
        findings.extend(consumer_failures)
        if not consumer_failures and not _requires_disposition(provider.tree_index(path), function):
            findings.append(
                _summary(
                    rule_id,
                    path,
                    f"{function} must require frozen_disposition as a keyword-only argument",
                )
            )
    for path in _python_paths(provider, _SRC_PREFIX):
        if path == _FROZEN_OWNER:
            continue
        index = provider.tree_index(path)
        if index is None:
            continue
        for node in index.nodes:
            reason = _frozen_flag_read(node) or _frozen_parameter(node, path)
            if reason is not None:
                findings.append(
                    violation(
                        rule_id,
                        path,
                        f"{reason}: only InstallService.frozen_disposition reads the "
                        "install frozen flag",
                        line=getattr(node, "lineno", 1),
                    )
                )
    return tuple(findings)


_MCP_OWNERSHIP_OWNER = "src/apm_cli/install/mcp/ownership.py"
_MCP_FINGERPRINT_OWNER = "src/apm_cli/install/mcp/fingerprint.py"
_MCP_RETIREMENT_OWNER = "src/apm_cli/install/mcp/retirement.py"


_MCP_INTEGRATOR = "src/apm_cli/integration/mcp_integrator_install.py"
_MCP_OWNERSHIP_CONSUMERS = (
    "src/apm_cli/install/mcp/integration.py",
    "src/apm_cli/install/mcp/entry_integration.py",
    "src/apm_cli/commands/uninstall/engine.py",
)


def check_mcp_ownership_migration(provider: FactsProvider) -> tuple[Violation, ...]:
    """MCP ownership comparison, removal, migration and adoption share one owner."""
    rule_id = _GUARD_MCP_OWNERSHIP
    owner, owner_fail = _facts_for(provider, _MCP_OWNERSHIP_OWNER, rule_id)
    consumer, consumer_fail = _facts_for(provider, _MCP_INTEGRATOR, rule_id)
    if owner_fail or consumer_fail:
        return tuple(list(owner_fail) + list(consumer_fail))

    duplicates = _duplicate_definition_lines(
        provider,
        rule_id=rule_id,
        prefix=_SRC_PREFIX,
        pattern=re.compile(r"^[ \t]*def migrate_legacy_project_target_servers\("),
        owner=_MCP_OWNERSHIP_OWNER,
        message="Legacy MCP target ownership migration must stay owned by install/mcp/ownership.py",
        respect_exempt=False,
    )
    duplicates += _duplicate_definition_lines(
        provider,
        rule_id=rule_id,
        prefix=_SRC_PREFIX,
        pattern=re.compile(r"^[ \t]*def resolve_mcp_target_servers\("),
        owner=_MCP_OWNERSHIP_OWNER,
        message="Legacy MCP target ownership adoption must stay owned by install/mcp/ownership.py",
        respect_exempt=False,
    )
    # Refused MCP retirements persist what reached disk through one owner (#4792).
    duplicates += _duplicate_definition_lines(
        provider,
        rule_id=rule_id,
        prefix=_SRC_PREFIX,
        pattern=re.compile(r"^[ \t]*def (?:retire_mcp_claims|record_refused_retirement)\("),
        owner=_MCP_RETIREMENT_OWNER,
        message="MCP claim retirement must stay owned by install/mcp/retirement.py",
        respect_exempt=False,
    )
    findings = list(duplicates)
    findings.extend(
        _duplicate_definition_lines(
            provider,
            rule_id=rule_id,
            prefix=_SRC_PREFIX,
            pattern=re.compile(
                r"^[ \t]*(?:def (?:compare_native_mcp_connection|"
                r"require_removable_mcp_connections|"
                r"project_mcp_cleanup_reachable|"
                r"retain_deferred_mcp_claims)\(|class NativeMcpConnectionState\b)"
            ),
            owner=_MCP_OWNERSHIP_OWNER,
            message="Native MCP connection ownership must stay owned by install/mcp/ownership.py",
            respect_exempt=False,
        )
    )
    # One owner fingerprints a written MCP entry (#5911).
    findings.extend(
        _duplicate_definition_lines(
            provider,
            rule_id=rule_id,
            prefix=_SRC_PREFIX,
            pattern=re.compile(
                r"^def (?:mcp_native_hash|managed_fingerprint_of|proves_managed_fingerprint)\("
            ),
            owner=_MCP_FINGERPRINT_OWNER,
            message="MCP entry fingerprints must stay owned by install/mcp/fingerprint.py",
            respect_exempt=False,
        )
    )
    fingerprint, fingerprint_fail = _facts_for(provider, _MCP_FINGERPRINT_OWNER, rule_id)
    findings.extend(fingerprint_fail)
    for name in ("mcp_native_hash", "managed_fingerprint_of", "proves_managed_fingerprint"):
        if not fingerprint_fail and not _present_re(fingerprint, re.compile(rf"^def {name}\(")):
            findings.append(
                _summary(rule_id, _MCP_FINGERPRINT_OWNER, f"Missing canonical MCP owner: {name}")
            )
    for name in (
        "compare_native_mcp_connection",
        "require_removable_mcp_connections",
        "retain_deferred_mcp_claims",
        "project_mcp_cleanup_reachable",
    ):
        if not _present_re(owner, re.compile(rf"^def {name}\(")):
            findings.append(
                _summary(rule_id, _MCP_OWNERSHIP_OWNER, f"Missing canonical MCP owner: {name}")
            )
    projection_calls = 0
    for path in _python_paths(provider, _SRC_PREFIX):
        facts = provider.file_facts(path)
        for call in getattr(facts, "calls", ()):
            if call.qualname.rsplit(".", 1)[-1] != "project_managed_server_config":
                continue
            if path == _MCP_OWNERSHIP_OWNER and call.scope == "compare_native_mcp_connection":
                projection_calls += 1
            else:
                findings.append(
                    violation(
                        rule_id,
                        path,
                        "Managed MCP projection may only be called by the canonical comparator",
                        line=call.line,
                    )
                )
    if projection_calls != 1:
        findings.append(
            _summary(
                rule_id,
                _MCP_OWNERSHIP_OWNER,
                "The canonical MCP comparator must route once through managed projection",
            )
        )
    for path, function, required_call in (
        (_MCP_INTEGRATOR, "_install_self_defined_deps", "compare_native_mcp_connection"),
        (_MCP_INTEGRATOR, "_install_registry_group", "compare_native_mcp_connection"),
        (_MCP_INTEGRATOR, "run_mcp_install", "compare_native_mcp_connection"),
        # The install preflight projects collisions through the same comparator
        # and diagnostic before any write (#4268).
        (
            "src/apm_cli/install/mcp/collision_preflight.py",
            "project_native_mcp_conflicts",
            "compare_native_mcp_connection",
        ),
        (
            "src/apm_cli/install/mcp/collision_preflight.py",
            "project_native_mcp_conflicts",
            "_report_native_conflict",
        ),
        (
            "src/apm_cli/install/mcp/collision_preflight.py",
            "refuse_projected_mcp_collisions",
            "project_native_mcp_conflicts",
        ),
        (
            "src/apm_cli/install/commit_gate.py",
            "_refuse_native_mcp_collisions",
            "refuse_projected_mcp_collisions",
        ),
        # A direct ``install --mcp`` entry refuses before apm.yml is written (#4759).
        (
            "src/apm_cli/install/mcp/command.py",
            "run_mcp_install",
            "_refuse_native_mcp_collision",
        ),
        (
            "src/apm_cli/install/mcp/command.py",
            "_refuse_native_mcp_collision",
            "refuse_projected_mcp_collisions",
        ),
        (
            "src/apm_cli/install/mcp/integration.py",
            "run_mcp_integration",
            "refuse_projected_mcp_collisions",
        ),
        (
            "src/apm_cli/install/commit_gate.py",
            "check_before_deploy",
            "_refuse_native_mcp_collisions",
        ),
        (
            _MCP_OWNERSHIP_OWNER,
            "require_removable_mcp_connections",
            "mcp_removal_conflicts",
        ),
        (
            "src/apm_cli/install/mcp/removal_proof.py",
            "mcp_removal_conflicts",
            "compare_native_mcp_connection",
        ),
        (
            "src/apm_cli/integration/mcp_integrator.py",
            "remove_stale",
            "require_removable_mcp_connections",
        ),
        (
            "src/apm_cli/integration/mcp_integrator.py",
            "verify",
            "require_removable_mcp_connections",
        ),
        (
            "src/apm_cli/integration/mcp_integrator.py",
            "remove_stale",
            "project_mcp_cleanup_reachable",
        ),
        (_MCP_OWNERSHIP_OWNER, "compare_native_mcp_connection", "proves_managed_fingerprint"),
        # A refused retirement records the run's writes before it propagates (#4792).
        ("src/apm_cli/install/mcp/integration.py", "run_mcp_integration", "retire_mcp_claims"),
        (
            "src/apm_cli/install/mcp/integration.py",
            "run_mcp_integration",
            "record_refused_retirement",
        ),
        (_MCP_RETIREMENT_OWNER, "retire_mcp_claims", "on_refusal"),
        (_MCP_RETIREMENT_OWNER, "record_refused_retirement", "MCPIntegrator.update_lockfile"),
        (
            "src/apm_cli/install/mcp/integration.py",
            "run_mcp_integration",
            "retain_deferred_mcp_claims",
        ),
        (
            "src/apm_cli/install/mcp/integration.py",
            "run_owned_mcp_integration",
            "retain_deferred_mcp_claims",
        ),
        # A bundle reinstall reconciles its owner's servers even when it ships
        # none, so revoke, deny and repack retire them (#3956).
        (
            "src/apm_cli/install/local_bundle_handler.py",
            "_wire_legacy_bundle_mcp_servers",
            "run_owned_mcp_integration",
        ),
        (
            "src/apm_cli/adapters/client/claude.py",
            "configure_mcp_server",
            "self.managed_fingerprint",
        ),
        (
            "src/apm_cli/adapters/client/codex.py",
            "configure_mcp_server",
            "self.managed_fingerprint",
        ),
        (
            "src/apm_cli/install/phases/lockfile.py",
            "_preserve_existing_mcp_state",
            "DeploymentLedgerCodec.mcp_native_hashes",
        ),
        # A config file APM emptied is deleted only by the provenance owner (#4867).
        (
            "src/apm_cli/integration/mcp_integrator.py",
            "_write_cleaned_json_config",
            "delete_emptied_config",
        ),
        (
            "src/apm_cli/integration/hook_ownership.py",
            "remove_emptied_hook_file",
            "delete_emptied_config",
        ),
        (
            "src/apm_cli/integration/hook_source_cleanup.py",
            "clean_source_entries",
            "remove_emptied_hook_file",
        ),
        (
            "src/apm_cli/integration/hook_integrator.py",
            "_clean_apm_entries_from_json",
            "remove_emptied_hook_file",
        ),
        (
            "src/apm_cli/install/mcp/retired_destinations.py",
            "heal_retired_project_mcp_destinations",
            "delete_emptied_config",
        ),
        # Crash recovery restores a shared config only on the owner's baseline (#5009).
        (
            "src/apm_cli/install/deploy_snapshot.py",
            "_shared_config_vouched",
            "vouches_for_current_bytes",
        ),
    ):
        facts, failures = _facts_for(provider, path, rule_id)
        findings.extend(failures)
        if (
            not failures
            and required_call not in _name_calls_in(facts, function)
            and not any(
                call.scope == function and call.qualname == required_call
                for call in getattr(facts, "calls", ())
            )
        ):
            findings.append(
                _summary(
                    rule_id,
                    path,
                    f"{function} must route native MCP ownership through {required_call}",
                )
            )
    bundle = provider.file_facts("src/apm_cli/install/local_bundle_handler.py")
    if not any(
        "bool(bundle_mcp_deps) or bundle_info.format == BundleFormat.CLAUDE_PLUGIN.value" in line
        for line in _lines(bundle)
    ):
        findings.append(
            _summary(
                rule_id,
                "src/apm_cli/install/local_bundle_handler.py",
                "A Claude bundle must reconcile its owned MCP servers even when its "
                "filtered list is empty (#3956)",
            )
        )
    cleanup = provider.file_facts("src/apm_cli/integration/mcp_integrator.py")
    opt_in_gate = re.compile(r'/ "\.(?:claude|opencode)"\)\.is_dir\(\)')
    for number, line in enumerate(_lines(cleanup), start=1):
        if opt_in_gate.search(line):
            findings.append(
                violation(
                    rule_id,
                    "src/apm_cli/integration/mcp_integrator.py",
                    "Stale MCP cleanup must gate opt-in dirs through project_mcp_cleanup_reachable",
                    line=number,
                )
            )
    # Every stale-removal cleaner's keys come from the owner through its verify
    # callback (#4792); contracts-tooling-mcp-removal-ownership polices each call.
    if not _present_re(
        owner, re.compile(r"^def migrate_legacy_project_target_servers\(")
    ) or not _present(consumer, "migrate_legacy_project_target_servers("):
        findings.append(
            _summary(
                rule_id,
                _MCP_OWNERSHIP_OWNER,
                "Legacy MCP target ownership migration must stay owned by install/mcp/ownership.py",
            )
        )
    if not _present_re(owner, re.compile(r"^def resolve_mcp_target_servers\(")):
        findings.append(
            _summary(
                rule_id,
                _MCP_OWNERSHIP_OWNER,
                "Legacy MCP target ownership adoption must stay owned by install/mcp/ownership.py",
            )
        )
    for path in _MCP_OWNERSHIP_CONSUMERS:
        consumer, consumer_fail = _facts_for(provider, path, rule_id)
        if consumer_fail:
            findings.extend(consumer_fail)
            continue
        if not _present(consumer, "resolve_mcp_target_servers("):
            findings.append(
                _summary(
                    rule_id,
                    path,
                    "MCP ownership consumers must route legacy adoption through install/mcp/ownership.py",
                )
            )
        index = provider.tree_index(path)
        if index is None:
            continue
        for node in index.nodes:
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "remove_stale"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id in {"MCPIntegrator", "_OwnedMCPIntegrator"}
                and not any(
                    keyword.arg == "stored_configs"
                    and isinstance(keyword.value, (ast.Name, ast.Attribute))
                    for keyword in node.keywords
                )
            ):
                findings.append(
                    violation(
                        rule_id,
                        path,
                        "MCP cleanup must pass its recorded configuration baseline to the owner",
                        line=node.lineno,
                    )
                )
    return tuple(findings)


_ORPHAN_OWNER = "src/apm_cli/install/orphans.py"


def check_uninstall_reachability(provider: FactsProvider) -> tuple[Violation, ...]:
    """The orphan owner must reuse deps/reachability.py's forward-reachability walk."""
    rule_id = _GUARD_UNINSTALL_REACHABILITY
    findings: list[Violation] = []
    owner, owner_fail = _facts_for(provider, _ORPHAN_OWNER, rule_id)
    if owner_fail:
        return tuple(owner_fail)

    if not _present_re(owner, re.compile(r"\bcompute_forward_reachable_keys\(")):
        findings.append(
            _summary(
                rule_id,
                _ORPHAN_OWNER,
                "Uninstall orphan decisions must call deps/reachability.py's "
                "compute_forward_reachable_keys",
            )
        )
    for path in _python_paths(provider, "src/apm_cli/commands/uninstall/"):
        facts = provider.file_facts(path)
        if getattr(facts, "read_error", None) is not None:
            continue
        for needle, message in (
            (
                "get_apm_dependencies",
                "Only deps/reachability.py may walk an installed package's own manifest dependencies",
            ),
            (
                "resolve_local_dep_dir",
                "Uninstall must not re-derive a parallel local-anchor reachability walk",
            ),
        ):
            for number, line in enumerate(_lines(facts), start=1):
                if EXEMPT_MARKER in line:
                    continue
                column = line.find(needle)
                if column >= 0:
                    findings.append(
                        violation(rule_id, path, message, line=number, column=column + 1)
                    )
    # Prune's orphan decision asks the reachability owner which lock entries
    # are retained instead of re-deriving ``depth > 1`` (#3668).
    for path in ("src/apm_cli/commands/prune.py", _ORPHAN_OWNER):
        facts, failures = _facts_for(provider, path, rule_id)
        findings.extend(failures)
        if failures:
            continue
        # The owner runs the walk; prune hands it the walk's inputs.
        needle = (
            re.compile(r"\bretained_lock_keys\(")
            if path == _ORPHAN_OWNER
            else re.compile(r"\breachability=ReachabilityProbe\(")
        )
        if not _present_re(facts, needle):
            findings.append(
                _summary(rule_id, path, "Retained lock keys must come from deps/reachability.py")
            )
        for number, line in enumerate(_lines(facts), start=1):
            column = line.find("depth > 1")
            if column >= 0 and EXEMPT_MARKER not in line:
                findings.append(
                    violation(
                        rule_id,
                        path,
                        "Retained lock entries are decided by deps/reachability.py",
                        line=number,
                        column=column + 1,
                    )
                )
    return tuple(findings)


_AUDIT_REPLAY_OWNER = "src/apm_cli/install/audit_replay.py"
_AUDIT_ROOTS_OWNER = "src/apm_cli/install/audit_target_roots.py"
_LINK_RESOLVER_OWNER = "src/apm_cli/compilation/link_resolver.py"
# Every replay-to-live map goes through DeploymentFrame.to_live (#7481).
_LIVE_LINK_FRAME = "return _to_live(ctx.deployment_frame, target_location) or target_location"
_LOCKFILE_OWNER = "src/apm_cli/deps/lockfile.py"
_SELF_ENTRY_CONSTRUCTOR = re.compile(r"""repo_url\s*=\s*["']<self>["']""")


def _check_project_self_entry(
    provider: FactsProvider, rule_id: str, run_replay_body: tuple[str, ...]
) -> list[Violation]:
    """Lockfile load and audit replay share one project self-entry owner (#3369).

    ``LockFile.project_self_entry`` is the only constructor of the virtual
    ``<self>`` row; ``LockFile.from_yaml`` (via ``_from_validated_data``) and
    ``run_replay`` must delegate to it, and replay must decide root ``.apm/``
    integration with the same ``_project_has_root_primitives`` predicate
    install uses.
    """
    lockfile, lockfile_fail = _facts_for(provider, _LOCKFILE_OWNER, rule_id)
    if lockfile_fail:
        return list(lockfile_fail)
    findings = _duplicate_definition_lines(
        provider,
        rule_id=rule_id,
        prefix=_SRC_PREFIX,
        pattern=_SELF_ENTRY_CONSTRUCTOR,
        owner=_LOCKFILE_OWNER,
        message="The project self-entry must be built by LockFile.project_self_entry",
        respect_exempt=False,
    )
    factory_body = _awk_body(
        lockfile, re.compile(r"^    def project_self_entry\("), re.compile(r"^    (def |@)")
    )
    load_body = _awk_body(
        lockfile, re.compile(r"^    def _from_validated_data\("), re.compile(r"^    (def |@)")
    )
    constructors = sum(
        1 for line in _lines(lockfile) if _SELF_ENTRY_CONSTRUCTOR.search(line) is not None
    )
    if not (
        constructors == 1
        and any(_SELF_ENTRY_CONSTRUCTOR.search(line) for line in factory_body)
        and _body_has(load_body, "lock.project_self_entry()")
    ):
        findings.append(
            _summary(
                rule_id,
                _LOCKFILE_OWNER,
                "LockFile loading must build the self-entry through project_self_entry",
            )
        )
    if not (
        _body_has(run_replay_body, "lock.project_self_entry()")
        and _body_has(run_replay_body, "else _project_has_root_primitives(project_root)")
        and _body_has(run_replay_body, "_root_holds_only_hook_primitives(self_source_root)")
        and _body_has(run_replay_body, "if config.user_scope")
    ):
        findings.append(
            _summary(
                rule_id,
                "src/apm_cli/install/drift.py",
                "Audit replay must add the project self-entry through "
                "LockFile.project_self_entry when install integrates root .apm/",
            )
        )
    return findings


_RECORDS_OWNER = "src/apm_cli/install/drift_records.py"


def _record_serving_findings(provider: FactsProvider, rule_id: str, drift: object) -> list:
    """Only the record owner decides that a package is served (#4940).

    ``served_outputs`` and ``ReplayRecords`` live only in the owner, the replay
    asks it once per package, and the owner's serve path goes through
    ``served_outputs``.
    """
    findings = _unique_definitions(
        provider, rule_id, _RECORDS_OWNER, ("served_outputs", "ReplayRecords")
    )
    # Whether a link stays unrewritten has one owner, shared with the renderer.
    findings.extend(
        _unique_definitions(provider, rule_id, _LINK_RESOLVER_OWNER, ("is_external_url",))
    )
    records, records_fail = _facts_for(provider, _RECORDS_OWNER, rule_id)
    findings.extend(records_fail)
    if records_fail:
        return findings
    if not (
        _present(drift, "if served.serve(lock_dep, install_path, package_info, selection):")
        and "served_outputs" in _name_calls_in(records, "serve")
        and "is_external_url" in _name_calls_in(records, "_may_rewrite_links")
    ):
        findings.append(
            _summary(
                rule_id,
                _RECORDS_OWNER,
                "Drift replay must decide served packages only through served_outputs",
            )
        )
    return findings


def check_audit_replay(provider: FactsProvider) -> tuple[Violation, ...]:
    """CI audit scratch materialization and replay intent must route through owners."""
    rule_id = _GUARD_AUDIT_REPLAY
    findings: list[Violation] = []
    drift, drift_fail = _facts_for(provider, "src/apm_cli/install/drift.py", rule_id)
    owner, owner_fail = _facts_for(provider, _AUDIT_REPLAY_OWNER, rule_id)
    audit, audit_fail = _facts_for(provider, "src/apm_cli/commands/audit.py", rule_id)
    ci_checks, ci_fail = _facts_for(provider, "src/apm_cli/policy/ci_checks.py", rule_id)
    failures = list(drift_fail) + list(owner_fail) + list(audit_fail) + list(ci_fail)
    if failures:
        return tuple(failures)

    findings.extend(
        _unique_definitions(provider, rule_id, _AUDIT_ROOTS_OWNER, ("replay_deployment_frame",))
    )
    findings.extend(_record_serving_findings(provider, rule_id, drift))
    roots, roots_fail = _facts_for(provider, _AUDIT_ROOTS_OWNER, rule_id)
    resolver, resolver_fail = _facts_for(provider, _LINK_RESOLVER_OWNER, rule_id)
    findings.extend(roots_fail)
    findings.extend(resolver_fail)
    replay_calls = _name_calls_in(drift, "run_replay")
    frame_calls = _name_calls_in(roots, "replay_deployment_frame")
    if (
        "replay_deployment_frame" not in replay_calls
        or {"get_modules_dir", "get_deploy_root"} & replay_calls
        or not {"get_modules_dir", "get_deploy_root"} <= frame_calls
    ):
        findings.append(
            _summary(
                rule_id,
                _AUDIT_ROOTS_OWNER,
                "Audit deployment modules must use the canonical scope projection",
            )
        )
    # Replay renders links in live coordinates and verifies native images it
    # materialized, wherever APM_HOME sits relative to HOME (#3901).
    if not (
        _present(drift, "package_info.deployment_frame = deployment_frame")
        and _present(drift, "replay_path=install_path,")
        and _present(resolver, _LIVE_LINK_FRAME)
    ):
        findings.append(
            _summary(
                rule_id,
                "src/apm_cli/install/drift.py",
                "Audit replay must render dependency links in the live deployment frame "
                "and verify native plugins against the materialized replay image",
            )
        )

    run_replay_body = _awk_body(
        drift,
        re.compile(r"^def run_replay\("),
        re.compile(r"^def "),
        keep=re.compile(r"run_replay"),
    )
    if not (
        _body_has(run_replay_body, "integrate_package_primitives(")
        and _body_has(run_replay_body, "skill_subset=")
        and _AUDIT_REPLAY_SELECTION.search("\n".join(run_replay_body)) is not None
    ):
        findings.append(
            _summary(
                rule_id,
                "src/apm_cli/install/drift.py",
                "Audit replay must preserve locked skill subset intent",
            )
        )

    services, services_fail = _facts_for(provider, _INSTALL_SERVICES, rule_id)
    project_package, project_package_fail = _facts_for(provider, _PROJECT_PACKAGE_OWNER, rule_id)
    if services_fail or project_package_fail:
        return tuple(services_fail) + tuple(project_package_fail)
    local_content_body = _awk_body(
        services,
        re.compile(r"^def integrate_local_content\("),
        re.compile(r"^def "),
        keep=re.compile(r"integrate_local_content"),
    )
    if not (
        _present_re(project_package, re.compile(r"^def build_project_local_package_info\("))
        and _body_has(local_content_body, "build_project_local_package_info(")
        and _body_has(run_replay_body, "build_project_local_package_info(")
    ):
        findings.append(
            _summary(
                rule_id,
                _PROJECT_PACKAGE_OWNER,
                "Install and audit replay must build the project's own package through "
                "build_project_local_package_info",
            )
        )

    findings.extend(_check_project_self_entry(provider, rule_id, run_replay_body))

    audit_gate_calls = _name_calls_in(audit, "_audit_ci_gate")
    audit_gate_body = _awk_body(audit, re.compile(r"^def _audit_ci_gate\("), re.compile(r"^def "))
    materialization_body = _awk_body(
        owner,
        re.compile(r"^def resolve_ci_audit_materialization\("),
        re.compile(r"^(def |class |@)"),
    )
    lockfile, lockfile_fail = _facts_for(provider, _LOCKFILE_OWNER, rule_id)
    findings.extend(lockfile_fail)
    modules_content_body = _awk_body(
        lockfile,
        re.compile(r"^    def records_modules_content\("),
        re.compile(r"^    (def |@)"),
    )
    # #3781: one owner decides whether a workspace needs live package
    # materialization; the user workspace needs it only when the lockfile
    # records apm_modules content (packages or local bundle staging).
    if not (
        _body_has(
            materialization_body,
            "get_workspace_deploy_root(project_root) != project_root.resolve()",
        )
        and _body_has(materialization_body, "lockfile.records_modules_content()")
        and _body_has(modules_content_body, "self.get_package_dependencies()")
        and _body_has(modules_content_body, "self.local_staging_slugs()")
        and _body_has(materialization_body, "prepare_ci_audit_replay(")
        and "resolve_ci_audit_materialization" in audit_gate_calls
        and not {"get_workspace_deploy_root", "prepare_ci_audit_replay"} & audit_gate_calls
        and not _body_has(audit_gate_body, "apm_modules")
        and not _body_has(audit_gate_body, "APM_MODULES_DIR")
    ):
        findings.append(
            _summary(
                rule_id,
                _AUDIT_REPLAY_OWNER,
                "CI audit must ask resolve_ci_audit_materialization whether a workspace "
                "needs package materialization (resolved identity; user scope only when "
                "the lockfile records apm_modules content)",
            )
        )
    findings.extend(
        _duplicate_definition_lines(
            provider,
            rule_id=rule_id,
            prefix=_SRC_PREFIX,
            pattern=re.compile(r"installed package materialization is missing"),
            owner=_AUDIT_REPLAY_OWNER,
            message="Missing-materialization refusals belong to resolve_ci_audit_materialization",
            respect_exempt=False,
        )
    )
    config_body = _awk_body(
        ci_checks, re.compile(r"^def _check_config_consistency\("), re.compile(r"^def ")
    )
    subset_body = _awk_body(
        ci_checks, re.compile(r"^def _check_skill_subset_consistency\("), re.compile(r"^def ")
    )
    view_body = _awk_body(ci_checks, re.compile(r"^def audit_mcp_view\("), re.compile(r"^def "))
    if (
        not _present_re(owner, re.compile(r"^def prepare_ci_audit_replay\("))
        or "run_replay" in audit_gate_calls
        or not _body_has(config_body, "prepared_replay.modules_root")
        or not _body_has(subset_body, "prepared_replay.modules_root")
        or not _body_has(subset_body, "prepared_replay_error is not None")
        or not _body_has(config_body, "audit_mcp_view(")
        or not _body_has(view_body, "project_root / APM_MODULES_DIR")
        or not _body_has(subset_body, "project_root / APM_MODULES_DIR")
    ):
        findings.append(
            _summary(
                rule_id,
                _AUDIT_REPLAY_OWNER,
                "CI audit scratch materialization must route through install/audit_replay.py",
            )
        )
    return tuple(findings)


def check_lifecycle_serialization(provider: FactsProvider) -> tuple[Violation, ...]:
    """Every declared lifecycle mutator must route through install/locking.py."""
    rule_id = _GUARD_LIFECYCLE_SERIALIZATION
    required = SERIALIZED_LIFECYCLE_ROUTES
    findings: list[Violation] = []
    for path, functions in required.items():
        facts, failures = _facts_for(provider, path, rule_id)
        if failures:
            findings.extend(failures)
            continue
        definitions = {definition.name: definition for definition in facts.definitions}
        for name, decorator in functions.items():
            definition = definitions.get(name)
            if definition is None or not any(
                item == decorator or item.startswith(f"{decorator}(")
                for item in definition.decorators
            ):
                findings.append(
                    _summary(
                        rule_id,
                        path,
                        f"{name} must route through @{decorator}",
                    )
                )

    watcher_path = "src/apm_cli/commands/compile/watcher.py"
    watcher, failures = _facts_for(provider, watcher_path, rule_id)
    if failures:
        findings.extend(failures)
    else:
        for name in ("_recompile", "_watch_mode"):
            if "lifecycle_operation" not in _name_calls_in(watcher, name):
                findings.append(
                    _summary(
                        rule_id,
                        watcher_path,
                        f"{name} must route through lifecycle_operation",
                    )
                )
    return tuple(findings)


def check_lifecycle_lock_holder_marker(provider: FactsProvider) -> tuple[Violation, ...]:
    """A lifecycle script learns that its runner holds the lifecycle lock (#6460)."""
    rule_id = GUARD_LIFECYCLE_LOCK_HOLDER_MARKER
    scripts_path = "src/apm_cli/core/script_executors.py"
    scripts, failures = _facts_for(provider, scripts_path, rule_id)
    if failures:
        return tuple(failures)
    if "lifecycle_script_environment" in _name_calls_in(scripts, "_build_script_env"):
        return ()
    return (
        _summary(
            rule_id,
            scripts_path,
            "_build_script_env must mark the lifecycle lock holder through "
            "lifecycle_script_environment (#6460)",
        ),
    )
