"""The legacy hash mirror check at its owner, ``policy/lock_mirror_check`` (#6609)."""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.deps.lockfile import LockFile
from apm_cli.policy.lock_mirror_check import CHECK_NAME, check_lock_mirror

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-audit.lock_integrity_detects_tamper")]

_RULE = ".github/instructions/house.instructions.md"
_LEDGER = "sha256:" + "a" * 64
_OTHER = "sha256:" + "b" * 64
_V4 = f"""lockfile_version: '4'
dependencies: []
deployments:
- kind: project-relative
  target: copilot
  value: {_RULE}
  scope: project
  owners: ['.']
  active_owner: '.'
  content_hash: {_LEDGER}
local_deployed_files: [{_RULE}]
"""


def _check(text: str):
    return check_lock_mirror(LockFile.from_yaml(text))


def test_a_local_mirror_matching_its_deployments_passes() -> None:
    result = _check(_V4 + f"local_deployed_file_hashes:\n  {_RULE}: {_LEDGER}\n")

    assert (result.name, result.passed, result.details) == (CHECK_NAME, True, [])


@pytest.mark.parametrize(
    ("mirror", "detail"),
    [
        (
            f"local_deployed_file_hashes:\n  {_RULE}: {_OTHER}\n",
            f"{_RULE}: local_deployed_file_hashes has {_OTHER}, deployments has {_LEDGER}",
        ),
        ("", f"{_RULE}: local_deployed_file_hashes has (absent), deployments has {_LEDGER}"),
        (
            f"local_deployed_file_hashes:\n  {_RULE}: {_LEDGER}\n  extra.md: {_OTHER}\n",
            f"extra.md: local_deployed_file_hashes has {_OTHER}, deployments has (absent)",
        ),
        (
            f"local_deployed_file_hashes:\n  {_RULE}: {_LEDGER}\n  extra.md: (absent)\n",
            "extra.md: local_deployed_file_hashes has (absent), deployments has (absent)",
        ),
    ],
    ids=["edited-hash", "dropped-row", "added-row", "added-row-spelled-absent"],
)
def test_a_local_mirror_that_disagrees_with_its_deployments_fails(mirror: str, detail: str) -> None:
    result = _check(_V4 + mirror)

    assert result.passed is False
    assert result.message == "lockfile mirror disagrees with deployments for 1 file(s)"
    assert result.details == [detail]
    assert "apm install" in result.next_step


def test_a_lock_without_a_deployments_ledger_is_not_compared() -> None:
    legacy = (
        "lockfile_version: '1'\ndependencies: []\n"
        f"local_deployed_files: [{_RULE}]\n"
        f"local_deployed_file_hashes:\n  {_RULE}: {_OTHER}\n"
    )

    assert _check(legacy).passed is True


def test_a_service_row_needs_no_mirror_hash() -> None:
    """The owner's projection skips MCP service rows; the check must not demand them."""
    service = (
        "- kind: uri\n  target: mcp\n  value: remote-srv\n  runtime: codex\n  scope: project\n"
        f"  owners: ['.']\n  active_owner: '.'\n  content_hash: {_OTHER}\n"
    )
    text = _V4.replace("local_deployed_files:", service + "local_deployed_files:")

    result = _check(text + f"local_deployed_file_hashes:\n  {_RULE}: {_LEDGER}\n")

    assert (result.passed, result.details) == (True, [])


_TAMPERED = _V4 + f"local_deployed_file_hashes:\n  {_RULE}: {_OTHER}\n"


@pytest.mark.parametrize(
    ("ci", "command", "then"),
    [
        (None, "apm install", ""),
        ("true", "apm install --no-frozen", "commit apm.lock.yaml"),
        ("false", "apm install", ""),
    ],
    ids=["local", "ci-frozen", "ci-false"],
)
def test_the_mirror_remedy_names_a_command_that_rewrites_it(
    monkeypatch, ci: str | None, command: str, then: str
) -> None:
    """#6635 review: under CI plain install resolves frozen and leaves the mirror as is."""
    if ci is None:
        monkeypatch.delenv("CI", raising=False)
    else:
        monkeypatch.setenv("CI", ci)

    result = _check(_TAMPERED)

    assert result.remediations[0].command == command
    assert f"Run '{command}' to rewrite the lockfile mirror" in result.next_step
    assert then in result.next_step


def test_the_json_report_carries_the_mirror_remedy(monkeypatch) -> None:
    """#6635 review: --format json serializes the advice, like every other check."""
    from apm_cli.policy.models import CIAuditResult

    monkeypatch.delenv("CI", raising=False)
    report = CIAuditResult(checks=[_check(_TAMPERED)]).to_json()

    (check,) = report["checks"]
    assert check["remediation"]["command"] == "apm install"
    assert check["remediations"] == [check["remediation"]]


_DOC = Path(__file__).resolve().parents[3] / "docs/src/content/docs/reference/baseline-checks.md"


@pytest.mark.parametrize("user_scope", [False, True], ids=["project", "user"])
@pytest.mark.parametrize("ci", [None, "true"], ids=["local", "ci"])
def test_the_reference_quotes_each_remedy_the_check_prints(
    monkeypatch: pytest.MonkeyPatch, user_scope: bool, ci: str | None
) -> None:
    """The baseline-checks reference names every scope's remedy verbatim, so it cannot drift."""
    if ci is None:
        monkeypatch.delenv("CI", raising=False)
    else:
        monkeypatch.setenv("CI", ci)
    lock = LockFile.from_yaml(_V4 + f"local_deployed_file_hashes:\n  {_RULE}: {_OTHER}\n")
    printed = check_lock_mirror(lock, user_scope=user_scope).next_step

    assert printed and f"`{printed}`" in _DOC.read_text(encoding="utf-8"), printed
