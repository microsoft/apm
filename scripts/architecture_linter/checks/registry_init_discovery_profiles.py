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
_OWNER_CALL = (
    "root, user_scope=user_scope, explicit_target=list(KNOWN_TARGETS), create_config=False"
)
# Only the scan may skip root validation; install's own resolution stays strict.
_SCAN_SAFE = re.compile(r"validate_project_roots\s*=\s*False")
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


RULES = (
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
