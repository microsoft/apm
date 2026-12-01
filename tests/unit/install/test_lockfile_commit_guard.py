"""The lock-write backstop refuses a no-commit row only for an indeterminate repository (#5552)."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from apm_cli.install.phases.lockfile_commit_guard import refuse_throttle_unresolved_rows
from apm_cli.models.apm_package import DependencyReference

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-outcome.status_matches_state")]

_SHA = "0123456789abcdef0123456789abcdef01234567"


def _dep() -> DependencyReference:
    return DependencyReference(
        repo_url="acme/widgets",
        virtual_path="prompts/example.prompt.md",
        is_virtual=True,
    )


def _ctx(unresolved: dict, *rows: tuple[DependencyReference, str | None]) -> MagicMock:
    ctx = MagicMock()
    ctx.downloader.unresolved_commit_repositories.return_value = unresolved
    ctx.installed_packages = [MagicMock(dep_ref=dep, resolved_commit=sha) for dep, sha in rows]
    return ctx


def test_refuses_a_null_row_for_a_throttled_repository() -> None:
    """Whatever path swallowed the typed error, the lock owner refuses the null row."""
    throttled = {("github.com", "acme/widgets"): "set APM_GITHUB_AUTH_FIRST=1"}
    with pytest.raises(RuntimeError, match=r"acme/widgets.*APM_GITHUB_AUTH_FIRST"):
        refuse_throttle_unresolved_rows(_ctx(throttled, (_dep(), None)))


@pytest.mark.parametrize(
    ("unresolved", "sha"),
    (
        ({("github.com", "acme/widgets"): "retry later"}, _SHA),
        ({("github.com", "other/repo"): "retry later"}, None),
        ({}, None),
    ),
    ids=("row-has-commit", "other-repository", "no-indeterminate-failure"),
)
def test_admits_rows_it_does_not_own(unresolved: dict, sha: str | None) -> None:
    assert refuse_throttle_unresolved_rows(_ctx(unresolved, (_dep(), sha))) is None


def test_unresolved_key_carries_the_port() -> None:
    """R49(e): the record follows the identity contract, so a port is part of the key."""
    from apm_cli.deps.git_reference_resolver import throttle_repository_key

    plain = DependencyReference(repo_url="acme/widgets", host="ghes.example.com")
    ported = DependencyReference(repo_url="acme/widgets", host="ghes.example.com", port=8443)
    assert throttle_repository_key(plain) == ("ghes.example.com", "acme/widgets")
    assert throttle_repository_key(ported) == ("ghes.example.com:8443", "acme/widgets")


def test_memo_never_shares_anonymous_and_authenticated_listings() -> None:
    """Anonymous and each token are distinct memo identities; no identity holds the token."""
    from apm_cli.core.auth import AuthResolver
    from apm_cli.core.token_manager import GitHubTokenManager
    from apm_cli.deps.github_downloader import GitHubPackageDownloader

    resolver = AuthResolver(token_manager=MagicMock(spec=GitHubTokenManager))
    refs = GitHubPackageDownloader(auth_resolver=resolver)._refs
    dep = DependencyReference(repo_url="acme/widgets", host="gitlab.com")
    ctx = MagicMock(source="GITLAB_TOKEN")
    identities = {
        refs._credential_identity(dep, (None, None)),
        refs._credential_identity(dep, ("token-one", ctx)),
        refs._credential_identity(dep, ("token-two", ctx)),
    }
    assert len(identities) == 3
    assert not any("token-one" in i[0] or "token-two" in i[0] for i in identities)


def test_unresolved_key_keeps_case_on_a_case_sensitive_host() -> None:
    """Case-distinct repositories on a case-sensitive host never share a key."""
    from apm_cli.deps.git_reference_resolver import throttle_repository_key

    upper = DependencyReference(repo_url="Team/Rules", host="git.example.com")
    lower = DependencyReference(repo_url="team/rules", host="git.example.com")
    github = DependencyReference(repo_url="Team/Rules", host="github.com")
    assert throttle_repository_key(upper) != throttle_repository_key(lower)
    assert throttle_repository_key(github) == ("github.com", "team/rules")
