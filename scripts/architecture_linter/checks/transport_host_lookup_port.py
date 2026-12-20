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
# Closed world: every port these modules send to is an HTTPS API port.
_HTTPS_API_MODULES = frozenset(
    {
        "src/apm_cli/deps/github_downloader_validation.py",
        "src/apm_cli/marketplace/audit.py",
    }
)
_SOURCES = frozenset({"dep_ref", "marketplace_source", "source", "ref", "ssh_ref"})


def _check_https_api_port(provider: FactsProvider) -> tuple[Violation, ...]:
    findings: list[Violation] = []
    for path in sorted(_HTTPS_API_MODULES):
        index = provider.tree_index(path)
        if index is None or index.root is None:
            continue
        for node in ast.walk(index.root):
            if (
                isinstance(node, ast.Attribute)
                and node.attr == "port"
                and isinstance(node.value, ast.Name)
                and node.value.id in _SOURCES
            ):
                findings.append(
                    violation(
                        _HTTPS_RULE_ID,
                        path,
                        f"{node.value.id}.port may be an SSH port; an HTTPS API call reads "
                        f"{node.value.id}.https_port (or https_api_reference)",
                        line=node.lineno,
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
)
