"""``apm audit``'s ``manifest-missing`` finding: a folder without apm.yml.

Moved out of ``ci_checks.run_baseline_checks`` (#7234). Run from the home folder
after ``install -g``, the user-scope APM folder is not a deleted project manifest:
audit names that it checks a project, never suggesting ``apm init`` there. Every
other folder keeps the advice it printed before.
"""

from __future__ import annotations

from pathlib import Path

from ..core import remediation
from ..deps.lockfile import LEGACY_LOCKFILE_NAME, LOCKFILE_NAME
from .models import CheckResult

_NOTHING_AUDITED = (
    " Run 'apm audit --ci' from the project root that"
    " contains apm.yml (APM does not search parent directories)."
)


def _is_home(project_root: Path) -> bool:
    from ..core.scope import InstallScope, get_deploy_root

    try:
        return project_root.resolve() == get_deploy_root(InstallScope.USER).resolve()
    except (OSError, RuntimeError):
        return False


def manifest_missing_check(project_root: Path, *, ci_mode: bool) -> CheckResult | None:
    """The finding for *project_root*, which has no apm.yml, or ``None``.

    A CI gate (*ci_mode*) always fails, so it never passes without auditing
    anything; otherwise the finding is advisory and only shown when APM
    artifacts are present.
    """
    artifacts = (
        (project_root / ".apm").is_dir()
        or (project_root / LOCKFILE_NAME).exists()
        or (project_root / LEGACY_LOCKFILE_NAME).exists()
    )
    if (artifacts or ci_mode) and _is_home(project_root):
        # In CI whatever HOME holds: APM_HOME may keep the user state elsewhere.
        return CheckResult(
            name="manifest-missing",
            passed=not ci_mode,
            message=(
                "No apm.yml in your home folder -- this audit checks a project and does not"
                " cover user-scope installs." + _NOTHING_AUDITED
            ),
        )
    if artifacts:
        return CheckResult(
            name="manifest-missing",
            passed=not ci_mode,
            message=(
                "apm.yml is missing but APM artifacts"
                " (.apm/ or apm.lock.yaml or apm.lock) were found"
                " -- this may indicate a deleted manifest. "
                f"{remediation.PROJECT_MANIFEST_MISSING.sentence()}"
            ),
            remediations=(remediation.PROJECT_MANIFEST_MISSING,),
        )
    if ci_mode:
        # A CI gate that checks nothing must not pass: the usual cause
        # is running from a subdirectory or the wrong checkout path.
        return CheckResult(
            name="manifest-missing",
            passed=False,
            message="No apm.yml in the current directory -- nothing was audited."
            + _NOTHING_AUDITED,
        )
    return None
