"""One authority formatter for every outbound ``host[:port]`` (#7236).

``core/host_providers.url_authority`` is the only place an outbound URL's
authority is formatted: it splits ``host:port`` input, brackets an IPv6 host and
keeps the port. A send site that writes ``f"{host}:{port}"`` (or appends
``f":{port}"``) itself drops the brackets of an IPv6 host and silently names
another origin.

The rule scans ``src/apm_cli`` for those f-strings. Strings that are not part of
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
    ("src/apm_cli/core/auth.py", "HostInfo.display_name"): "display label",
    ("src/apm_cli/core/token_manager.py", "_format_credential_host"): (
        "git credential helper host field"
    ),
    ("src/apm_cli/deps/anonymous_ref_listing.py", "_proxy"): "proxy setting, not an origin",
    ("src/apm_cli/deps/git_reference_resolver.py", "throttle_repository_key"): "memo key",
    ("src/apm_cli/deps/registry/auth.py", "_normalize_url_prefix"): "prefix match key",
    ("src/apm_cli/deps/shared_clone_cache.py", "_safe_repository_log_label"): "log label",
    ("src/apm_cli/marketplace/source_identity.py", "catalog_pin_identity"): "identity key",
    ("src/apm_cli/models/dependency/identity.py", "build_dependency_unique_key"): (
        "dependency identity key"
    ),
    ("src/apm_cli/models/dependency/reference.py", "DependencyReference._format_reference"): (
        "manifest and display form"
    ),
    ("src/apm_cli/models/dependency/reference.py", "DependencyReference.get_identity"): (
        "identity key"
    ),
    ("src/apm_cli/models/dependency/reference.py", "DependencyReference.to_apm_yml_entry"): (
        "manifest serialisation"
    ),
    ("src/apm_cli/models/dependency/reference.py", "DependencyReference.__str__"): "display",
    ("src/apm_cli/models/dependency/reference_support.py", "parse_ssh_url"): (
        "parse normalisation and diagnostics"
    ),
    ("src/apm_cli/policy/_gitlab.py", "_gitlab_source_label"): "policy source label",
    ("src/apm_cli/policy/_gitlab.py", "_fetch_from_gitlab_repo"): "policy source label",
    ("src/apm_cli/policy/_gitlab.py", "_fetch_gitlab_contents"): "policy source label",
    ("src/apm_cli/policy/discovery.py", "_fetch_from_ado_repo"): "policy source label",
    ("src/apm_cli/policy/discovery.py", "_fetch_ado_contents"): "policy source label",
    ("src/apm_cli/policy/discovery_support.py", "_redact_policy_ref"): "redaction label",
    ("src/apm_cli/utils/credential_rendering.py", "redact_url_userinfo"): "redaction",
    ("src/apm_cli/utils/git_credential_origin.py", "_host_label"): "credential origin label",
    ("src/apm_cli/utils/git_env.py", "_redact_git_diagnostic_url"): "redaction",
    ("src/apm_cli/utils/github_host.py", "configured_github_host"): (
        "GITHUB_HOST normalisation (no IPv6 accepted)"
    ),
    ("src/apm_cli/utils/http_credentials.py", "origin_label"): "diagnostic label",
}


def _formats_authority(node: ast.JoinedStr) -> bool:
    """``{<host...>}:{<port...>}`` or a leading ``:{<port...>}`` inside one f-string."""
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


def _qualnames(tree: ast.AST) -> dict[int, str]:
    names: dict[int, str] = {}

    def walk(node: ast.AST, stack: list[str]) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                walk(child, [*stack, child.name])
                continue
            for inner in ast.walk(child):
                if isinstance(inner, ast.JoinedStr):
                    names.setdefault(id(inner), ".".join(stack) or "<module>")
            walk(child, stack)

    walk(tree, [])
    return names


def _check_url_authority_owner(provider: FactsProvider) -> tuple[Violation, ...]:
    findings: list[Violation] = []
    seen: set[tuple[str, str]] = set()
    for path in _src_python(provider):
        index = provider.tree_index(path)
        if index is None or index.root is None:
            continue
        names = _qualnames(index.root)
        for node in ast.walk(index.root):
            if not isinstance(node, ast.JoinedStr) or not _formats_authority(node):
                continue
            key = (path, names.get(id(node), "<module>"))
            if key == _OWNER:
                continue
            if key in _EXEMPT:
                seen.add(key)
                continue
            findings.append(
                violation(
                    _RULE_ID,
                    path,
                    f"{key[1]} formats host:port itself; build an outbound URL's authority "
                    "with core.host_providers.url_authority (IPv6 brackets, the port)",
                    line=node.lineno,
                )
            )
    for path, qualname in sorted(set(_EXEMPT) - seen):
        findings.append(
            violation(
                _RULE_ID,
                path,
                f"stale exemption {qualname}: it no longer formats host:port; "
                "remove it from the inventory (the inventory only shrinks)",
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
