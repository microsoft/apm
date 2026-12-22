"""Explicit ``--policy`` source ownership guard (#1925).

``policy/explicit_source.py`` owns the per-invocation explicit policy source
and its tighten-only composition with discovered policy. Discovery composes
through it exactly once; only the ``apm install`` / ``apm update`` ``--policy``
option (commands/_helpers.py) binds the source; nothing else reads it. Audit's
replacing ``--policy`` (#7192) is bound only by ``apm audit --ci`` and reaches
every reader through the one ``with_replacing_selection`` hook on discovery.
"""

from __future__ import annotations

import re

from scripts.architecture_linter.checks.install_policy_shared import (
    _POLICY_DISCOVERY,
    _banned,
    _configured,
    _count_re,
    _report,
    _tree_python_paths,
)
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.models import Violation

RULE_EXPLICIT_POLICY_SOURCE = "install-deployment-explicit-policy-source-owner"
RULE_USER_POLICY_SOURCE_SCOPE = "install-deployment-user-policy-source-scope"

_OWNER = "src/apm_cli/policy/explicit_source.py"
_SCOPE_OPENERS = ("src/apm_cli/commands/_helpers.py",)
_SOURCE_TREE = "src/apm_cli/"
_COMPOSE_CALL = re.compile(r"\bcompose_explicit_policy\(")
_ACTIVE_READ = re.compile(r"\bactive_explicit_policy_source\(")
_SCOPE_OPEN = re.compile(r"\bexplicit_policy_scope\(")
_MERGE_CALL = re.compile(r"\binheritance\.merge_policies\(discovered\.policy, explicit\.policy\)")
_AUDIT = "src/apm_cli/commands/audit.py"
_REPLACING_HOOK = re.compile(r"^@with_replacing_selection\s*$")
_REPLACING_USE = re.compile(r"\bwith_replacing_selection\b")
_REPLACING_BIND = re.compile(r"\breplacing_policy_scope\(policy_source\)")
_REPLACING_OPEN = re.compile(r"\breplacing_policy_scope\(")
# The selected source per scope (#3703): only selected_source.py reads the
# user-scope key, and discovery picks a scope's source through it alone.
_SELECTED_OWNER = "src/apm_cli/policy/selected_source.py"
_USER_KEY_READ = re.compile(r"\b(get_policy_source|user_policy_source)\(")
_USER_KEY_READERS = (_SELECTED_OWNER, "src/apm_cli/config.py", "src/apm_cli/commands/config.py")
_SCOPE_PICK = re.compile(r"\bscope_selected_source\(")


def check_explicit_policy_source_owner(provider: FactsProvider) -> tuple[Violation, ...]:
    """Explicit policy sources compose only through policy/explicit_source.py."""
    rule_id = RULE_EXPLICIT_POLICY_SOURCE
    findings: list[Violation] = []
    owner, owner_fail = _configured(provider, _OWNER, rule_id)
    discovery, discovery_fail = _configured(provider, _POLICY_DISCOVERY, rule_id)
    findings.extend((*owner_fail, *discovery_fail))
    if owner_fail or discovery_fail:
        return tuple(findings)
    if _count_re(owner, _MERGE_CALL) != 1:
        findings.append(
            _report(
                rule_id,
                _OWNER,
                "compose_explicit_policy must merge the explicit source as the "
                "tighten-only child of the discovered policy",
            )
        )
    if _count_re(discovery, _COMPOSE_CALL) != 1:
        findings.append(
            _report(
                rule_id,
                _POLICY_DISCOVERY,
                "discover_policy_with_chain must compose the explicit source exactly once",
            )
        )
    findings.extend(_replacing_selection_findings(provider, rule_id, discovery))
    others = _tree_python_paths(provider, _SOURCE_TREE, excluded=(_OWNER,))
    findings.extend(
        _banned(
            provider,
            rule_id=rule_id,
            paths=others,
            pattern=_ACTIVE_READ,
            message="Read the explicit policy source only inside policy/explicit_source.py",
            configured=False,
            respect_exempt=False,
        )
    )
    findings.extend(
        _banned(
            provider,
            rule_id=rule_id,
            paths=tuple(path for path in others if path not in _SCOPE_OPENERS),
            pattern=_SCOPE_OPEN,
            message="Only the shared --policy option (commands/_helpers.py) binds a policy source",
            configured=False,
            respect_exempt=False,
        )
    )
    return tuple(findings)


def _replacing_selection_findings(
    provider: FactsProvider, rule_id: str, discovery: tuple[tuple[int, str], ...]
) -> list[Violation]:
    """Audit binds its replacing --policy once; discovery hands it to every reader (#7192)."""
    audit, audit_fail = _configured(provider, _AUDIT, rule_id)
    findings: list[Violation] = list(audit_fail)
    if _count_re(discovery, _REPLACING_HOOK) != 1:
        findings.append(
            _report(
                rule_id,
                _POLICY_DISCOVERY,
                "discover_policy_with_chain must carry the with_replacing_selection hook "
                "once, so every reader of an audit --policy run applies that policy",
            )
        )
    if not audit_fail and _count_re(audit, _REPLACING_BIND) != 1:
        findings.append(
            _report(
                rule_id,
                _AUDIT,
                "apm audit --ci must bind its --policy with replacing_policy_scope once",
            )
        )
    tree = _tree_python_paths(provider, _SOURCE_TREE, excluded=(_OWNER,))
    for pattern, allowed, message in (
        (_REPLACING_USE, (_POLICY_DISCOVERY,), "Only policy discovery applies the replacing hook"),
        (_REPLACING_OPEN, (_AUDIT,), "Only apm audit --ci binds a replacing policy source"),
    ):
        findings.extend(
            _banned(
                provider,
                rule_id=rule_id,
                paths=tuple(path for path in tree if path not in allowed),
                pattern=pattern,
                message=message,
                configured=False,
                respect_exempt=False,
            )
        )
    return findings


def check_user_policy_source_scope(provider: FactsProvider) -> tuple[Violation, ...]:
    """Discovery picks a scope's selected source through selected_source.py alone (#3703)."""
    rule_id = RULE_USER_POLICY_SOURCE_SCOPE
    discovery, failures = _configured(provider, _POLICY_DISCOVERY, rule_id)
    if failures:
        return tuple(failures)
    findings: list[Violation] = []
    if _count_re(discovery, _SCOPE_PICK) != 1:
        findings.append(
            _report(
                rule_id,
                _POLICY_DISCOVERY,
                "discovery must pick a scope's selected policy source through "
                "selected_source.scope_selected_source exactly once (#3703)",
            )
        )
    findings.extend(
        _banned(
            provider,
            rule_id=rule_id,
            paths=_tree_python_paths(provider, _SOURCE_TREE, excluded=_USER_KEY_READERS),
            pattern=_USER_KEY_READ,
            message="Read the user-scope policy-source key only in policy/selected_source.py",
            configured=False,
            respect_exempt=False,
        )
    )
    return tuple(findings)
