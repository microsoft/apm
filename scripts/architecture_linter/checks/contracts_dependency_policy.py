"""Policy casing and generated-bytecode lifecycle owner guards."""

from __future__ import annotations

import ast
import re

from scripts.architecture_linter.checks.contracts_test_shared import _python_paths, _summary
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import checked_facts
from scripts.architecture_linter.models import Rule, Violation

POLICY_RULE = "contracts-tooling-policy-identity"
BYTECODE_RULE = "contracts-tooling-python-artifact-membership"
GRAPH_RULE = "contracts-tooling-required-graph-routing"
MARKETPLACE_SOURCE_RULE = "contracts-tooling-marketplace-policy-source"
LOCK_SUPPORT = "src/apm_cli/deps/lockfile_support.py"
IDENTITY = "src/apm_cli/models/dependency/identity.py"
MATCHER = "src/apm_cli/policy/matcher.py"
CHECKS = "src/apm_cli/policy/policy_checks.py"
BYTECODE = "src/apm_cli/security/gate.py"
REQUIRED_GRAPH = "src/apm_cli/policy/required_graph.py"
# Closed world (#5991): every judge of ``dependencies.require`` builds its subject
# set through ``required_presence_graph``, and only these modules call it.
_REQUIRED_GRAPH_ROUTES = {
    # Every lock-based judge verifies rows against the installed packages (#6018).
    CHECKS: 'evidence=LockEvidence(project_root / "apm_modules")',
    "src/apm_cli/install/commit_gate.py": (
        "return required_presence_graph(declared, resolved=resolved, lock=lock, evidence=evidence)"
    ),
    "src/apm_cli/install/pipeline_entry.py": (
        "required_presence_graph(apm_deps, lock=lock, evidence=evidence)"
    ),
    "src/apm_cli/policy/allowlist_remedy.py": (
        "refs, lock=project.lock, evidence=LockEvidence(project.modules_dir)"
    ),
    "src/apm_cli/install/phases/policy_gate.py": "require_deps = pipeline_require_deps(ctx)",
}


# Closed world (#6611): dependencies.allow and deny judge a marketplace declaration
# as its verified source, mapped only by lockfile_support.policy_source; install
# feeds it the sources it resolved, the audit the ones apm.lock.yaml records.
_MARKETPLACE_SOURCE_ROUTES = {
    CHECKS: "deps = [policy_source(dep, verified) for dep in deps]",
    "src/apm_cli/install/pipeline_entry.py": "policy_source(dep, verified) for dep in apm_deps",
}
_LABEL_PAIR_LOOKUP = re.compile(
    r"\.get\(\(\s*\w+\.marketplace_name,\s*\w+\.marketplace_plugin_name\s*\)"
)
_SYNTHETIC_IDENTITY = re.compile(r"[\"']_marketplace[/\"']")


def _unique_definitions(
    provider: FactsProvider, rule_id: str, owner: str, names: tuple[str, ...]
) -> list[Violation]:
    """Reject relocated or duplicated owner definitions using shared facts."""
    findings: list[Violation] = []
    definitions: dict[str, list[str]] = {name: [] for name in names}
    for path in _python_paths(provider, "src/apm_cli/"):
        facts, failures = checked_facts(provider, path, rule_id)
        findings.extend(failures)
        for definition in facts.definitions:
            if definition.name in definitions:
                definitions[definition.name].append(path)
    for name, paths in definitions.items():
        if paths != [owner]:
            findings.append(_summary(rule_id, owner, f"{name} must be defined only in {owner}"))
    return findings


def check_policy_identity(provider: FactsProvider) -> tuple[Violation, ...]:
    """Policy evaluation and index keys must share the dependency identity owner."""
    findings = _unique_definitions(
        provider,
        POLICY_RULE,
        IDENTITY,
        (
            "normalize_package_policy_identity",
            "normalize_policy_host",
            "split_policy_pattern_host",
            "effective_policy_host",
            "required_package_policy_hosts",
        ),
    )
    required = {
        IDENTITY: ("classify_package_identity_case", "case_insensitive_identity_prefix_segments"),
        MATCHER: (
            "normalize_package_policy_identity(",
            "dependency.case_insensitive_identity_prefix_segments",
            "split_policy_pattern_host(pattern)",
            "dependency.policy_host",
            "required_package_policy_hosts(policy_name)",
            "lock.get_dependency(self.lock_key)",
        ),
        CHECKS: (
            "check_dependency_allowed(dep, policy)",
            "DependencyPolicyIndex.from_dependencies(deps)",
            "index.find_name(pkg_name)",
            "index.find(pkg_name)",
            "match.locked_in(lock)",
        ),
    }
    parallel_case = re.compile(
        r"\.lower\(\)|\.casefold\(\)|\.translate\(|maketrans\(|re\.(I|IGNORECASE)\b|is_github_hostname"
    )
    for path, needles in required.items():
        facts, failures = checked_facts(provider, path, POLICY_RULE)
        findings.extend(failures)
        text = "\n".join(facts.lines)
        if path == CHECKS:
            text = text.split("def _check_transitive_depth(", 1)[0]
        if any(needle not in text for needle in needles) or (
            path != IDENTITY and parallel_case.search(text)
        ):
            findings.append(
                _summary(
                    POLICY_RULE,
                    path,
                    "Dependency policy casing and hosts must route through "
                    "models/dependency/identity.py",
                )
            )
        if path == CHECKS and facts.tree_index is not None:
            findings.extend(_required_lock_identity_findings(facts.tree_index))
        if path == MATCHER and facts.tree_index is not None:
            for method in ("from_dependencies", "_first"):
                function = facts.tree_index.function(f"DependencyPolicyIndex.{method}")
                nodes = facts.tree_index.own_scope(function) if function is not None else ()
                if not any(
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id == "normalize_package_policy_identity"
                    and any(
                        keyword.arg == "case_insensitive_prefix_segments"
                        and isinstance(keyword.value, ast.Name)
                        and keyword.value.id == "prefix"
                        for keyword in node.keywords
                    )
                    for node in nodes
                ):
                    findings.append(
                        _summary(
                            POLICY_RULE,
                            path,
                            f"DependencyPolicyIndex.{method} must normalize through the identity owner",
                        )
                    )
    return tuple(findings)


_LOCK_CHECKS = (
    "_check_required_packages_deployed",
    "_check_required_executable_untrusted",
    "_check_required_package_version",
)
_NO_SKIP_CHECKS = ("_check_required_packages", "_check_required_packages_deployed")
_RAW_LOCK_ACCESS = frozenset(
    {"dependencies", "get_dependency", "has_dependency", "get_unique_key", "find_name"}
)


def _required_lock_identity_findings(tree_index) -> list[Violation]:
    """Closed world for required-package identity (#3993).

    A required check that reads the lockfile resolves the entry through the
    host-aware ``DependencyPolicyIndex`` and reads the row only through
    ``RequiredPackageMatch.locked_in``; any other lock accessor or host-blind
    name lookup is a second identity. The two presence checks never skip.
    """
    findings: list[Violation] = []
    for name in (*_LOCK_CHECKS, *_NO_SKIP_CHECKS):
        function = tree_index.function(name)
        if function is None:
            findings.append(_summary(POLICY_RULE, CHECKS, f"{name} must exist"))
            continue
        nodes = tuple(tree_index.own_scope(function))
        attributes = {node.attr for node in nodes if isinstance(node, ast.Attribute)}
        if name in _LOCK_CHECKS and (
            "locked_in" not in attributes or attributes & _RAW_LOCK_ACCESS
        ):
            findings.append(
                _summary(
                    POLICY_RULE,
                    CHECKS,
                    f"{name} must read lock rows only via RequiredPackageMatch.locked_in",
                )
            )
        if name in _NO_SKIP_CHECKS and any(isinstance(node, ast.Continue) for node in nodes):
            findings.append(_summary(POLICY_RULE, CHECKS, f"{name} must not skip a require entry"))
    return findings


def check_required_graph_routing(provider: FactsProvider) -> tuple[Violation, ...]:
    """``required_presence_graph`` is the one owner of what ``require`` is judged against."""
    findings = _unique_definitions(
        provider, GRAPH_RULE, REQUIRED_GRAPH, ("required_presence_graph",)
    )
    callers = {*_REQUIRED_GRAPH_ROUTES, REQUIRED_GRAPH} - {
        "src/apm_cli/install/phases/policy_gate.py"
    }
    for path in _python_paths(provider, "src/apm_cli/"):
        facts, failures = checked_facts(provider, path, GRAPH_RULE)
        findings.extend(failures)
        text = "\n".join(facts.lines)
        if path in _REQUIRED_GRAPH_ROUTES and _REQUIRED_GRAPH_ROUTES[path] not in text:
            findings.append(
                _summary(
                    GRAPH_RULE,
                    path,
                    "dependencies.require must route through "
                    "policy/required_graph.py required_presence_graph",
                )
            )
        if path not in callers and "required_presence_graph(" in text:
            findings.append(
                _summary(
                    GRAPH_RULE,
                    path,
                    "only the routed require judges may call required_presence_graph",
                )
            )
    return tuple(findings)


def check_marketplace_policy_source(provider: FactsProvider) -> tuple[Violation, ...]:
    """Only ``policy_source`` maps a marketplace declaration to its policy identity."""
    findings = _unique_definitions(
        provider,
        MARKETPLACE_SOURCE_RULE,
        LOCK_SUPPORT,
        ("policy_source", "locked_marketplace_sources"),
    )
    for path in _python_paths(provider, "src/apm_cli/"):
        facts, failures = checked_facts(provider, path, MARKETPLACE_SOURCE_RULE)
        findings.extend(failures)
        text = "\n".join(facts.lines)
        route = _MARKETPLACE_SOURCE_ROUTES.get(path)
        if route is not None and route not in text:
            findings.append(
                _summary(
                    MARKETPLACE_SOURCE_RULE,
                    path,
                    "dependencies.allow and deny must judge a marketplace declaration "
                    "through deps/lockfile_support.py policy_source",
                )
            )
        if path != LOCK_SUPPORT and _LABEL_PAIR_LOOKUP.search(text):
            findings.append(
                _summary(
                    MARKETPLACE_SOURCE_RULE,
                    path,
                    "only lockfile_support.policy_source maps a marketplace declaration "
                    "to its verified source",
                )
            )
        if path.startswith("src/apm_cli/policy/") and _SYNTHETIC_IDENTITY.search(text):
            findings.append(
                _summary(
                    MARKETPLACE_SOURCE_RULE,
                    path,
                    "a policy check must not match the synthetic _marketplace identity",
                )
            )
    return tuple(findings)


def check_python_artifact_membership(provider: FactsProvider) -> tuple[Violation, ...]:
    """Copy, lock inventory, and cleanup must use the shared bytecode predicates."""
    findings = _unique_definitions(
        provider,
        BYTECODE_RULE,
        BYTECODE,
        ("is_generated_python_artifact", "is_python_bytecode_cache_path"),
    )
    consumers = {
        BYTECODE: "is_generated_python_artifact(Path(c))",
        "src/apm_cli/install/deployed_paths.py": "is_generated_python_artifact(relative)",
        "src/apm_cli/integration/cleanup.py": "is_python_bytecode_cache_path(relative_child)",
    }
    for path, call in consumers.items():
        facts, failures = checked_facts(provider, path, BYTECODE_RULE)
        findings.extend(failures)
        if not any(call in line for line in facts.lines):
            findings.append(
                _summary(
                    BYTECODE_RULE,
                    path,
                    "Python bytecode copy, inventory, and cleanup must share security/gate.py",
                )
            )
    return tuple(findings)


RULES = (
    Rule(
        POLICY_RULE,
        "contracts_tests",
        (POLICY_RULE,),
        "Dependency policy casing and cached exact names use one identity authority.",
        check_policy_identity,
    ),
    Rule(
        GRAPH_RULE,
        "contracts_tests",
        (GRAPH_RULE,),
        "Every dependencies.require judge builds its subjects through required_presence_graph.",
        check_required_graph_routing,
    ),
    Rule(
        MARKETPLACE_SOURCE_RULE,
        "contracts_tests",
        (MARKETPLACE_SOURCE_RULE,),
        "A marketplace declaration's policy identity has one owner: lockfile_support.policy_source.",
        check_marketplace_policy_source,
    ),
    Rule(
        BYTECODE_RULE,
        "contracts_tests",
        (BYTECODE_RULE,),
        "Python bytecode membership is shared across the deployment lifecycle.",
        check_python_artifact_membership,
    ),
)
