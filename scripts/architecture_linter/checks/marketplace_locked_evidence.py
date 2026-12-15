"""Keep marketplace declaration association, ref and catalog-origin evidence in their owners."""

import ast

from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import checked_facts, violation
from scripts.architecture_linter.models import Rule, Violation

RULE_ID = "marketplace-integrations-locked-evidence"
SHARED_SOURCE_RULE_ID = "marketplace-integrations-shared-source"
# One Git source per root marketplace declaration (#6406): the refusal and the
# update guidance render through marketplace/shared_source.py.
_SHARED_SOURCE_ROUTES = (
    (
        "src/apm_cli/deps/apm_resolver.py",
        "_resolve_marketplace_or_record_error",
        "tree.claim_marketplace_source",
    ),
    ("src/apm_cli/deps/dependency_graph.py", "claim_marketplace_source", "shared_source_message"),
    (
        "src/apm_cli/marketplace/catalog_origin.py",
        "_declared_row_keeps_provenance",
        "shared_source_message",
    ),
)
ORIGIN_RULE_ID = "marketplace-integrations-catalog-origin"
ENVELOPE_RULE_ID = "marketplace-integrations-json-envelope"
PROJECTION_RULE_ID = "marketplace-integrations-json-projection"
_ENVELOPE_CONSUMERS = (
    "src/apm_cli/commands/marketplace/__init__.py",
    "src/apm_cli/commands/view.py",
)
_ROUTES = (
    ("src/apm_cli/policy/ci_checks.py", "_check_ref_consistency", "lock.get_dependency"),
    ("src/apm_cli/policy/ci_checks.py", "_check_ref_consistency", "marketplace_ref_mismatch"),
    ("src/apm_cli/policy/ci_checks.py", "_check_ref_consistency", "dep_ref.get_display_name"),
    ("src/apm_cli/install/orphans.py", "_intent_keys", "lockfile.get_dependency"),
    # Declaration labels associate through one rule (#6321).
    ("src/apm_cli/deps/lockfile.py", "marketplace_index", "index_marketplace_labels"),
    (
        "src/apm_cli/install/pipeline_entry.py",
        "verified_marketplace_sources",
        "index_marketplace_labels",
    ),
    ("src/apm_cli/install/plan.py", "lockfile_satisfies_manifest", "lockfile.get_dependency"),
    ("src/apm_cli/install/plan.py", "lockfile_satisfies_manifest", "dep.get_display_name"),
    ("src/apm_cli/drift.py", "detect_ref_change", "marketplace_ref_mismatch"),
    ("src/apm_cli/drift.py", "marketplace_ref_mismatch", "satisfies_range"),
    ("src/apm_cli/drift.py", "marketplace_ref_mismatch", "is_full_revision_pin"),
    ("src/apm_cli/drift.py", "locked_marketplace_row", "lockfile.get_dependency"),
    ("src/apm_cli/drift.py", "locked_marketplace_row", "marketplace_ref_mismatch"),
    ("src/apm_cli/drift.py", "locked_marketplace_replay", "locked_marketplace_row"),
    ("src/apm_cli/install/dry_run_plan.py", "_resolved_key", "locked_marketplace_row"),
    ("src/apm_cli/drift.py", "locked_marketplace_replay", "locked_dep.to_edge_reference"),
    ("src/apm_cli/drift.py", "locked_marketplace_replay", "_owns_locked_servers"),
    ("src/apm_cli/drift.py", "_owns_locked_servers", "package_lsp_owner"),
    ("src/apm_cli/drift.py", "_owns_locked_servers", "mcp_package_owner"),
    ("src/apm_cli/install/lsp/integration.py", "_dependency_provenance", "package_lsp_owner"),
    (
        "src/apm_cli/integration/mcp_config_view.py",
        "_collect_locked_dependencies",
        "mcp_package_owner",
    ),
    ("src/apm_cli/integration/mcp_config_view.py", "_collect_unlocked_compat", "mcp_package_owner"),
    ("src/apm_cli/deps/reachability.py", "locked_marketplace_form", "locked.to_edge_reference"),
    ("src/apm_cli/install/orphans.py", "_build_expected_install_paths", "locked_marketplace_form"),
    ("src/apm_cli/deps/apm_resolver.py", "_resolve_marketplace_dep", "locked_marketplace_replay"),
    ("src/apm_cli/deps/apm_resolver.py", "_resolve_marketplace_dep", "frozen_marketplace_refusal"),
    ("src/apm_cli/marketplace/resolver.py", "resolve_marketplace_plugin", "build_tag_regex"),
    # A cold server-owning row reads the catalog for metadata only; the lock
    # row keeps pinning the download (#3989).
    ("src/apm_cli/deps/apm_resolver.py", "_resolve_marketplace_dep", "catalog_metadata_refusal"),
    ("src/apm_cli/drift.py", "catalog_metadata_refusal", "locked_marketplace_row"),
    ("src/apm_cli/drift.py", "catalog_metadata_refusal", "detect_ref_change"),
)
# The only consumer of a ``catalog-metadata`` replay decision outside its owner
# is the resolver entry that applies catalog_metadata_refusal (closed world).
_CATALOG_METADATA_NAME = "MARKETPLACE_CATALOG_METADATA"
_CATALOG_METADATA_OWNER = "src/apm_cli/drift.py"
_CATALOG_METADATA_CONSUMER = ("src/apm_cli/deps/apm_resolver.py", "_resolve_marketplace_dep")
# Lock-first replay (#3911): the replay decision precedes any catalog call.
_ORDERED = (
    (
        "src/apm_cli/deps/apm_resolver.py",
        "_resolve_marketplace_dep",
        "locked_marketplace_replay",
        "resolve_marketplace_plugin",
    ),
    (
        "src/apm_cli/deps/apm_resolver.py",
        "_resolve_marketplace_dep",
        "frozen_marketplace_refusal",
        "resolve_marketplace_plugin",
    ),
)


_ORIGIN_ROUTES = (
    ("src/apm_cli/marketplace/resolver.py", "resolve_marketplace_plugin", "marketplace_origin"),
    # A catalog ref names only the origin's own branches and tags.
    ("src/apm_cli/marketplace/registration.py", "parse_registration_source", "check_catalog_ref"),
    ("src/apm_cli/marketplace/catalog_ref_pins.py", "require_origin_pin", "check_catalog_ref"),
    ("src/apm_cli/marketplace/catalog_ref_pins.py", "require_origin_pin", "origin_ref_tips"),
    ("src/apm_cli/marketplace/client.py", "_parse_catalog", "catalog_digest"),
    (
        "src/apm_cli/deps/apm_resolver.py",
        "_resolve_marketplace_dep",
        "require_locked_catalog_origin",
    ),
    (
        "src/apm_cli/marketplace/catalog_origin.py",
        "require_locked_catalog_origin",
        "require_locked_row_origin",
    ),
    (
        "src/apm_cli/marketplace/catalog_origin.py",
        "require_locked_row_origin",
        "same_marketplace_origin",
    ),
    (
        "src/apm_cli/marketplace/catalog_origin.py",
        "require_locked_catalog_origin",
        "lockfile.marketplace_rows",
    ),
    (
        "src/apm_cli/marketplace/catalog_origin.py",
        "registrations_sharing_origin",
        "same_marketplace_catalog",
    ),
    ("src/apm_cli/commands/marketplace/__init__.py", "add", "_warn_if_duplicate_origin"),
    (
        "src/apm_cli/commands/marketplace/__init__.py",
        "_warn_if_duplicate_origin",
        "registrations_sharing_origin",
    ),
    ("src/apm_cli/marketplace/reconcile.py", "_apply", "registrations_sharing_origin"),
)
# Every marketplace resolution entry point (#3959): (path, function, origin
# check, first catalog call). The origin check must run before the catalog is
# reached, so a rebound alias fails closed on every path, not only update.
_ORIGIN_ENTRY_POINTS = (
    # The ref pin is verified before any catalog contents request.
    ("src/apm_cli/marketplace/client.py", "_fetch_file", "require_origin_pin", "fetcher"),
    (
        "src/apm_cli/marketplace/catalog_origin.py",
        "reverify_locked_provenance",
        "require_locked_row_origin",
        "resolve_marketplace_plugin",
    ),
    (
        "src/apm_cli/marketplace/catalog_origin.py",
        "_declared_row_keeps_provenance",
        "require_locked_catalog_origin",
        "resolve_marketplace_plugin",
    ),
    (
        "src/apm_cli/deps/apm_resolver.py",
        "_resolve_marketplace_dep",
        "require_locked_catalog_origin",
        "resolve_marketplace_plugin",
    ),
    # #5669: update's root-to-subdir planner re-reads the catalog for a locked row.
    (
        "src/apm_cli/marketplace/subdir_migration.py",
        "_catalog_reference",
        "require_locked_catalog_origin",
        "resolve_marketplace_plugin",
    ),
    (
        "src/apm_cli/install/local_content_verdict.py",
        "local_catalog_selection_reasons",
        "require_locked_catalog_origin",
        "resolve_marketplace_plugin",
    ),
    (
        "src/apm_cli/commands/install.py",
        "_resolve_package_references",
        "require_locked_catalog_origin",
        "resolve_marketplace_plugin",
    ),
    (
        "src/apm_cli/commands/uninstall/engine.py",
        "_resolve_marketplace_packages",
        "require_locked_row_origin",
        "resolve_marketplace_plugin",
    ),
    (
        "src/apm_cli/commands/outdated.py",
        "_check_marketplace_ref",
        "require_locked_row_origin",
        "fetch_or_cache",
    ),
)
# Call sites that resolve a plugin without any lock association.
_ORIGIN_EXEMPT_ENTRY_POINTS = {
    (
        "src/apm_cli/commands/view.py",
        "_display_marketplace_plugin",
    ): "read-only display of what the alias names now; never reads or writes apm.lock.yaml",
}
_RESOLUTION_CALLEE = "resolve_marketplace_plugin"


def _call_lines(provider: FactsProvider, path: str, function: str, callee: str, rule_id: str):
    """Return (failures, lines of *callee* calls inside the single *function* definition)."""
    facts, failures = checked_facts(provider, path, rule_id, require_python=True)
    if failures:
        return failures, ()
    definitions = [definition for definition in facts.definitions if definition.name == function]
    if len(definitions) != 1:
        return (), ()
    start, end = definitions[0].line, definitions[0].end_line
    return (), tuple(
        call.line for call in facts.calls if call.qualname == callee and start <= call.line <= end
    )


def _check_routes(
    provider: FactsProvider, rule_id: str, routes: tuple[tuple[str, str, str], ...]
) -> list[Violation]:
    findings: list[Violation] = []
    for path, function, callee in routes:
        failures, lines = _call_lines(provider, path, function, callee, rule_id)
        if failures:
            findings.extend(failures)
        elif not lines:
            findings.append(
                violation(rule_id, path, f"{function} must call canonical owner {callee}")
            )
    return findings


def _check_origin(provider: FactsProvider) -> tuple[Violation, ...]:
    """Lock origin evidence and alias checks route through the catalog-origin owners."""
    findings = _check_routes(provider, ORIGIN_RULE_ID, _ORIGIN_ROUTES)
    registered = {(path, function) for path, function, _g, _c in _ORIGIN_ENTRY_POINTS}
    for path, function, guard, catalog in _ORIGIN_ENTRY_POINTS:
        failures, guard_lines = _call_lines(provider, path, function, guard, ORIGIN_RULE_ID)
        _failures, catalog_lines = _call_lines(provider, path, function, catalog, ORIGIN_RULE_ID)
        if failures:
            findings.extend(failures)
        elif not catalog_lines:
            findings.append(
                violation(ORIGIN_RULE_ID, path, f"entry point {function} no longer calls {catalog}")
            )
        elif not guard_lines or min(guard_lines) > min(catalog_lines):
            findings.append(
                violation(
                    ORIGIN_RULE_ID,
                    path,
                    f"{function} must call {guard} before {catalog} reaches the catalog",
                )
            )
    for path in provider.inventory:
        if not (path.startswith("src/apm_cli/") and path.endswith(".py")):
            continue
        facts = provider.file_facts(path)
        for call in getattr(facts, "calls", ()):
            if call.qualname.rsplit(".", 1)[-1] != _RESOLUTION_CALLEE:
                continue
            site = (path, call.scope)
            if site not in registered and site not in _ORIGIN_EXEMPT_ENTRY_POINTS:
                findings.append(
                    violation(
                        ORIGIN_RULE_ID,
                        path,
                        f"{call.scope} resolves a marketplace plugin outside the registered "
                        "origin-checked entry points (#3959)",
                        line=call.line,
                    )
                )
    return tuple(findings)


def _route_findings(provider: FactsProvider, rule_id: str, routes) -> list[Violation]:
    """Each ``(path, function, callee)`` route must make that scoped AST call."""
    findings: list[Violation] = []
    for path, function, callee in routes:
        facts, failures = checked_facts(provider, path, rule_id, require_python=True)
        if failures:
            findings.extend(failures)
            continue
        definitions = [
            definition for definition in facts.definitions if definition.name == function
        ]
        if len(definitions) != 1 or not any(
            call.qualname == callee and definitions[0].line <= call.line <= definitions[0].end_line
            for call in facts.calls
        ):
            findings.append(
                violation(rule_id, path, f"{function} must call canonical owner {callee}")
            )
    return findings


def _check_shared_source(provider: FactsProvider) -> tuple[Violation, ...]:
    """The shared-source refusal routes through its one owner (#6406)."""
    return tuple(_route_findings(provider, SHARED_SOURCE_RULE_ID, _SHARED_SOURCE_ROUTES))


def _check(provider: FactsProvider) -> tuple[Violation, ...]:
    """Require actual scoped AST calls, not imports, comments, or dead strings."""
    findings: list[Violation] = _route_findings(provider, RULE_ID, _ROUTES)
    for path, function, first, then in _ORDERED:
        facts, failures = checked_facts(provider, path, RULE_ID, require_python=True)
        if failures:
            findings.extend(failures)
            continue
        definitions = [
            definition for definition in facts.definitions if definition.name == function
        ]
        lines = {
            callee: [
                call.line
                for call in facts.calls
                if call.qualname == callee
                and len(definitions) == 1
                and definitions[0].line <= call.line <= definitions[0].end_line
            ]
            for callee in (first, then)
        }
        if not lines[first] or (lines[then] and min(lines[then]) < min(lines[first])):
            findings.append(violation(RULE_ID, path, f"{function} must call {first} before {then}"))
    findings.extend(_catalog_metadata_consumers(provider))
    return tuple(findings)


def _catalog_metadata_consumers(provider: FactsProvider) -> list[Violation]:
    """Only the refusal-applying resolver entry may act on a catalog-metadata decision."""
    findings: list[Violation] = []
    for path in provider.inventory:
        if (
            not (path.startswith("src/apm_cli/") and path.endswith(".py"))
            or path == _CATALOG_METADATA_OWNER
        ):
            continue
        facts, failures = checked_facts(provider, path, RULE_ID, require_python=True)
        if failures:
            findings.extend(failures)
            continue
        allowed = [
            (definition.line, definition.end_line)
            for definition in facts.definitions
            if (path, definition.name) == _CATALOG_METADATA_CONSUMER
        ]
        findings.extend(
            violation(
                RULE_ID,
                path,
                f"{_CATALOG_METADATA_NAME} is consumed only by "
                f"{_CATALOG_METADATA_CONSUMER[1]}, which applies catalog_metadata_refusal",
                line=number,
            )
            for number, text in enumerate(facts.lines, start=1)
            if _CATALOG_METADATA_NAME in text
            and not any(start <= number <= end for start, end in allowed)
        )
    return findings


def check_json_envelope(provider: FactsProvider) -> tuple[Violation, ...]:
    """Reject duplicate literal envelopes in the marketplace and view commands."""
    findings: list[Violation] = []
    for path in _ENVELOPE_CONSUMERS:
        facts, failures = checked_facts(provider, path, ENVELOPE_RULE_ID, require_python=True)
        findings.extend(failures)
        if failures or facts.tree_index is None:
            continue
        for node in facts.tree_index.nodes:
            if not isinstance(node, ast.Dict):
                continue
            keys = {key.value for key in node.keys if isinstance(key, ast.Constant)}
            if "schema_version" in keys and ("data" in keys or "error" in keys):
                findings.append(
                    violation(
                        ENVELOPE_RULE_ID,
                        path,
                        "Marketplace and view envelopes must use core/marketplace_view_json.py",
                        line=node.lineno,
                    )
                )
    return tuple(findings)


def check_json_projection(provider: FactsProvider) -> tuple[Violation, ...]:
    """Keep JSON string/path sanitization in the shared projection owner."""
    findings: list[Violation] = []
    for path in _ENVELOPE_CONSUMERS:
        facts, failures = checked_facts(provider, path, PROJECTION_RULE_ID, require_python=True)
        findings.extend(failures)
        if failures or facts.tree_index is None:
            continue
        for node in facts.tree_index.nodes:
            if not isinstance(node, ast.FunctionDef) or not node.name.startswith("safe_"):
                continue
            findings.append(
                violation(
                    PROJECTION_RULE_ID,
                    path,
                    "Marketplace and view safe_* projection belongs in core/marketplace_view_json.py",
                    line=node.lineno,
                )
            )
        for call in facts.calls:
            if call.qualname.rsplit(".", 1)[-1] in {
                "urlsplit",
                "urlunsplit",
                "urlparse",
                "urlunparse",
            }:
                # Registration's URL parser is unrelated to JSON projection.
                if path.endswith("marketplace/__init__.py") and call.scope in {
                    "_default_alias_from_remote_url",
                    "_default_alias_from_url",
                }:
                    continue
                findings.append(
                    violation(
                        PROJECTION_RULE_ID,
                        path,
                        "Route JSON URL projection through safe_source/safe_text",
                        line=call.line,
                    )
                )
    return tuple(findings)


RULES = (
    Rule(
        id=SHARED_SOURCE_RULE_ID,
        group="marketplace_integrations",
        guard_ids=(SHARED_SOURCE_RULE_ID,),
        description="Two root marketplace declarations of one Git source refuse through one owner.",
        check=_check_shared_source,
    ),
    Rule(
        id=RULE_ID,
        group="marketplace_integrations",
        guard_ids=(RULE_ID, "marketplace-integrations-locked-association"),
        description="Marketplace audit and replay consume canonical locked association and ref evidence.",
        check=_check,
    ),
    Rule(
        id=ORIGIN_RULE_ID,
        group="marketplace_integrations",
        guard_ids=(
            ORIGIN_RULE_ID,
            "marketplace-catalog-origin-fetch-pin",
            "marketplace-catalog-origin-pin-tips",
            "marketplace-catalog-origin-registration-pin",
        ),
        description=(
            "Marketplace lock evidence records the catalog origin, and alias resolution "
            "and registration compare that origin, never the alias (#3912)."
        ),
        check=_check_origin,
    ),
    Rule(
        id=ENVELOPE_RULE_ID,
        group="marketplace_integrations",
        guard_ids=(ENVELOPE_RULE_ID,),
        description="Marketplace and view JSON envelopes use their shared owner.",
        check=check_json_envelope,
    ),
    Rule(
        id=PROJECTION_RULE_ID,
        group="marketplace_integrations",
        guard_ids=(PROJECTION_RULE_ID,),
        description="Marketplace and view safe string/path projection uses its shared owner.",
        check=check_json_projection,
    ),
)
