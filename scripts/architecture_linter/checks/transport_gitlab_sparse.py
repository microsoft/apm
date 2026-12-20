"""Executable ownership edges for the bounded GitLab sparse-fetch consumer."""

from __future__ import annotations

import ast

from scripts.architecture_linter.checks.python_semantics import assignments_to
from scripts.architecture_linter.checks.transport_platform_shared import GROUP
from scripts.architecture_linter.checks.tree_index import TreeIndex
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.models import Rule, Violation

RULE_ID = "transport-platform-gitlab-sparse-plan"
_CONSUMER = "src/apm_cli/deps/download_strategies.py"
_OWNER = "src/apm_cli/deps/transport_selection.py"


def _expr(node: ast.AST | None) -> str:
    """Compare executable expressions, never comments or source substrings."""
    return "" if node is None else ast.unparse(node)


def _calls(index: TreeIndex, scope: ast.AST, target: str) -> tuple[ast.Call, ...]:
    return tuple(
        node
        for node in index.own_scope(scope)
        if isinstance(node, ast.Call) and _expr(node.func) == target
    )


def _binding(index: TreeIndex, scope: ast.AST, name: str) -> ast.AST | None:
    bindings = assignments_to(index, scope, name)
    return bindings[0].value if len(bindings) == 1 else None


def _keywords(call: ast.Call) -> dict[str, str]:
    return {item.arg: _expr(item.value) for item in call.keywords if item.arg is not None}


def check_gitlab_prepared_remote(provider: FactsProvider, rule_id: str) -> tuple[Violation, ...]:
    """Share tokenless construction and prepared-callback evidence with auth guards."""
    index = provider.tree_index(_CONSUMER)
    method = None if index is None else index.function("DownloadDelegate.download_gitlab_file")
    executor = (
        None if index is None else index.function("DownloadDelegate._download_gitlab_file_via_git")
    )
    valid = False
    if (
        index is not None
        and isinstance(method, ast.FunctionDef)
        and isinstance(executor, ast.FunctionDef)
    ):
        builders = _calls(index, method, "self.build_repo_url")
        constructors = [
            node
            for node in index.own_scope(executor)
            if isinstance(node, ast.Call) and "build_repo_url_fn" in _keywords(node)
        ]
        if len(constructors) == 1:
            callback = index.function(
                "DownloadDelegate._download_gitlab_file_via_git."
                + _keywords(constructors[0])["build_repo_url_fn"]
            )
            valid = (
                bool(builders)
                and all("token" not in _keywords(call) for call in builders)
                and isinstance(callback, ast.FunctionDef)
                and len(callback.body) == 1
                and isinstance(callback.body[0], ast.Return)
                and _expr(callback.body[0].value) == "requested_url"
                and _keywords(constructors[0]).get("git_env") == "git_env"
            )
    if valid:
        return ()
    return (
        Violation(
            rule_id,
            _CONSUMER,
            getattr(executor, "lineno", 1),
            1,
            "GitLab sparse transport must preserve the prepared URL callback ownership "
            "edge and keep managed credentials out of every constructed remote URL",
        ),
    )


_SELECT = "self._host._transport_selector.select"
_RESOLVE_SUFFIXES = (".resolve", ".resolve_for_remote", ".try_with_fallback")


def _resolutions(index: TreeIndex, scope: ast.AST) -> list[ast.Call]:
    """Every credential resolution an own scope performs, whatever the receiver."""
    return [
        node
        for node in index.own_scope(scope)
        if isinstance(node, ast.Call) and _expr(node.func).endswith(_RESOLVE_SUFFIXES)
    ]


def _top_index(index: TreeIndex, function: ast.FunctionDef, node: ast.AST) -> int:
    """Return the position of the top-level statement executing `node`, or -1."""
    for position, statement in enumerate(function.body):
        if node in index.walk(statement):
            return position
    return -1


_ANONYMOUS = "attempt.scheme == 'https' and ssh_derived_https_port(dep_ref)"
_ANONYMOUS_ENV = (
    "self._host._build_noninteractive_git_env(preserve_config_isolation=True, "
    "suppress_credential_helpers=True)"
)


def _anonymous_attempt(index: TreeIndex, method: ast.FunctionDef) -> bool:
    """An HTTPS attempt on an SSH-derived port goes anonymously (#7253)."""
    return _expr(_binding(index, method, "anonymous")) == _ANONYMOUS


def _without_anonymous(node: ast.AST | None, anonymous_branch: str) -> ast.AST | None:
    """The attempt's own expression under the ``X if anonymous else ...`` guard."""
    if (
        isinstance(node, ast.IfExp)
        and _expr(node.test) == "anonymous"
        and _expr(node.body) == anonymous_branch
    ):
        return node.orelse
    return None


def _anonymous_plan(index: TreeIndex, method: ast.FunctionDef, loops: list[ast.For]) -> bool:
    """One selector plan, token-first only for an env-selected token, runs every download."""
    selects = _calls(index, method, _SELECT)
    plan = _binding(index, method, "plan")
    return (
        len(selects) == 1
        and plan is selects[0]
        and _expr(_binding(index, method, "env_token_first"))
        == "resolver.has_env_credential(host_info)"
        and _keywords(plan).get("candidate_url") == "candidate_url"
        and _keywords(plan).get("allow_fallback") == "self._host._allow_fallback"
        and _keywords(plan).get("has_token") == "env_token_first"
        and not assignments_to(index, method, "anonymous_plan")
        and len(loops) == 1
    )


def _lazy_attempt_credential(index: TreeIndex, method: ast.FunctionDef) -> bool:
    """Only a token attempt resolves, for its own effective origin (#5672)."""
    attempt_ctx = _without_anonymous(_binding(index, method, "attempt_ctx"), "None")
    if not isinstance(attempt_ctx, ast.IfExp) or not _anonymous_attempt(index, method):
        return False
    resolve = attempt_ctx.body
    return (
        _expr(attempt_ctx.test) == "attempt.use_token"
        and _expr(attempt_ctx.orelse) == "None"
        and isinstance(resolve, ast.Call)
        and _expr(resolve.func) == "resolver.resolve_for_remote"
        and tuple(map(_expr, resolve.args[:2])) == ("host", "effective_url")
        and _resolutions(index, method) == [resolve]
    )


def _challenge_escalation(index: TreeIndex, method: ast.FunctionDef, loop: ast.For) -> bool:
    """A failed anonymous attempt escalates once, in the executed plan's handler."""
    calls = _calls(index, method, "self._gitlab_escalate")
    escalated = assignments_to(index, method, "escalated")
    if len(calls) != 1 or len(escalated) != 2 or _expr(escalated[0].value) != "env_token_first":
        return False
    assign = index.parent(calls[0])
    gate = None if assign is None else index.parent(assign)
    handler = None if gate is None else index.parent(gate)
    return (
        isinstance(assign, ast.Assign)
        and [_expr(target) for target in assign.targets] == ["(escalated, rest_token)"]
        and tuple(map(_expr, calls[0].args[1:4])) == ("plan", "attempt", "exc")
        and isinstance(gate, ast.If)
        and _expr(gate.test) == "not escalated and (not attempt.use_token) and (not anonymous)"
        and isinstance(handler, ast.ExceptHandler)
        and _expr(handler.type) == "GitFileTransportError"
        and handler in index.walk(loop)
    )


def _escalation_owner(index: TreeIndex) -> bool:
    """Classify first, resolve only on a non-throttle challenge, then append in place."""
    function = index.function("DownloadDelegate._gitlab_escalate")
    if not isinstance(function, ast.FunctionDef):
        return False
    classify = _calls(index, function, "classify_auth_outcome")
    resolves = _resolutions(index, function)
    selects = _calls(index, function, _SELECT)
    extends = _calls(index, function, "plan.attempts.extend")
    throttles = [
        position
        for position, statement in enumerate(function.body)
        if isinstance(statement, ast.If)
        and _expr(statement.test)
        == "outcome.kind is AuthOutcomeKind.THROTTLED or not outcome.is_auth_failure"
        and len(statement.body) == 1
        and isinstance(statement.body[0], ast.Return)
        and not statement.orelse
    ]
    if not (
        len(classify) == 1
        and len(resolves) == 1
        and len(selects) == 1
        and len(extends) == 1
        and len(throttles) == 1
    ):
        return False
    resolve = resolves[0]
    appended = extends[0].args[0] if len(extends[0].args) == 1 else None
    order = [
        _top_index(index, function, node) for node in (classify[0], resolve, selects[0], extends[0])
    ]
    return (
        _expr(resolve.func) == "self._host.auth_resolver.resolve_for_remote"
        and tuple(map(_expr, resolve.args[:2])) == ("host", "effective_url")
        and _keywords(classify[0]).get("anonymous_leg") == "True"
        and _keywords(selects[0]).get("has_token") == "True"
        and isinstance(appended, ast.GeneratorExp)
        and any("candidate.use_token" in _expr(test) for test in appended.generators[0].ifs)
        and -1 not in order
        and order[0] < throttles[0] < order[1] < order[2] <= order[3]
    )


def _rest_credential(index: TreeIndex, method: ast.FunctionDef, loop: ast.For) -> bool:
    """REST reuses the executed or escalated attempt credential and never resolves its own."""
    rest = index.function("DownloadDelegate._download_gitlab_file_via_rest")
    calls = _calls(index, method, "self._download_gitlab_file_via_rest")
    handoffs = [
        node
        for node in loop.body
        if isinstance(node, ast.If)
        and _expr(node.test) == "attempt_ctx is not None"
        and [_expr(item) for item in node.body] == ["rest_token = attempt_ctx.token"]
        and not node.orelse
    ]
    owner = index.function("DownloadDelegate._gitlab_rest_credential")
    challenged = index.function("DownloadDelegate._gitlab_rest_challenged")
    gates = (
        [
            node
            for node in index.own_scope(rest)
            if isinstance(node, ast.If)
            and _expr(node.test)
            == "token is None and escalate is not None "
            "and self._gitlab_rest_challenged(response, host_info)"
        ]
        if isinstance(rest, ast.FunctionDef)
        else []
    )
    classify = (
        _calls(index, challenged, "classify_auth_outcome")
        if isinstance(challenged, ast.FunctionDef)
        else ()
    )
    owner_resolves = _resolutions(index, owner) if isinstance(owner, ast.FunctionDef) else []
    return (
        isinstance(rest, ast.FunctionDef)
        and len(handoffs) == 1
        and len(calls) == 1
        and _keywords(calls[0]).get("escalate")
        == "None if escalated else partial(self._gitlab_rest_credential, dep_ref, rest_remote)"
        and len(gates) == 1
        and len(classify) == 1
        and _keywords(classify[0]).get("anonymous_leg") == "True"
        and _keywords(classify[0]).get("credential_presented") == "False"
        and len(owner_resolves) == 1
        and _expr(owner_resolves[0].func) == "self._host.auth_resolver.resolve_for_remote"
        and _expr(owner_resolves[0].args[1]) == "remote_url"
        and _keywords(calls[0]).get("token") == "rest_token"
        and not _resolutions(index, rest)
    )


def _rest_gate(index: TreeIndex, method: ast.FunctionDef, loop: ast.For) -> bool:
    """Require authorization accumulated from executed attempts before REST."""
    bindings = assignments_to(index, method, "rest_eligible")
    if len(bindings) != 2 or _expr(bindings[0].value) != "False":
        return False
    update = bindings[1]
    value = update.value
    if not (
        isinstance(value, ast.BoolOp)
        and isinstance(value.op, ast.Or)
        and len(value.values) == 2
        and _expr(value.values[0]) == "rest_eligible"
        and _expr(value.values[1])
        == "not anonymous and self._gitlab_rest_eligible(effective_url, host_info.api_base)"
    ):
        return False
    handler = index.parent(update.node)
    if not (
        isinstance(handler, ast.ExceptHandler)
        and _expr(handler.type) == "GitFileTransportError"
        and handler in index.walk(loop)
    ):
        return False
    rest_calls = _calls(index, method, "self._download_gitlab_file_via_rest")
    gates = [
        statement
        for statement in method.body
        if isinstance(statement, ast.If) and _expr(statement.test) == "rest_eligible"
    ]
    return (
        len(rest_calls) == 1
        and len(gates) == 1
        and method.body.index(gates[0]) > method.body.index(loop)
        and any(rest_calls[0] in index.walk(statement) for statement in gates[0].body)
        and not gates[0].orelse
    )


def _check_gitlab_sparse_plan(provider: FactsProvider) -> tuple[Violation, ...]:
    """Defend selector, prepared remote, auth owner, and REST authorization edges."""
    index = provider.tree_index(_CONSUMER)
    owner = provider.tree_index(_OWNER)
    findings: list[Violation] = []

    def require(condition: bool, edge: str, node: ast.AST | None = None) -> None:
        if not condition:
            findings.append(
                Violation(
                    RULE_ID,
                    _CONSUMER,
                    getattr(node, "lineno", 1),
                    1,
                    f"GitLab sparse transport must preserve the {edge} ownership edge",
                )
            )

    if index is None or owner is None:
        require(False, "parseable transport policy")
        return tuple(findings)
    method = index.function("DownloadDelegate.download_gitlab_file")
    executor = index.function("DownloadDelegate._download_gitlab_file_via_git")
    require(
        owner.function("initial_transport_scheme") is not None
        and owner.function("TransportSelector.select") is not None,
        "transport-selection authority",
    )
    if not isinstance(method, ast.FunctionDef) or not isinstance(executor, ast.FunctionDef):
        require(False, "orchestrator and prepared-attempt executor")
        return tuple(findings)

    initial_calls = _calls(index, method, "initial_transport_scheme")
    candidate = _binding(index, method, "candidate_url")
    require(
        len(initial_calls) == 1
        and isinstance(candidate, ast.Call)
        and initial_calls[0] in index.walk(candidate)
        and "token" not in _keywords(candidate),
        "initial-scheme helper",
        method,
    )
    plan = _binding(index, method, "plan")
    loops = [
        node
        for node in method.body
        if isinstance(node, ast.For)
        and _expr(node.target) == "attempt"
        and _expr(node.iter) == "plan.attempts"
    ]
    require(
        isinstance(plan, ast.Call) and _anonymous_plan(index, method, loops),
        "anonymous-first selector plan execution",
        method,
    )
    git_env = _without_anonymous(_binding(index, method, "git_env"), _ANONYMOUS_ENV)
    require(
        _expr(_binding(index, method, "resolver")) == "self._host.auth_resolver"
        and isinstance(git_env, ast.IfExp)
        and _expr(git_env.test) == "attempt.use_token"
        and _expr(git_env.body) == "resolver.git_env_for_remote(attempt_ctx, effective_url)"
        and _expr(git_env.orelse)
        == "resolver.build_native_git_credential_env(host_info, effective_url)",
        "AuthResolver routing",
        method,
    )
    require(
        _lazy_attempt_credential(index, method),
        "lazy token-attempt credential",
        method,
    )
    require(
        len(loops) == 1
        and _challenge_escalation(index, method, loops[0])
        and _escalation_owner(index),
        "throttle-exempt challenge escalation",
        method,
    )
    prepared = _calls(index, method, "self._download_gitlab_file_via_git")
    require(
        len(prepared) == 1
        and len(loops) == 1
        and prepared[0] in index.walk(loops[0])
        and all(
            _keywords(prepared[0]).get(name) == name
            for name in ("requested_url", "effective_url", "git_env")
        ),
        "prepared attempt arguments",
        method,
    )
    findings.extend(check_gitlab_prepared_remote(provider, RULE_ID))
    require(
        len(loops) == 1 and _rest_gate(index, method, loops[0]),
        "executed HTTPS REST gate",
        method,
    )
    require(
        len(loops) == 1 and _rest_credential(index, method, loops[0]),
        "REST attempt credential",
        method,
    )
    return tuple(findings)


RULES = (
    Rule(
        id=RULE_ID,
        group=GROUP,
        guard_ids=(RULE_ID,),
        description=(
            "GitLab sparse fetch runs one selector plan, token-first only for an env-selected "
            "token, else anonymous-first with one challenge escalation, and gates REST."
        ),
        check=_check_gitlab_sparse_plan,
    ),
)
