"""One authority formatter for every outbound ``host[:port]`` (#7236).

``core/host_providers.url_authority`` is the only place an outbound URL's
authority is formatted: it splits ``host:port`` input, brackets an IPv6 host and
keeps the port, and keeps the host's case as written. A send site that writes ``f"{host}:{port}"`` (or appends
``f":{port}"``) itself drops the brackets of an IPv6 host and silently names
another origin.

The rule scans ``src/apm_cli`` for four needles: (a) an f-string value in URL
authority position (after ``scheme://`` or ``scheme://<user>@``) that is not
``url_authority(...)``, a name bound to it, or a parsed URL's own ``netloc``;
(b) ``f"{host}:{port}"`` or a leading ``f":{port}"``; (c) a ``+`` join with
``":"`` next to a host or port; (d) ``urlunsplit``/``urlunparse`` or
``_replace(netloc=...)`` with a netloc that is neither the owner's nor the parsed
URL's own. Strings that are not part of
an outbound URL (display and redaction labels, cache and memo keys, the
credential-helper host field, manifest serialisation, parse diagnostics) are
listed in ``_EXEMPT`` with their reason. The inventory may only shrink: an entry
whose function no longer formats an authority is reported as stale.
"""

from __future__ import annotations

import ast

from scripts.architecture_linter.checks.transport_platform_shared import GROUP, _src_python
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import violation
from scripts.architecture_linter.models import Rule, Violation

_RULE_ID = "transport-platform-url-authority-owner"
_OWNER = ("src/apm_cli/core/host_providers.py", "url_authority")

# (path, qualname) -> why the formatted string is not an outbound URL authority.
_EXEMPT: dict[tuple[str, str], str] = {
    ("src/apm_cli/cache/url_normalize.py", "normalize_repo_url"): "cache key normaliser",
    ("src/apm_cli/commands/auth.py", "token_page_url"): "browser hint printed to the user",
    ("src/apm_cli/commands/marketplace/check.py", "check"): "display label",
    ("src/apm_cli/core/auth.py", "AuthResolver.build_error_context"): "diagnostic text",
    ("src/apm_cli/core/auth.py", "HostInfo.display_name"): "display label",
    (
        "src/apm_cli/core/token_manager.py",
        "_format_credential_host",
    ): "git credential helper host field",
    ("src/apm_cli/deps/anonymous_ref_listing.py", "_proxy"): (
        "re-wraps the proxy setting as written for parsing"
    ),
    (
        "src/apm_cli/deps/download_strategies.py",
        "DownloadDelegate._build_unsupported_or_missing_error",
    ): "diagnostic text",
    ("src/apm_cli/deps/git_reference_resolver.py", "throttle_repository_key"): "memo key",
    ("src/apm_cli/deps/registry/auth.py", "_normalize_url_prefix"): "prefix match key",
    ("src/apm_cli/deps/registry_proxy.py", "proxy_origin"): "origin comparison key",
    ("src/apm_cli/deps/shared_clone_cache.py", "_safe_repository_log_label"): "log label",
    ("src/apm_cli/lens/readers/sources.py", "url_origin"): "origin comparison key",
    ("src/apm_cli/marketplace/output_mappers.py", "_codex_remote_url"): "manifest serialisation",
    ("src/apm_cli/marketplace/output_mappers.py", "_remote_source_url"): "manifest serialisation",
    (
        "src/apm_cli/marketplace/source_identity.py",
        "_parse_ssh_url",
    ): "re-wraps the URL text as written",
    ("src/apm_cli/marketplace/source_identity.py", "catalog_pin_identity"): "identity key",
    ("src/apm_cli/marketplace/source_identity.py", "marketplace_origin"): "origin identity key",
    (
        "src/apm_cli/marketplace/source_identity.py",
        "marketplace_policy_subject",
    ): "policy subject string",
    (
        "src/apm_cli/marketplace/source_identity.py",
        "parse_marketplace_source",
    ): "file:// path, no host",
    ("src/apm_cli/marketplace/subdir_migration.py", "_invalid_subdir"): "manifest serialisation",
    ("src/apm_cli/marketplace/yml_schema.py", "<module>"): "validation regex",
    (
        "src/apm_cli/models/dependency/identity.py",
        "build_dependency_unique_key",
    ): "dependency identity key",
    ("src/apm_cli/models/dependency/reference.py", "DependencyReference.__str__"): "display",
    (
        "src/apm_cli/models/dependency/reference.py",
        "DependencyReference._format_reference",
    ): "manifest and display form",
    (
        "src/apm_cli/models/dependency/reference.py",
        "DependencyReference._resolve_shorthand_to_parsed_url",
    ): "re-wraps the text as written for parsing",
    (
        "src/apm_cli/models/dependency/reference.py",
        "DependencyReference.get_identity",
    ): "identity key",
    (
        "src/apm_cli/models/dependency/reference.py",
        "DependencyReference.to_apm_yml_entry",
    ): "manifest serialisation",
    (
        "src/apm_cli/models/dependency/reference_support.py",
        "_split_web_url",
    ): "re-wraps the text as written for parsing",
    (
        "src/apm_cli/models/dependency/reference_support.py",
        "parse_ssh_url",
    ): "parse normalisation and diagnostics",
    ("src/apm_cli/policy/_gitlab.py", "_fetch_from_gitlab_repo"): "policy source label",
    ("src/apm_cli/policy/_gitlab.py", "_fetch_gitlab_contents"): "policy source label",
    ("src/apm_cli/policy/_gitlab.py", "_gitlab_source_label"): "policy source label",
    ("src/apm_cli/policy/discovery.py", "_fetch_ado_contents"): "policy source label",
    ("src/apm_cli/policy/discovery.py", "_fetch_from_ado_repo"): "policy source label",
    ("src/apm_cli/policy/discovery_support.py", "_redact_policy_ref"): "redaction label",
    ("src/apm_cli/utils/credential_rendering.py", "redact_url_userinfo"): "redaction",
    ("src/apm_cli/utils/credential_rendering.py", "shape_url"): "redacted display",
    ("src/apm_cli/utils/git_credential_origin.py", "_git_redirect_target"): "origin comparison key",
    ("src/apm_cli/utils/git_credential_origin.py", "_host_label"): "credential origin label",
    ("src/apm_cli/utils/git_env.py", "_http_config_scope"): "git config scope key",
    ("src/apm_cli/utils/git_env.py", "_redact_git_diagnostic_url"): "redaction",
    (
        "src/apm_cli/utils/github_host.py",
        "configured_github_host",
    ): "GITHUB_HOST normalisation (no IPv6 accepted)",
    (
        "src/apm_cli/utils/github_host.py",
        "format_github_gitlab_host_conflict_error",
    ): "diagnostic text",
    ("src/apm_cli/utils/http_credentials.py", "origin_label"): "diagnostic label",
    (
        "src/apm_cli/utils/http_credentials.py",
        "split_url_credentials",
    ): "strips userinfo from the parsed netloc",
}


def _is_owner_call(expr: ast.AST) -> bool:
    func = expr.func if isinstance(expr, ast.Call) else None
    return (isinstance(func, ast.Name) and func.id == "url_authority") or (
        isinstance(func, ast.Attribute) and func.attr == "url_authority"
    )


def _owner_bound(function: ast.AST) -> set[str]:
    """Names a function binds to a ``url_authority(...)`` result."""
    return {
        target.id
        for node in ast.walk(function)
        if isinstance(node, ast.Assign) and _is_owner_call(node.value)
        for target in node.targets
        if isinstance(target, ast.Name)
    }


def _admitted(expr: ast.AST, bound: set[str]) -> bool:
    """An authority from the owner, or a parsed URL's own netloc left unchanged."""
    return (
        _is_owner_call(expr)
        or (isinstance(expr, ast.Name) and expr.id in bound)
        or (isinstance(expr, ast.Attribute) and expr.attr == "netloc")
    )


def _formats_host_port(node: ast.JoinedStr) -> bool:
    """(b) ``{<host...>}:{<port...>}`` or a leading ``:{<port...>}`` in one f-string."""
    values = node.values
    for index, value in enumerate(values[:-1]):
        nxt = values[index + 1]
        if not (
            isinstance(value, ast.Constant)
            and isinstance(value.value, str)
            and value.value.endswith(":")
            and isinstance(nxt, ast.FormattedValue)
            and "port" in ast.unparse(nxt.value).lower()
        ):
            continue
        if index == 0 and value.value == ":":
            return True
        before = values[index - 1] if index else None
        if isinstance(before, ast.FormattedValue) and "host" in ast.unparse(before.value).lower():
            return True
    return False


def _url_authority_values(node: ast.JoinedStr) -> list[ast.AST]:
    """(a) What an f-string URL puts in authority position: after ``scheme://``, or
    after ``scheme://<user>@``."""
    values = node.values
    found: list[ast.AST] = []
    scheme = False
    for index, value in enumerate(values[:-1]):
        nxt = values[index + 1]
        if not isinstance(value, ast.Constant) or not isinstance(value.value, str):
            continue
        if value.value.endswith("://") and isinstance(nxt, ast.FormattedValue):
            scheme = True
            after = values[index + 2] if index + 2 < len(values) else None
            userinfo = (
                isinstance(after, ast.Constant)
                and isinstance(after.value, str)
                and after.value.startswith("@")
            )
            if not userinfo:
                found.append(nxt.value)
        elif value.value.endswith("://"):
            scheme = True
        elif scheme and value.value == "@" and isinstance(nxt, ast.FormattedValue):
            found.append(nxt.value)
    return found


def _colon_join(node: ast.BinOp) -> bool:
    """(c) ``... + ":" + ...`` next to a host or port name."""
    if not isinstance(node.op, ast.Add):
        return False
    sides = (node.left, node.right)
    if not any(isinstance(side, ast.Constant) and side.value == ":" for side in sides):
        return False
    text = ast.unparse(node).lower()
    return "host" in text or "port" in text


def _foreign_netloc(node: ast.Call, bound: set[str]) -> bool:
    """(d) ``urlunsplit``/``urlunparse`` or ``_replace(netloc=...)`` with a netloc that is
    neither the owner's nor the parsed URL's own."""
    func = node.func
    name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
    if name == "_replace":
        netloc = next((kw.value for kw in node.keywords if kw.arg == "netloc"), None)
        return netloc is not None and not _admitted(netloc, bound)
    if name in {"urlunsplit", "urlunparse"} and node.args:
        parts = node.args[0]
        if isinstance(parts, (ast.Tuple, ast.List)) and len(parts.elts) > 1:
            return not _admitted(parts.elts[1], bound)
        return False
    return False


def _findings(tree: ast.AST) -> list[tuple[str, int, str]]:
    """``(qualname, line, needle)`` of each authority formatted outside the owner."""
    found: list[tuple[str, int, str]] = []

    def visit(node: ast.AST, stack: list[str], bound: set[str]) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                visit(child, [*stack, child.name], bound | _owner_bound(child))
                continue
            if isinstance(child, ast.ClassDef):
                visit(child, [*stack, child.name], bound)
                continue
            qualname = ".".join(stack) or "<module>"
            if isinstance(child, ast.JoinedStr):
                if _formats_host_port(child):
                    found.append((qualname, child.lineno, "b"))
                if any(not _admitted(e, bound) for e in _url_authority_values(child)):
                    found.append((qualname, child.lineno, "a"))
            elif isinstance(child, ast.BinOp) and _colon_join(child):
                found.append((qualname, child.lineno, "c"))
            elif isinstance(child, ast.Call) and _foreign_netloc(child, bound):
                found.append((qualname, child.lineno, "d"))
            visit(child, stack, bound)

    visit(tree, [], set())
    return found


def _check_url_authority_owner(provider: FactsProvider) -> tuple[Violation, ...]:
    findings: list[Violation] = []
    seen: set[tuple[str, str]] = set()
    for path in _src_python(provider):
        index = provider.tree_index(path)
        if index is None or index.root is None:
            continue
        for qualname, line, needle in _findings(index.root):
            key = (path, qualname)
            if key == _OWNER:
                continue
            if key in _EXEMPT:
                seen.add(key)
                continue
            findings.append(
                violation(
                    _RULE_ID,
                    path,
                    f"{qualname} builds a URL authority itself ({needle}); format an outbound "
                    "host[:port] with core.host_providers.url_authority",
                    line=line,
                )
            )
    for path, qualname in sorted(set(_EXEMPT) - seen):
        findings.append(
            violation(
                _RULE_ID,
                path,
                f"stale exemption {qualname}: it no longer builds an authority; remove it "
                "from the inventory (the inventory only shrinks)",
                line=1,
            )
        )
    return tuple(findings)


RULES: tuple[Rule, ...] = (
    Rule(
        id=_RULE_ID,
        group=GROUP,
        guard_ids=(_RULE_ID,),
        description=(
            "Every outbound host[:port] is formatted by core.host_providers.url_authority; "
            "other host:port strings are an exempt, shrink-only inventory."
        ),
        check=_check_url_authority_owner,
    ),
)
