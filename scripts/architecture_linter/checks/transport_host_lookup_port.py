"""Every host lookup names its port (#7236), and an HTTPS API call never takes an SSH port (#7253).

``AuthResolver.try_with_fallback`` and ``AuthResolver.classify_host`` key a
request, and everything selected for it, on ``(host, port)``. A caller that
omits ``port=`` silently asks for the host's default port, so a resource on a
non-default port would be looked up on another origin. Outside the auth owner
every such call passes ``port=`` explicitly (``port=None`` where the host is
bare by contract).

The HTTPS-API-only send modules read a source's port only through its HTTPS
accessor (``https_port`` / ``https_api_reference``): a ``.port`` read there could
be an SSH port and would name another origin.
"""

from __future__ import annotations

import ast

from scripts.architecture_linter.checks.transport_platform_shared import GROUP, _src_python
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import violation
from scripts.architecture_linter.models import Rule, Violation

_RULE_ID = "transport-platform-host-lookup-port"
_OWNERS = frozenset({"src/apm_cli/core/auth.py", "src/apm_cli/core/auth_chain.py"})
_LOOKUPS = frozenset({"try_with_fallback", "classify_host"})


def _check_host_lookup_port(provider: FactsProvider) -> tuple[Violation, ...]:
    findings: list[Violation] = []
    for path in _src_python(provider, exclude=_OWNERS):
        index = provider.tree_index(path)
        if index is None or index.root is None:
            continue
        for node in ast.walk(index.root):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in _LOOKUPS
            ):
                continue
            keywords = {keyword.arg for keyword in node.keywords}
            if "port" in keywords or None in keywords:
                continue
            findings.append(
                violation(
                    _RULE_ID,
                    path,
                    f"{node.func.attr}() must pass port= (the resource's port, or None for a "
                    "bare host) so the lookup keys on the exact origin",
                    line=node.lineno,
                )
            )
    return tuple(findings)


_HTTPS_RULE_ID = "transport-platform-https-api-port"
# Closed world: every port these modules send an HTTPS API request to is read
# through the HTTPS accessor. The allow-list names each function that reads a
# declared port on purpose, with its exact read count: a Git transport that
# keeps the dependency's own transport and port (#786), or a function that
# already holds the HTTPS view (``https_api_reference``).
_HTTPS_API_MODULES = frozenset(
    {
        "src/apm_cli/deps/download_strategies.py",
        "src/apm_cli/deps/github_downloader_validation.py",
        "src/apm_cli/deps/host_backends.py",
        "src/apm_cli/install/pipeline.py",
        "src/apm_cli/marketplace/audit.py",
    }
)
_DECLARED_PORT_READS: dict[tuple[str, str], int] = {
    # Rebound to https_api_reference(dep_ref) on entry.
    ("src/apm_cli/deps/download_strategies.py", "_download_github_file_via_git"): 2,
    ("src/apm_cli/deps/download_strategies.py", "_git_file_transport_key"): 1,
    # GitLab: the Git plan's own transport; an SSH-port HTTPS attempt is anonymous.
    ("src/apm_cli/deps/download_strategies.py", "download_gitlab_file"): 3,
    ("src/apm_cli/deps/download_strategies.py", "_gitlab_escalate"): 1,
    ("src/apm_cli/deps/download_strategies.py", "_gitlab_rest_credential"): 1,
    ("src/apm_cli/deps/download_strategies.py", "_download_gitlab_file_via_rest"): 2,
    # Clone URLs keep the declared port on every scheme (the documented
    # --allow-protocol-fallback); ssh_derived_https_port keeps them anonymous.
    ("src/apm_cli/deps/host_backends.py", "build_clone_https_url"): 4,
    ("src/apm_cli/deps/host_backends.py", "build_clone_ssh_url"): 3,
    ("src/apm_cli/deps/host_backends.py", "build_clone_http_url"): 3,
    # The origin owners themselves.
    ("src/apm_cli/deps/host_backends.py", "https_api_reference"): 1,
    ("src/apm_cli/deps/host_backends.py", "https_port_of"): 1,
    ("src/apm_cli/deps/host_backends.py", "ssh_derived_https_port"): 1,
    # The probe dedupe key; the probe itself follows the dependency's transport.
    ("src/apm_cli/install/pipeline.py", "_preflight_auth_check"): 1,
}
_SOURCES = frozenset({"dep", "dep_ref", "marketplace_source", "source", "ref", "ssh_ref"})


def _reads_port(node: ast.AST) -> bool:
    """``<source>.port`` or ``getattr(<source>, "port", ...)``."""
    if isinstance(node, ast.Attribute):
        return (
            node.attr == "port" and isinstance(node.value, ast.Name) and node.value.id in _SOURCES
        )
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "getattr"
        and len(node.args) >= 2
        and isinstance(node.args[0], ast.Name)
        and node.args[0].id in _SOURCES
        and isinstance(node.args[1], ast.Constant)
        and node.args[1].value == "port"
    )


def _declared_port_reads(root: ast.AST) -> list[tuple[str, ast.AST]]:
    """``(enclosing function, node)`` of each ``<source>.port`` read under *root*."""
    reads: list[tuple[str, ast.AST]] = []

    def _walk(node: ast.AST, function: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                _walk(child, child.name)
                continue
            if _reads_port(child):
                reads.append((function, child))
            _walk(child, function)

    _walk(root, "<module>")
    return reads


def _check_https_api_port(provider: FactsProvider) -> tuple[Violation, ...]:
    findings: list[Violation] = []
    for path in sorted(_HTTPS_API_MODULES):
        index = provider.tree_index(path)
        if index is None or index.root is None:
            continue
        seen: dict[str, int] = {}
        for function, node in _declared_port_reads(index.root):
            seen[function] = seen.get(function, 0) + 1
            if seen[function] <= _DECLARED_PORT_READS.get((path, function), 0):
                continue
            findings.append(
                violation(
                    _HTTPS_RULE_ID,
                    path,
                    f"a source's .port in {function}() may be an SSH port; an HTTPS request "
                    "reads https_port / https_port_of / https_api_reference",
                    line=node.lineno,
                )
            )
    return tuple(findings)


_ANONYMOUS_RULE_ID = "transport-platform-ssh-port-anonymous"
# Closed world: every function that sends an HTTPS Git request for a dependency
# decides, through the one owner predicate, that a port taken from its SSH URL
# goes anonymously (#7253).
_ANONYMOUS_SITES: tuple[tuple[str, str], ...] = (
    ("src/apm_cli/deps/clone_engine.py", "execute"),
    ("src/apm_cli/deps/download_strategies.py", "download_gitlab_file"),
    ("src/apm_cli/deps/github_downloader.py", "_persistent_cache_checkout"),
    ("src/apm_cli/deps/github_downloader.py", "_resolve_dep_auth_ctx"),
    ("src/apm_cli/deps/github_downloader.py", "_resolve_dep_token"),
    ("src/apm_cli/deps/github_downloader.py", "_try_sparse_checkout"),
    ("src/apm_cli/deps/github_downloader_validation.py", "_build_validation_attempts"),
    ("src/apm_cli/deps/github_downloader_validation.py", "_ref_exists_via_ls_remote"),
)
_PREDICATES = frozenset({"ssh_derived_https_port", "_ssh_derived"})


def _consults_predicate(function: ast.AST) -> bool:
    return any(isinstance(node, ast.Name) and node.id in _PREDICATES for node in ast.walk(function))


def _check_ssh_port_anonymous(provider: FactsProvider) -> tuple[Violation, ...]:
    findings: list[Violation] = []
    for path, name in _ANONYMOUS_SITES:
        index = provider.tree_index(path)
        if index is None or index.root is None:
            continue
        functions = [
            node
            for node in ast.walk(index.root)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name
        ]
        if functions and all(_consults_predicate(node) for node in functions):
            continue
        findings.append(
            violation(
                _ANONYMOUS_RULE_ID,
                path,
                f"{name}() must consult ssh_derived_https_port: an HTTPS Git request whose "
                "port comes from an SSH URL goes anonymously",
                line=functions[0].lineno if functions else 1,
            )
        )
    return tuple(findings)


RULES: tuple[Rule, ...] = (
    Rule(
        id=_RULE_ID,
        group=GROUP,
        guard_ids=(_RULE_ID,),
        description=(
            "Outside core/auth.py every try_with_fallback / classify_host call passes port=, "
            "so a request and its lookup key on the exact origin."
        ),
        check=_check_host_lookup_port,
    ),
    Rule(
        id=_HTTPS_RULE_ID,
        group=GROUP,
        guard_ids=(_HTTPS_RULE_ID,),
        description=(
            "The HTTPS-API-only send modules read a source's port only via https_port / "
            "https_api_reference, so an SSH port never names an HTTPS origin."
        ),
        check=_check_https_api_port,
    ),
    Rule(
        id=_ANONYMOUS_RULE_ID,
        group=GROUP,
        guard_ids=(_ANONYMOUS_RULE_ID,),
        description=(
            "Every function that sends an HTTPS Git request for a dependency consults "
            "ssh_derived_https_port, so a port taken from an SSH URL goes anonymously."
        ),
        check=_check_ssh_port_anonymous,
    ),
)
