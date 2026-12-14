"""Test and benchmark harnesses start APM only through the shipped ``apm`` command (#6295).

Users run the console script ``apm = apm_cli.entrypoint:main`` (or a packaged
binary). The entrypoint replays and records install verdicts before the CLI
runs; ``python -m apm_cli.cli`` and ``from apm_cli.cli import main`` skip both,
so a harness launched that way measures a path no user takes.
``tests/utils/apm_launcher.py`` (``apm_command``) is the one launcher.

This closed-world rule refuses, in ``tests/`` and ``scripts/``, every code
launch form that bypasses it: an argv ``"-m", "apm_cli..."`` pair, a ``-c``
string that imports the CLI or entrypoint ``main``, and ``runpy.run_module``
of ``apm_cli``. Prose (``python -m apm_cli.cli`` in a docstring) is not a
launch and is not matched.
"""

import re

from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import inventory_paths, violation
from scripts.architecture_linter.models import Rule, Violation

RULE_ID = "contracts-tests-shipped-entrypoint-launch"
_LAUNCHER = "tests/utils/apm_launcher.py"

_LAUNCH = re.compile(
    r"""["']-m["']\s*,\s*["']apm_cli\b"""
    r"""|["'](?:import sys;\s*)?from apm_cli\.(?:cli|entrypoint) import main\b"""
    r"""|run_module\(\s*["']apm_cli\b"""
)
_PREFILTER = ("apm_cli",)

# Reviewed exceptions: the entrypoint's own tests start it by its entry function,
# and the guard's negative control launches the bypass on purpose to prove it fails.
ALLOWED = frozenset(
    {
        "tests/integration/test_apm_entry_guard.py",
        "tests/integration/test_binary_entry.py",
        "tests/integration/test_cli_startup_import_budget.py",
    }
)

# Launch sites that predate the launcher, moving onto it under #6295 (step 3).
# This set only shrinks; a new entry fails review.
PENDING_MIGRATION = frozenset(
    {
        "tests/fixtures/antigravity_entry_skip/generate.py",
        "tests/fixtures/gate_mutants/skip_approval_check.py",
        "tests/fixtures/output_mutants/non_ascii_status_line.py",
        "tests/fixtures/upgrade_0361/t2/generate.py",
        "tests/fixtures/upgrade_0361/t3/generate_fixtures.py",
        "tests/fixtures/user_global_update_audit/generate_fixtures.py",
        "tests/integration/conftest.py",
        "tests/integration/test_fast_path_consent.py",
        "tests/integration/test_git_semver_install_e2e.py",
        "tests/integration/test_local_repass_record.py",
        "tests/integration/test_self_update_release_lifecycle.py",
        "tests/integration/test_skill_name_truncation_lifecycle.py",
        "tests/integration/test_trusted_executable_discovery.py",
        "tests/integration/test_verdict_record_attested_world.py",
        "tests/integration/test_version_provenance.py",
        "tests/lifecycle/driver.py",
        "tests/lifecycle/scenarios/test_mcp_entry_fingerprint.py",
        "tests/lifecycle/scenarios/test_mcp_project_env_reference.py",
        "tests/lifecycle/world/builder.py",
        "tests/lifecycle/world/scopes.py",
        "tests/perf/test_install_scenarios.py",
        "tests/spec_conformance/test_claude_mcp_reference_reqs.py",
        "tests/spec_conformance/test_codex_mcp_reqs.py",
        "tests/spec_conformance/test_frozen_service_lock_reqs.py",
        "tests/spec_conformance/test_lockfile_reqs.py",
        "tests/spec_conformance/test_manifest_reqs.py",
        "tests/spec_conformance/test_policy_reqs.py",
        "tests/spec_conformance/test_shared_mcp_document_reqs.py",
        "tests/spec_conformance/test_source_replacement_lifecycle.py",
        "tests/unit/scripts/test_lifecycle_evidence.py",
        "tests/unit/test_bench_plugin_journeys.py",
        "tests/unit/test_compile_rich_output.py",
        "tests/unit/test_integration_binary_path_contract.py",
        "tests/utils/lifecycle_evidence.py",
    }
)


def _check(provider: FactsProvider) -> tuple[Violation, ...]:
    """Refuse every APM launch in tests/ and scripts/ that bypasses the launcher."""
    findings: list[Violation] = []
    exempt = ALLOWED | PENDING_MIGRATION | {_LAUNCHER}
    paths = inventory_paths(
        provider,
        prefixes=("tests/", "scripts/"),
        excluded_prefixes=("scripts/architecture_linter/",),
    )
    for path in paths:
        if not path.endswith(".py") or path in exempt:
            continue
        text, read_error = provider.source_cache.read(path)
        if text is None:
            findings.append(violation(RULE_ID, path, f"required source unavailable: {read_error}"))
            continue
        if not any(token in text for token in _PREFILTER):
            continue
        for number, line in enumerate(text.splitlines(), start=1):
            match = _LAUNCH.search(line)
            if match is not None:
                findings.append(
                    violation(
                        RULE_ID,
                        path,
                        "start APM through tests/utils/apm_launcher.py (apm_command), which runs "
                        "the shipped apm command; this launch skips apm_cli.entrypoint.main and "
                        "its verdict replay and record",
                        line=number,
                        column=match.start() + 1,
                    )
                )
    return tuple(findings)


RULES = (
    Rule(
        RULE_ID,
        "contracts_tests",
        (RULE_ID,),
        "Test and benchmark harnesses start APM only through the shipped apm command.",
        _check,
    ),
)
