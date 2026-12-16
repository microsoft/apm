"""`apm init` reads user skills where `apm install -g` puts them: one profile owner (#6784).

``integration/targets.py`` (``resolve_targets`` -> ``TargetProfile.for_scope``)
decides every target's scope-resolved root. Onboarding discovery must take its
profiles, at both scopes, from that owner, never expand raw profiles itself, and no
onboarding module may compute a per-target user root (``user_root_dir``,
``effective_root``): a second computation is how init and install disagreed.
"""

from __future__ import annotations

import re

from scripts.architecture_linter.checks.lexical_shared import count_contracts, forbid_scan
from scripts.architecture_linter.checks.registry_shared import GROUP
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.models import Rule, Violation

RULE_INIT_DISCOVERY_PROFILES = "registry_delegation.init_discovery_user_profiles"
GUARD_INIT_DISCOVERY_PROFILES = "registry-delegation-init-discovery-user-profiles"
_DISCOVERY = "src/apm_cli/adopt/discovery.py"
_ADOPT = "src/apm_cli/adopt/"
_OWNER_CALL = "root, user_scope=user_scope, explicit_target=name, create_config=False,"
# Only the scan may skip root validation; install's own resolution stays strict.
_SCAN_SAFE = re.compile(r"validate_project_roots\s*=\s*False")
RULE_PROJECT_SCOPE_ELIGIBILITY = "registry_delegation.project_scope_eligibility"
GUARD_PROJECT_SCOPE_ELIGIBILITY = "registry-delegation-project-scope-eligibility"
_INSTALL_TARGETS = "src/apm_cli/install/phases/targets.py"
_ELIGIBILITY = "if not t.project_scope_supported]"
# The one literal Cowork test left in install is its resolution check, not eligibility.
_LITERAL = 'any(t.name == "copilot-cowork" for t in targets)'
_SECOND_ROOT = re.compile(
    r"\bactive_targets(?:_user_scope)?\(|\.user_root_dir\b|\beffective_root\("
)


def _check_init_discovery_user_profiles(provider: FactsProvider) -> tuple[Violation, ...]:
    """Discovery asks the profile owner once; no onboarding module computes a user root."""
    rule_id = RULE_INIT_DISCOVERY_PROFILES
    inventory = frozenset(provider.inventory)
    findings = list(
        count_contracts(
            provider,
            inventory,
            rule_id,
            _DISCOVERY,
            (("sub", _OWNER_CALL, 1, "eq"),),
            "init's inventory must come from install's scoped profiles (resolve_targets)",
        )
    )
    findings.extend(
        forbid_scan(
            provider,
            inventory,
            rule_id,
            tuple(path for path in provider.inventory if path.startswith(_ADOPT)),
            _SECOND_ROOT,
            "only integration/targets.py computes a target's user root",
            exempt=False,
        )
    )
    findings.extend(
        forbid_scan(
            provider,
            inventory,
            rule_id,
            tuple(
                path
                for path in provider.inventory
                if path.startswith("src/apm_cli/") and path.endswith(".py") and path != _DISCOVERY
            ),
            _SCAN_SAFE,
            "only init's discovery scan may resolve targets without root validation",
            exempt=False,
        )
    )
    return tuple(findings)


def _check_project_scope_eligibility(provider: FactsProvider) -> tuple[Violation, ...]:
    """Install's project-scope gate asks the profile owner, as discovery does (#6784)."""
    return count_contracts(
        provider,
        frozenset(provider.inventory),
        RULE_PROJECT_SCOPE_ELIGIBILITY,
        _INSTALL_TARGETS,
        (("sub", _ELIGIBILITY, 1, "eq"), ("sub", _LITERAL, 1, "eq")),
        "project-scope eligibility is TargetProfile.project_scope_supported, never a name",
    )


RULES = (
    Rule(
        id=RULE_PROJECT_SCOPE_ELIGIBILITY,
        group=GROUP,
        guard_ids=(GUARD_PROJECT_SCOPE_ELIGIBILITY,),
        description="install and init read one project-scope eligibility owner.",
        check=_check_project_scope_eligibility,
    ),
    Rule(
        id=RULE_INIT_DISCOVERY_PROFILES,
        group=GROUP,
        guard_ids=(GUARD_INIT_DISCOVERY_PROFILES,),
        description="apm init discovers user skills through install's scoped profile owner.",
        check=_check_init_discovery_user_profiles,
    ),
)

COLLECTORS: tuple[object, ...] = ()

__all__ = ["COLLECTORS", "RULES"]
