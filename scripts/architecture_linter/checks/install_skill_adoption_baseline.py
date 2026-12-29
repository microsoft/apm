"""Guard the receipt-less skill adoption baseline owner (#3391, #3625, #3883)."""

from __future__ import annotations

import ast
import re

from scripts.architecture_linter.checks.install_deployment_shared import (
    _duplicate_definition_lines,
    _facts_for,
    _line_findings,
    _present,
    _python_paths,
    _summary,
)
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.models import Violation

GUARD_SKILL_ADOPTION_BASELINE = "install-deployment-skill-adoption-baseline"
_OWNER = "src/apm_cli/integration/skill_adoption.py"


def check_skill_adoption_baseline(provider: FactsProvider) -> tuple[Violation, ...]:
    """Adoption compares with the locked render whenever the installed commit changes."""
    required = {
        _OWNER: (
            "def installing_commit(",
            "if not tree_equals_install_output(integrator, source, destination, ignore):",
            "return LockedSkillSources(fetch, locked_commit)",
            "locked = locked_sources.plan(owner, plan, targets, commit)",
            "owner, commit = integrator._skill_current_owner, integrator._skill_current_commit",
            # A rowless member is recovered only on the installing package's receipt (#7990).
            "digest = owned_baseline(member, targets)",
            "vouched = {path: own(path, targets) for path in rowless if path in shipped}",
            "if digest is None or owner is None or receipt_owned(session, path, owner) is None:",
        ),
        "src/apm_cli/integration/skill_preflight.py": (
            "commit=installing_commit(package_info),",
            "and not trusted_output(",
        ),
        "src/apm_cli/integration/skill_integrator.py": (
            "self._skill_current_commit = installing_commit(package_info)",
            "adopted = skill_tree_baselines(",
            "and not trusted_output(rewriter, sub_skill_path, target, ignore, managed_files)",
            "unchanged = may_adopt and trusted_output(",
        ),
        "src/apm_cli/install/pipeline.py": ("locked = locked_skill_sources(ctx)",),
    }
    failures: list[Violation] = []
    for path, fragments in required.items():
        facts, missing = _facts_for(provider, path, GUARD_SKILL_ADOPTION_BASELINE)
        failures.extend(missing)
        if not missing and any(not _present(facts, fragment) for fragment in fragments):
            failures.append(
                _summary(
                    GUARD_SKILL_ADOPTION_BASELINE,
                    path,
                    "Skill adoption baselines must route through skill_adoption with the installing commit",
                )
            )
    index = provider.tree_index(_OWNER)
    gate = index.function("locked_skill_sources") if index is not None else None
    if gate is None or any(
        isinstance(node, ast.Attribute) and node.attr == "update_refs" for node in index.walk(gate)
    ):
        failures.append(
            _summary(
                GUARD_SKILL_ADOPTION_BASELINE,
                _OWNER,
                "The locked-source baseline follows the lock and installing commit, not apm update mode",
            )
        )
    failures.extend(
        _duplicate_definition_lines(
            provider,
            rule_id=GUARD_SKILL_ADOPTION_BASELINE,
            prefix="src/apm_cli/",
            pattern=re.compile(
                r"^def (skill_tree_baselines|locked_skill_sources|installing_commit"
                r"|trusted_output|tree_equals_install_output)\("
            ),
            owner=_OWNER,
            message="Receipt-less skill adoption baselines have one owner",
            respect_exempt=False,
        )
    )
    # A kept skill folder is trusted only through trusted_output (#7697): bytes equal to
    # the install's output AND the baseline the copy path trusts; no caller asks the
    # equality alone.
    for path in _python_paths(provider, "src/apm_cli/"):
        if path == _OWNER:
            continue
        facts, missing = _facts_for(provider, path, GUARD_SKILL_ADOPTION_BASELINE)
        failures.extend(missing)
        if not missing:
            failures.extend(
                _line_findings(
                    facts,
                    path,
                    GUARD_SKILL_ADOPTION_BASELINE,
                    _EQUALITY_ALONE,
                    "A kept skill folder's trust routes through skill_adoption.trusted_output",
                    respect_exempt=False,
                )
            )
    return tuple(failures)


_EQUALITY_ALONE = re.compile(r"\btree_equals_install_output\(")
