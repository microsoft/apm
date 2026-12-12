"""Version-control metadata membership owner guard."""

from __future__ import annotations

import re

from scripts.architecture_linter.checks.contracts_dependency_policy import _unique_definitions
from scripts.architecture_linter.checks.contracts_test_shared import _summary
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import checked_facts
from scripts.architecture_linter.models import Rule, Violation

VCS_RULE = "contracts-tooling-vcs-metadata-membership"
OWNER = "src/apm_cli/security/gate.py"
CONSUMERS = {
    OWNER: "is_vcs_metadata_name(c)",
    "src/apm_cli/install/phases/local_content.py": "is_vcs_metadata_name(entry.name)",
    "src/apm_cli/install/deployable_source_plan.py": "is_vcs_metadata_name(part)",
    "src/apm_cli/install/diff_apply.py": "is_vcs_metadata_name(part)",
    "src/apm_cli/utils/content_hash.py": "is_vcs_metadata_name(part)",
    "src/apm_cli/utils/archive.py": "has_vcs_metadata_part(name)",
    "src/apm_cli/install/local_bundle_paths.py": "has_vcs_metadata_part(rel)",
    "src/apm_cli/bundle/unpacker.py": "has_vcs_metadata_part(f)",
    "src/apm_cli/core/command_logger.py": "group_vcs_metadata(paths)",
    "src/apm_cli/policy/ci_checks.py": "vcs_metadata_root(finding.path.replace(",
    "src/apm_cli/install/frozen_retirement.py": "group_vcs_metadata(recorded)",
}
_RAW_VCS_NAME = re.compile(
    r"""(==|!=)\s*["']\.git["']|["']\.git["']\s*(==|!=|in\b)|["']git~1["']"""
)


def check_vcs_metadata_membership(provider: FactsProvider) -> tuple[Violation, ...]:
    """Local copies, skill deploy copies, source plans and cleanup share one .git predicate."""
    findings = _unique_definitions(provider, VCS_RULE, OWNER, ("is_vcs_metadata_name",))
    for path, call in CONSUMERS.items():
        facts, failures = checked_facts(provider, path, VCS_RULE)
        findings.extend(failures)
        raw = path != OWNER and any(_RAW_VCS_NAME.search(line) for line in facts.lines)
        if raw or not any(call in line for line in facts.lines):
            findings.append(
                _summary(
                    VCS_RULE,
                    path,
                    "Version-control metadata membership must route through "
                    "security/gate.py is_vcs_metadata_name",
                )
            )
    return tuple(findings)


RULES = (
    Rule(
        VCS_RULE,
        "contracts_tests",
        (VCS_RULE,),
        "Version-control metadata never enters a local copy, deploy copy or source plan.",
        check_vcs_metadata_membership,
    ),
)
