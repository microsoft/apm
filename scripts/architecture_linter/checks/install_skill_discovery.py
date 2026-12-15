"""Guard the skill discovery owner (#5990).

Where a package's skills are found is decided once, in
``integration/skill_discovery.py``: detection, validation, routing, the
deployable source plan, local admission and the install summary all ask it,
and no other module walks a package for skills or keeps its own container
table. The owner never follows a directory link and stops below a skill root.
"""

from __future__ import annotations

import re

from scripts.architecture_linter.checks.install_deployment_shared import (
    _count_re,
    _duplicate_definition_lines,
    _facts_for,
    _present,
    _summary,
)
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.models import Violation

GUARD_SKILL_DISCOVERY = "install-deployment-skill-discovery"
_OWNER = "src/apm_cli/integration/skill_discovery.py"
_SRC_PREFIX = "src/apm_cli/"
_MESSAGE = "Where a package's skills are found must be decided by integration/skill_discovery.py"

_REQUIRED: dict[str, tuple[str, ...]] = {
    _OWNER: (
        "AGENT_SKILL_CONTAINERS: tuple[str, ...] = (",
        "entry.is_dir(follow_symlinks=False)",
        "if not self.skills and not self.internal and not self.conflicts:",
        "elif depth < FALLBACK_DEPTH:",
        "block = read_frontmatter_prefix(skill_md, self.limits.max_frontmatter_bytes)",
    ),
    "src/apm_cli/models/format_detection.py": ("return finds_skills(report.package_path)",),
    "src/apm_cli/models/validation.py": ("discovery = package_skills(package_path)",),
    "src/apm_cli/integration/skill_integrator.py": (
        "return resolved_skill_paths(package_path, None, package_info)",
        "_source_paths = resolved_skill_paths(package_path, skill_subset, package_info)",
    ),
    "src/apm_cli/integration/skill_preflight.py": (
        "walks_package(root)",
        "Path(package_info.install_path), skill_subset, package_info",
    ),
    "src/apm_cli/install/deployable_source_plan.py": (
        "package_skills(source_root, package_info).resolve(selected)",
    ),
    "src/apm_cli/install/template.py": ("if not report_skill_discovery(",),
    "src/apm_cli/install/phases/local_content.py": (
        "or finds_skills(local)",
        "forget_walk(install_path)",
    ),
}

# Publish and restore each forget the cached walk: two code calls, not comments.
_MIN_CALLS = {"src/apm_cli/install/resolution_staging.py": (re.compile(r"\bforget_walk\(\)"), 2)}

_SECOND_OWNER = (
    re.compile(r"^\s*(?:async\s+)?def (?:discover_skills|replay_skills)\("),
    re.compile(r"^\s*AGENT_SKILL_CONTAINERS\b.*="),
)


def check_skill_discovery(provider: FactsProvider) -> tuple[Violation, ...]:
    """Require every skill-location consumer to ask the one discovery owner."""
    findings: list[Violation] = []
    for path, fragments in _REQUIRED.items():
        facts, missing = _facts_for(provider, path, GUARD_SKILL_DISCOVERY)
        findings.extend(missing)
        if not missing and any(not _present(facts, fragment) for fragment in fragments):
            findings.append(_summary(GUARD_SKILL_DISCOVERY, path, _MESSAGE))
    for path, (call, minimum) in _MIN_CALLS.items():
        facts, missing = _facts_for(provider, path, GUARD_SKILL_DISCOVERY)
        if not missing and _count_re(facts, call) < minimum:
            findings.append(_summary(GUARD_SKILL_DISCOVERY, path, _MESSAGE))
    for pattern in _SECOND_OWNER:
        findings.extend(
            _duplicate_definition_lines(
                provider,
                rule_id=GUARD_SKILL_DISCOVERY,
                prefix=_SRC_PREFIX,
                pattern=pattern,
                owner=_OWNER,
                message=_MESSAGE,
                respect_exempt=False,
            )
        )
    return tuple(findings)
