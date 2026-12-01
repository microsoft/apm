"""One owner decides when an anonymous "not found" hides a private repository (#5672 R185).

``core/host_providers.HostProviderDescriptor.masks_private_as_not_found`` is
the single per-host fact: an anonymous 404 may hide a private repository on
GitHub-family, GitLab and generic hosts, while Azure DevOps answers with a
challenge, so its 404 is a real "not found" and never unlocks a credential.
``core/auth_outcome.classify_auth_outcome`` is its only reader, and applies it
only on a caller-declared anonymous leg (``anonymous_leg``) where no credential
was presented. ``AuthResolver.try_with_fallback`` declares that leg for every
host, so a masked 404 escalates once on any masking host. The retired
host-specific ``public_github_anonymous`` flag cannot return, and no call site
reads the provider fact itself.
"""

from __future__ import annotations

import ast
import re

from scripts.architecture_linter.checks.python_semantics import assignments_to
from scripts.architecture_linter.checks.transport_platform_shared import (
    GROUP,
    _count_checks,
    _forbid_scan,
    _src_python,
)
from scripts.architecture_linter.checks.tree_index import TreeIndex
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.models import Rule, Violation

RULE_ID = "transport-platform-private-not-found-owner"
_PROVIDERS = "src/apm_cli/core/host_providers.py"
_OUTCOME = "src/apm_cli/core/auth_outcome.py"
_AUTH = "src/apm_cli/core/auth.py"
_FLAG = "masks_private_as_not_found"
_RETIRED = re.compile(r"\bpublic_github_anonymous\b")
_READ = re.compile(rf"\b{_FLAG}\(")
_LEG = re.compile(r"\banonymous_leg=")
# Every anonymous-first leg that may escalate on a masked 404. The github.com
# legs keep their v0.39.2 behaviour; try_with_fallback covers every host.
# clone_engine's _unanswered_public_challenge is message-only and declares no
# leg: it reuses the injected public-github classifier for the D1 2(d) wording.
# download_strategies declares two: the Git escalation (_gitlab_escalate) and
# the anonymous REST challenge (_gitlab_rest_challenged, AUTH #5679 (2)).
_LEG_SITES = {
    _AUTH: 2,
    "src/apm_cli/deps/clone_engine.py": 1,
    "src/apm_cli/deps/download_strategies.py": 2,
    "src/apm_cli/deps/git_reference_resolver.py": 1,
}


def _expr(node: ast.AST | None) -> str:
    return "" if node is None else ast.unparse(node)


def _keywords(call: ast.Call) -> dict[str, str]:
    return {item.arg: _expr(item.value) for item in call.keywords if item.arg is not None}


def _provider_fact(index: TreeIndex) -> bool:
    """The descriptor carries the fact, and only Azure DevOps turns it off."""
    owner = index.function(_FLAG)
    fields = [
        node
        for node in index.walk(index.root)
        if isinstance(node, ast.ClassDef) and node.name == "HostProviderDescriptor"
    ]
    declared = len(fields) == 1 and any(
        isinstance(item, ast.AnnAssign)
        and _expr(item.target) == _FLAG
        and _expr(item.annotation) == "bool"
        and _expr(item.value) == "True"
        for item in fields[0].body
    )
    descriptors = [
        _keywords(node)
        for node in index.walk(index.root)
        if isinstance(node, ast.Call) and _expr(node.func) == "HostProviderDescriptor"
    ]
    overrides = {item.get("kind"): item[_FLAG] for item in descriptors if _FLAG in item}
    return (
        isinstance(owner, ast.FunctionDef)
        and declared
        and "'ado'" in {item.get("kind") for item in descriptors}
        and overrides == {"'ado'": "False"}
    )


def _classifier_read(index: TreeIndex) -> bool:
    """classify_auth_outcome reads the fact once, gated by the declared anonymous leg."""
    function = index.function("classify_auth_outcome")
    if not isinstance(function, ast.FunctionDef):
        return False
    reads = [
        node
        for node in index.own_scope(function)
        if isinstance(node, ast.Call) and _expr(node.func) == _FLAG
    ]
    masked = assignments_to(index, function, "masked")
    params = {arg.arg for arg in function.args.kwonlyargs}
    return (
        "anonymous_leg" in params
        and len(reads) == 1
        and len(masked) == 1
        and _expr(masked[0].value)
        == f"anonymous_leg and (not credential_presented) and {_FLAG}(kind_name)"
    )


def _escalation_leg(index: TreeIndex) -> bool:
    """try_with_fallback declares the anonymous leg for every host class."""
    function = index.function("AuthResolver.try_with_fallback._escalates")
    if not isinstance(function, ast.FunctionDef):
        return False
    calls = [
        node
        for node in index.own_scope(function)
        if isinstance(node, ast.Call) and _expr(node.func) == "classify_auth_outcome"
    ]
    return (
        len(calls) == 1
        and _keywords(calls[0]).get("anonymous_leg") == "attempt_unauthenticated and (not token)"
        and _keywords(calls[0]).get("credential_presented") == "bool(token)"
    )


def _check_private_not_found_owner(provider: FactsProvider) -> tuple[Violation, ...]:
    inventory = frozenset(provider.inventory)
    findings: list[Violation] = []
    for path, edge, holds in (
        (_PROVIDERS, "host provider masks_private_as_not_found fact", _provider_fact),
        (_OUTCOME, "classify_auth_outcome anonymous-leg read", _classifier_read),
        (_AUTH, "try_with_fallback anonymous-leg declaration", _escalation_leg),
    ):
        index = provider.tree_index(path)
        if index is None or not holds(index):
            findings.append(
                Violation(
                    RULE_ID,
                    path,
                    1,
                    1,
                    f"Masked not-found must preserve the {edge} ownership edge",
                )
            )
    for path, count in _LEG_SITES.items():
        findings.extend(
            _count_checks(
                provider,
                inventory,
                RULE_ID,
                path,
                (("re", _LEG.pattern, count, "eq"),),
                "anonymous_leg is declared only by the registered anonymous-first legs",
            )
        )
    findings.extend(
        _forbid_scan(
            provider,
            inventory,
            RULE_ID,
            _src_python(provider, exclude=set(_LEG_SITES)),
            _LEG,
            "only a registered anonymous-first leg declares anonymous_leg; a new one "
            "needs an AUTH ruling and a _LEG_SITES entry",
            exempt=False,
        )
    )
    findings.extend(
        _forbid_scan(
            provider,
            inventory,
            RULE_ID,
            _src_python(provider, exclude=set()),
            _RETIRED,
            "the host-specific public_github_anonymous flag is retired; pass anonymous_leg "
            "and let the host provider's masks_private_as_not_found decide",
            exempt=False,
        )
    )
    findings.extend(
        _forbid_scan(
            provider,
            inventory,
            RULE_ID,
            _src_python(provider, exclude={_PROVIDERS, _OUTCOME}),
            _READ,
            "only classify_auth_outcome reads masks_private_as_not_found; call sites "
            "classify through it instead of checking a 404 themselves",
            exempt=False,
        )
    )
    return tuple(findings)


RULES: tuple[Rule, ...] = (
    Rule(
        id=RULE_ID,
        group=GROUP,
        guard_ids=(RULE_ID,),
        description=(
            "Only classify_auth_outcome reads the host provider's masks_private_as_not_found, "
            "and only on an anonymous leg that try_with_fallback declares for every host."
        ),
        check=_check_private_not_found_owner,
    ),
)

COLLECTORS: tuple[object, ...] = ()

__all__ = ["COLLECTORS", "RULES"]
