"""Guard: project-root discovery has one owner, and it stops at $HOME (#5448).

``commands/_helpers.discover_project_manifest`` is the only walk for a
project's ``apm.yml``: it never adopts the user's home directory, or anything
above it, from a folder below it, and ``refuse_home_manifest`` is the one
refusal for a manifest the stop passed over. Closed world: only
``commands/update.py`` (once), ``commands/lock.py`` (lock and lock export),
``commands/install.py`` (once), and ``install/fast_entry.py`` (once)
call it, and the removed ``_find_apm_yml`` entry point stays removed.
"""

from __future__ import annotations

from collections import Counter

from scripts.architecture_linter.checks.lexical_shared import source_python_paths
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import violation
from scripts.architecture_linter.models import Violation

GUARD_PROJECT_MANIFEST_DISCOVERY = "install-deployment-project-manifest-discovery"
_OWNER = "src/apm_cli/commands/_helpers.py"
_CALL = "discover_project_manifest("
_CALLERS = Counter(
    {
        "src/apm_cli/commands/update.py": 1,
        "src/apm_cli/commands/lock.py": 2,
        "src/apm_cli/commands/install.py": 1,
        "src/apm_cli/install/fast_entry.py": 1,
    }
)
_REQUIRED = (
    ("if candidate != cwd and is_home is not None and is_home(candidate):", "stop at $HOME"),
    ("def refuse_home_manifest(", "own the refusal for a manifest the stop passed over"),
)


def check_project_manifest_discovery(provider: FactsProvider) -> tuple[Violation, ...]:
    """Only the listed commands call the discovery owner, which keeps its home stop."""
    rule_id = GUARD_PROJECT_MANIFEST_DISCOVERY
    findings: list[Violation] = []
    seen: Counter[str] = Counter()
    for path in source_python_paths(provider):
        lines, error = provider.lexical_lines(path)
        if error is not None:
            findings.append(violation(rule_id, path, f"required source unavailable: {error}"))
            continue
        for index, line in enumerate(lines, start=1):
            code = line.split("#", 1)[0]
            if "_find_apm_yml" in code:
                findings.append(
                    violation(
                        rule_id,
                        path,
                        "discover project roots through discover_project_manifest only",
                        line=index,
                    )
                )
            if _CALL in code and f"def {_CALL}" not in code and path != _OWNER:
                seen[path] += 1
        if path == _OWNER:
            findings.extend(
                violation(rule_id, path, f"the discovery owner must {purpose}")
                for needle, purpose in _REQUIRED
                if not any(needle in line for line in lines)
            )
    for path in sorted(set(seen) | set(_CALLERS)):
        if seen[path] != _CALLERS[path]:
            findings.append(
                violation(
                    rule_id,
                    path,
                    f"calls discover_project_manifest {seen[path]} time(s); the closed "
                    f"inventory allows {_CALLERS[path]}",
                )
            )
    return tuple(findings)
