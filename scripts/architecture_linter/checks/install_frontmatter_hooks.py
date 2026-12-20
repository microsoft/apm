"""One owner decides whether a Markdown file's frontmatter declares hooks.

``security/frontmatter_hooks.py`` holds the predicate and the enumeration of a
package's hooked ``SKILL.md`` files. Every gate that asks routes through it:

* the deploy plan admits a hooked skill only on the package's hooks approval
  and the skill's own pin (``install/deployable_source_plan.py``);
* the executables inventory counts each hooked skill as a ``hooks`` item
  (``security/executables.py``), so ``apm approve`` sees and pins it;
* the trust owner enumerates hook items, hook files and hooked skills, from one
  helper (``security/trust.py``);
* the local bundle route withholds every file of a hooked skill's folder until
  approval (``install/local_bundle_paths.py``).

Closed world: no other module defines the predicate or the enumeration.
"""

from __future__ import annotations

from scripts.architecture_linter.checks.install_deployment_shared import (
    _facts_for,
    _lines,
    _present,
    _python_paths,
    _summary,
)
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import violation
from scripts.architecture_linter.models import Violation

GUARD_FRONTMATTER_HOOKS = "install-deployment-frontmatter-hooks-owner"

_OWNER = "src/apm_cli/security/frontmatter_hooks.py"
_REQUIRED: dict[str, tuple[str, ...]] = {
    _OWNER: (
        "def markdown_declares_hooks(",
        "def skill_declares_hooks(",
        "def hooked_skill_files(",
        "def hooked_skill_folder(",
    ),
    "src/apm_cli/install/local_bundle_paths.py": (
        "if hooked_skill_folder(bundle_root, \"/\".join(parts)) is not None:",
    ),
    "src/apm_cli/install/deployable_source_plan.py": (
        "if not skill_declares_hooks(skill_file):",
        "admitted = hook_file_admitted is None or hook_file_admitted(skill_file)",
    ),
    "src/apm_cli/security/executables.py": ("hooked_skills = hooked_skill_files(install_path)",),
    "src/apm_cli/security/trust.py": (
        "return [*HookIntegrator().find_hook_files(package_path), *hooked_skill_files(package_path)]",
        "verdicts = [self(hook_file) for hook_file in hook_item_files(self._path)]",
        "for hook_file in hook_item_files(root)",
    ),
}
_DEFINITIONS = (
    "def markdown_declares_hooks(",
    "def skill_declares_hooks(",
    "def hooked_skill_files(",
    "def hooked_skill_folder(",
)


def check_frontmatter_hooks_owner(provider: FactsProvider) -> tuple[Violation, ...]:
    """Every frontmatter-hooks gate routes through the one owner (closed world)."""
    findings: list[Violation] = []
    for path, needles in _REQUIRED.items():
        facts, failures = _facts_for(provider, path, GUARD_FRONTMATTER_HOOKS)
        findings.extend(failures)
        if failures:
            continue
        missing = [needle for needle in needles if not _present(facts, needle)]
        if missing:
            findings.append(
                _summary(
                    GUARD_FRONTMATTER_HOOKS,
                    path,
                    "Frontmatter hooks routing is missing: " + ", ".join(missing),
                )
            )
    for path in _python_paths(provider, "src/apm_cli/"):
        if path == _OWNER:
            continue
        facts, failures = _facts_for(provider, path, GUARD_FRONTMATTER_HOOKS)
        if failures:
            continue
        findings.extend(
            violation(
                GUARD_FRONTMATTER_HOOKS,
                path,
                "Ask security.frontmatter_hooks whether frontmatter declares hooks; "
                "never decide it a second time",
                line=number,
            )
            for number, line in enumerate(_lines(facts), start=1)
            if any(line.lstrip().startswith(definition) for definition in _DEFINITIONS)
        )
    return tuple(findings)
