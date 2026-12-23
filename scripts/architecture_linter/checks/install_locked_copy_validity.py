"""Guard the canonical apm_modules copy-validity owner (#3884).

``drift.locked_copy_proof`` alone decides whether an existing package copy
holds its locked commit or content. The resolver gate, the parallel
pre-download skip, the integrate skip and the ``.apm-pin`` writer consume
it; none re-derives the answer from a git HEAD probe or a raw content-hash
comparison, and no marker is stamped on an unproven copy.
"""

from __future__ import annotations

from scripts.architecture_linter.checks.install_deployment_shared import (
    _facts_for,
    _present,
    _summary,
)
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.models import Violation

GUARD = "install-deployment-locked-copy-validity"
DRIFT = "src/apm_cli/drift.py"
DOWNLOAD = "src/apm_cli/install/phases/download.py"
INTEGRATE = "src/apm_cli/install/phases/integrate.py"
CACHE_PIN = "src/apm_cli/install/cache_pin.py"

_REQUIRED: dict[str, tuple[tuple[str, str], ...]] = {
    DRIFT: (
        ("def locked_copy_proof(", "own proof"),
        ("return LOCKED_COPY_GIT_HEAD if head == commit else None", "let a readable HEAD decide"),
        ("verify_marker(package_path, commit)", "accept the .apm-pin locked commit"),
        (
            "return package_path is not None and locked_copy_is_stale(locked_dep, package_path, "
            "lockfile)",
            "keep the resolver gate behind the copy-validity owner",
        ),
    ),
    DOWNLOAD: (("_pd_proof = locked_copy_proof(", "consume the owner"),),
    INTEGRATE: (
        (
            "else locked_copy_proof(locked_dep, install_path, lockfile=ctx.existing_lockfile)",
            "consume the owner",
        ),
    ),
    CACHE_PIN: (
        (
            "if not _copy_holds_locked_commit(dep, install_path, lockfile):",
            "stamp only proven copies",
        ),
        (
            "return not locked_copy_is_stale(dep, install_path, lockfile)",
            "prove copies via the owner",
        ),
    ),
}

AUDIT_REPLAY = "src/apm_cli/install/audit_replay.py"
REPLAY = "src/apm_cli/install/drift.py"
_REQUIRED[AUDIT_REPLAY] = (
    ("if locked_copy_is_stale(dep, path, lockfile):", "decide warm audit copies through the owner"),
    ("_live_copies_stale(project_root / APM_MODULES_DIR, lockfile_path)", "check warm copies"),
)
_REQUIRED[REPLAY] = (
    ("if not locked_copy_holds_commit(lock_dep, candidate, lockfile):", "prove replay copies"),
)
# Closed world (#3964): outside the owner modules, only these sites may touch
# the copy evidence, each for a different decision.
_OWNER_MODULES = frozenset({DRIFT, CACHE_PIN, "src/apm_cli/install/phases/_redownload.py"})
_EXEMPT = {
    "src/apm_cli/install/sources.py": "Codex source-pin identity reporting, not copy validity",
    "src/apm_cli/deps/github_downloader.py": "fresh clone HEAD resolution, not copy validity",
    "src/apm_cli/deps/bare_cache.py": "bare cache commit resolution, not copy validity",
}

_REDERIVATIONS = (
    "_should_skip_redownload(",
    "head.commit.hexsha",
    "verify_marker(",
    "trust_marker=True",
)


def check_locked_copy_validity(provider: FactsProvider) -> tuple[Violation, ...]:
    """Require one copy-validity owner and reject consumer re-derivations."""
    findings: list[Violation] = []
    for path, needles in _REQUIRED.items():
        facts, failures = _facts_for(provider, path, GUARD)
        findings.extend(failures)
        if failures:
            continue
        for needle, purpose in needles:
            if not _present(facts, needle):
                findings.append(_summary(GUARD, path, f"Locked copy validity must {purpose}"))
    for path in provider.inventory:
        if not (path.startswith("src/apm_cli/") and path.endswith(".py")):
            continue
        if path in _OWNER_MODULES or path in _EXEMPT:
            continue
        facts, failures = _facts_for(provider, path, GUARD)
        if failures:
            continue
        for number, line in enumerate(getattr(facts, "lines", ()), start=1):
            if line.lstrip().startswith("#"):
                continue
            if any(token in line for token in _REDERIVATIONS):
                findings.append(
                    _summary(
                        GUARD,
                        path,
                        f"line {number}: ask drift.locked_copy_proof whether the copy "
                        "holds the locked content instead of re-deriving it",
                    )
                )
    return tuple(findings)
