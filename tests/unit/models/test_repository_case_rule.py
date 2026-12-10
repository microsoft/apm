"""Repository identity case is a fixed function of the host (#5965).

github.com and ``*.ghe.com`` fold owner/repository; every other host keeps
the case it was declared with, and ``GITHUB_HOST`` changes neither. A lock
row an earlier APM folded under ``GITHUB_HOST`` loads under its declared
spelling; a known non-GitHub provider never folded, so its pair is refused.
"""

from __future__ import annotations

import pytest

from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.models.dependency.identity import normalize_package_repo_url

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-credential-origin-scope")]

GHES = "ghes.corp.test"


@pytest.mark.parametrize(
    "github_host", [None, GHES, "other.corp.test"], ids=["unset", "ghes", "other"]
)
@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("github.com", "org/repo"),
        ("corp.ghe.com", "org/repo"),
        (GHES, "Org/Repo"),
        ("gitlab.com", "Org/Repo"),
        ("git.corp.test", "Org/Repo"),
    ],
)
def test_identity_case_follows_the_host_never_github_host(
    monkeypatch: pytest.MonkeyPatch, github_host: str | None, host: str, expected: str
) -> None:
    if github_host is None:
        monkeypatch.delenv("GITHUB_HOST", raising=False)
    else:
        monkeypatch.setenv("GITHUB_HOST", github_host)

    assert normalize_package_repo_url("Org/Repo", host=host) == expected


@pytest.mark.parametrize("github_host", [None, GHES], ids=["unset", "ghes"])
def test_a_ghes_row_folded_by_an_earlier_apm_loads_under_its_declared_spelling(
    monkeypatch: pytest.MonkeyPatch, github_host: str | None
) -> None:
    if github_host is None:
        monkeypatch.delenv("GITHUB_HOST", raising=False)
    else:
        monkeypatch.setenv("GITHUB_HOST", github_host)
    lock = LockFile.from_yaml(
        "lockfile_version: '4'\n"
        "dependencies:\n"
        "- repo_url: org/repo\n"
        "  materialization_repo_url: Org/Repo\n"
        f"  host: {GHES}\n"
        "  resolved_commit: " + "a" * 40 + "\n"
        "  deployed_files: [.claude/skills/x/SKILL.md]\n"
        "deployments:\n"
        "- kind: project-relative\n"
        "  target: claude\n"
        "  value: .claude/skills/x/SKILL.md\n"
        "  scope: project\n"
        f"  owners: [{GHES}/org/repo]\n"
        f"  active_owner: {GHES}/org/repo\n"
    )

    (row,) = lock.get_package_dependencies()
    assert (row.get_unique_key(), row.materialization_repo_url) == (f"{GHES}/Org/Repo", None)
    assert lock.needs_identity_rewrite
    owners = {o for record in lock.deployment_ledger.records.values() for o in record.owners}
    assert owners == {f"{GHES}/Org/Repo"}


def test_a_gitlab_case_pair_is_not_a_fold() -> None:
    with pytest.raises(ValueError, match="does not identify the same package"):
        LockedDependency(
            repo_url="org/repo", materialization_repo_url="Org/Repo", host="gitlab.com"
        )


def test_a_lock_in_the_fixed_rule_needs_no_rewrite() -> None:
    lock = LockFile.from_yaml(
        "lockfile_version: '4'\ndependencies:\n- repo_url: Org/Repo\n"
        f"  host: {GHES}\n  resolved_commit: " + "a" * 40 + "\n"
    )
    assert not lock.needs_identity_rewrite
