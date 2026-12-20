"""The native route contains a relocated harness home through the bundle route's owner (#7186).

``native_plugins/scopes.py::harness_user_root`` alone resolves a native harness's
user home (``CLAUDE_CONFIG_DIR``, ``COPILOT_HOME``), and contains a relocated one
through ``integration/hook_bundle.hook_containment_root``, the owner the bundle
route asks. The settings file, Claude's marketplace registry and the Copilot home
read it; ``install/bundle_route.py`` asks it for every relocatable home among the run's
targets (Codex's too, never a fixed list) before any preview or write, so the dry run and
the install refuse an unusable home alike. No other Claude
native module resolves a harness user root itself. ``copilot_plugins`` keeps the
registry-delegated ``resolve_user_root("copilot")`` (registry_delegation.
harness_user_root_resolution); its settings path is the owner's.
"""

from __future__ import annotations

from scripts.architecture_linter.checks.install_deployment_shared import (
    _facts_for,
    _present,
    _summary,
)
from scripts.architecture_linter.checks.lexical_shared import python_paths
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.models import Violation

GUARD_NATIVE_HARNESS_HOME = "install-deployment-native-harness-home-containment"

_OWNER = "src/apm_cli/native_plugins/scopes.py"
_EDGES = {
    _OWNER: (
        "ensure_path_within(root, hook_containment_root(target, Path.home()))",
        'return harness_user_root(harness) / "settings.json"',
    ),
    "src/apm_cli/native_plugins/claude_marketplaces.py": ("return harness_user_root(CLAUDE)",),
    "src/apm_cli/install/bundle_route.py": (
        "    _refuse_unusable_harness_homes(names, global_)",
        "        _refuse_unusable_harness_homes(reached, global_)",
        "for harness in sorted(names & set(USER_ROOT_VARIABLES)):",
        "        harness_user_root(harness)",
    ),
}
_NATIVE_PACKAGES = (
    "src/apm_cli/native_plugins/",
    "src/apm_cli/claude_plugins/",
)
_RESOLVER = "resolve_user_root("


def check_native_harness_home(provider: FactsProvider) -> tuple[Violation, ...]:
    """Every native harness home is resolved and contained by one owner."""
    rule = GUARD_NATIVE_HARNESS_HOME
    findings: list[Violation] = []
    for path, needles in _EDGES.items():
        facts, failures = _facts_for(provider, path, rule)
        findings.extend(failures)
        for needle in () if failures else needles:
            if not _present(facts, needle):
                findings.append(
                    _summary(
                        rule,
                        path,
                        "a native harness home must be resolved and contained by "
                        f"native_plugins/scopes.harness_user_root; missing {needle!r}",
                    )
                )
    for package in _NATIVE_PACKAGES:
        for path in python_paths(provider, under=package):
            if path != _OWNER and _present(provider.file_facts(path), _RESOLVER):
                findings.append(
                    _summary(
                        rule,
                        path,
                        "resolve a native harness home only through "
                        "native_plugins/scopes.harness_user_root (hook_containment_root)",
                    )
                )
    return tuple(findings)
