"""Git network commands stay on the dependency's own host, credential or not.

Owner: ``utils/git_credential_origin.py`` decides what a git request does when
the server moves the repository (one retry on the same scheme, host and port;
refuse any other host). ``utils/git_env.py`` sets ``http.followRedirects=false``
on every HTTP(S) network git env, with or without an APM-managed credential
(#6024 D1): a credential-free listing that followed a move could vouch for a
commit another host serves.

* The git env owner emits the setting for every HTTP(S) network env, and no
  other source file names ``followRedirects``.
* The owner judges every move, not only a credentialed one.
* Every source file that runs ``git ls-remote``, ``clone`` or ``fetch`` with a
  network env calls the credential-origin owner, unless it is in the frozen,
  reasoned inventory below.
"""

from __future__ import annotations

import re
from collections.abc import Mapping

from scripts.architecture_linter.checks.transport_platform_shared import (
    GROUP,
    _count_checks,
    _forbid_scan,
    _src_python,
)
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import violation
from scripts.architecture_linter.models import Rule, Violation

_RULE_ID = "transport-platform-git-credential-origin"
_ROUTING_GUARD = "transport-platform-git-credential-origin-routing"
_OWNER = "src/apm_cli/utils/git_credential_origin.py"
_GIT_ENV = "src/apm_cli/utils/git_env.py"

_CODE_LINE = r"^(?!\s*#)"
_NETWORK_SUBCOMMAND = re.compile(_CODE_LINE + r""".*["'](?:ls-remote|clone|fetch)["']""")
_NETWORK_ENV = re.compile(
    _CODE_LINE
    + r".*\b(?:git_network_env|git_clone_env|clone_git_worktree|init_git_remote_worktree)\("
)
_ROUTED = re.compile(
    r"\b(?:run_moved_once|run_origin_moved_once|moved_on_credential_origin|"
    r"run_on_credential_origin|_credential_origin_move)\("
)
_FOLLOW_REDIRECTS = re.compile(_CODE_LINE + r".*followRedirects")

# Frozen inventory: files that run network git without calling the owner.
_UNROUTED_EXEMPT: Mapping[str, str] = {
    _GIT_ENV: "owner of the git primitives the credential-origin owner wraps",
    "src/apm_cli/deps/anonymous_ref_listing.py": (
        "in-process listing is origin-bounded (max_hops=0, redirect -> git fallback); "
        "its git listing goes through git_remote_refs"
    ),
    "src/apm_cli/deps/bare_cache.py": (
        "every network action runs inside CloneEngine's attempt runner, which calls the owner"
    ),
}


def _routing_findings(provider: FactsProvider, paths: tuple[str, ...]) -> list[Violation]:
    findings: list[Violation] = []
    for path in paths:
        if path in _UNROUTED_EXEMPT or path == _OWNER:
            continue
        lines, error = provider.lexical_lines(path)
        if error is not None:
            findings.append(violation(_RULE_ID, path, f"required source unavailable: {error}"))
            continue
        spawns = any(_NETWORK_SUBCOMMAND.search(line) for line in lines)
        network = any(_NETWORK_ENV.search(line) for line in lines)
        if spawns and network and not any(_ROUTED.search(line) for line in lines):
            findings.append(
                violation(
                    _RULE_ID,
                    path,
                    "network git with a credential must run through "
                    "utils/git_credential_origin.py (run_moved_once / run_origin_moved_once)",
                )
            )
    return findings


def _check_git_credential_origin(provider: FactsProvider) -> tuple[Violation, ...]:
    """Keep credentialed git on its origin through one owner."""
    inventory = frozenset(provider.inventory)
    findings: list[Violation] = []
    findings.extend(
        _count_checks(
            provider,
            inventory,
            _RULE_ID,
            _GIT_ENV,
            (
                ("sub", '_NO_REDIRECTS = ("http.followRedirects", "false")', 1, "eq"),
                (
                    "sub",
                    'retained.extend((_NO_REDIRECTS, (f"http.{redirect_scope}.followRedirects", "false")))',
                    1,
                    "eq",
                ),
                ("sub", "http_url=transport_url if retain_auth else None,", 1, "eq"),
            ),
            "an HTTP(S) git env, with or without a credential, must not follow redirects",
        )
    )
    findings.extend(
        _count_checks(
            provider,
            inventory,
            _RULE_ID,
            _OWNER,
            (
                ("sub", "def moved_on_credential_origin(", 1, "eq"),
                ("sub", "def git_remote_refs(", 1, "eq"),
                ("sub", "if _origin(target) != _origin(contacted)", 1, "eq"),
                ("sub", "if managed_authorization(env) is None", 0, "eq"),
            ),
            "the credential-origin owner must refuse a move to another origin",
        )
    )
    findings.extend(
        _forbid_scan(
            provider,
            inventory,
            _RULE_ID,
            _src_python(provider, exclude={_GIT_ENV, _OWNER}),
            _FOLLOW_REDIRECTS,
            "Only utils/git_env.py may set git's followRedirects",
            exempt=True,
        )
    )
    paths = tuple(path for path in _src_python(provider, exclude=set()) if path in inventory)
    findings.extend(_routing_findings(provider, paths))
    return tuple(findings)


RULES: tuple[Rule, ...] = (
    Rule(
        id=_RULE_ID,
        group=GROUP,
        guard_ids=(_RULE_ID, _ROUTING_GUARD),
        description="Credentialed git network commands stay on the dependency's own host.",
        check=_check_git_credential_origin,
    ),
)

COLLECTORS: tuple[object, ...] = ()

__all__ = ["COLLECTORS", "RULES"]
