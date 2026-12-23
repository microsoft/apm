"""Guard the one verifier of an installed copy against its lock row (#7330, #7349).

``install/nested_packages.py`` alone decides whether a package copy holds the
bytes its lock row records: the row's stream, the folders of packages the lock
nests in it left out, and a lock written before 1.0.1 still verifying. Install,
``--frozen``, ``audit --ci``, the policy ``dependencies.require`` check and
``apm approve`` ask it (``matches_locked_hash`` / ``verify_locked_row``), and
a parallel fetch orders a nested package after its outer one
(``download_waves``). Closed world: outside the owners, a package-hash call is
allowed only at the sites listed below, each for a decision that is not a lock
row's verdict.
"""

from __future__ import annotations

from scripts.architecture_linter.checks.install_deployment_shared import (
    _facts_for,
    _present,
    _summary,
)
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.models import Violation

GUARD = "install-deployment-nested-package-hash"
OWNER = "src/apm_cli/install/nested_packages.py"

_REQUIRED: dict[str, tuple[tuple[str, str], ...]] = {
    OWNER: (
        ("def matches_locked_hash(", "own the lock row hash verdict"),
        ("def verify_locked_row(", "own the lock row copy verdict"),
        ("return matches_pre_nested_hash(", "verify a lock written before 1.0.1"),
        ("def download_waves(", "order a nested fetch after its outer package"),
        ("def nested_rows_match_lock(", "prove the rows nested in a whole package"),
    ),
    "src/apm_cli/deps/carried_license.py": (
        ("return matches_pre_nested_hash(", "verify a lock written before 1.0.1"),
    ),
    "src/apm_cli/install/source_helpers.py": (
        ("if matches_locked_hash(", "ask the owner for install's locked content verdict"),
    ),
    "src/apm_cli/policy/required_graph.py": (
        ("return matches_locked_hash(path, row, self._lock)", "ask the owner"),
    ),
    "src/apm_cli/security/trust.py": (
        ("return matches_locked_hash(package_dir, locked_dependency, lockfile)", "ask the owner"),
        (
            "if not nested_rows_match_lock(package_dir, locked_dependency, lockfile):",
            "approve proves the packages nested in the approved one",
        ),
    ),
    "src/apm_cli/install/native_plugin_admission.py": (
        (
            "intact = verify_locked_row(candidate, lock_dep, lockfile) and nested_rows_match_lock(",
            "the harness loads the whole plugin root, nested packages included",
        ),
    ),
    "src/apm_cli/install/phases/download.py": (
        ("for _wave in download_waves(ctx, _keys):", "fetch a nested package after its outer"),
    ),
}

_OWNERS = frozenset(
    {OWNER, "src/apm_cli/utils/content_hash.py", "src/apm_cli/deps/carried_license.py"}
)
_CALLS = (
    "verify_package_hash(",
    "compute_package_hash(",
    "verify_locked_package(",
    "locked_hash_exclusions(",
    "locked_nested_dirs(",
    "matches_pre_nested_hash(",
)
# path -> (allowed call lines, why that site is not a lock row's verdict)
_EXEMPT: dict[str, tuple[tuple[str, ...], str]] = {
    "src/apm_cli/install/primitive_index.py": (
        ("compute_package_hash(folder, framed=True)", "compute_package_hash(root, exclude="),
        "primitive identity digests, not a lock row",
    ),
    "src/apm_cli/install/legacy_plugin_compat.py": (
        ("legacy_hash = compute_package_hash(", "actual_hash = compute_package_hash("),
        "pre-normalization plugin rows, hashed whole by the upgrade proof",
    ),
    "src/apm_cli/install/native_plugin_admission.py": (
        ("expected_hash = compute_package_hash(replay_path", "intact = verify_locked_package("),
        "a local native plugin against its own replay image; local rows never nest",
    ),
    "src/apm_cli/install/source_helpers.py": (
        (
            "exclude = locked_hash_exclusions(locked_dep, lockfile, carried_source=",
            "return compute_package_hash(package_path, exclude=exclude, framed=framed)",
        ),
        "the observed digest a mismatch message prints, and the legacy-plugin exclusions",
    ),
    "src/apm_cli/install/phases/resolve.py": (
        ("content_hash = compute_package_hash(candidate_path, framed=True)",),
        "this run's fresh-download receipt",
    ),
    "src/apm_cli/install/phases/integrate.py": (
        ("if verify_package_hash(install_path, receipt[1], framed=True):",),
        "this run's fresh-download receipt; a miss falls back to the lock row verdict",
    ),
    "src/apm_cli/install/phases/local_content.py": (
        ("return compute_package_hash(snapshot,", "return verify_package_hash(image,"),
        "a local package against its own snapshot; local rows never nest",
    ),
    "src/apm_cli/install/resolution_staging.py": (
        (
            "exclude = locked_hash_exclusions(dep, lock)",
            "return compute_package_hash(folder, exclude=exclude, framed=framed)",
        ),
        "one digest per hash stream, then the owner's verdict on it",
    ),
    "src/apm_cli/install/verdict_record.py": (
        ("if not verify_locked_package(",),
        "the whole-tree replay proof; a copy it cannot prove runs the full install",
    ),
}


def check_nested_package_hash(provider: FactsProvider) -> tuple[Violation, ...]:
    """Require one lock row verifier and reject verdicts taken around it."""
    findings: list[Violation] = []
    for path, needles in _REQUIRED.items():
        facts, failures = _facts_for(provider, path, GUARD)
        findings.extend(failures)
        if failures:
            continue
        for needle, purpose in needles:
            if not _present(facts, needle):
                findings.append(_summary(GUARD, path, f"Locked package bytes must {purpose}"))
    for path in sorted(provider.inventory):
        if not (path.startswith("src/apm_cli/") and path.endswith(".py")) or path in _OWNERS:
            continue
        facts, failures = _facts_for(provider, path, GUARD)
        if failures:
            continue
        allowed = _EXEMPT.get(path, ((), ""))[0]
        for number, line in enumerate(getattr(facts, "lines", ()), start=1):
            stripped = line.lstrip()
            if stripped.startswith("#") or stripped.startswith("def "):
                continue
            if any(call in line for call in _CALLS) and not any(a in line for a in allowed):
                findings.append(
                    _summary(
                        GUARD,
                        path,
                        f"line {number}: verify a lock row's copy through "
                        "nested_packages.matches_locked_hash or verify_locked_row",
                    )
                )
    return tuple(findings)
