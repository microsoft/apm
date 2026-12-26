"""Architectural invariants for the install engine package.

These tests are the structural defence against regression to a
god-function/god-module design. They are intentionally activated as the
modularization refactor progresses; LOC budgets are set to current actuals
and tightened as more code is extracted.
"""

from __future__ import annotations

from pathlib import Path

import pytest  # noqa: F401

ENGINE_ROOT = Path(__file__).resolve().parents[3] / "src" / "apm_cli" / "install"


def _line_count(path: Path) -> int:
    return sum(1 for _ in path.read_text(encoding="utf-8").splitlines())


def test_engine_package_exists():
    """The engine package must exist as a sibling of commands/."""
    assert ENGINE_ROOT.is_dir(), f"{ENGINE_ROOT} is missing"
    assert (ENGINE_ROOT / "__init__.py").is_file()
    assert (ENGINE_ROOT / "context.py").is_file()
    assert (ENGINE_ROOT / "phases").is_dir()
    assert (ENGINE_ROOT / "helpers").is_dir()
    assert (ENGINE_ROOT / "presentation").is_dir()


def test_install_context_importable():
    """InstallContext is the contract carrying state between phases."""
    from apm_cli.install.context import InstallContext

    assert hasattr(InstallContext, "__dataclass_fields__"), "InstallContext must be a dataclass"


MAX_MODULE_LOC = 1000

KNOWN_LARGE_MODULES = {
    # Deletion evidence (#3701) threads one required evidence argument through
    # every reconciliation deleter and skill path migration. Decomposition
    # tracked as follow-up.
    # R-5720 pins recorded user links before the first -g write (#5720).
    "pipeline.py": 1027,
    "manifest_reconcile.py": 1010,
    # services.py grew past 1000 when exec-gate delegation helpers (main)
    # and canvas integration helpers (canvas PR) merged concurrently.
    # Further growth from target-reconcile warning helper extraction (#2362).
    # Added _resolve_bin_skip helper for trust-bin gate (#1620).
    # G2 adds the atomic native Agent Plugin deployment boundary before any
    # target reconciliation or generic integrator can mutate state.
    # Decomposition tracked as follow-up.
    # Local plugin bundle hooks route through HookIntegrator (#3700).
    # Bundle Codex agents render through AgentIntegrator (#3714).
    # #7410: the integration entry renders links for its install scope.
    "services.py": 1212,
    # #5455: the manifest refusal (one local dependency directory spelled twice)
    # runs in InstallService.run before pre-install scripts can write.
    # #3188: the frozen leftover refusal raises here, after every preflight.
    "service.py": 1008,
    # drift.py crossed 1000 when replay target-root claim scoping (#2655)
    # merged atop main's replay growth. Decomposition tracked as follow-up.
    # Replay builds the project's own package through the install builder (#3151).
    # Root-only hook replay (#3600), native Claude cache verification (#3290)
    # and local bundle hash drift through the deployed-hash verifier (#3989).
    # Cleanup evidence renders recorded targets too (#3701).
    # Replay copies ask install's locked content verdict (#4187).
    "drift.py": 1058,
    # The resolver takes its frozen pin mode from InstallService (#4012).
    "phases/resolve.py": 1001,
    # #7668: every MCP lockfile write records the registry each server came
    # from (``mcp_registries``), and the rebuilt lock carries it forward.
    "phases/lockfile.py": 1001,
    "mcp/integration.py": 1007,
}


def test_no_install_module_exceeds_loc_budget():
    """No file in the engine package may grow past its LOC budget.

    Default budget: 1000 LOC. Specific modules with documented oversize
    extractions have their own per-file budget in KNOWN_LARGE_MODULES; any
    file under the default budget is fine. This guards against the
    mega-function pattern returning by accident.

    KNOWN_LARGE_MODULES entries are technical debt: their natural seams
    (e.g. integrate.py's 4 per-package code paths) should be decomposed in
    a follow-up PR, after which their entry should be removed.
    """
    offenders = []
    for path in ENGINE_ROOT.rglob("*.py"):
        rel = path.relative_to(ENGINE_ROOT).as_posix()
        budget = KNOWN_LARGE_MODULES.get(rel, MAX_MODULE_LOC)
        n = _line_count(path)
        if n > budget:
            offenders.append((rel, n, budget))
    assert not offenders, f"Modules exceeding LOC budget (file, actual, budget): {offenders}"


def test_install_py_under_legacy_budget():
    """commands/install.py is the legacy seam being thinned.

    It started this refactor at 2905 LOC. The post-P2 actual is ~1268 LOC.
    Budget is set with headroom for follow-ups; tighten when further
    extractions land.

    NOTE TO AGENTS: when this test fails, do NOT trim the file by deleting
    comments, collapsing whitespace, or inlining helpers to dodge the
    budget. Engage the python-architecture skill
    (.github/skills/python-architecture/SKILL.md) and propose a real
    extraction into apm_cli/install/ -- modularity is what gets us back
    under budget honestly. The python-architect agent persona owns these
    decisions; trimming LOC for its own sake is the anti-pattern this
    invariant exists to catch.

    PR #810 raised the ceiling 1500 -> 1525 to land the MCP install
    surface (--mcp / --registry / chaos-fix C1-C3, U1-U3). A python-
    architect follow-up will extract _maybe_handle_mcp_install() and
    tighten this back below 1500 with proper headroom.

    Issue #827 (W2-mcp-preflight) raised 1525 -> 1625 to land the
    --mcp policy preflight block. The preflight adds ~36 lines of
    policy enforcement wiring inside the --mcp branch. A python-
    architect extraction of the --mcp branch into
    apm_cli/install/_mcp_install.py should recover this budget.

    Issue #827 (W2-dry-run) raised 1625 -> 1650 to add policy
    preflight in preview mode to the --dry-run block (+17 lines).
    The call lives in install.py because it coordinates between
    policy discovery and the existing render_and_exit presenter.
    The pending --mcp extraction will recover all #827 headroom.

    Issue #827 (C2-S1) raised 1650 -> 1675 to add a second
    run_policy_preflight call guarding transitive MCP servers
    collected from installed APM packages (+23 lines). This is a
    security-critical gate: without it, transitive MCP servers
    bypass policy enforcement entirely (panel blocker S1).
    The pending --mcp extraction will recover this budget.

    PR #832 (review fix) raised 1675 -> 1680 to land the
    PolicyViolationError unwrap in the install error handler so the
    user sees the policy message verbatim instead of double-nested
    under "Failed to install ... Failed to resolve ..." (+5 lines:
    one import + four error-handler lines). Recovered by the same
    pending --mcp extraction.
    PR #852 (panel fix B7) raised 1680 -> 1690 to add the
    HACK(#852) try/finally cleanup around APM_VERBOSE so that the
    env-var mutation that surfaces --verbose to the auth layer does
    not leak past this command invocation (+10 lines: 4-line save
    block at function entry + 6-line finally block at function exit).
    The follow-up issue tracks threading verbose state through
    AuthResolver as a constructor arg, after which both blocks can
    be deleted.

    PR #856 (post-PR review fix C1+F2/F3) raised 1690 -> 1700 to:
    move ``_apm_verbose_prev`` initialisation outside the ``try:``
    so the ``finally`` clause never sees an UnboundLocalError if
    ``InstallLogger(...)`` raises (+1 line C1) and to wire the
    InstallLogger into AuthResolver via ``set_logger()`` so the
    deferred stale-PAT diagnostic and verbose auth-source line route
    through CommandLogger / DiagnosticCollector instead of stderr
    (+5 lines comment + call F2/F3). Both will be recovered by the
    same pending --mcp extraction.

    WI-3 (complexity audit) raised 1700 -> 1950 for god-function
    decomposition within the same file.  The net +235 LOC comes from
    function-definition overhead (signatures, docstrings, blank lines)
    of the seven extracted helpers and the ``InstallContext`` dataclass.
    Cyclomatic complexity of ``install()`` dropped from ~70 to ~15 and
    ``_validate_and_add_packages_to_apm_yml()`` from ~50 to ~10.  This
    is a structural improvement, not feature growth -- the follow-up
    file-split into ``apm_cli/install/`` will recover the budget.

    PR #803 rebase follow-up raised 1950 -> 1980 to keep the
    scope-aware Codex MCP arguments threaded through the extracted
    ``_install_apm_packages()`` helper after upstream rebases. This is
    still helper overhead inside the same pending file-split work, not
    new install surface area.
    PR #999 (Ruff guardrails) raised 1980 -> 2100 for noqa directives
    added during mass linting rollout. These are suppression comments on
    pre-existing patterns (F401, RUF013, B904, etc.) that make violations
    visible and searchable. The line count increase is mechanical, not
    new logic -- each noqa is a cleanup target for future PRs.

    Post-rebase (main merged into #999) install.py shrank from 2100 to
    ~1700 as upstream refactors extracted helpers. Budget tightened to
    1800 to track the improvement.

    Issue #737 (skills convergence) raised 1800 -> 1825 to land the
    ``--legacy-skill-paths`` opt-out flag plumbing through ``install()``
    and ``InstallContext`` so users can opt back into per-client skill
    paths during the .agents/ convergence migration window. The pending
    --mcp extraction will recover this budget.

    v0.12.4 (orphan-cleanup gate) raised 1840 -> 1855 to add the
    ``_has_orphan_deps_in_lock`` short-circuit so emptying apm.yml
    actually removes deployed files (regression dating back to #1116).

    Issue #<TBD> (test re-export restoration) raised 1855 -> 1950 to land
    module-level re-exports for 15 names that tests still import from
    apm_cli.commands.install (_copy_local_package, _has_local_apm_content,
    _local_path_no_markers_hint, _collect_insecure_dependency_infos,
    _format_insecure_dependency_warning,
    _guard_transitive_insecure_dependencies, _InsecureDependencyInfo,
    _hash_deployed, _rich_success, DiagnosticCollector,
    _pre_deploy_security_scan, _add_mcp_to_apm_yml, _build_mcp_entry,
    _integrate_package_primitives, _integrate_local_content). The
    re-exports are mechanical aliases over already-extracted helpers and
    add no new logic. The pending --mcp extraction will recover this
    budget.

    Issue #1203 (lockfile UX P0) raised 1950 -> 2010 to land the
    ``--frozen`` flag, plan-callback plumbing, FrozenInstallError
    exception handlers, and the no-op "Run 'apm update'" nudge required
    by the new ``apm update`` command and CI-safe install flow. All
    additions are entry-point glue at the Click handler boundary; the
    actual logic lives in ``apm_cli/install/`` (plan, errors, service).

    Issue #1537 (sync/check/status/doctor workflow) raised 2010 -> 2014
    to add two contextual error-hint blocks: an ``apm doctor`` tip on
    ``AuthenticationError`` and an ``apm outdated`` -> ``apm update``
    tip on ``FrozenInstallError``. Both are entry-point glue (one
    ``_rich_info(..., symbol="info")`` call per handler, expanded to
    multiple lines by ruff's formatter) -- no new logic.

    The unified install-time audit feature (external scanners +
    optional ``apm audit`` at install, behind the ``external_scanners``
    experimental flag) raised 2014 -> 2045 to add the ``--audit`` and
    ``--no-audit`` Click options plus their signature params and a
    single override-resolution call. All glue at the handler boundary;
    the precedence logic lives in ``apm_cli/core/install_audit.py`` and
    the phase itself in ``apm_cli/install/phases/audit.py``.

    Issue #888 (``--root DIR`` deploy redirection) raised 2045 -> 2085
    to add the ``--root`` Click option plus its signature param, the
    ``--root`` + ``--global`` UsageError guard, and the
    ``install_root_redirect`` bracket (manual ``__enter__`` + a single
    ``__exit__`` in the existing ``finally``). All glue at the handler
    boundary; the chdir + source-root-override mechanism lives in
    ``apm_cli/install/root_redirect.py`` and ``apm_cli/core/scope.py``.

    ``allowExecutables`` MCP gate raised 2100 -> 2130 to add the
    MCP filtering loop after ``collect_transitive`` that filters out MCP
    servers from packages not approved in ``allowExecutables``.  The gate
    also removed ``--trust-canvas-extensions`` Click option and the
    ``trust_canvas`` ``InstallContext`` field; canvas trust is now unified
    under ``allowExecutables``.  All logic at the handler boundary; the
    actual approval check delegates to ``is_package_approved`` in
    ``apm_cli/security/executables.py``.

    Default-registry CLI routing raised 2110 -> 2128 to wire
    ``_default_registry_for_cli`` into ``_validate_and_add_packages_to_apm_yml``
    and add the ``should_skip_github_probe_for_dep`` bypass in
    ``_resolve_package_references``.  The probe-skip condition and the
    default-registry extractor both live in
    ``apm_cli/install/registry_wiring.py``; only the glue wiring at the
    handler boundary remains here.

    Non-semver ref guard raised 2128 -> 2136 to add the
    ``validate_registry_ref`` call inside the bypass block so that
    malformed semver-range refs (e.g. ``^1.0`` without a patch component)
    are rejected with a clear error instead of falling through.  Logic
    lives in ``validate_registry_ref`` in ``registry_wiring.py``; the
    inline addition is a 6-line guard + a 3-line import expansion.

    Review fix raised 2136 -> 2138 to record marketplace provenance in the
    probe-skip bypass block (the normal probe path already did this; the
    bypass dropped it for registry-routed marketplace installs).  Two lines:
    the same ``if marketplace_provenance:`` guard the normal path uses.

    Bypass+probe restructuring reduced 2138 -> 2100 by sharing the outcome
    recording block between the registry bypass path and the normal GitHub
    probe path, eliminating duplicated ``update_existing_dependency_entry_if_needed``
    + ``valid_outcomes.append`` + provenance blocks.

    Argv-boundary extraction reduced 2111 -> 2080 by moving
    ``_get_invocation_argv`` / ``_split_argv_at_double_dash`` (and their
    explanatory block comment) into ``apm_cli/install/argv.py``, which
    ``commands/mcp.py`` already consumed through this module.  Budget
    tightened 2150 -> 2100 to match the CI file-length guardrail.
    """
    install_py = Path(__file__).resolve().parents[3] / "src" / "apm_cli" / "commands" / "install.py"
    assert install_py.is_file()
    n = _line_count(install_py)
    assert n <= 2100, (
        f"commands/install.py grew to {n} LOC (budget 2100). "
        "Do NOT trim cosmetically -- engage the python-architecture skill "
        "(.apm/skills/python-architecture/SKILL.md) and propose an "
        "extraction into apm_cli/install/."
    )
