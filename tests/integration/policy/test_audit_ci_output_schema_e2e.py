"""Installed-CLI ``apm audit --ci`` JSON reports validate against the published schema (#5999).

Each cell runs the real CLI in a hermetic project and validates the report it
prints on stdout, or writes to a fresh ``--output`` file, against
``docs/public/specs/schemas/audit-ci-output-v1.schema.json``. Verdicts, counts
and exit codes are checked independently of the schema, and each report also
proves the schema rejects it without its required ``policy`` or with a renamed
``passed``. Cells for findings, coverage, remedies, attribution, the composed
GitLab chain and the error envelopes extend ``tests/integration/test_json_output_shapes.py``.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from apm_cli.deps.lockfile import LOCKFILE_NAME, LockFile
from tests.utils.audit_ci_schema import audit_ci_schema_errors, audit_ci_schema_failures
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-DOC-audit-ci-output-schema"),
]

_MANIFEST = "name: service\nversion: 1.0.0\ndescription: governed\ntargets: [copilot]\n"
_SCRIPTS = "scripts:\n  build: echo hi\n"


class _Project:
    def __init__(self, tmp_path: Path, apm_binary_path: Path, manifest: str) -> None:
        isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
        self.env = isolated.subprocess_env()
        self.root = isolated.work_root / "service"
        self.root.mkdir()
        (self.root / "apm.yml").write_text(manifest, encoding="utf-8")
        self.binary = str(apm_binary_path)

    def write(self, name: str, text: str) -> str:
        (self.root / name).write_text(text, encoding="utf-8")
        return name

    def audit(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [self.binary, "audit", "--ci", *args],
            cwd=self.root,
            env=self.env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=180,
            check=False,
        )


def _evidence(result: subprocess.CompletedProcess[str]) -> str:
    return f"exit={result.returncode}\nstdout={result.stdout!r}\nstderr={result.stderr!r}"


def _counts(report: dict) -> dict[str, int]:
    checks = report["checks"]
    return {
        "total": len(checks),
        "passed": sum(1 for check in checks if check["passed"] is True),
        "failed": sum(1 for check in checks if check["passed"] is False),
        "warned": sum(1 for check in checks if check.get("warned") is True),
        "not_run": len(report.get("not_run", []))
        + sum(len(check.get("not_run", [])) for check in checks),
    }


def _schema_breaks(report: dict) -> bool:
    """Negative control on the real report: no policy, or a renamed verdict, fails."""
    without_policy = {key: value for key, value in report.items() if key != "policy"}
    renamed = {("pass" if key == "passed" else key): value for key, value in report.items()}
    missing = ("$", "required")
    return missing in audit_ci_schema_failures(without_policy) and missing in (
        audit_ci_schema_failures(renamed)
    )


_POLICY_CASES = {
    "clean": ("enforcement: warn\n", "", 0, 0, 0),
    "warned": ("enforcement: warn\nmanifest:\n  scripts: deny\n", _SCRIPTS, 0, 0, 1),
    "blocked": ("enforcement: block\nmanifest:\n  scripts: deny\n", _SCRIPTS, 1, 1, 0),
}


@pytest.mark.parametrize(
    ("policy", "extra", "exit_code", "failed", "warned"),
    _POLICY_CASES.values(),
    ids=_POLICY_CASES.keys(),
)
def test_policy_verdicts_validate_with_independent_counts(
    tmp_path: Path,
    apm_binary_path: Path,
    policy: str,
    extra: str,
    exit_code: int,
    failed: int,
    warned: int,
) -> None:
    project = _Project(tmp_path, apm_binary_path, _MANIFEST + extra)
    path = project.write("org-policy.yml", f"name: org\n{policy}")

    result = project.audit("--no-drift", "-f", "json", "--policy", path)

    assert result.returncode == exit_code, _evidence(result)
    report = json.loads(result.stdout)
    assert audit_ci_schema_errors(report) == []
    assert report["summary"] == _counts(report)
    assert (report["summary"]["failed"], report["summary"]["warned"]) == (failed, warned)
    assert report["passed"] is (exit_code == 0)
    assert report["policy"]["enforced"] is True
    assert report["policy"]["source"] == f"file:{path}" and "chain" not in report["policy"]
    assert "drift" not in report
    assert _schema_breaks(report)


def test_an_added_policy_reports_a_chain_that_validates(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    project = _Project(tmp_path, apm_binary_path, _MANIFEST + _SCRIPTS)
    base = project.write("org-policy.yml", "name: org\nenforcement: block\n")
    added = project.write("added-policy.yml", "name: added\nmanifest:\n  scripts: deny\n")

    result = project.audit("--no-drift", "-f", "json", "--policy", base, "--policy-add", added)

    assert result.returncode == 1, _evidence(result)
    report = json.loads(result.stdout)
    assert audit_ci_schema_errors(report) == []
    assert report["policy"]["chain"] == [f"file:{base}", f"file:{added}"]
    assert report["summary"] == _counts(report) and report["summary"]["failed"] == 1
    assert _schema_breaks(report)


@pytest.mark.parametrize("drift", [False, True], ids=["no-drift", "drift"])
def test_no_policy_validates_with_drift_on_and_off(
    tmp_path: Path, apm_binary_path: Path, drift: bool
) -> None:
    project = _Project(tmp_path, apm_binary_path, _MANIFEST)

    result = project.audit("--no-policy", "-f", "json", *(() if drift else ("--no-drift",)))

    assert result.returncode == 0, _evidence(result)
    report = json.loads(result.stdout)
    assert audit_ci_schema_errors(report) == []
    assert report["policy"] == {"enforced": False, "source": None, "enforcement": None}
    assert report["passed"] is True and report["summary"] == _counts(report)
    assert ("drift" in report) is drift
    if drift:
        assert report["drift"] == {"drift": []}
    assert _schema_breaks(report)


def test_a_report_file_inferred_from_its_extension_validates_like_stdout(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    project = _Project(tmp_path, apm_binary_path, _MANIFEST + _SCRIPTS)
    path = project.write(
        "org-policy.yml", "name: org\nenforcement: block\nmanifest:\n  scripts: deny\n"
    )
    output = project.root / "reports" / "result.json"
    output.parent.mkdir()

    written = project.audit("--policy", path, "-o", str(output))
    printed = project.audit("--policy", path, "-f", "json")

    assert written.returncode == printed.returncode == 1, _evidence(written)
    assert not written.stdout.lstrip().startswith("{"), _evidence(written)
    report = json.loads(output.read_text(encoding="utf-8"))
    assert audit_ci_schema_errors(report) == []
    assert report == json.loads(printed.stdout)
    assert report["drift"] == {"drift": []} and report["summary"] == _counts(report)
    assert _schema_breaks(report)


@pytest.mark.parametrize("to_file", [False, True], ids=["stdout", "file"])
def test_a_lockfile_refusal_validates_as_its_one_failed_check(
    tmp_path: Path, apm_binary_path: Path, to_file: bool
) -> None:
    project = _Project(tmp_path, apm_binary_path, _MANIFEST)
    project.write(LOCKFILE_NAME, LockFile().to_yaml() + "\nfuture_top_field: true\n")
    output = project.root / "refusal.json"

    result = project.audit(*(("-o", str(output)) if to_file else ("-f", "json")))

    assert result.returncode == 1, _evidence(result)
    report = json.loads(output.read_text(encoding="utf-8") if to_file else result.stdout)
    assert audit_ci_schema_errors(report) == []
    assert [check["name"] for check in report["checks"]] == ["lockfile-fields-certifiable"]
    assert report["passed"] is False and report["summary"] == _counts(report)
    assert "policy" not in report and "drift" not in report
    with_policy = {**report, "policy": {"enforced": False, "source": None, "enforcement": None}}
    assert ("$", "not") in audit_ci_schema_failures(with_policy)
