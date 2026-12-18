"""Installed-CLI ``apm audit --ci`` policy attribution (#6000).

``checks[].policy_attribution`` names, for each failed or warned policy
violation, the rule that triggered it and the positions of the policies in
the report's ``policy.chain`` that authored it (``[0]`` for a single
``policy.source``). Clean, skipped and non-policy checks carry no rows, and
every other field, verdict and exit code is unchanged.

Single policies come from ``--policy <file>``; composed chains come from the
GitLab namespace ancestry discovered over a loopback HTTPS proxy, cold, warm
and offline. ``--policy-add`` compositions (#5992) are not on main yet.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from copy import deepcopy
from pathlib import Path

import pytest

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_github_https_fixture import openssl_executable
from tests.utils.local_gitlab_policy_https_fixture import (
    LocalGitLabPolicyFixture,
    local_gitlab_policy_fixture,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-DOC-audit-ci-policy-attribution"),
]

_AUDIT = ("audit", "--ci", "--no-fail-fast", "--no-drift", "-f", "json")
_ORIGIN = "https://gitlab.com/acme/dept-a/team-x/service.git"
_COMPANY = "acme/apm-policy"
_DEPT = "acme/dept-a/apm-policy"
_TEAM = "acme/dept-a/team-x/apm-policy"
# Fields every check carried before attribution; attribution adds exactly one.
_KNOWN_CHECK_KEYS = {
    "name",
    "passed",
    "warned",
    "message",
    "details",
    "content_findings",
    "primitive_coverage",
    "remediation",
    "remediations",
}


def _evidence(result: CommandResult) -> str:
    return f"exit={result.returncode}\nstdout={result.stdout!r}\nstderr={result.stderr!r}"


def _row(detail_index: int | None, rule: str | None, basis: str, sources: list[int]) -> dict:
    return {"detail_index": detail_index, "rule": rule, "basis": basis, "sources": sources}


def _check(report: dict, name: str) -> dict:
    return next(check for check in report["checks"] if check["name"] == name)


def _attribution(report: dict) -> dict[str, list[dict]]:
    return {
        check["name"]: check["policy_attribution"]
        for check in report["checks"]
        if "policy_attribution" in check
    }


def _assert_contract(report: dict) -> None:
    """Rows only on violations, valid detail indices, positions inside the chain."""
    chain = report["policy"].get("chain") or [report["policy"]["source"]]
    for check in report["checks"]:
        assert set(check) - {"policy_attribution"} <= _KNOWN_CHECK_KEYS, check
        rows = check.get("policy_attribution")
        if rows is None:
            continue
        assert rows, check
        for row in rows:
            assert set(row) == {"detail_index", "rule", "basis", "sources"}, row
            assert row["basis"] in {"direct", "joint", "default", "unknown"}, row
            if row["detail_index"] is not None:
                assert 0 <= row["detail_index"] < len(check["details"]), (row, check)
            assert row["sources"] == sorted(set(row["sources"])), row
            assert all(0 <= index < len(chain) for index in row["sources"]), (row, chain)
            if row["basis"] in {"default", "unknown"}:
                assert row["sources"] == [], row


def _assert_owners(report: dict, check_name: str, expected: dict[str, list[int]]) -> None:
    """Each violation's subject (its detail) maps to exactly the expected authors."""
    _assert_contract(report)
    check = _check(report, check_name)
    rows = check["policy_attribution"]
    owners = {
        check["details"][row["detail_index"]].split(":", 1)[0]: row["sources"] for row in rows
    }
    assert len(rows) == len(expected), rows
    assert owners == expected, owners


def _assert_seeded_wrong_attribution_fails(
    report: dict, check_name: str, expected: dict[str, list[int]]
) -> None:
    """Negative controls: a wrong owner or a wrong detail index must fail the oracle."""
    _assert_owners(report, check_name, expected)
    seeds = []
    wrong_owner = deepcopy(report)
    rows = _check(wrong_owner, check_name)["policy_attribution"]
    rows[0]["sources"] = [0, 1, 2] if rows[0]["sources"] != [0, 1, 2] else [1]
    seeds.append(wrong_owner)
    swapped_detail = deepcopy(report)
    rows = _check(swapped_detail, check_name)["policy_attribution"]
    rows[0]["detail_index"], rows[1]["detail_index"] = (
        rows[1]["detail_index"],
        rows[0]["detail_index"],
    )
    seeds.append(swapped_detail)
    out_of_range = deepcopy(report)
    _check(out_of_range, check_name)["policy_attribution"][0]["detail_index"] = len(
        _check(out_of_range, check_name)["details"]
    )
    seeds.append(out_of_range)
    for seeded in seeds:
        with pytest.raises((AssertionError, IndexError)):
            _assert_owners(seeded, check_name, expected)


class _Project:
    """One isolated consumer project audited by the installed CLI."""

    def __init__(self, tmp_path: Path, apm_binary_path: Path, manifest: str) -> None:
        self.isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
        self.env = self.isolated.subprocess_env()
        self.root = self.isolated.work_root / "service"
        self.root.mkdir()
        (self.root / "apm.yml").write_text(manifest, encoding="utf-8")
        self.runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)

    def git_origin(self, origin: str) -> None:
        for args in (("init", "-q"), ("remote", "add", "origin", origin)):
            subprocess.run(
                ["git", *args], cwd=self.root, env=self.env, check=True, capture_output=True
            )

    def audit_with_policy(self, policy: str, *extra: str) -> tuple[CommandResult, dict]:
        path = self.root / "org-policy.yml"
        path.write_text(policy, encoding="utf-8")
        result = self.runner.run(
            (*_AUDIT, "--policy", str(path), *extra), cwd=self.root, env=self.env
        )
        return result, json.loads(result.stdout)

    def audit_discovered(self, fixture: LocalGitLabPolicyFixture) -> tuple[CommandResult, dict]:
        env = fixture.child_environment(self.env)
        result = self.runner.run(_AUDIT, cwd=self.root, env=env)
        return result, json.loads(result.stdout)


def _manifest(*deps: str, extra: str = "") -> str:
    lines = "".join(f"    - {dep}\n" for dep in deps)
    return (
        "name: service\nversion: 1.0.0\ndescription: governed\ntargets: [copilot]\n"
        f"dependencies:\n  apm:\n{lines}{extra}"
    )


# -- Single policy (--policy <file>) ------------------------------------------


def test_single_policy_attributes_each_check_family_to_source_zero(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    project = _Project(
        tmp_path,
        apm_binary_path,
        _manifest("evil-org/evil-pkg", "outside/pkg", extra="scripts:\n  build: echo hi\n"),
    )
    policy = (
        "name: org\nenforcement: block\n"
        "dependencies:\n"
        "  allow: [evil-org/*]\n"
        "  deny: [evil-org/*]\n"
        "  require: [acme/must-have]\n"
        "manifest:\n  scripts: deny\n"
        "compilation:\n  target:\n    allow: [claude]\n"
    )

    result, report = project.audit_with_policy(policy)

    assert result.returncode == 1, _evidence(result)
    _assert_contract(report)
    assert "chain" not in report["policy"]
    rows = _attribution(report)
    assert rows["dependency-denylist"] == [_row(0, "dependencies.deny", "direct", [0])]
    assert rows["dependency-allowlist"] == [_row(0, "dependencies.allow", "direct", [0])]
    assert _check(report, "dependency-allowlist")["details"][0].startswith("github.com/outside/pkg")
    assert rows["required-packages"] == [_row(0, "dependencies.require", "direct", [0])]
    assert rows["scripts-policy"] == [_row(0, "manifest.scripts", "direct", [0])]
    assert rows["compilation-target"] == [_row(0, "compilation.target.allow", "direct", [0])]
    # Clean and non-policy checks carry no attribution.
    assert set(rows) == {
        "dependency-denylist",
        "dependency-allowlist",
        "required-packages",
        "scripts-policy",
        "compilation-target",
    }


def test_overlapping_denies_follow_first_match_precedence(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    project = _Project(tmp_path, apm_binary_path, _manifest("evil-org/evil-pkg"))
    policy = "name: org\ndependencies:\n  deny: [evil-org/evil-pkg, evil-org/*]\n"

    result, report = project.audit_with_policy(policy)

    assert result.returncode == 1, _evidence(result)
    _assert_contract(report)
    assert _attribution(report)["dependency-denylist"] == [
        _row(0, "dependencies.deny", "direct", [0])
    ]


def test_warn_enforcement_attributes_without_changing_the_verdict(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    project = _Project(tmp_path, apm_binary_path, _manifest("evil-org/evil-pkg"))
    policy = "name: org\nenforcement: warn\ndependencies:\n  deny: [evil-org/*]\n"

    _, report = project.audit_with_policy(policy)

    _assert_contract(report)
    denylist = _check(report, "dependency-denylist")
    assert denylist["passed"] is True
    assert denylist["message"].endswith("(enforcement: warn)")
    assert denylist["policy_attribution"] == [_row(0, "dependencies.deny", "direct", [0])]


def test_empty_allow_list_is_an_authored_restriction(tmp_path: Path, apm_binary_path: Path) -> None:
    project = _Project(tmp_path, apm_binary_path, _manifest("any-org/pkg"))

    result, report = project.audit_with_policy("name: org\ndependencies:\n  allow: []\n")

    assert result.returncode == 1, _evidence(result)
    _assert_contract(report)
    assert _attribution(report)["dependency-allowlist"] == [
        _row(0, "dependencies.allow", "direct", [0])
    ]


def test_native_warning_from_the_built_in_default_is_attributed_to_the_default(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    mcp = (
        "  mcp:\n    - name: local-srv\n      registry: false\n"
        "      transport: stdio\n      command: echo\n"
    )
    project = _Project(tmp_path, apm_binary_path, _manifest("acme/pkg", extra=mcp))

    _, defaulted = project.audit_with_policy("name: org\ndependencies:\n  deny: [nothing/*]\n")
    _, authored = project.audit_with_policy("name: org\nmcp:\n  self_defined: warn\n")

    _assert_contract(defaulted)
    _assert_contract(authored)
    assert _check(defaulted, "mcp-self-defined")["passed"] is True
    assert _attribution(defaulted)["mcp-self-defined"] == [
        _row(0, "mcp.self_defined", "default", [])
    ]
    assert _attribution(authored)["mcp-self-defined"] == [
        _row(0, "mcp.self_defined", "direct", [0])
    ]


@pytest.mark.parametrize(
    ("base_deny", "added_deny", "owners"),
    [
        pytest.param(
            "acme/*",
            "evil-org/*",
            {"github.com/acme/pkg": [0], "github.com/evil-org/evil-pkg": [1]},
            id="added-policy-owns-its-deny",
        ),
        pytest.param(
            "evil-org/*",
            "acme/*",
            {"github.com/acme/pkg": [1], "github.com/evil-org/evil-pkg": [0]},
            id="swapped-authors-move-attribution",
        ),
    ],
)
def test_policy_add_compositions_attribute_each_added_policy(
    tmp_path: Path, apm_binary_path: Path, base_deny: str, added_deny: str, owners: dict
) -> None:
    """``--policy-add`` layers are positions after the base in ``policy.chain`` (#5992)."""
    project = _Project(tmp_path, apm_binary_path, _manifest("acme/pkg", "evil-org/evil-pkg"))
    added = project.root / "added-policy.yml"
    added.write_text(
        f"name: added\ndependencies:\n  deny: [{added_deny}]\n  allow: [acme/*, evil-org/*, shared/*]\n",
        encoding="utf-8",
    )
    base = f"name: base\nenforcement: block\ndependencies:\n  deny: [{base_deny}]\n"

    result, report = project.audit_with_policy(base, "--policy-add", str(added))

    assert result.returncode == 1, _evidence(result)
    assert len(report["policy"]["chain"]) == 2, report["policy"]
    _assert_seeded_wrong_attribution_fails(report, "dependency-denylist", owners)


# -- Composed GitLab namespace ancestry -----------------------------------------


_composed = pytest.mark.skipif(openssl_executable() is None, reason="openssl CLI not available")


def _gitlab_project(tmp_path: Path, apm_binary_path: Path, *deps: str) -> _Project:
    project = _Project(tmp_path, apm_binary_path, _manifest(*deps))
    project.git_origin(_ORIGIN)
    return project


@_composed
@pytest.mark.requires_e2e_mode
def test_composed_chain_attributes_owners_cold_warm_and_offline(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Two owners in one check, a duplicate deny, a BU-only allow, and a joint intersection."""
    project = _gitlab_project(
        tmp_path,
        apm_binary_path,
        "evil-org/evil-pkg",
        "team-only/blocked",
        "shared/bad",
        "outside/pkg",
    )
    projects = {
        _COMPANY: "name: company\ndependencies:\n  deny: [evil-org/*, shared/bad]\n",
        _DEPT: (
            "name: dept\ndependencies:\n  allow: [evil-org/*, team-only/*, shared/*, joint/pkg]\n"
        ),
        _TEAM: (
            "name: team\nenforcement: warn\ndependencies:\n"
            "  deny: [team-only/blocked, shared/bad]\n"
        ),
    }
    with local_gitlab_policy_fixture(tmp_path / "certs") as fixture:
        fixture.publish(projects)
        cold_result, cold = project.audit_discovered(fixture)
        cold_requests = [request.project for request in fixture.requests]
        warm_result, warm = project.audit_discovered(fixture)
        fixture.publish({})
        offline_result, offline = project.audit_discovered(fixture)
        offline_requests = list(fixture.requests)

    assert cold_result.returncode == warm_result.returncode == offline_result.returncode
    assert cold["policy"]["chain"] == [f"gitlab.com/{ref}" for ref in (_COMPANY, _DEPT, _TEAM)]
    rows = _attribution(cold)
    _assert_seeded_wrong_attribution_fails(
        cold,
        "dependency-denylist",
        {
            "github.com/evil-org/evil-pkg": [0],
            "github.com/team-only/blocked": [2],
            "github.com/shared/bad": [0, 2],
        },
    )
    assert {row["basis"] for row in rows["dependency-denylist"]} == {"direct"}
    assert rows["dependency-allowlist"] == [_row(0, "dependencies.allow", "direct", [1])]
    assert _attribution(warm) == rows
    assert _attribution(offline) == rows
    assert offline_requests == []
    # Attribution reads the one discovery walk: each namespace is fetched once.
    assert sorted(cold_requests) == sorted([_TEAM, _DEPT, _COMPANY])


@_composed
@pytest.mark.requires_e2e_mode
def test_joint_intersection_and_swapped_authors_move_attribution(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    project = _gitlab_project(tmp_path, apm_binary_path, "acme/pkg", "evil-org/evil-pkg")
    joint = {
        _COMPANY: "name: company\ndependencies:\n  allow: [acme/*, evil-org/*]\n",
        _TEAM: "name: team\ndependencies:\n  allow: [acme/pkg, evil-org/*]\n  deny: [evil-org/*]\n",
    }
    swapped = {
        _COMPANY: "name: company\ndependencies:\n  allow: [acme/*, evil-org/*]\n  deny: [evil-org/*]\n",
        _TEAM: "name: team\ndependencies:\n  allow: [acme/pkg, evil-org/*]\n",
    }
    with local_gitlab_policy_fixture(tmp_path / "certs") as fixture:
        fixture.publish(joint)
        _, before = project.audit_discovered(fixture)
        shutil.rmtree(project.isolated.cache_root / "policy_v1", ignore_errors=True)
        fixture.publish(swapped)
        _, after = project.audit_discovered(fixture)

    _assert_contract(before)
    _assert_contract(after)
    assert _attribution(before)["dependency-allowlist"] == [
        _row(0, "dependencies.allow", "joint", [0, 1])
    ]
    assert _attribution(before)["dependency-denylist"] == [
        _row(0, "dependencies.deny", "direct", [1])
    ]
    assert _attribution(after)["dependency-denylist"] == [
        _row(0, "dependencies.deny", "direct", [0])
    ]


@_composed
@pytest.mark.requires_e2e_mode
def test_attribution_adds_no_fetches_or_scans(
    tmp_path: Path, apm_binary_path: Path, apm_engine_command: tuple[str, ...]
) -> None:
    """The same audit with attribution (JSON) and without it (text) costs the same.

    Counted on the Python CLI (the perf counters hook its interpreter): policy
    fetches from the loopback GitLab, git spawns, and filesystem scans and reads.
    """
    from tests.fixtures.perf.count_budgets import AA_JITTER
    from tests.fixtures.perf.counters import run_counted

    project = _gitlab_project(tmp_path, apm_binary_path, "evil-org/evil-pkg", "outside/pkg")
    projects = {
        _COMPANY: "name: company\ndependencies:\n  deny: [evil-org/*]\n",
        _TEAM: "name: team\ndependencies:\n  allow: [evil-org/*]\n",
    }
    base = ("audit", "--ci", "--no-fail-fast", "--no-drift", "--no-cache")
    measured: dict[str, tuple[dict, list[str], str]] = {}
    with local_gitlab_policy_fixture(tmp_path / "certs") as fixture:
        for fmt in ("json", "text"):
            fixture.publish(projects)
            result, counts = run_counted(
                [*apm_engine_command, *base, "-f", fmt],
                cwd=project.root,
                env=fixture.child_environment(project.env),
                log=tmp_path / f"{fmt}.jsonl",
            )
            fetched = sorted(request.project for request in fixture.requests)
            measured[fmt] = (counts, fetched, result.stdout)

    (with_counts, with_fetches, stdout), (without_counts, without_fetches, _) = (
        measured["json"],
        measured["text"],
    )
    assert _attribution(json.loads(stdout)), stdout  # the counted JSON run attributed
    assert with_counts["fs"].get("open_reads", 0) > 0, with_counts  # the counters ran
    assert with_fetches == without_fetches == sorted([_TEAM, _DEPT, _COMPANY])
    assert with_counts["spawns"] == without_counts["spawns"]
    assert with_counts["git_verbs"] == without_counts["git_verbs"]
    # Every filesystem counter (scans, reads, writes, hashing) within run-to-run jitter.
    for counter in sorted(set(with_counts["fs"]) | set(without_counts["fs"])):
        slack = AA_JITTER.get(f"fs.{counter}", 0)
        moved = with_counts["fs"].get(counter, 0) - without_counts["fs"].get(counter, 0)
        assert moved <= slack, (counter, with_counts["fs"], without_counts["fs"])
