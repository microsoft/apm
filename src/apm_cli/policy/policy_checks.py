"""Policy checks for organisational governance enforcement.

These checks run WITH a policy file and validate that the project's manifest,
lockfile, and on-disk state comply with the organisation's declared policies.
They are always run in addition to the baseline checks in ``ci_checks``.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from apm_cli.core.scope import manifest_file
from apm_cli.utils.credential_rendering import display_ref

from ..core.remediation import (
    BUNDLE_PACKAGES_UNRECORDED,
    CONTENT_HASHES_MISSING,
    REQUIRED_PACKAGE_UNLOCKED,
    UNMANAGED_FILE_TRACK,
)
from . import unmanaged_scan
from .allowlist_remedy import with_allowlist_next_step as _advise
from .attribution import RuleHit, allow_hit, entry_hit, value_hit, value_hits
from .models import (
    CheckResult,
    CIAuditResult,
    LocalBundleSubjects,
    PolicyRemedy,
    PolicySubject,
)
from .registry_source_check import check_registry_source as _check_registry_source
from .trust_transitive_check import parked_trust_transitive as _parked_trust_transitive
from .trust_transitive_check import trust_transitive_result as _trust_transitive_result
from .unmanaged_projection import (
    _format_unmanaged_detail,
    _unclaimed_projected_writes,
    _unmanaged_deny_conflict,
)

if TYPE_CHECKING:
    pass

_logger = logging.getLogger(__name__)
FAIL_CLOSED_POLICY_CHECKS = frozenset({"dependency-content-hashes"})


# -- Helpers -------------------------------------------------------


def _load_raw_apm_yml(project_root: Path, *, quiet: bool = False) -> dict | None:
    """Load raw apm.yml as a dict for policy checks that inspect raw fields.

    This helper is called **after** :pymethod:`APMPackage.from_apm_yml` has
    already succeeded in :func:`run_policy_checks`.  The primary security
    gate is ``from_apm_yml()`` -- if it fails, the audit aborts with a
    ``manifest-parse`` check result and this function is never reached.

    Returning ``None`` here is therefore **defence-in-depth**: it covers
    edge cases (TOCTOU race, transient I/O error) where the file becomes
    unreadable between the two calls.  Callers that receive ``None``
    gracefully skip supplementary raw-field checks (e.g.
    ``compilation-target``, ``extensions-present``) rather than hard-failing.

    Returns ``None`` when the file is absent, unreadable, malformed YAML,
    or not a mapping -- but logs a warning so the failure is visible
    rather than silently swallowed. *quiet* skips the warning for a caller
    whose manifest parse owner refuses the same file with a named remedy.
    """
    import yaml

    apm_yml_path = manifest_file(project_root)
    if not apm_yml_path.exists():
        return None
    try:
        from apm_cli.utils.yaml_io import read_served_text

        data = yaml.safe_load(read_served_text(apm_yml_path))
    except FileNotFoundError:
        # TOCTOU: file disappeared between exists() check and open(); normal condition.
        return None
    except yaml.YAMLError as exc:
        warning = ("Malformed YAML in %s: %s", apm_yml_path, exc)
    except OSError as exc:
        warning = ("Cannot read %s: %s", apm_yml_path, exc)
    except UnicodeDecodeError as exc:
        warning = ("Cannot decode %s as UTF-8: %s", apm_yml_path, exc)
    else:
        if isinstance(data, dict):
            return data
        warning = (
            "apm.yml is not a YAML mapping (got %s) -- skipping raw-field checks",
            type(data).__name__,
        )
    if not quiet:
        _logger.warning(*warning)
    return None


# -- Individual policy checks --------------------------------------


def _subjects_result(
    name: str,
    message: str,
    subjects: Sequence[PolicySubject],
    *,
    passed: bool = False,
    hits: Iterable[RuleHit] = (),
) -> CheckResult:
    """Build a check result whose ``details`` mirror its structured subjects.

    ``details`` keeps the ``"{ref}: {reason}"`` report contract that
    ``apm audit`` renders; ``subjects`` carries the same violations for the
    install gate. *hits* name the rule behind each detail (#6000).
    """
    return CheckResult(
        name=name,
        passed=passed,
        message=message,
        details=[f"{s.ref}: {s.reason}" for s in subjects],
        subjects=tuple(subjects),
        rule_hits=tuple(hits),
    )


def _with_mcp_declarers(
    checks: list[CheckResult],
    mcp_deps: list,
    brought_in_by: Mapping[str, str] | None,
) -> list[CheckResult]:
    """Point each transitive MCP server's removal hint at an apm.yml entry.

    A transitive server is not in apm.yml, so the hint names the direct
    dependency that brings it in (*brought_in_by*, keyed by server name).
    ``resolved_by`` is only the declaring package's display name, never an
    apm.yml entry, so without a known direct dependency no apm.yml edit is
    suggested.
    """
    root_declared = {m.name for m in mcp_deps if not getattr(m, "resolved_by", None)}
    transitive = {m.name for m in mcp_deps if getattr(m, "resolved_by", None)} - root_declared
    if not transitive:
        return checks
    brought_in_by = brought_in_by or {}

    def _hint(subject: PolicySubject) -> PolicySubject:
        if subject.ref not in transitive or subject.remedy != PolicyRemedy.REMOVE:
            return subject
        declarer = brought_in_by.get(subject.ref)
        if declarer:
            return replace(subject, declared_by=declarer)
        return replace(subject, remedy=None)

    return [
        replace(check, subjects=tuple(_hint(subject) for subject in check.subjects))
        for check in checks
    ]


def _required_policy_index(
    deps: list[DependencyReference],
    dep_names: set[str] | DependencyPolicyIndex | None,
) -> DependencyPolicyIndex:
    """Reuse a rich snapshot or honor the legacy supplied-name contract."""
    from .matcher import DependencyPolicyIndex

    if isinstance(dep_names, DependencyPolicyIndex):
        return dep_names
    if dep_names is not None:
        return DependencyPolicyIndex.from_names(dep_names)
    return DependencyPolicyIndex.from_dependencies(deps)


def _declared_then_bundled(
    deps: Sequence[DependencyReference], bundled: Sequence[DependencyReference]
) -> list[tuple[DependencyReference, PolicyRemedy | None]]:
    """Each declared dependency, then each bundled one not declared, with its remedy.

    A declared dependency's violation suggests removing it from apm.yml; a
    bundled one has no apm.yml entry, so it suggests no edit.
    """
    keys = {dep.get_unique_key() for dep in deps}
    return [(dep, PolicyRemedy.REMOVE) for dep in deps] + [
        (dep, None) for dep in bundled if dep.get_unique_key() not in keys
    ]


def _check_dependency_allowlist(
    deps: list[DependencyReference],
    policy: DependencyPolicy,
    bundle: LocalBundleSubjects | None = None,
) -> CheckResult:
    """Check 1: every dependency matches policy allow list.

    A local *bundle* is judged by the packages it records, never by its
    author-chosen name; one that records none is refused (#4646).
    """
    from .matcher import (
        check_dependency_allowed,
        dependency_allow_excludes,
        dependency_policy_subject,
    )

    if policy.allow is None:
        return CheckResult(
            name="dependency-allowlist",
            passed=True,
            message="No dependency allow list configured",
        )

    subjects: list[PolicySubject] = []
    hits: list[RuleHit] = []
    for dep, remedy in _declared_then_bundled(deps, bundle.packages if bundle else ()):
        allowed, reason = check_dependency_allowed(dep, policy)
        if not allowed and "not in allowed" in reason:
            hits.append(
                allow_hit(len(subjects), "dependencies.allow", dependency_allow_excludes(dep))
            )
            subjects.append(PolicySubject(dependency_policy_subject(dep), reason, remedy))
    if bundle is not None and not bundle.packages:
        hits.append(allow_hit(len(subjects), "dependencies.allow", lambda _patterns: True))
        subjects.append(_unmatchable_bundle_subject(bundle))

    if not subjects:
        return CheckResult(
            name="dependency-allowlist",
            passed=True,
            message="All dependencies match allow list",
        )
    return _subjects_result(
        "dependency-allowlist",
        f"{len(subjects)} dependency(ies) not in allow list",
        subjects,
        hits=hits,
    )


def _unmatchable_bundle_subject(bundle: LocalBundleSubjects) -> PolicySubject:
    """The allow-list refusal of a local bundle that records no packages (#4646).

    Passing it would let any content through an allow list under an
    author-chosen name, so it fails closed.
    """
    from .matcher import dependency_policy_subject

    ref = dependency_policy_subject(bundle.names[0]) if bundle.names else "local bundle"
    return PolicySubject(
        ref,
        "the bundle records no packages for dependencies.allow to match, and a bundle "
        f"name never satisfies the allow list. {BUNDLE_PACKAGES_UNRECORDED.sentence()}",
        None,
    )


def _check_dependency_denylist(
    deps: list[DependencyReference],
    policy: DependencyPolicy,
    bundled: Sequence[DependencyReference] = (),
) -> CheckResult:
    """Check 2: no dependency matches policy deny list.

    *bundled* are packages a local bundle or a pack ships without an apm.yml
    entry in this project; they meet the deny list only, and their
    violations suggest no apm.yml edit. One declared in *deps* is judged once.
    """
    from .matcher import dependency_policy_subject, dependency_policy_verdict

    if not policy.effective_deny:
        return CheckResult(
            name="dependency-denylist",
            passed=True,
            message="No dependency deny list configured",
        )

    subjects: list[PolicySubject] = []
    hits: list[RuleHit] = []
    for dep, remedy in _declared_then_bundled(deps, bundled):
        _allowed, reason, denied = dependency_policy_verdict(dep, policy)
        if denied is not None:
            hits.append(entry_hit(len(subjects), "dependencies.deny", denied))
            subjects.append(PolicySubject(dependency_policy_subject(dep), reason, remedy))

    if not subjects:
        return CheckResult(
            name="dependency-denylist",
            passed=True,
            message="No dependencies match deny list",
        )
    return _subjects_result(
        "dependency-denylist",
        f"{len(subjects)} dependency(ies) match deny list",
        subjects,
        hits=hits,
    )


def _check_required_packages(
    deps: list[DependencyReference],
    policy: DependencyPolicy,
    *,
    dep_names: set[str] | DependencyPolicyIndex | None = None,
) -> CheckResult:
    """Check 3: every required package is in the resolved graph (#5991)."""
    if not policy.effective_require:
        return CheckResult(
            name="required-packages",
            passed=True,
            message="No required packages configured",
        )

    index = _required_policy_index(deps, dep_names)
    subjects: list[PolicySubject] = []
    hits: list[RuleHit] = []
    for req in policy.effective_require:
        pkg_name = req.split("#", 1)[0]
        if index.find_name(pkg_name) is None:
            hits.append(entry_hit(len(subjects), "dependencies.require", req))
            subjects.append(_unresolved_required_subject(index, pkg_name))

    if not subjects:
        return CheckResult(
            name="required-packages",
            passed=True,
            message="All required packages present in the resolved graph",
        )
    return CheckResult(
        name="required-packages",
        passed=False,
        message=f"{len(subjects)} required package(s) missing from the resolved graph."
        + _wrong_host_hint(index, subjects),
        details=[subject.ref for subject in subjects],
        subjects=tuple(subjects),
        rule_hits=tuple(hits),
    )


def _unresolved_required_subject(index: DependencyPolicyIndex, pkg_name: str) -> PolicySubject:
    """Explain a ``require`` entry that identifies no declared dependency.

    When the same package is declared on another host, name both fixes;
    otherwise the package must be added to apm.yml.
    """
    fix = _wrong_host_fix(index, pkg_name)
    if fix is not None:
        return PolicySubject(pkg_name, f"required by org policy, but {fix}", remedy=None)
    return PolicySubject(pkg_name, "required by org policy but not declared", PolicyRemedy.ADD)


def _wrong_host_fix(index: DependencyPolicyIndex, pkg_name: str) -> str | None:
    """Describe a same-path package declared on another host, manifest fix first.

    The declared host is not trusted by default: it may be a typosquat, so the
    policy rewrite is offered only for a host the reader trusts.
    """
    mismatch = index.host_mismatch(pkg_name)
    if mismatch is None:
        return None
    wanted, declared = mismatch
    where = declared.host or "a local path"
    return (
        f"'{pkg_name}' is declared on {where}, not {wanted} -- declare it on {wanted}, "
        f"or, if {where} is trusted, change the policy require entry to "
        f"'{declared.require_entry}'"
    )


def _wrong_host_hint(index: DependencyPolicyIndex, subjects: Iterable[PolicySubject]) -> str:
    """Append the wrong-host fixes to a check message.

    ``apm audit --ci`` prints the message and details, not subject reasons, so
    the fix must be in the message to reach the user.
    """
    fixes = [fix for subject in subjects if (fix := _wrong_host_fix(index, subject.ref))]
    return f" {'; '.join(fixes)}." if fixes else ""


def required_packages_not_installed(
    declared: Iterable[DependencyReference],
    installing: Iterable[DependencyReference],
    lock: LockFile | None,
    policy: DependencyPolicy,
) -> list[str]:
    """Required packages the project declares that neither *lock* records nor this
    install locks: a named install passes them, and ``apm audit --ci`` flags them."""
    if not policy.effective_require:
        return []
    index = _required_policy_index(list(declared), None)
    installing_keys = {dep.get_unique_key() for dep in installing}
    pending: list[str] = []
    for req in policy.effective_require:
        pkg_name = req.split("#", 1)[0]
        match = index.find(pkg_name)
        if match is None or match.lock_key in installing_keys:
            continue
        if lock is None or match.locked_in(lock) is None:
            pending.append(pkg_name)
    return pending


def _check_required_packages_deployed(
    deps: list[DependencyReference],
    lock: LockFile | None,
    policy: DependencyPolicy,
    *,
    dep_names: set[str] | DependencyPolicyIndex | None = None,
    installing: bool = False,
) -> CheckResult:
    """Check 4: required packages are PRESENT in the lockfile (issue #1873, Gap B).

    *installing* means the caller is the install that locks *deps*: a declared
    required package it is about to record is not absent, or the check would
    block the very install that satisfies it.

    Asserts package PRESENCE, not materialised ``deployed_files``. A package
    can be legitimately present-but-parked -- resolved and locked, with its
    executable primitives gated pending approval (``exec_status =
    gated_pending_approval``) and therefore zero deployed files yet. The old
    ``not locked.deployed_files`` test mis-fired on exactly that healthy state
    and blocked installs that should succeed. Executable trust is now audited
    separately by ``required-executable-untrusted``.
    """
    if not policy.effective_require or lock is None:
        return CheckResult(
            name="required-packages-deployed",
            passed=True,
            message="No required packages to verify deployment",
        )

    index = _required_policy_index(deps, dep_names)
    unresolved: list[PolicySubject] = []
    absent: list[PolicySubject] = []
    # The require entry behind each absent / unresolved subject (#6000).
    absent_reqs: list[str] = []
    unresolved_reqs: list[str] = []
    for req in policy.effective_require:
        pkg_name = req.split("#", 1)[0]
        match = index.find(pkg_name)
        if match is None:
            # Never skip: the entry cannot locate its lock row by identity.
            unresolved.append(_unresolved_required_subject(index, pkg_name))
            unresolved_reqs.append(req)
        elif match.locked_in(lock) is None and not installing:
            # PRESENCE, not deployment: the package must appear in the lockfile.
            absent.append(
                PolicySubject(
                    pkg_name,
                    "required package absent from the lockfile -- "
                    f"{REQUIRED_PACKAGE_UNLOCKED.clause()}",
                    remedy=None,
                )
            )
            absent_reqs.append(req)

    if not unresolved and not absent:
        return CheckResult(
            name="required-packages-deployed",
            passed=True,
            message="All required packages present in lockfile",
        )
    messages: list[str] = []
    if absent:
        messages.append(
            f"{len(absent)} required package(s) absent from the lockfile. "
            f"Hint: {REQUIRED_PACKAGE_UNLOCKED.sentence()}"
        )
    if unresolved:
        messages.append(
            f"{len(unresolved)} require entry(ies) match no package in the resolved graph."
            + _wrong_host_hint(index, unresolved)
        )
    subjects = absent + unresolved
    return CheckResult(
        name="required-packages-deployed",
        passed=False,
        message=" ".join(messages),
        details=[subject.ref for subject in subjects],
        subjects=tuple(subjects),
        rule_hits=tuple(
            entry_hit(i, "dependencies.require", req)
            for i, req in enumerate(absent_reqs + unresolved_reqs)
        ),
    )


def _check_required_executable_untrusted(
    deps: list[DependencyReference],
    lock: LockFile | None,
    exec_policy: ExecutablesPolicy,
    *,
    dep_names: set[str] | DependencyPolicyIndex | None = None,
) -> CheckResult:
    """Check 4b: required-executable packages must be TRUSTED, not parked.

    For every package in the org ``executables.require`` set, the lockfile's
    ``exec_status`` must be ``deployed``. A present-but-parked package
    (``gated_pending_approval``) or a denied one is a hard CI failure here --
    the install itself SUCCEEDS so a developer can self-approve, but a fleet
    that mandates the executable cannot ship it untrusted (issue #1873).
    """
    required = tuple(exec_policy.require or ())
    if not required or lock is None:
        return CheckResult(
            name="required-executable-untrusted",
            passed=True,
            message="No required executables to verify",
        )

    from ..security.executables import TRUST_DEPLOYED

    index = _required_policy_index(deps, dep_names)
    untrusted: list[str] = []
    misnamed: list[PolicySubject] = []
    # The require entry behind each untrusted / misnamed subject (#6000).
    untrusted_reqs: list[str] = []
    misnamed_reqs: list[str] = []
    for req in required:
        pkg_name = req.split("#", 1)[0]
        match = index.find(pkg_name)
        if match is None:
            if index.host_mismatch(pkg_name) is not None:
                misnamed_reqs.append(req)
                misnamed.append(_unresolved_required_subject(index, pkg_name))
            continue  # undeclared: presence is audited by required-packages / -deployed
        locked = match.locked_in(lock)
        # Trusted when exec_status is absent (no executables declared) or when
        # the executable gate recorded a deployed state. Gated or denied
        # required executables are untrusted.
        if locked is None or (
            locked.exec_status is not None and locked.exec_status != TRUST_DEPLOYED
        ):
            untrusted_reqs.append(req)
            untrusted.append(pkg_name)

    if not untrusted and not misnamed:
        return CheckResult(
            name="required-executable-untrusted",
            passed=True,
            message="All required executables are trusted",
        )
    messages: list[str] = []
    if untrusted:
        recommend = set(exec_policy.recommend or ())
        remedy = "Trust them to deploy: `apm approve <package>` per package."
        if any(pkg in recommend for pkg in untrusted):
            remedy += (
                " Org-recommended packages can be bulk-trusted with `apm approve --recommended`."
            )
        messages.append(f"{len(untrusted)} required executable(s) present but untrusted. {remedy}")
    if misnamed:
        messages.append(
            f"{len(misnamed)} required executable(s) name another host."
            + _wrong_host_hint(index, misnamed)
        )
    subjects = [
        PolicySubject(
            pkg,
            f"required executable present but untrusted -- trust it with `apm approve {pkg}`",
            remedy=None,
        )
        for pkg in untrusted
    ] + misnamed
    return CheckResult(
        name="required-executable-untrusted",
        passed=False,
        message=" ".join(messages),
        details=[subject.ref for subject in subjects],
        subjects=tuple(subjects),
        rule_hits=tuple(
            entry_hit(i, "executables.require", req)
            for i, req in enumerate(untrusted_reqs + misnamed_reqs)
        ),
    )


def _check_required_package_version(
    deps: list[DependencyReference],
    lock: LockFile | None,
    policy: DependencyPolicy,
    *,
    dep_names: set[str] | DependencyPolicyIndex | None = None,
) -> CheckResult:
    """Check 5: required packages with version pins match per resolution strategy."""
    pinned = [(r, r.split("#", 1)) for r in policy.effective_require if "#" in r]
    if not pinned or lock is None:
        return CheckResult(
            name="required-package-version",
            passed=True,
            message="No version-pinned required packages",
        )

    resolution = policy.require_resolution
    violations: list[PolicySubject] = []
    warnings: list[PolicySubject] = []
    reqs: dict[int, list[str]] = {0: [], 1: []}  # warnings, violations -> entries (#6000)

    index = _required_policy_index(deps, dep_names)

    for req, parts in pinned:
        pkg_name, expected_ref = parts[0], parts[1]

        # Without a manifest dependency there is no host/source authority from
        # which to derive casing: an undeclared name keeps the legacy raw lock
        # lookup (checks 3 and 4 report it unmatched). A same-path package
        # declared on another host is never compared; check 3 names the fix.
        match = index.find_or_undeclared(pkg_name)
        locked = match.locked_in(lock) if match is not None else None
        if locked is not None:
            actual_ref = locked.resolved_ref or ""
            if actual_ref != expected_ref:
                detail = PolicySubject(
                    pkg_name,
                    f"expected ref '{expected_ref}', got '{display_ref(actual_ref)}'",
                    remedy=None,
                )
                blocking = resolution in ("block", "policy-wins")
                (violations if blocking else warnings).append(detail)
                reqs[int(blocking)].append(req)

    hits = [
        hit
        for i, req in enumerate(reqs[int(bool(violations))])
        for hit in (
            entry_hit(i, "dependencies.require", req),
            value_hit(i, "dependencies.require_resolution", resolution),
        )
    ]
    if not violations:
        return _subjects_result(
            "required-package-version",
            "Required package versions match"
            + (f" (warnings: {len(warnings)})" if warnings else ""),
            warnings,
            passed=True,
            hits=hits,
        )
    return _subjects_result(
        "required-package-version",
        f"{len(violations)} version mismatch(es)",
        violations,
        hits=hits,
    )


def _check_transitive_depth(
    lock: LockFile | None,
    policy: DependencyPolicy,
) -> CheckResult:
    """Check 6: no lockfile dep exceeds max_depth."""
    if lock is None or policy.max_depth >= 50:
        return CheckResult(
            name="transitive-depth",
            passed=True,
            message="No transitive depth limit configured"
            if policy.max_depth >= 50
            else "No lockfile to check",
        )

    violations = [
        PolicySubject(key, f"depth {dep.depth} exceeds limit {policy.max_depth}", remedy=None)
        for key, dep in lock.dependencies.items()
        if dep.depth > policy.max_depth
    ]

    if not violations:
        return CheckResult(
            name="transitive-depth",
            passed=True,
            message=f"All dependencies within depth limit ({policy.max_depth})",
        )
    return _subjects_result(
        "transitive-depth",
        f"{len(violations)} dependency(ies) exceed max depth {policy.max_depth}",
        violations,
        hits=value_hits(len(violations), "dependencies.max_depth", policy.max_depth),
    )


def _check_mcp_allowlist(
    mcp_deps: list,
    policy: McpPolicy,
) -> CheckResult:
    """Check 7: MCP server names match allow list."""
    from .matcher import check_mcp_allowed, first_matching_pattern

    if policy.allow is None:
        return CheckResult(
            name="mcp-allowlist",
            passed=True,
            message="No MCP allow list configured",
        )

    violations: list[PolicySubject] = []
    hits: list[RuleHit] = []
    for mcp in mcp_deps:
        allowed, reason = check_mcp_allowed(mcp.name, policy)
        if not allowed and "not in allowed" in reason:
            excludes = lambda pats, name=mcp.name: first_matching_pattern(name, pats) is None  # noqa: E731
            hits.append(allow_hit(len(violations), "mcp.allow", excludes))
            violations.append(PolicySubject(mcp.name, reason))

    if not violations:
        return CheckResult(
            name="mcp-allowlist",
            passed=True,
            message="All MCP servers match allow list",
        )
    return _subjects_result(
        "mcp-allowlist",
        f"{len(violations)} MCP server(s) not in allow list",
        violations,
        hits=hits,
    )


def _check_mcp_denylist(
    mcp_deps: list,
    policy: McpPolicy,
) -> CheckResult:
    """Check 8: no MCP server matches deny list."""
    from .matcher import mcp_policy_verdict

    if not policy.deny:
        return CheckResult(
            name="mcp-denylist",
            passed=True,
            message="No MCP deny list configured",
        )

    violations: list[PolicySubject] = []
    hits: list[RuleHit] = []
    for mcp in mcp_deps:
        _allowed, reason, denied = mcp_policy_verdict(mcp.name, policy)
        if denied is not None:
            hits.append(entry_hit(len(violations), "mcp.deny", denied))
            violations.append(PolicySubject(mcp.name, reason))

    if not violations:
        return CheckResult(
            name="mcp-denylist",
            passed=True,
            message="No MCP servers match deny list",
        )
    return _subjects_result(
        "mcp-denylist",
        f"{len(violations)} MCP server(s) match deny list",
        violations,
        hits=hits,
    )


def _effective_mcp_transports(
    mcp_deps: list,
    policy: McpPolicy,
) -> Mapping[str, EffectiveTransport]:
    """Resolve each server's effective canonical transports for check 9.

    Resolution queries the MCP registry for every registry server, with or
    without a declared ``transport:`` (install writes what the registry
    serves), so it runs only when ``mcp.transport.allow`` is configured.
    """
    if policy.transport.allow is None or not mcp_deps:
        return {}
    from ..integration.mcp_transport_resolution import resolve_effective_mcp_transports

    return resolve_effective_mcp_transports(mcp_deps)


def _check_mcp_transport(
    effective_transports: Mapping[str, EffectiveTransport],
    policy: McpPolicy,
) -> CheckResult:
    """Check 9: effective MCP transports match the policy allow list.

    *effective_transports* maps each server name to the canonical
    transports APM may write for it, or an ``UnresolvedTransport`` reason.
    ``policy.transport.allow`` is canonical from the parser.
    """
    from ..mcp_transport import UnresolvedTransport

    allowed_transports = policy.transport.allow
    if allowed_transports is None:
        return CheckResult(
            name="mcp-transport",
            passed=True,
            message="No MCP transport restrictions configured",
        )

    allowed_label = f"[{', '.join(allowed_transports)}]"
    violations: list[PolicySubject] = []
    hits: list[RuleHit] = []
    for name, transports in effective_transports.items():
        if isinstance(transports, UnresolvedTransport):
            hits.append(allow_hit(len(violations), "mcp.transport.allow", lambda _allow: True))
            violations.append(
                PolicySubject(
                    name,
                    f"effective transport unknown ({transports.reason}); "
                    f"cannot check it against allowed {allowed_label}. Check the server "
                    "name and registry URL, or make the MCP registry reachable, then "
                    "retry. A declared 'transport:' cannot stand in: install writes the "
                    "transport the registry serves",
                )
            )
            continue
        for transport in sorted(t for t in transports if t not in allowed_transports):
            excludes = lambda allow, t=transport: t not in allow  # noqa: E731
            hits.append(allow_hit(len(violations), "mcp.transport.allow", excludes))
            violations.append(
                PolicySubject(name, f"transport '{transport}' not in allowed {allowed_label}")
            )

    if not violations:
        return CheckResult(
            name="mcp-transport",
            passed=True,
            message="All MCP transports comply with policy",
        )
    return _subjects_result(
        "mcp-transport",
        f"{len(violations)} MCP transport violation(s)",
        violations,
        hits=hits,
    )


def _check_mcp_self_defined(
    mcp_deps: list,
    policy: McpPolicy,
) -> CheckResult:
    """Check 10: self-defined MCP servers comply with policy."""
    self_defined_policy = policy.self_defined
    if self_defined_policy == "allow":
        return CheckResult(
            name="mcp-self-defined",
            passed=True,
            message="Self-defined MCP servers allowed",
        )

    self_defined = [m for m in mcp_deps if m.registry is False]
    if not self_defined:
        return CheckResult(
            name="mcp-self-defined",
            passed=True,
            message="No self-defined MCP servers found",
        )

    subjects = [PolicySubject(m.name, "self-defined server") for m in self_defined]
    hits = value_hits(len(subjects), "mcp.self_defined", self_defined_policy)
    if self_defined_policy == "deny":
        return _subjects_result(
            "mcp-self-defined",
            f"{len(self_defined)} self-defined MCP server(s) denied by policy",
            subjects,
            hits=hits,
        )
    # warn -- pass but with details
    return _subjects_result(
        "mcp-self-defined",
        f"{len(self_defined)} self-defined MCP server(s) (warn)",
        subjects,
        passed=True,
        hits=hits,
    )


def _check_mcp_trust_transitive(mcp_deps: list, policy: McpPolicy) -> CheckResult:
    """Check 10b: with ``mcp.trust_transitive`` false, transitive servers need mcp.allow.

    A transitive server (declared by a package at lock depth > 1, and not
    re-declared by the root apm.yml) passes only when ``mcp.allow`` lists it
    (req-sc-016). A direct dependency's server is not transitive.
    """
    from ..security.trust import transitive_server_listed

    if policy.trust_transitive:
        return _trust_transitive_result(())
    root = {m.name for m in mcp_deps if not getattr(m, "resolved_by", None)}
    transitive = sorted({m.name for m in mcp_deps if getattr(m, "declared_depth", 0) > 1} - root)
    return _trust_transitive_result(
        [name for name in transitive if not transitive_server_listed(name, policy)], policy
    )


def mcp_policy_checks(mcp_list: list, policy: ApmPolicy) -> list[CheckResult]:
    """Run org MCP checks 7-10b (allow, deny, transport, self-defined, trust_transitive).

    The one composition of the MCP checks: the install gate and the native
    Claude plugin route (which vets the servers a plugin declares) both use it.
    """
    return [
        _check_mcp_allowlist(mcp_list, policy.mcp),
        _check_mcp_denylist(mcp_list, policy.mcp),
        _check_mcp_transport(_effective_mcp_transports(mcp_list, policy.mcp), policy.mcp),
        _check_mcp_self_defined(mcp_list, policy.mcp),
        _check_mcp_trust_transitive(mcp_list, policy.mcp),
    ]


def mcp_policy_restricts(policy: ApmPolicy) -> bool:
    """Whether checks 7-10 can reject some self-defined server.

    A server APM cannot read can only be shown to comply with a policy that
    restricts nothing; any allow, deny, transport or self-defined rule makes
    it fail closed.
    """
    mcp = policy.mcp
    return bool(
        mcp.allow is not None
        or mcp.deny
        or mcp.transport.allow is not None
        or mcp.self_defined == "deny"
    )


def _check_compilation_target(
    targets: tuple[str, ...] | None,
    policy: CompilationPolicy,
    *,
    source: str = "apm.yml",
    personal: tuple[str, ...] = (),
    deployed: tuple[str, ...] | None = None,
) -> CheckResult:
    """Check 11: the selected target profiles match compilation-target policy.

    *targets* must be an :attr:`EffectiveTargetDecision.canonical_targets`
    projection: aliases resolved, ``all`` expanded, MCP-only targets mapped to
    their primitive profile. ``None`` means nothing is selected; an empty tuple
    is a declared empty team (``targets: []``), which ``enforce`` judges (#6968).
    *personal* names this run's personal harnesses: ``allow`` judges them, never
    ``enforce``. *deployed*, when given, is the set this run deploys, which ``allow``
    judges instead of *targets* plus *personal* (a ``--target`` run deploys only its
    own set, while ``enforce`` still judges the team declaration).
    """
    from ..core.target_detection import (
        EffectiveTargetDecision,
        canonical_policy_target_name,
        canonical_policy_target_names,
    )

    enforce = canonical_policy_target_name(policy.target.enforce)
    allow = canonical_policy_target_names(policy.target.allow)

    if not enforce and allow is None:
        return CheckResult(
            name="compilation-target",
            passed=True,
            message="No compilation target restrictions configured",
        )

    if targets is None and not personal:
        return CheckResult(
            name="compilation-target",
            passed=True,
            message="No compilation target set in manifest",
        )

    target_list = list(targets or ())
    failures: list[CheckResult] = []
    if enforce and targets is not None:
        required = (
            EffectiveTargetDecision("all", "policy").canonical_targets or ()
            if enforce == "all"
            else (enforce,)
        )
        missing = [name for name in required if name not in target_list]
        if missing:
            failures.append(_enforce_failure(enforce, missing, target_list, source, policy))
    # allow is judged whether or not enforce is set (#6968): both can fail.
    if allow is not None:
        judged = (
            list(deployed)
            if deployed is not None
            else [*target_list, *(name for name in personal if name not in target_list)]
        )
        disallowed = [name for name in judged if name not in allow]
        if disallowed:
            failures.append(_allow_failure(disallowed, judged, allow, source, len(failures)))
    if failures:
        return _merged_failures(failures)

    return CheckResult(
        name="compilation-target",
        passed=True,
        message="Compilation target compliant",
    )


def _allow_failure(
    disallowed: list[str], judged: list[str], allow, source: str, index: int
) -> CheckResult:
    """The allow verdict for *disallowed*; *index* is its detail's position."""
    from ..core.target_detection import canonical_policy_target_names

    return CheckResult(
        name="compilation-target",
        passed=False,
        message=f"Target(s) {disallowed} not in allowed list {sorted(allow)}",
        details=[f"targets: {judged} (source: {source}), allowed: {sorted(allow)}"],
        rule_hits=(
            allow_hit(
                index,
                "compilation.target.allow",
                lambda listed: bool(
                    set(disallowed) - set(canonical_policy_target_names(listed) or ())
                ),
            ),
        ),
    )


def _merged_failures(failures: list[CheckResult]) -> CheckResult:
    """One compilation-target verdict naming every rule the selection fails."""
    if len(failures) == 1:
        return failures[0]
    first = failures[0]
    return CheckResult(
        name="compilation-target",
        passed=False,
        message="; ".join(failure.message for failure in failures),
        details=[detail for failure in failures for detail in failure.details],
        rule_hits=tuple(hit for failure in failures for hit in failure.rule_hits),
        remediations=first.remediations,
        next_step=first.next_step,
    )


def _enforce_failure(
    enforce: str, missing: list[str], target_list: list[str], source: str, policy
) -> CheckResult:
    """The enforce verdict, naming the add that declares the missing target (#6968)."""
    from ..core.remediation import TEAM_TARGETS_DECLARE

    remedy = (TEAM_TARGETS_DECLARE.with_command(f"apm targets add {missing[0]}"),)
    return CheckResult(
        name="compilation-target",
        passed=False,
        message=f"Enforced target '{enforce}' not present in {target_list}",
        details=[f"targets: {target_list} (source: {source}), enforced: {enforce}"],
        rule_hits=(value_hit(0, "compilation.target.enforce", policy.target.enforce),),
        remediations=remedy,
        next_step=remedy[0].sentence(),
    )


def _check_compilation_strategy(
    raw_yml: dict | None,
    policy: CompilationPolicy,
) -> CheckResult:
    """Check 12: compilation strategy matches policy."""
    enforce = policy.strategy.enforce
    if not enforce:
        return CheckResult(
            name="compilation-strategy",
            passed=True,
            message="No compilation strategy enforced",
        )

    compilation = (raw_yml or {}).get("compilation", {})
    strategy = compilation.get("strategy") if isinstance(compilation, dict) else None
    if not strategy:
        return CheckResult(
            name="compilation-strategy",
            passed=True,
            message="No compilation strategy set in manifest",
        )

    if strategy != enforce:
        return CheckResult(
            name="compilation-strategy",
            passed=False,
            message=f"Strategy '{strategy}' does not match enforced '{enforce}'",
            details=[f"strategy: {strategy}, enforced: {enforce}"],
            rule_hits=(value_hit(0, "compilation.strategy.enforce", enforce),),
        )
    return CheckResult(
        name="compilation-strategy",
        passed=True,
        message="Compilation strategy compliant",
    )


def _check_source_attribution(
    raw_yml: dict | None,
    policy: CompilationPolicy,
) -> CheckResult:
    """Check 13: source attribution enabled if policy requires."""
    if not policy.source_attribution:
        return CheckResult(
            name="source-attribution",
            passed=True,
            message="Source attribution not required by policy",
        )

    compilation = (raw_yml or {}).get("compilation", {})
    attribution = compilation.get("source_attribution") if isinstance(compilation, dict) else None
    if attribution is True:
        return CheckResult(
            name="source-attribution",
            passed=True,
            message="Source attribution enabled",
        )
    return CheckResult(
        name="source-attribution",
        passed=False,
        message="Source attribution required by policy but not enabled in manifest",
        details=["Set compilation.source_attribution: true in apm.yml"],
        rule_hits=(value_hit(None, "compilation.source_attribution", True),),
    )


def _check_required_manifest_fields(
    raw_yml: dict | None,
    policy: ManifestPolicy,
) -> CheckResult:
    """Check 14: all required fields are present with non-empty values."""
    if not policy.required_fields:
        return CheckResult(
            name="required-manifest-fields",
            passed=True,
            message="No required manifest fields configured",
        )

    data = raw_yml or {}
    missing: list[str] = []
    for field_name in policy.required_fields:
        value = data.get(field_name)
        if not value:  # None, empty string, missing
            missing.append(field_name)

    if not missing:
        return CheckResult(
            name="required-manifest-fields",
            passed=True,
            message="All required manifest fields present",
        )
    return CheckResult(
        name="required-manifest-fields",
        passed=False,
        message=f"{len(missing)} required manifest field(s) missing",
        details=missing,
        rule_hits=tuple(
            entry_hit(i, "manifest.required_fields", name) for i, name in enumerate(missing)
        ),
    )


_INCLUDES_NOT_PROVIDED = object()


def _check_includes_explicit(
    manifest_includes,
    policy: ManifestPolicy,
) -> CheckResult:
    """Check: manifest declares an explicit ``includes:`` list when policy requires it.

    ``manifest_includes`` is the parsed value of the manifest's ``includes:``
    field as exposed by :class:`APMPackage` -- one of ``None`` (field
    absent), the literal string ``"auto"``, or a list of repo-relative
    path strings.

    Violation when ``policy.require_explicit_includes`` is True and
    ``manifest_includes`` is ``None`` or ``"auto"``.
    """
    if not policy.require_explicit_includes:
        return CheckResult(
            name="explicit-includes",
            passed=True,
            message="Explicit includes not required by policy",
        )

    if manifest_includes is None:
        return CheckResult(
            name="explicit-includes",
            passed=False,
            message=(
                "Policy requires explicit 'includes:' paths but none are "
                "declared. Add 'includes: [<path>, ...]' to apm.yml with "
                "the paths you intend to publish."
            ),
            details=[
                "includes: <absent>, require_explicit_includes: true",
            ],
            rule_hits=(value_hit(0, "manifest.require_explicit_includes", True),),
        )

    if manifest_includes == "auto":
        return CheckResult(
            name="explicit-includes",
            passed=False,
            message=(
                "Policy requires explicit 'includes:' paths but manifest "
                "uses 'includes: auto'. Replace with an explicit list of "
                "paths."
            ),
            details=[
                "includes: 'auto', require_explicit_includes: true",
            ],
            rule_hits=(value_hit(0, "manifest.require_explicit_includes", True),),
        )

    return CheckResult(
        name="explicit-includes",
        passed=True,
        message="Manifest declares explicit includes paths",
    )


def _check_scripts_policy(
    raw_yml: dict | None,
    policy: ManifestPolicy,
) -> CheckResult:
    """Check 15: scripts section absent if policy denies it."""
    if policy.scripts != "deny":
        return CheckResult(
            name="scripts-policy",
            passed=True,
            message="Scripts allowed by policy",
        )

    scripts = (raw_yml or {}).get("scripts")
    if scripts:
        details = list(scripts.keys()) if isinstance(scripts, dict) else ["scripts"]
        return CheckResult(
            name="scripts-policy",
            passed=False,
            message="Scripts section present but denied by policy",
            details=details,
            rule_hits=value_hits(len(details), "manifest.scripts", "deny"),
        )
    return CheckResult(
        name="scripts-policy",
        passed=True,
        message="No scripts section (compliant with deny policy)",
    )


# Appended once to a non-empty unmanaged-files report so a flagged file is
# self-resolving: the reader learns how to track it or how to suppress it.
_UNMANAGED_NEXT_ACTION = (
    f"Next: {UNMANAGED_FILE_TRACK.clause()}, "
    "or add a glob to unmanaged_files.exclude to suppress it."
)


def _classify_primitive_type(rel_path: str) -> str | None:
    """Lazily classify an already-flagged unmanaged file by APM convention.

    Called ONLY on files already flagged as unmanaged -- never on the whole
    tree -- so a user can triage skill / agent / instruction / mcp artifacts.
    Returns ``None`` when the path matches no known primitive convention.
    """
    posix = rel_path.replace("\\", "/").lower()
    name = posix.rsplit("/", 1)[-1]
    segments = posix.split("/")
    # Explicit filename conventions win first (most specific signal).
    if name.endswith(".instructions.md"):
        return "instruction"
    if name.endswith(".agent.md"):
        return "agent"
    if name == "mcp.json" or name.endswith(".mcp.json"):
        return "mcp"
    if name == "skill.md":
        return "skill"
    # Directory-segment hints next (less specific). MCP is narrowed to a
    # dedicated ``.mcp/`` root -- a directory merely named ``mcp`` is not an
    # MCP config and must not mislabel files under it.
    if "instructions" in segments:
        return "instruction"
    if "agents" in segments:
        return "agent"
    if "skills" in segments:
        return "skill"
    if ".mcp" in segments:
        return "mcp"
    return None


def _check_unmanaged_files(
    project_root: Path,
    lock: LockFile | None,
    policy: UnmanagedFilesPolicy,
    *,
    dependency_deny: tuple[str, ...] | None = None,
    mcp_deny: tuple[str, ...] | None = None,
    projected_writes: Iterable[str] = (),
    personal_files: Iterable[str] = (),
) -> CheckResult:
    """Check 16: surface files in governance dirs not tracked in apm.lock.yaml.

    This is the ONE unified unmanaged-files report. Each flagged file is
    enriched in-place (within this single scan) with a factual reason, a lazy
    primitive-type classification, and -- where it matches APM's own
    ``dependencies.deny`` / ``mcp.deny`` -- a deny-conflict note for a human to
    resolve. Paths matching ``policy.exclude`` are suppressed. This is drift /
    divergence visibility, not supply-chain-attack prevention.

    *projected_writes* are project-relative files an install is about to
    create or edit through server ownership (MCP, LSP and hook configs, #4956):
    they carry no ``deployed_files`` claim, so each is judged here with the
    files already on disk, whether or not it exists yet.
    """
    from ..integration.hook_ownership import verified_apm_hook_files
    from .matcher import first_matching_pattern

    if policy.effective_action == "ignore":
        return CheckResult(
            name="unmanaged-files",
            passed=True,
            message="Unmanaged files check disabled (action: ignore)",
        )

    exclude = policy.exclude or ()

    deployed: set[str] = set(verified_apm_hook_files(project_root, lock)) if lock else set()
    deployed_dir_prefixes: list[str] = []
    if lock:
        for _key, dep in lock.dependencies.items():
            for f in dep.deployed_files:
                cleaned = f.rstrip("/")
                deployed.add(cleaned)
                if f.endswith("/"):
                    deployed_dir_prefixes.append(cleaned + "/")

    # Personal files are never locked, but receipt-proven ones APM keeps out of git are
    # APM's, not unmanaged (#5955 (c)); an install adds the ones it proved or wrote.
    from apm_cli.install.overlay_state import excluded_personal_files

    deployed |= {*personal_files, *excluded_personal_files(project_root)}
    dir_prefix_tuple = tuple(deployed_dir_prefixes)

    scan = unmanaged_scan.scan_governed_files(project_root, policy.directories)
    if scan.capped:
        return CheckResult(
            name="unmanaged-files",
            passed=True,
            message=(
                f"Scan capped at {unmanaged_scan.MAX_UNMANAGED_SCAN_FILES:,} files "
                "-- skipping unmanaged-files check"
            ),
            details=[
                f"Governance directories contain > {unmanaged_scan.MAX_UNMANAGED_SCAN_FILES:,} files; "
                "consider adding exclude patterns in the unmanaged_files policy"
            ],
        )

    details: list[str] = []
    flagged: set[str] = set(scan.exempt)
    from .unmanaged_scan import absolute_claims

    absolute = absolute_claims(project_root, deployed, dir_prefix_tuple, scan.files)
    for rel, file_path in scan.files:
        if (
            rel in deployed or rel.startswith(dir_prefix_tuple) or rel in absolute
        ) and file_path.is_file():
            continue
        if first_matching_pattern(rel, exclude) is not None:
            continue
        flagged.add(rel)
        primitive_type = _classify_primitive_type(rel)
        deny_hit = _unmanaged_deny_conflict(rel, dependency_deny, mcp_deny)
        details.append(_format_unmanaged_detail(rel, primitive_type, deny_hit))
    for rel in _unclaimed_projected_writes(
        projected_writes, scan.roots, exclude, deployed, dir_prefix_tuple, flagged
    ):
        deny_hit = _unmanaged_deny_conflict(rel, dependency_deny, mcp_deny)
        details.append(_format_unmanaged_detail(rel, _classify_primitive_type(rel), deny_hit))
    unmanaged_count = len(details)
    notes = tuple(scan.notes)

    if not details and not scan.refused:
        return CheckResult(
            name="unmanaged-files",
            passed=True,
            message="No unmanaged files in governance directories",
            notes=notes,
        )

    # One report carries a single next-action hint after the per-file lines;
    # a refused entry (outside the project) leads and names its own fix.
    if details:
        details.append(_UNMANAGED_NEXT_ACTION)
    details[:0] = scan.refused
    refusal = scan.refused[0] if scan.refused and not unmanaged_count else None
    # Refused and flagged lines are violations; the trailing next-action line is advice.
    hits = value_hits(
        len(scan.refused) + unmanaged_count, "unmanaged_files.action", policy.effective_action
    )

    if policy.effective_action == "warn":
        return CheckResult(
            name="unmanaged-files",
            passed=True,
            message=refusal or f"{unmanaged_count} unmanaged file(s) found (warn)",
            details=details,
            notes=notes,
            rule_hits=hits,
        )

    # action == "deny"
    return CheckResult(
        name="unmanaged-files",
        passed=False,
        message=refusal or f"{unmanaged_count} unmanaged file(s) in governance directories",
        details=details,
        notes=notes,
        rule_hits=hits,
    )


class MarketplaceOrigins(NamedTuple):
    """Marketplace catalog origins ``marketplace.allow`` judges (#2903).

    *declared* holds the root ``marketplaces:`` entries; *resolved* holds
    ``(label, catalog origin)`` per marketplace-resolved dependency
    (:func:`marketplace_resolution_origins`).
    """

    declared: Sequence | None = None
    resolved: Sequence[tuple[str, str]] = ()


def marketplace_resolution_origins(
    lockfile,
    *,
    keys: Iterable[str] | None = None,
    provenance: Mapping[str, Mapping[str, str]] | None = None,
) -> tuple[tuple[str, str], ...]:
    """Return ``(label, catalog origin)`` for each marketplace-resolved dependency.

    Reads the lock rows' ``source_url`` and, for an install, the fresh
    resolutions in *provenance* (which replace the row they re-resolve).
    *keys* limits the set to the dependencies being installed; ``None``
    means every lock row (``apm audit --ci``). An empty origin means none
    was recorded (a local catalog or an older lock).
    """
    wanted = None if keys is None else set(keys)
    origins: dict[str, tuple[str, str]] = {}

    def _record(key: str, via: str | None, plugin: str | None, origin: str | None) -> None:
        if via and plugin and (wanted is None or key in wanted):
            origins[key] = (f"{plugin}@{via} ({key})", origin or "")

    for key, dep in getattr(lockfile, "dependencies", {}).items():
        _record(key, dep.discovered_via, dep.marketplace_plugin_name, dep.source_url)
    for key, prov in (provenance or {}).items():
        _record(
            key,
            prov.get("discovered_via"),
            prov.get("marketplace_plugin_name"),
            prov.get("source_url"),
        )
    return tuple(origins[key] for key in sorted(origins))


def _check_marketplace_allow(origins: MarketplaceOrigins, policy: MarketplacePolicy) -> CheckResult:
    """Check marketplace catalog origins against ``marketplace.allow`` (#2903).

    Covers the root ``marketplaces:`` entries and the origins resolved
    marketplace dependencies were taken from (lock rows and fresh
    resolutions, :func:`marketplace_resolution_origins`), so a committed
    lock cannot install from a catalog the list does not name. A local
    catalog, an unparseable source and a row with no recorded origin are
    refused: an allow-list must never pass an origin it cannot name.
    """
    from ..core.remediation import MARKETPLACE_ALLOW_READD
    from ..marketplace.project_marketplaces import declared_marketplace_origin
    from ..marketplace.source_identity import marketplace_policy_subject
    from .matcher import first_matching_pattern

    check_name = "marketplace-allow"
    patterns = tuple(marketplace_policy_subject(p) for p in policy.allow or ())

    def _disallowed(origin: str) -> str | None:
        subject = marketplace_policy_subject(origin) if origin else ""
        if subject and first_matching_pattern(subject, patterns) is not None:
            return None
        return subject

    subjects: list[PolicySubject] = []
    hits: list[RuleHit] = []

    def _excludes(subject: str):  # one authored allow list alone rejects *subject* (#6000)
        listed = lambda allow: tuple(marketplace_policy_subject(p) for p in allow)  # noqa: E731
        return lambda allow: not subject or first_matching_pattern(subject, listed(allow)) is None

    for entry in origins.declared or ():
        try:
            origin = declared_marketplace_origin(entry)
        except ValueError:
            origin = ""
        subject = _disallowed(origin)
        if subject is None:
            continue
        hits.append(allow_hit(len(subjects), "marketplace.allow", _excludes(subject)))
        reason = (
            f"origin '{subject or entry.source}' is not in the org policy marketplace.allow "
            "list; remove it from 'marketplaces:' in apm.yml or ask your org admin to allow it"
        )
        subjects.append(PolicySubject(f"marketplace '{entry.name}'", reason, remedy=None))
    for label, origin in origins.resolved:
        subject = _disallowed(origin)
        if subject is None:
            continue
        hits.append(allow_hit(len(subjects), "marketplace.allow", _excludes(subject)))
        # The lock carries a package's catalog provenance forward on every
        # write, so only dropping its apm.yml entry (which prunes the row)
        # and adding it back clears it; 'apm update' never does.
        problem = (
            f"resolved from catalog '{subject}', which is not in the org policy "
            "marketplace.allow list"
            if subject
            else "has no recorded catalog origin, so the org policy marketplace.allow list "
            "cannot admit it"
        )
        reason = f"{problem}; {MARKETPLACE_ALLOW_READD.clause()}, or ask your org admin to allow the catalog"
        subjects.append(PolicySubject(label, reason, remedy=None))
    if subjects:
        return CheckResult(
            name=check_name,
            passed=False,
            message=f"{len(subjects)} marketplace origin(s) not allowed by org policy",
            details=[f"{s.ref}: {s.reason}" for s in subjects],
            subjects=tuple(subjects),
            rule_hits=tuple(hits),
        )
    return CheckResult(name=check_name, passed=True, message="All marketplace origins are allowed")


def _check_pinned_constraints(
    deps: list[DependencyReference],
    policy: DependencyPolicy,
    direct_dep_keys: set[str] | None = None,
    declared_refs: Mapping[str, Sequence[DependencyReference]] | None = None,
) -> CheckResult:
    """Check: every direct dep declares a bounded constraint.

    Skipped (passes vacuously) when
    ``policy.require_pinned_constraint`` is ``False`` -- the default.

    Operates on the **declared** constraint, not the resolved one, so
    authors learn before the install completes that a moving ref
    slipped past review. After the resolve phase ``dep.reference``
    already holds the selected tag, so the install-pipeline callers
    pass ``declared_refs`` (unique key -> a snapshot of every declaration
    of it, see ``collect_declared_refs``) and the check classifies each
    of those instead (#3224); one bounded declaration never covers for an
    unbounded one sharing the key. ``apm audit`` passes the same
    snapshot (``collect_manifest_declarations``); install preflight already
    receives source-selected manifest deps and leaves it ``None``.

    When ``direct_dep_keys`` is provided, the check is restricted to
    direct dependencies only -- transitives are excluded, since the
    consumer cannot rewrite a constraint declared in a transitive
    package's own manifest. Callers that have direct-vs-transitive
    context (the install pipeline gate, the target-aware re-check,
    and the install preflight) should always pass it. When ``None``
    (legacy dep-only seam, or the audit wrapper that already iterates
    direct-only manifest deps) the check falls back to evaluating
    every dep in ``deps``.

    See ``_constraint_pinning.py`` for classification rules.
    """
    from ._constraint_pinning import classify_unbounded_reason, humanize_reason

    check_name = "dependency-pinned-constraint"
    if not policy.require_pinned_constraint:
        return CheckResult(
            name=check_name,
            passed=True,
            message="Pinned-constraint requirement disabled",
        )

    violations: list[PolicySubject] = []
    for dep in deps:
        unique_key = dep.get_unique_key()
        if direct_dep_keys is not None and unique_key not in direct_dep_keys:
            continue
        declared = declared_refs.get(unique_key) if declared_refs else None
        for judged in declared or (dep,):
            reason = classify_unbounded_reason(judged)
            if reason is None:
                continue
            violations.append(
                PolicySubject(
                    judged.get_canonical_dependency_string(),
                    humanize_reason(reason, judged),
                    remedy=PolicyRemedy.PIN,
                )
            )
    violations = list(dict.fromkeys(violations))
    hits = value_hits(len(violations), "dependencies.require_pinned_constraint", True)

    if not violations:
        return CheckResult(
            name=check_name,
            passed=True,
            message="All dependencies use pinned constraints",
        )

    return _subjects_result(
        check_name,
        f"{len(violations)} dependency(ies) use unbounded constraints "
        "(hint: pin to a semver range, literal tag, or SHA)",
        violations,
        hits=hits,
    )


def _check_dependency_content_hashes(
    lockfile,
    policy: IntegrityPolicy,
) -> CheckResult:
    """Check that persisted non-local dependencies carry required hashes.

    The integrity decision remains owned by
    :func:`apm_cli.install.integrity.enforce_require_hashes`; this adapter only
    translates its fail-closed result into the public audit check vocabulary.
    A missing lockfile is handled by the baseline ``lockfile-exists`` check, and
    a project with no lockfile dependencies satisfies this rule vacuously.
    """
    check_name = "dependency-content-hashes"
    from apm_cli.install.integrity import (
        enforce_require_hashes,
        require_hashes_enabled,
    )

    if not require_hashes_enabled(policy):
        return CheckResult(
            name=check_name,
            passed=True,
            message="Dependency content hashes not required by policy",
        )
    if lockfile is None:
        return CheckResult(
            name=check_name,
            passed=True,
            message=("No lockfile available -- see lockfile-exists for required remediation"),
        )

    try:
        enforce_require_hashes(
            lockfile.get_package_dependencies(),
            enabled=True,
        )
    except RuntimeError as exc:
        from apm_cli.install.integrity import unhashed_dependencies, unhashed_dependency_names

        names = unhashed_dependency_names(
            unhashed_dependencies(lockfile.get_package_dependencies())
        )
        return CheckResult(
            name=check_name,
            passed=False,
            message=(
                f"Locked dependencies are missing required content hashes ({names}) -- "
                f"{CONTENT_HASHES_MISSING.clause()}"
            ),
            details=[str(exc)],
            rule_hits=(value_hit(0, "security.integrity.require_hashes", True),),
        )
    return CheckResult(
        name=check_name,
        passed=True,
        message="All locked dependencies carry required content hashes",
    )


# -- Aggregate runners ---------------------------------------------


def run_dependency_deny_check(
    deps: Iterable[DependencyReference],
    policy: ApmPolicy,
    bundled_deps: Iterable[DependencyReference] = (),
) -> CIAuditResult:
    """Judge *deps* and *bundled_deps* against ``dependencies.deny`` alone.

    For a command that ships content rather than installing it (``apm pack``):
    allow, require and pin rules judge what a project installs, not what it
    may hand on.
    """
    result = CIAuditResult()
    result.checks.append(
        _check_dependency_denylist(list(deps), policy.dependencies, list(bundled_deps))
    )
    return result


def run_dependency_policy_checks(  # noqa: PLR0913
    deps_to_install,
    *,
    lockfile=None,
    policy: ApmPolicy,
    mcp_deps=None,
    mcp_brought_in_by: Mapping[str, str] | None = None,
    effective_target: tuple[str, ...] | None = None,
    effective_target_source: str = "effective target",
    effective_personal_targets: tuple[str, ...] = (),
    effective_deployed_targets: tuple[str, ...] | None = None,
    fetch_outcome: str | None = None,
    fail_fast: bool = True,
    manifest_includes=_INCLUDES_NOT_PROVIDED,
    registries: dict[str, str] | None = None,
    direct_dep_keys: set[str] | None = None,
    source_deps: Iterable[DependencyReference] | None = None,
    declared_refs: Mapping[str, Sequence[DependencyReference]] | None = None,
    installing: bool = False,
    marketplace_origins: MarketplaceOrigins | None = None,
    bundled_deps: Iterable[DependencyReference] | LocalBundleSubjects = (),
    depth_lockfile: LockFile | None = None,
    require_deps: Iterable[DependencyReference] | None = None,
    root_mcp_deps: Sequence | None = None,
) -> CIAuditResult:
    """Evaluate :class:`ApmPolicy` against an already-resolved dependency set.

    Used by both ``apm audit --ci`` (after resolving from disk) and the
    install pipeline ``policy_gate`` phase.  Reuses the private ``_check_*``
    helpers -- no logic duplication.

    Parameters
    ----------
    deps_to_install:
        Iterable of ``DependencyReference`` (the resolved set, including
        transitives).  This is what ``InstallContext.deps_to_install``
        contains after the resolve phase.
    lockfile:
        An ``ApmLockfile`` / ``LockFile`` instance, or ``None``.  Needed
        for deployed-files and version-pin checks.
    depth_lockfile:
        Rows of the graph an install resolved; ``dependencies.max_depth``
        judges these instead of *lockfile* when given.
    policy:
        The effective :class:`ApmPolicy` to enforce.
    mcp_deps:
        Iterable of ``MCPDependency`` objects, or ``None``.  When the
        resolved set includes MCP entries they are checked against
        ``policy.mcp``.
    mcp_brought_in_by:
        Transitive MCP server name -> key of the direct apm.yml dependency
        that brings it in (``CurrentMcpConfigView.brought_in_by``). Removal
        hints for transitive servers name that entry; servers absent from
        the map get no apm.yml edit hint.
    effective_target:
        The ``EffectiveTargetDecision.canonical_targets`` projection of the
        resolved target selection, or ``None``. When ``None``
        target/compilation checks are **skipped** (they belong to the
        separate W2-target-aware call).
    effective_target_source:
        Where the target selection came from (``apm.yml``, ``--target flag``,
        ...), named in compilation-target violation details.
    effective_personal_targets:
        This run's personal harnesses, judged by ``allow`` only, never by
        ``enforce`` (#6968).
    effective_deployed_targets:
        The set this run deploys, which ``allow`` judges; ``None`` judges the
        effective target plus the personal harnesses.
    fetch_outcome:
        Human-readable label for diagnostic context (e.g.
        ``"cached"``, ``"fetched"``).  Currently informational only.
    fail_fast:
        Stop after the first failing check (default ``True``).
    manifest_includes:
        The parsed value of the manifest's ``includes:`` field
        (``None``, ``"auto"``, or a list of paths).  When omitted,
        the ``explicit-includes`` check is skipped -- callers that
        do not have manifest information available (e.g. dep-only
        seams) can leave it unset.
    direct_dep_keys:
        Optional set of ``DependencyReference.get_unique_key()`` for
        the direct (manifest-declared) deps. When supplied, the
        ``require_pinned_constraint`` check only evaluates direct
        deps -- transitive entries are excluded because the consumer
        cannot rewrite a constraint declared inside a transitive
        package's own manifest. When ``None`` (legacy dep-only seam
        and the audit wrapper that already iterates direct-only
        manifest deps) every dep in ``deps_to_install`` is evaluated.
    source_deps:
        Optional dependency set for the allow/deny source checks. Defaults
        to ``deps_to_install``. The audit wrapper passes effective direct deps
        (production, dev, and ``replace``-selected sources) plus locked
        transitive deps so every installed source is gated.
    declared_refs:
        Optional map of ``get_unique_key()`` -> a snapshot of every
        declaration of that direct dep (``collect_declared_refs``). The
        resolve phase rewrites ``dep.reference`` to the selected tag, so
        the install-pipeline callers pass the declarations they captured
        beforehand and ``require_pinned_constraint`` judges the authored
        constraint rather than the selected tag (#3224).
    installing:
        ``True`` for the install gate, which is about to lock
        *deps_to_install*: a declared required package missing only from
        the previous lockfile does not block the install that records it.
    marketplace_origins:
        The root manifest's ``marketplaces:`` entries and the catalog
        origins of marketplace-resolved dependencies (lock rows and fresh
        resolutions), checked against ``marketplace.allow`` when the policy
        sets it, so a lock cannot bypass it.
    require_deps:
        Optional dependency set the required-package checks judge. Defaults
        to ``deps_to_install``. A named install resolves only the named
        subtree, so the install gate passes the whole declared set (#5964).
    bundled_deps:
        Packages shipped without an apm.yml entry in this project. A plain
        iterable meets ``dependencies.deny`` only. A local bundle's
        :class:`LocalBundleSubjects` meets deny with its name and packages,
        and ``dependencies.allow`` with its packages alone (#4646). Require
        and pin checks judge the project's own declarations.

    Returns
    -------
    CIAuditResult
        Contains individual :class:`CheckResult` entries.  The caller
        decides how to map ``enforcement`` level (block vs warn) onto
        these results.

    Notes
    -----
    ``require_resolution: project-wins`` semantics (rubber-duck I7):
    version-pin mismatches are downgraded to warnings; missing required
    packages still block; inherited org deny still wins.  This is
    handled inside ``_check_required_package_version`` which already
    reads ``policy.dependencies.require_resolution``.

    Does **not** load ``apm.yml`` from disk -- the caller supplies the
    resolved dep set directly.
    """
    result = CIAuditResult()
    deps_list = list(deps_to_install)
    source_list = deps_list if source_deps is None else list(source_deps)
    mcp_list = list(mcp_deps) if mcp_deps is not None else []

    def _run(check: CheckResult) -> bool:
        """Append check and return True if fail-fast should stop."""
        result.checks.append(check)
        return fail_fast and not check.passed

    # -- Dependency checks (1-6) -----------------------------------
    bundle = bundled_deps if isinstance(bundled_deps, LocalBundleSubjects) else None
    deny_bundled = [*bundle.names, *bundle.packages] if bundle else list(bundled_deps)
    if _run(_check_dependency_allowlist(source_list, policy.dependencies, bundle)):
        return result
    if _run(_check_dependency_denylist(source_list, policy.dependencies, deny_bundled)):
        return result
    required = deps_list if require_deps is None else list(require_deps)
    dep_names = None
    if policy.dependencies.effective_require or (
        policy.executables.require and lockfile is not None
    ):
        dep_names = _required_policy_index(required, None)
    if _run(_check_required_packages(required, policy.dependencies, dep_names=dep_names)):
        return result
    if _run(
        _check_required_packages_deployed(
            required, lockfile, policy.dependencies, dep_names=dep_names, installing=installing
        )
    ):
        return result
    if _run(
        _check_required_executable_untrusted(
            required, lockfile, policy.executables, dep_names=dep_names
        )
    ):
        return result
    if _run(
        _check_required_package_version(
            required, lockfile, policy.dependencies, dep_names=dep_names
        )
    ):
        return result
    # An install judges the graph it resolved, not the lockfile it replaces (#4826).
    depth_lock = depth_lockfile if depth_lockfile is not None else lockfile
    if _run(_check_transitive_depth(depth_lock, policy.dependencies)):
        return result

    # -- Registry source + pinned-constraint + MCP + tail checks -----
    # Collect all remaining checks into a single loop so the function
    # stays within the max-returns threshold.
    remaining_checks: list[CheckResult] = [
        _check_registry_source(deps_list, policy.registry_source, registries, lockfile),
        # Pinned-constraint: property check on declared refs. Cheap
        # (O(N) string classification, no I/O) so it always runs.
        # When direct_dep_keys is supplied, restrict to direct deps -- a
        # transitive package with an unbounded ref in its own manifest is
        # not actionable by the consumer (see Copilot review on #1494).
        _check_pinned_constraints(
            deps_list, policy.dependencies, direct_dep_keys, declared_refs=declared_refs
        ),
    ]
    if policy.marketplace.allow is not None and marketplace_origins is not None:
        remaining_checks.append(_check_marketplace_allow(marketplace_origins, policy.marketplace))
    # MCP checks -- when mcp_deps is None (not provided), skip entirely.
    # When mcp_deps is an empty list (provided but no MCP deps), still
    # run MCP checks so they report "no X configured" for completeness.
    if mcp_deps is not None:
        mcp_checks = mcp_policy_checks(mcp_list, policy)
        # Pins judge the root declarations themselves, never the merged set (#6590).
        from .mcp_version_pinning import check_mcp_pinned_version

        if root_mcp_deps is None:
            raise TypeError("root_mcp_deps is required when mcp_deps is judged")
        mcp_checks.append(check_mcp_pinned_version(list(root_mcp_deps), policy.mcp))
        remaining_checks += _with_mcp_declarers(mcp_checks, mcp_list, mcp_brought_in_by)
    # Target / compilation + manifest tail checks.
    if effective_target is not None or effective_personal_targets:
        remaining_checks.append(
            _check_compilation_target(
                effective_target,
                policy.compilation,
                source=effective_target_source,
                personal=effective_personal_targets,
                deployed=effective_deployed_targets,
            )
        )
    if manifest_includes is not _INCLUDES_NOT_PROVIDED:
        remaining_checks.append(_check_includes_explicit(manifest_includes, policy.manifest))
    for check in remaining_checks:
        if _run(check):
            return result

    # NOTE: compilation strategy, source attribution, manifest fields,
    # scripts policy, and unmanaged files are disk-level / manifest-level
    # concerns.  They are NOT included in the resolved-dep seam because
    # the install pipeline does not have the raw manifest at this point
    # and they are already covered by the full ``run_policy_checks``
    # wrapper that ``apm audit --ci`` calls.

    return result


def _audit_source_dependencies(
    manifest: APMPackage, lock: LockFile | None
) -> list[DependencyReference]:
    """Return effective direct deps plus locked transitive deps for source checks.

    Direct production and dev declarations are projected through the
    manifest's ``replace`` rules, so the selected source (not the original)
    is gated, as install does.  Raises ``ValueError`` when the replacement
    table cannot be bound.
    """
    from ..models.dependency.replacement import project_manifest_dependencies

    deps = list(project_manifest_dependencies(manifest))
    if lock is None:
        return deps
    from ..deps.lockfile_support import locked_marketplace_sources, policy_source

    # A marketplace declaration is judged as its locked verified source, as install judges it.
    verified = locked_marketplace_sources(lock)
    deps = [policy_source(dep, verified) for dep in deps]
    seen = {dep.get_unique_key() for dep in deps}
    for locked in lock.get_package_dependencies():
        if locked.depth <= 1 or locked.get_unique_key() in seen:
            continue
        seen.add(locked.get_unique_key())
        deps.append(locked.to_dependency_ref())
    return deps


def run_policy_checks(
    project_root: Path,
    policy: ApmPolicy,
    *,
    fail_fast: bool = True,
    modules_root: Path | None = None,
    no_policy: bool = False,
    policy_source: str | None = None,
    audit: bool = False,
) -> CIAuditResult:
    """Run the full set of policy checks against a project on disk.

    Thin wrapper: loads manifest + lockfile from *project_root*, resolves
    deps, and delegates dependency/MCP checks to
    :func:`run_dependency_policy_checks`.  Then appends the disk-level
    checks (compilation, manifest, unmanaged files) that require the raw
    ``apm.yml``.

    *modules_root* and *no_policy* select the same MCP view the baseline
    config-consistency check reads (the CI scratch replay, when prepared).

    *audit* adds the audit-only checks (``explicit-targets``, #1882). Only
    ``apm audit`` sets it; the install no-op fast path never does, so an
    audit-only requirement never changes what install does.

    These checks are ADDED to baseline checks -- caller runs both.
    When *fail_fast* is ``True`` (default), stops after the first
    failing check; fail-closed checks still run before that stop.
    Returns :class:`CIAuditResult` with individual check results.
    """
    from ..deps.lockfile import LockFile, get_lockfile_path
    from ..models.dependency.replacement import project_manifest_dependencies
    from ._shared import _parse_apm_yml_safe

    result = CIAuditResult()

    # Load manifest
    apm_yml_path = manifest_file(project_root)
    if not apm_yml_path.exists():
        return result

    manifest = _parse_apm_yml_safe(apm_yml_path, result)
    if manifest is None:
        return result

    # Load lockfile (optional -- some checks work without it)
    lockfile_path = get_lockfile_path(project_root)
    lock = LockFile.read(lockfile_path) if lockfile_path.exists() else None

    # Load raw YAML for field-level checks
    raw_yml = _load_raw_apm_yml(project_root)

    # Every MCP server the lock keeps as baseline deploys (root, transitive and
    # recorded local-bundle servers), so policy judges the audit view's set,
    # as the install preflight judges the merged set.
    mcp_brought_in_by = None
    trust_check: CheckResult | None = None
    if lock is None:
        mcp_deps = manifest.get_all_mcp_dependencies()
    else:
        from .ci_checks import audit_mcp_view

        view, _admission = audit_mcp_view(
            manifest, lock, modules_root=modules_root, no_policy=no_policy
        )
        mcp_deps = list(view.kept_dependencies())
        mcp_brought_in_by = view.brought_in_by
        from ..claude_plugins.admission import locked_transitive_native_refusals
        from ..codex_plugins.admission import locked_transitive_codex_refusals

        modules = modules_root or project_root / "apm_modules"
        native = [
            *locked_transitive_native_refusals(lock, modules, policy),
            *locked_transitive_codex_refusals(lock, modules, policy),
        ]
        trust_check = _parked_trust_transitive(view, native, policy.mcp)

    try:
        source_deps = _audit_source_dependencies(manifest, lock)
        # Production declarations through ``replace:``, as the install gate
        # judges them: required-package matching follows source replacement.
        apm_deps = project_manifest_dependencies(manifest, include_dev=False)
    except ValueError as exc:
        result.checks.append(
            CheckResult(
                name="dependency-sources",
                passed=False,
                message=f"Cannot resolve dependency sources from apm.yml: {exc}",
            )
        )
        return result

    # -- Delegate dependency + MCP checks to shared seam ---------------
    from ._constraint_pinning import collect_manifest_declarations
    from .mcp_version_pinning import root_mcp_policy_inputs
    from .required_graph import LockEvidence, required_presence_graph

    dep_result = run_dependency_policy_checks(
        apm_deps,
        lockfile=lock,
        # require is met anywhere in the graph the declared roots reach (#5991).
        require_deps=required_presence_graph(
            apm_deps,
            lock=lock,
            # The project's own installed packages, the tree install --mcp and
            # --frozen judge too, never the audit's scratch replay (I3).
            evidence=LockEvidence(project_root / "apm_modules"),
        ),
        policy=policy,
        mcp_deps=mcp_deps,
        mcp_brought_in_by=mcp_brought_in_by,
        root_mcp_deps=root_mcp_policy_inputs(manifest),
        # effective_target=None: the manifest target check runs below.
        fail_fast=fail_fast,
        manifest_includes=manifest.includes,
        registries=getattr(manifest, "registries", None),
        source_deps=source_deps,
        # Judge the same source-selected declarations as the install gate.
        declared_refs=collect_manifest_declarations(manifest),
        marketplace_origins=MarketplaceOrigins(
            manifest.marketplaces, marketplace_resolution_origins(lock)
        ),
    )
    inputs = (project_root, manifest, apm_deps, lock, raw_yml)
    result.checks.extend(_advise(dep_result.checks, source_deps, policy, policy_source, inputs))

    # Fail-closed checks run before any fail-fast exit: enforcement: warn
    # downgrades the earlier violations, never these (FAIL_CLOSED_POLICY_CHECKS).
    hash_check = _check_dependency_content_hashes(
        lock,
        policy.security.integrity,
    )
    stop = fail_fast and not dep_result.passed
    if not stop and trust_check is not None:
        result.checks.append(trust_check)
        stop = fail_fast and not trust_check.passed
    if stop:
        if not hash_check.passed:
            result.checks.append(hash_check)
        return result

    result.checks.append(hash_check)
    if fail_fast and not hash_check.passed:
        return result

    def _run(check: CheckResult) -> bool:
        """Append check and return True if fail-fast should stop."""
        result.checks.append(check)
        return fail_fast and not check.passed

    # -- Disk-level checks that only apply to full-project audits --

    # Compilation checks (11-13). Audit judges the targets the manifest
    # declares, through the same projection the install gate uses.
    from ..core.target_detection import EffectiveTargetDecision
    from ..models.apm_package import package_target_selection

    manifest_decision = EffectiveTargetDecision(package_target_selection(manifest), "apm.yml")
    if (
        _run(
            _check_compilation_target(
                manifest_decision.canonical_targets,
                policy.compilation,
                source=manifest_decision.source,
            )
        )
        or _run(_check_compilation_strategy(raw_yml, policy.compilation))
        or _run(_check_source_attribution(raw_yml, policy.compilation))
    ):
        return result

    # Manifest checks (14-15); explicit targets is audit-only (#1882).
    if _run(_check_required_manifest_fields(raw_yml, policy.manifest)):
        return result
    if audit:
        # Imported here: install imports this module and has an import budget.
        from .explicit_targets_check import check_explicit_targets

        if _run(check_explicit_targets(raw_yml, policy.manifest)):
            return result
    if lock is not None and policy.manifest.content_types is not None:
        from .content_types_check import audit_content_types

        if _run(audit_content_types(lock, policy.manifest, project_root, modules_root)):
            return result
    if _run(_check_scripts_policy(raw_yml, policy.manifest)):
        return result

    # Unmanaged files check (16)
    _run(
        _check_unmanaged_files(
            project_root,
            lock,
            policy.unmanaged_files,
            dependency_deny=policy.dependencies.effective_deny,
            mcp_deny=policy.mcp.deny,
        )
    )

    return result
