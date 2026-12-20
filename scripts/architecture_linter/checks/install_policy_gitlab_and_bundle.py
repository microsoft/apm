"""GitLab-adapter, local-bundle, require-hashes, and winner-selection install
policy analyzers.

Ports five guard-less semantic rules (AC3 policy authorities / AC4 declared
intent).
"""

from __future__ import annotations

import ast
import re
from collections.abc import Sequence

from scripts.architecture_linter.checks.install_policy_shared import (
    _APM_RESOLVER,
    _ELSE_TERMINATOR,
    _POLICY_DISCOVERY,
    _banned,
    _configured,
    _count_re,
    _first_line,
    _indent_scoped_branch,
    _matches,
    _report,
    _require_all,
    _tree_python_paths,
)
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.models import Violation

RULE_GITLAB_ADAPTER = "install-deployment-gitlab-policy-adapter"


RULE_GITLAB_FACADE = "install-deployment-gitlab-facade-orchestration"


RULE_LOCAL_BUNDLE_PREFLIGHT = "install-deployment-local-bundle-policy-preflight"


RULE_REQUIRE_HASHES = "install-deployment-require-hashes-enforcement"


RULE_WINNER_SELECTION = "install-deployment-dependency-winner-selection"


RULE_REMOTE_ORIGIN_OWNER = "install-deployment-policy-remote-origin-owner"
RULE_REMOTE_READ_REUSE = "install-deployment-remote-read-reuse"


def _count_text(lines: Sequence[tuple[int, str]], needle: str) -> int:
    """Return how many lines contain `needle` (``grep -Fc``)."""
    return sum(1 for _, text in lines if needle in text)


_GITLAB_ADAPTER = "src/apm_cli/policy/_gitlab.py"


_POLICY_TREE = "src/apm_cli/policy/"


_GITLAB_ADAPTER_DEFS = re.compile(
    r"^def (_fetch_from_gitlab_repo|_fetch_gitlab_contents"
    r"|_gitlab_project_state_via_git|_fetch_gitlab_chain_parent|_fetch_gitlab_ancestry)\("
)


_GITLAB_FACADE_CALL = re.compile(
    r"_gitlab\._fetch_(from_gitlab_repo|gitlab_chain_parent|gitlab_ancestry)\("
)


_GITLAB_ADAPTER_DEF_COUNT = 5


_GITLAB_FACADE_CALL_COUNT = 2


def check_gitlab_policy_adapter(provider: FactsProvider) -> tuple[Violation, ...]:
    """GitLab policy discovery must route through policy/_gitlab.py."""
    rule_id = RULE_GITLAB_ADAPTER
    adapter, adapter_fail = _configured(provider, _GITLAB_ADAPTER, rule_id)
    facade, facade_fail = _configured(provider, _POLICY_DISCOVERY, rule_id)
    failures = [*adapter_fail, *facade_fail]
    if failures:
        return tuple(failures)

    findings: list[Violation] = []
    definitions = _count_re(adapter, _GITLAB_ADAPTER_DEFS)
    if definitions != _GITLAB_ADAPTER_DEF_COUNT:
        findings.append(
            _report(
                rule_id,
                _GITLAB_ADAPTER,
                "GitLab policy adapter must define exactly "
                f"{_GITLAB_ADAPTER_DEF_COUNT} fetch/state helpers (found {definitions})",
            )
        )
    facade_calls = _count_re(facade, _GITLAB_FACADE_CALL)
    if facade_calls != _GITLAB_FACADE_CALL_COUNT:
        findings.append(
            _report(
                rule_id,
                _POLICY_DISCOVERY,
                "Policy discovery must delegate to the GitLab adapter exactly "
                f"{_GITLAB_FACADE_CALL_COUNT} times (found {facade_calls})",
            )
        )
    findings.extend(
        _banned(
            provider,
            rule_id=rule_id,
            paths=_tree_python_paths(provider, _POLICY_TREE, excluded=(_GITLAB_ADAPTER,)),
            pattern=_GITLAB_ADAPTER_DEFS,
            message="Duplicate GitLab policy fetch helper; route through policy/_gitlab.py",
            configured=False,
            respect_exempt=True,
        )
    )
    return tuple(findings)


_REMOTE_ORIGIN_ARGV = re.compile(r'"remote",\s*"get-url",\s*"origin"')


_REMOTE_PARSER_DEFS = re.compile(
    r"^def (_remote_url_parts|_parse_remote_url|_git_remote_origin_url"
    r"|_extract_org_host_port_from_git_remote)\("
)


_REMOTE_PARSER_DEF_COUNT = 4


_REMOTE_ORIGIN_READ_COUNT = 1


# The origin a GitHub-family policy is fetched from, port included (#7236), and the
# ref built on it: one owner, so no caller drops the port again.
_POLICY_ORIGIN_DEFS = re.compile(
    r"^def (github_policy_origin|github_policy_host|remote_policy_origin"
    r"|github_policy_refs|github_policy_repo|extends_origin_crossed)\("
)
_POLICY_ORIGIN_DEF_COUNT = 6
_POLICY_REF_BUILD = re.compile(
    r'f"\{(?:leaf_host|host|prefix)\}(?:\{org\})?/|repo_ref\.split\("/"\)'
)
_POLICY_REF_BUILDERS = (
    "src/apm_cli/policy/discovery.py",
    "src/apm_cli/policy/discovery_support.py",
    "src/apm_cli/policy/_cached_candidates.py",
    "src/apm_cli/install/verdict_policy.py",
)


_REMOTE_MODULE = "src/apm_cli/policy/_remote.py"


# The process-scoped remote reuse is a closed seam: only the verified-state
# record's writer enters it, and the owner drops answers read before
# user code ran (#4977).
_REUSE_CALL = re.compile(r"\breuse_remote_reads\(")
_REUSE_CALLER = "src/apm_cli/install/verdict_record.py"
_REUSE_EPOCH = re.compile(r"\bforget_epoch\(\)")


def check_policy_remote_origin_owner(provider: FactsProvider) -> tuple[Violation, ...]:
    """Reading and parsing the project git remote for policy discovery has one owner.

    ``policy/_remote.py`` is the sole reader of ``git remote get-url origin`` and
    the sole home of the remote-URL splitter/parsers/identity extractor
    (``_remote_url_parts``, ``_parse_remote_url``, ``_git_remote_origin_url``,
    ``_extract_org_host_port_from_git_remote``). The owner MUST define all four,
    and no other module in the policy tree may re-read or re-parse the remote --
    either would reintroduce the double-read / divergent-parse the single-owner
    refactor removed (#2753).
    """
    rule_id = RULE_REMOTE_ORIGIN_OWNER
    owner, owner_fail = _configured(provider, _REMOTE_MODULE, rule_id)
    if owner_fail:
        return tuple(owner_fail)
    findings: list[Violation] = []
    definitions = _count_re(owner, _REMOTE_PARSER_DEFS)
    if definitions != _REMOTE_PARSER_DEF_COUNT:
        findings.append(
            _report(
                rule_id,
                _REMOTE_MODULE,
                "policy/_remote.py must define exactly "
                f"{_REMOTE_PARSER_DEF_COUNT} canonical git-remote read/parse helpers "
                f"(found {definitions})",
            )
        )
    origin_defs = _count_re(owner, _POLICY_ORIGIN_DEFS)
    if origin_defs != _POLICY_ORIGIN_DEF_COUNT:
        findings.append(
            _report(
                rule_id,
                _REMOTE_MODULE,
                f"policy/_remote.py must define the {_POLICY_ORIGIN_DEF_COUNT} policy origin "
                f"helpers (found {origin_defs})",
            )
        )
    origin_reads = _count_re(owner, _REMOTE_ORIGIN_ARGV)
    if origin_reads != _REMOTE_ORIGIN_READ_COUNT:
        findings.append(
            _report(
                rule_id,
                _REMOTE_MODULE,
                "policy/_remote.py must read the git remote origin exactly "
                f"{_REMOTE_ORIGIN_READ_COUNT} time via _git_remote_origin_url "
                f"(found {origin_reads} origin-read argv occurrences)",
            )
        )
    findings.extend(
        _banned(
            provider,
            rule_id=rule_id,
            paths=_tree_python_paths(provider, _POLICY_TREE, excluded=(_REMOTE_MODULE,)),
            pattern=_REMOTE_ORIGIN_ARGV,
            message="Read the git remote origin only via _remote.py::_git_remote_origin_url",
            configured=False,
            respect_exempt=True,
        )
    )
    findings.extend(
        _banned(
            provider,
            rule_id=rule_id,
            paths=_tree_python_paths(provider, _POLICY_TREE, excluded=(_REMOTE_MODULE,)),
            pattern=_REMOTE_PARSER_DEFS,
            message="Remote-URL split/parse owner is _remote.py; do not redefine these helpers",
            configured=False,
            respect_exempt=True,
        )
    )
    findings.extend(
        _banned(
            provider,
            rule_id=rule_id,
            paths=_tree_python_paths(provider, _POLICY_TREE, excluded=(_REMOTE_MODULE,)),
            pattern=_POLICY_ORIGIN_DEFS,
            message="The policy origin owner is _remote.py; do not redefine its helpers",
            configured=False,
            respect_exempt=True,
        )
    )
    findings.extend(
        _banned(
            provider,
            rule_id=rule_id,
            paths=_POLICY_REF_BUILDERS,
            pattern=_POLICY_REF_BUILD,
            message="Build and split policy refs only through _remote.py (github_policy_refs, "
            "github_policy_origin, github_policy_repo), so the port is kept (#7236)",
            configured=False,
            respect_exempt=True,
        )
    )
    return tuple(findings)


_GITLAB_BRANCH_START = re.compile(r"^[ \t]*elif is_gitlab_hostname\(host\):")


_NON_WHITESPACE = re.compile(r"[^\s]")


_GITLAB_ORCHESTRATION = re.compile(
    r"(_read_cache_entry|_write_cache|requests\.|AuthResolver|subprocess\.run"
    r"|_fetch_gitlab_contents|_gitlab_project_state_via_git)"
)


def check_gitlab_facade_orchestration(provider: FactsProvider) -> tuple[Violation, ...]:
    """GitLab policy cache and transport must remain in policy/_gitlab.py."""
    rule_id = RULE_GITLAB_FACADE
    lines, failures = _configured(provider, _POLICY_DISCOVERY, rule_id)
    if failures:
        return failures

    branch = _indent_scoped_branch(
        lines,
        start=_GITLAB_BRANCH_START,
        terminator=_ELSE_TERMINATOR,
        probe=_NON_WHITESPACE,
        include_start=False,
        restart_skips=True,
    )
    return tuple(
        _report(
            rule_id,
            _POLICY_DISCOVERY,
            "GitLab policy cache and transport must remain in policy/_gitlab.py; "
            "the facade branch must not orchestrate cache, transport, or auth",
            line,
            column,
        )
        for line, column in _matches(branch, _GITLAB_ORCHESTRATION, respect_exempt=False)
    )


_LOCAL_BUNDLE_HANDLER = "src/apm_cli/install/local_bundle_handler.py"
# Bundle installs reach the preflight through the shared bundle admission owner.
_BUNDLE_ADMISSION = "src/apm_cli/install/bundle_admission.py"


_LOCAL_BUNDLE_PREFLIGHT_NEEDLES = (
    "from ..policy.install_preflight import run_policy_preflight",
    "policy_fetch, _enforcement_active = run_policy_preflight(",
)


def _has_online_preflight(provider: FactsProvider) -> bool:
    """Return whether the sole canonical preflight call resolves policy online.

    A local bundle install resolves org policy as a package install does; a
    cache-only lookup reads a cold cache as "no policy" (#4027).
    """
    index = provider.tree_index(_BUNDLE_ADMISSION)
    if index is None:
        return False
    calls = tuple(
        node
        for node in index.nodes
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "run_policy_preflight"
        )
    )
    return len(calls) == 1 and not any(
        keyword.arg in ("cache_only", None) for keyword in calls[0].keywords
    )


def check_local_bundle_preflight(provider: FactsProvider) -> tuple[Violation, ...]:
    """Local bundle installs must route policy through install_preflight.py."""
    rule_id = RULE_LOCAL_BUNDLE_PREFLIGHT
    lines, failures = _configured(provider, _BUNDLE_ADMISSION, rule_id)
    handler_lines, handler_failures = _configured(provider, _LOCAL_BUNDLE_HANDLER, rule_id)
    if failures or handler_failures:
        return (*failures, *handler_failures)
    findings = list(
        _require_all(
            rule_id,
            _BUNDLE_ADMISSION,
            lines,
            _LOCAL_BUNDLE_PREFLIGHT_NEEDLES,
            "Local bundle installs must route policy through install_preflight.py",
        )
    )
    findings.extend(
        _require_all(
            rule_id,
            _LOCAL_BUNDLE_HANDLER,
            handler_lines,
            ("mcp_deps=bundle_mcp_deps",),
            "Local bundle installs must hand their MCP servers to the policy preflight",
        )
    )
    if not _has_online_preflight(provider):
        findings.append(
            _report(
                rule_id,
                _BUNDLE_ADMISSION,
                "Local bundle policy preflight must resolve org policy as package "
                "installs do, never cache-only",
            )
        )
    return tuple(findings)


_INSTALL_PIPELINE = "src/apm_cli/install/pipeline.py"


_POLICY_CHECKS = "src/apm_cli/policy/policy_checks.py"


_REQUIRE_HASHES = re.compile(r"policy(\.security\.integrity)?\.require_hashes")


def check_require_hashes_enforcement(provider: FactsProvider) -> tuple[Violation, ...]:
    """require_hashes enforcement must route through install/integrity.py."""
    return tuple(
        _banned(
            provider,
            rule_id=RULE_REQUIRE_HASHES,
            paths=(_INSTALL_PIPELINE, _LOCAL_BUNDLE_HANDLER, _BUNDLE_ADMISSION, _POLICY_CHECKS),
            pattern=_REQUIRE_HASHES,
            message=(
                "require_hashes enforcement must route through install/integrity.py, "
                "not be re-read from policy here"
            ),
            respect_exempt=True,
        )
    )


_WINNER_LOCALS = re.compile(r"download_winners|level_winners|seen_keys|nodes_at_depth\.sort")


_WINNER_SELECTOR_CALL = "_select_dependency_winners("


_WINNER_SELECTOR_CALL_COUNT = 3


def check_dependency_winner_selection(provider: FactsProvider) -> tuple[Violation, ...]:
    """Dependency ref winner selection must use one shared helper."""
    rule_id = RULE_WINNER_SELECTION
    lines, failures = _configured(provider, _APM_RESOLVER, rule_id)
    if failures:
        return failures

    findings: list[Violation] = [
        _report(
            rule_id,
            _APM_RESOLVER,
            "Dependency ref winner selection must use one helper, not local "
            "winner/seen-key bookkeeping",
            line,
            column,
        )
        for line, column in _matches(lines, _WINNER_LOCALS, respect_exempt=True)
    ]
    calls = _count_text(lines, _WINNER_SELECTOR_CALL)
    if calls != _WINNER_SELECTOR_CALL_COUNT:
        findings.append(
            _report(
                rule_id,
                _APM_RESOLVER,
                "Dependency dispatch and flattening must share _select_dependency_winners "
                f"(expected {_WINNER_SELECTOR_CALL_COUNT} call sites, found {calls})",
                _first_line(lines, _WINNER_SELECTOR_CALL),
            )
        )
    return tuple(findings)


def check_remote_read_reuse(provider: FactsProvider) -> tuple[Violation, ...]:
    """The process-scoped remote-read reuse is a closed seam (#4977).

    Only the verified-state record's writer (install/verdict_record.py) may
    enter ``reuse_remote_reads``, and the owner must drop an answer read
    before user code ran (``core/invocation_memo.forget_epoch``).
    """
    rule_id = RULE_REMOTE_READ_REUSE
    owner, owner_fail = _configured(provider, _REMOTE_MODULE, rule_id)
    if owner_fail:
        return tuple(owner_fail)
    findings: list[Violation] = []
    if _count_re(owner, _REUSE_EPOCH) < 1:
        findings.append(
            _report(
                rule_id,
                _REMOTE_MODULE,
                "policy/_remote.py must drop a reused remote read once user code ran "
                "(core/invocation_memo.forget_epoch)",
            )
        )
    findings.extend(
        _banned(
            provider,
            rule_id=rule_id,
            paths=_tree_python_paths(
                provider, "src/apm_cli/", excluded=(_REMOTE_MODULE, _REUSE_CALLER)
            ),
            pattern=_REUSE_CALL,
            message="Only install/verdict_record.py may reuse a remote read",
            configured=False,
            respect_exempt=False,
        )
    )
    return tuple(findings)
