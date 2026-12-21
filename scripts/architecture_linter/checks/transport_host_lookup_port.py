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
    # Exact read count per function qualname: an excess and a shortfall both fail.
    # Rebound to https_api_reference(dep_ref) on entry.
    (
        "src/apm_cli/deps/download_strategies.py",
        "DownloadDelegate._download_github_file_via_git",
    ): 2,
    ("src/apm_cli/deps/download_strategies.py", "DownloadDelegate._git_file_transport_key"): 1,
    # GitLab: the Git plan's own transport; an SSH-port HTTPS attempt is anonymous.
    ("src/apm_cli/deps/download_strategies.py", "DownloadDelegate.download_gitlab_file"): 3,
    ("src/apm_cli/deps/download_strategies.py", "DownloadDelegate._gitlab_escalate"): 1,
    ("src/apm_cli/deps/download_strategies.py", "DownloadDelegate._gitlab_rest_credential"): 1,
    # Clone URLs keep the declared port on every scheme (the documented
    # --allow-protocol-fallback); ssh_derived_https_port keeps them anonymous.
    ("src/apm_cli/deps/host_backends.py", "_GitHubFamilyBase.build_clone_https_url"): 1,
    ("src/apm_cli/deps/host_backends.py", "ADOBackend.build_clone_https_url"): 1,
    ("src/apm_cli/deps/host_backends.py", "GitLabBackend.build_clone_https_url"): 1,
    ("src/apm_cli/deps/host_backends.py", "GenericGitBackend.build_clone_https_url"): 1,
    # SSH clone URLs (ssh:// or SCP form only), the Azure DevOps Server one included (#7302).
    ("src/apm_cli/deps/host_backends.py", "_GitHubFamilyBase.build_clone_ssh_url"): 1,
    ("src/apm_cli/deps/host_backends.py", "ADOBackend.build_clone_ssh_url"): 1,
    ("src/apm_cli/deps/host_backends.py", "GitLabBackend.build_clone_ssh_url"): 1,
    ("src/apm_cli/deps/host_backends.py", "GenericGitBackend.build_clone_ssh_url"): 1,
    ("src/apm_cli/deps/host_backends.py", "_GitHubFamilyBase.build_clone_http_url"): 1,
    ("src/apm_cli/deps/host_backends.py", "GitLabBackend.build_clone_http_url"): 1,
    ("src/apm_cli/deps/host_backends.py", "GenericGitBackend.build_clone_http_url"): 1,
    # The origin owners themselves.
    ("src/apm_cli/deps/host_backends.py", "https_api_reference"): 1,
    ("src/apm_cli/deps/host_backends.py", "https_port_of"): 1,
    ("src/apm_cli/deps/host_backends.py", "ssh_derived_https_port"): 1,
    ("src/apm_cli/deps/host_backends.py", "anonymous_https_transport"): 1,
    # The SSH clone's port under --ssh: an HTTPS port never names an SSH origin (#7304).
    ("src/apm_cli/deps/host_backends.py", "ssh_flag_moves_port"): 1,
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
    """``(enclosing qualname, node)`` of each ``<source>.port`` read under *root*."""
    reads: list[tuple[str, ast.AST]] = []

    def _walk(node: ast.AST, stack: tuple[str, ...]) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                _walk(child, (*stack, child.name))
                continue
            if _reads_port(child):
                reads.append((".".join(stack) or "<module>", child))
            _walk(child, stack)

    _walk(root, ())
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
        for (allowed_path, function), count in sorted(_DECLARED_PORT_READS.items()):
            if allowed_path == path and seen.get(function, 0) < count:
                findings.append(
                    violation(
                        _HTTPS_RULE_ID,
                        path,
                        f"stale allowance: {function}() reads a declared port "
                        f"{seen.get(function, 0)} time(s), allowed {count}; lower the count",
                        line=1,
                    )
                )
    return tuple(findings)


_ANONYMOUS_RULE_ID = "transport-platform-ssh-port-anonymous"
# The OWNER decides (#7253): every origin an ssh:// source declares is noted at
# parse time, and the one Git credential policy plus the one auth-chain entry fence
# it. A new call site cannot opt out: it gets credentials only through these.
_FENCE_EDGES: tuple[tuple[str, str, str], ...] = (
    ("src/apm_cli/core/host_providers.py", "git_transport_policy", "is_ssh_origin"),
    ("src/apm_cli/core/auth.py", "AuthResolver.try_with_fallback", "ssh_origin_fence"),
    ("src/apm_cli/models/dependency/reference.py", "DependencyReference.parse", "note_ssh_origin"),
    (
        "src/apm_cli/marketplace/source_identity.py",
        "parse_marketplace_source",
        "note_ssh_origin",
    ),
    ("src/apm_cli/deps/transport_selection.py", "TransportSelector.select", "_fence_ssh_port"),
    ("src/apm_cli/install/validation.py", "_validate_ado_git_package", "attempt_git_env"),
    # Every requests-based send asks at send time, on each hop (#7269 G4).
    ("src/apm_cli/utils/http_credentials.py", "_anonymous_for_ssh_origin", "is_ssh_origin"),
    (
        "src/apm_cli/utils/http_credentials.py",
        "CredentialScopedSession.send",
        "_anonymous_for_ssh_origin",
    ),
    (
        "src/apm_cli/utils/http_credentials.py",
        "origin_bounded_request",
        "_anonymous_for_ssh_origin",
    ),
    (
        "src/apm_cli/deps/download_strategies.py",
        "DownloadDelegate.resilient_get",
        "_anonymous_for_ssh_origin",
    ),
    (
        "src/apm_cli/deps/download_strategies.py",
        "DownloadDelegate.resilient_get",
        "ssh_origin_redirect_hooks",
    ),
    ("src/apm_cli/utils/archive.py", "_archive_session", "CredentialScopedSession"),
)
# (replay_transport) apply fails closed when no manifest declares a ported row.
_REPLAY_APPLY = (
    "src/apm_cli/install/replay_transport.py",
    "DeclaredTransportIndex.apply",
    ("self._unrecovered_port(lock_dep, dep_ref)",),
)
# Every consumer of a marked attempt (G2) or noted origin: an ``if`` on the exact
# guard whose body returns or assigns the one anonymous environment (C7), or, with
# no needle, a guard that keeps a marked attempt off the configured-access path (C1).
_CONSUMER_GUARDS: tuple[tuple[str, str, str, str | None], ...] = (
    (
        "src/apm_cli/core/auth_chain.py",
        "attempt_git_env",
        "getattr(attempt, 'anonymous', False) is True",
        "return anonymous_git_env(",
    ),
    (
        "src/apm_cli/core/auth.py",
        "AuthResolver.git_env_for_remote",
        "policy.isolate_home",
        "return anonymous_git_env(",
    ),
    (
        "src/apm_cli/core/auth.py",
        "AuthResolver.build_native_git_credential_env",
        "policy.isolate_home",
        "return anonymous_git_env(",
    ),
    (
        "src/apm_cli/deps/clone_engine.py",
        "CloneEngine.execute",
        "attempt.anonymous is True",
        "return anonymous_git_env(",
    ),
    # The Azure DevOps clone enters the auth chain only for an attempt the plan did not
    # mark anonymous: no second, narrower predicate (#7269 follow-up).
    (
        "src/apm_cli/deps/clone_engine.py",
        "CloneEngine.execute",
        "is_ado and attempt.scheme == 'https' and (dep_ref is not None) "
        "and (attempt.anonymous is not True)",
        None,
    ),
    (
        "src/apm_cli/deps/git_reference_resolver.py",
        "GitReferenceResolver._listing_git_env",
        "transport_attempt.anonymous is True",
        "return anonymous_git_env(",
    ),
    (
        "src/apm_cli/install/helpers/ref_reuse.py",
        "maybe_resolve_git_semver",
        "selected_attempt.anonymous is True",
        "return anonymous_git_env(",
    ),
    (
        "src/apm_cli/marketplace/ref_resolver.py",
        "RefResolver._git_url_and_env",
        "not use_ssh and is_ssh_origin(url)",
        "env = anonymous_git_env(",
    ),
    (
        "src/apm_cli/deps/github_downloader_validation.py",
        "_build_validation_attempts",
        "anonymous_https",
        "plain_env = anonymous_git_env(",
    ),
    (
        "src/apm_cli/deps/github_downloader_validation.py",
        "_build_validation_attempts",
        "is_ado and (not anonymous_https)",
        None,
    ),
    (
        "src/apm_cli/install/validation.py",
        "_validate_ado_git_package",
        "is_ado and _scheme_of(probe_url) == 'https' and (attempt.anonymous is not True)",
        None,
    ),
)


def _anonymous_env_first(function: ast.AST) -> bool:
    """In the clone's ``_env_for`` the anonymous branch is the first returning ``if``:
    every later branch builds an environment with the host's access (C7b)."""
    for node in ast.walk(function):
        if isinstance(node, ast.FunctionDef) and node.name == "_env_for":
            for stmt in node.body:
                if isinstance(stmt, ast.If) and any(isinstance(s, ast.Return) for s in stmt.body):
                    return ast.unparse(stmt.test) == "attempt.anonymous is True"
    return False


def _guarded(function: ast.AST, test: str, needle: str | None) -> bool:
    for node in ast.walk(function):
        if not isinstance(node, ast.If) or ast.unparse(node.test) != test:
            continue
        if needle is None or any(ast.unparse(stmt).startswith(needle) for stmt in node.body):
            return True
    return False


# The anonymous attempt and environment themselves (F2: shape, not mentions).
_OWNER_SHAPES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    _REPLAY_APPLY,
    # The isolated home keeps the user's own TLS paths resolvable (#7269 H2).
    (
        "src/apm_cli/core/ssh_origins.py",
        "isolate_home",
        ("_expand_inherited_paths(env, env.get('HOME') or os.path.expanduser('~'))",),
    ),
    (
        "src/apm_cli/deps/transport_selection.py",
        "_fence_ssh_port",
        ("anonymous_https_transport(dep_ref)", "use_token=False, anonymous=True"),
    ),
    # A lock row on an explicit port starts transport-unknown (G3-b); only a
    # recovered declaration clears it.
    (
        "src/apm_cli/deps/lockfile.py",
        "LockedDependency.to_dependency_ref",
        ("transport_unknown=self.port not in (None, 443) and self.source in (None, 'git')",),
    ),
    (
        "src/apm_cli/deps/host_backends.py",
        "anonymous_https_transport",
        ("ssh_derived_https_port(dep_ref)", "'transport_unknown'"),
    ),
    (
        "src/apm_cli/core/auth_chain.py",
        "attempt_git_env",
        ("anonymous_git_env(resolver, None)", "resolver.git_env_for_remote(ctx, remote_url)"),
    ),
    (
        "src/apm_cli/core/auth_chain.py",
        "anonymous_git_env",
        (
            "suppress_credential_helpers=True",
            "_clear_platform_token_env(env, remove=True)",
            "_inherit_ambient_github_tls(env)",
            "env.pop('NETRC', None)",
            "'http.extraheader', ''",
            "isolate_home(env)",
        ),
    ),
)


def _calls_name(function: ast.AST, name: str) -> bool:
    return any(
        isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == name
        for node in ast.walk(function)
    )


def _fenced_policy_first(function: ast.AST) -> bool:
    """git_transport_policy returns the anonymous policy before any other branch."""
    for statement in getattr(function, "body", []):
        if isinstance(statement, ast.If):
            return (
                isinstance(statement.test, ast.Call)
                and isinstance(statement.test.func, ast.Name)
                and statement.test.func.id == "is_ssh_origin"
                and "isolate_home=True" in ast.unparse(statement.body[-1])
                and "use_resolved_credentials=False" in ast.unparse(statement.body[-1])
            )
    return False


def _check_ssh_port_anonymous(provider: FactsProvider) -> tuple[Violation, ...]:
    findings: list[Violation] = []
    for path, qualname, name in _FENCE_EDGES:
        index = provider.tree_index(path)
        function = None if index is None else index.function(qualname)
        valid = function is not None and _calls_name(function, name)
        if valid and qualname == "git_transport_policy":
            valid = _fenced_policy_first(function)
        if valid:
            continue
        findings.append(
            violation(
                _ANONYMOUS_RULE_ID,
                path,
                f"{qualname} must call {name}: an HTTPS request to a port an ssh:// "
                "source declared goes anonymously, decided by the owner",
                line=getattr(function, "lineno", 1),
            )
        )
    clone = provider.tree_index("src/apm_cli/deps/clone_engine.py")
    execute = None if clone is None else clone.function("CloneEngine.execute")
    if execute is None or not _anonymous_env_first(execute):
        findings.append(
            violation(
                _ANONYMOUS_RULE_ID,
                "src/apm_cli/deps/clone_engine.py",
                "CloneEngine.execute._env_for must test `attempt.anonymous` before any other "
                "returning branch: later branches carry the host's access",
                line=getattr(execute, "lineno", 1),
            )
        )
    for path, qualname, test, needle in _CONSUMER_GUARDS:
        index = provider.tree_index(path)
        function = None if index is None else index.function(qualname)
        if function is not None and _guarded(function, test, needle):
            continue
        findings.append(
            violation(
                _ANONYMOUS_RULE_ID,
                path,
                f"{qualname} must keep `if {test}:`"
                + (f" -> {needle}" if needle else "")
                + ": a marked attempt goes anonymously",
                line=getattr(function, "lineno", 1),
            )
        )
    for path, qualname, needles in _OWNER_SHAPES:
        index = provider.tree_index(path)
        function = None if index is None else index.function(qualname)
        text = "" if function is None else ast.unparse(function)
        missing = [needle for needle in needles if needle not in text]
        if missing:
            findings.append(
                violation(
                    _ANONYMOUS_RULE_ID,
                    path,
                    f"{qualname} must keep {missing[0]!r}: the anonymous attempt sends "
                    "nothing configured for the host",
                    line=getattr(function, "lineno", 1),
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
            "Origins declared by ssh:// sources are noted at parse time and fenced by the "
            "Git credential policy and the auth-chain entry, so they go anonymously."
        ),
        check=_check_ssh_port_anonymous,
    ),
)
