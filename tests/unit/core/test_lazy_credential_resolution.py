"""Anonymous-first attempts resolve no credential until the same origin challenges (#5672).

Every credential source the resolver can consult (environment, gh, git
credential helper) is counted through the token manager boundary.
"""

from __future__ import annotations

import os
import subprocess
from unittest.mock import MagicMock, patch

import pytest

from apm_cli.core.auth import AuthResolver
from apm_cli.core.token_manager import GitHubTokenManager

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-host-credential-resolution")]

_TOKEN = "fixture-" + "LazyResolutionToken".ljust(32, "0")
_PATH = "acme/widgets"
_GHES = "ghes.example.com"


_GH_HOME = ""


@pytest.fixture(autouse=True)
def _no_real_gh(tmp_path, monkeypatch):
    """No test here may reach a real ``gh auth token`` (keychain or credential manager)."""
    home = tmp_path / "empty-home"
    home.mkdir()
    monkeypatch.setattr(f"{__name__}._GH_HOME", str(home))

    def unreachable() -> str:
        raise FileNotFoundError("gh is not reachable from the lazy credential tests")

    # token_manager binds the name at import; patch both bindings.
    monkeypatch.setattr("apm_cli.utils.git_env.get_gh_executable", unreachable)
    monkeypatch.setattr("apm_cli.core.token_manager.get_gh_executable", unreachable)


def _bare_env(env: dict[str, str]) -> dict[str, str]:
    """*env* with no token variables, but with PATH and SYSTEMROOT kept.

    GitPython is imported lazily; when its first import happens under an emptied
    PATH, Windows cannot find git ("Bad git executable"), so a cleared
    environment must keep them for the result not to depend on test order.
    Every home and gh config root points at an empty directory, so a ``gh``
    found on PATH has no stored login to return.
    """
    kept = {key: os.environ[key] for key in ("PATH", "SYSTEMROOT") if key in os.environ}
    isolated = {
        name: _GH_HOME for name in ("HOME", "USERPROFILE", "XDG_CONFIG_HOME", "GH_CONFIG_DIR")
    }
    return {**kept, **isolated, **env}


def _resolver() -> tuple[AuthResolver, MagicMock]:
    manager = MagicMock(spec=GitHubTokenManager)
    manager.setup_environment.return_value = {}
    manager.get_token_for_purpose.return_value = _TOKEN
    manager.resolve_credential_from_gh_cli.return_value = None
    manager.resolve_credential_from_git.return_value = None
    return AuthResolver(token_manager=manager), manager


def _resolutions(manager: MagicMock) -> int:
    return (
        manager.get_token_for_purpose.call_count
        + manager.resolve_credential_from_gh_cli.call_count
        + manager.resolve_credential_from_git.call_count
    )


def _challenge(host: str) -> subprocess.CalledProcessError:
    stderr = (
        f"fatal: unable to access 'https://{host}/{_PATH}/': "
        "The requested URL returned error: 401\n"
    )
    return subprocess.CalledProcessError(128, ["git", "ls-remote"], output="", stderr=stderr)


class _Operation:
    """Anonymous attempts fail with *failure* while ``fails`` lasts; records every token."""

    def __init__(self, failure: BaseException | None = None, fails: int = 0) -> None:
        self.failure, self.fails, self.tokens = failure, fails, []

    def __call__(self, token, _env):
        self.tokens.append(token)
        if token is None and self.fails > 0:
            self.fails -= 1
            raise self.failure
        return "refs"


def _run(host: str, operation: _Operation, *, unauth_first: bool = True) -> MagicMock:
    resolver, manager = _resolver()
    env = {"GITHUB_HOST": _GHES} if host == _GHES else {}
    with patch.dict(os.environ, _bare_env(env), clear=True):
        result = resolver.try_with_fallback(
            host, operation, org="acme", path=_PATH, unauth_first=unauth_first
        )
    assert result == "refs"
    return manager


@pytest.mark.parametrize("host", [_GHES, "gitlab.com", "github.com", "git.example.com"])
def test_an_anonymous_success_resolves_no_credential(host: str) -> None:
    operation = _Operation()

    manager = _run(host, operation)

    assert operation.tokens == [None]
    assert _resolutions(manager) == 0


@pytest.mark.parametrize("host", [_GHES, "gitlab.com", "github.com"])
def test_a_challenge_from_the_origin_resolves_exactly_one_credential(host: str) -> None:
    operation = _Operation(_challenge(host), fails=1)

    manager = _run(host, operation)

    assert operation.tokens == [None, _TOKEN]
    assert _resolutions(manager) == 1


def test_an_auth_first_attempt_still_resolves_up_front() -> None:
    """Auth-first paths are unchanged: the first attempt carries the credential."""
    operation = _Operation()

    manager = _run(_GHES, operation, unauth_first=False)

    assert operation.tokens == [_TOKEN]
    assert _resolutions(manager) == 1


@pytest.mark.parametrize("host", [_GHES, "github.com"])
def test_a_throttled_anonymous_attempt_resolves_no_credential(host: str) -> None:
    """QL R160 (3): a throttle is never a challenge, so nothing is resolved (D1(a))."""
    from apm_cli.deps.github_rate_limit import GitHubThrottleError, ListingProbe

    forbidden = subprocess.CalledProcessError(
        128,
        ["git", "ls-remote"],
        output="",
        stderr=f"fatal: unable to access 'https://{host}/{_PATH}/': "
        "The requested URL returned error: 403\n",
    )
    operation = _Operation(forbidden, fails=1)
    resolver, manager = _resolver()
    env = {"GITHUB_HOST": _GHES} if host == _GHES else {}
    with (
        patch.dict(os.environ, _bare_env(env), clear=True),
        patch("apm_cli.core.listing_route.probe_listing_url", return_value=ListingProbe.THROTTLED),
        pytest.raises(GitHubThrottleError),
    ):
        resolver.try_with_fallback(host, operation, org="acme", path=_PATH, unauth_first=True)

    assert operation.tokens == [None]
    assert _resolutions(manager) == 0


_NON_CHALLENGES = {
    "dns": "fatal: unable to access 'https://{h}/{p}/': Could not resolve host: {h}\n",
    "tls": "fatal: unable to access 'https://{h}/{p}/': SSL certificate problem: "
    "certificate verify failed\n",
    "timeout": "fatal: unable to access 'https://{h}/{p}/': Operation timed out after "
    "30000 milliseconds\n",
    "http-500": "fatal: unable to access 'https://{h}/{p}/': The requested URL returned "
    "error: 500\n",
}


@pytest.mark.parametrize("failure", _NON_CHALLENGES.keys())
@pytest.mark.parametrize("host", [_GHES, "gitlab.com"])
def test_an_anonymous_failure_that_is_no_challenge_resolves_no_credential(
    host: str, failure: str
) -> None:
    """AUTH G2: an anonymous attempt escalates only on a challenge; a network, TLS,
    timeout or server error surfaces as-is and nothing is resolved."""
    stderr = _NON_CHALLENGES[failure].format(h=host, p=_PATH)
    error = subprocess.CalledProcessError(128, ["git", "ls-remote"], output="", stderr=stderr)
    operation = _Operation(error, fails=1)
    resolver, manager = _resolver()
    env = {"GITHUB_HOST": _GHES} if host == _GHES else {}
    with (
        patch.dict(os.environ, _bare_env(env), clear=True),
        pytest.raises(subprocess.CalledProcessError),
    ):
        resolver.try_with_fallback(host, operation, org="acme", path=_PATH, unauth_first=True)

    assert operation.tokens == [None]
    assert _resolutions(manager) == 0


@pytest.mark.parametrize("host", [_GHES, "gitlab.com"])
def test_git_asking_for_a_username_is_a_challenge(host: str) -> None:
    """AUTH G2: git's "could not read Username" is a challenge: exactly one resolution."""
    stderr = f"fatal: could not read Username for 'https://{host}': terminal prompts disabled\n"
    error = subprocess.CalledProcessError(128, ["git", "ls-remote"], output="", stderr=stderr)
    operation = _Operation(error, fails=1)

    manager = _run(host, operation)

    assert operation.tokens == [None, _TOKEN]
    assert _resolutions(manager) == 1


def test_a_ghe_cloud_host_stays_auth_only_and_resolves_up_front() -> None:
    """*.ghe.com has no public repositories: one credential, before the first attempt."""
    operation = _Operation()

    manager = _run("acme.ghe.com", operation)

    assert operation.tokens == [_TOKEN]
    assert _resolutions(manager) == 1


def test_one_command_resolves_once_per_effective_origin_and_path() -> None:
    """R185f(a) / AUTH D1 2(c): the commits API (host/org scope) and the GitLab
    escalation (the effective .git URL) of one dependency share one resolution;
    another origin or another repository resolves its own."""
    from apm_cli.models.dependency.reference import DependencyReference

    resolver, manager = _resolver()
    dep_ref = DependencyReference.parse("gitlab.com/grp/rules/instructions/x.instructions.md")
    with patch.dict(os.environ, _bare_env({}), clear=True):
        first = resolver.resolve_for_dep(dep_ref)
        again = resolver.resolve_for_remote("gitlab.com", "https://gitlab.com/grp/rules.git", "grp")
        assert again is first
        assert _resolutions(manager) == 1

        resolver.resolve_for_remote("gitlab.com", "https://gitlab.com/grp/other.git", "grp")
        resolver.resolve_for_remote("github.com", "https://github.com/grp/rules.git", "grp")
    assert _resolutions(manager) == 3


def _git_failure(stderr: str) -> subprocess.CalledProcessError:
    return subprocess.CalledProcessError(128, ["git", "ls-remote"], output="", stderr=stderr)


_NOT_FOUND = (
    f"remote: Repository not found.\nfatal: repository 'https://{_GHES}/{_PATH}/' not found\n"
)


def _presented(resolver: AuthResolver, failure: str, *, answers: str | None = None):
    """An auth-first GHES attempt whose presented env token fails with *failure*;
    a secondary credential equal to *answers* succeeds."""

    def _op(token, _env):
        if answers is not None and token == answers:
            return "refs"
        raise _git_failure(failure)

    with patch.dict(os.environ, _bare_env({"GITHUB_HOST": _GHES}), clear=True):
        return resolver.try_with_fallback(_GHES, _op, org="acme", path=_PATH)


def test_b1_a_presented_token_404_recovers_through_gh() -> None:
    """AUTH ruling B / B1: the v0.39.2 secondary chain recovers a wrong-org PAT."""
    resolver, manager = _resolver()
    manager.resolve_credential_from_gh_cli.return_value = "gh-" + _TOKEN

    assert _presented(resolver, _NOT_FOUND, answers="gh-" + _TOKEN) == "refs"
    assert manager.resolve_credential_from_gh_cli.call_count == 1
    assert manager.resolve_credential_from_git.call_count == 0


def test_b2_b3_the_secondary_chain_runs_once_per_origin_and_path() -> None:
    """B2: a missing repository tries gh and fill once each, then fails not found.
    B3: a second caller on the same (origin, path) consults neither again."""
    resolver, manager = _resolver()
    for _ in range(2):
        with pytest.raises(subprocess.CalledProcessError):
            _presented(resolver, _NOT_FOUND)
    assert manager.resolve_credential_from_gh_cli.call_count == 1
    assert manager.resolve_credential_from_git.call_count == 1


def test_b4_a_throttled_presented_token_consults_no_secondary_source() -> None:
    """B4: a throttle on a presented credential never walks gh or fill (D1)."""
    resolver, manager = _resolver()
    with pytest.raises(subprocess.CalledProcessError):
        _presented(resolver, "remote: API rate limit exceeded\nfatal: error: 403\n")
    assert manager.resolve_credential_from_gh_cli.call_count == 0
    assert manager.resolve_credential_from_git.call_count == 0


def test_a_gh_token_that_also_fails_ends_the_chain_without_a_fill() -> None:
    """AUTH v1.6 (v0.39.2 parity): a gh token that gets the same 404 stands; no fill."""
    resolver, manager = _resolver()
    manager.resolve_credential_from_gh_cli.return_value = "gh-" + _TOKEN
    with pytest.raises(subprocess.CalledProcessError):
        _presented(resolver, _NOT_FOUND)
    assert manager.resolve_credential_from_gh_cli.call_count == 1
    assert manager.resolve_credential_from_git.call_count == 0


@pytest.mark.parametrize(
    ("stderr", "inaccessible"),
    [
        (
            "remote: Repository not found.\n"
            "fatal: repository 'https://github.com/acme/private/' not found\n",
            True,
        ),
        (
            "fatal: unable to access 'https://github.com/acme/private/': "
            "Could not resolve host: github.com\n",
            False,
        ),
    ],
    ids=["not-found", "network"],
)
def test_an_unseen_repository_is_named_not_found_or_not_accessible(
    stderr: str, inaccessible: bool
) -> None:
    """QL R185f wording: when the listing cannot see the repository, the unresolved
    reason is one "not found or not accessible" line with the owner's token names,
    gh auth login and a credential helper, never "no commit for the default branch".
    A network failure keeps its own reason."""
    from apm_cli.deps.github_downloader import GitHubPackageDownloader
    from apm_cli.models.dependency.reference import DependencyReference

    def ls_remote(_url, *_patterns, **_kwargs):
        return MagicMock(returncode=128, stdout="", stderr=stderr)

    resolver, _manager = _resolver()
    dep = DependencyReference.parse("acme/private/prompts/p.prompt.md")
    with (
        patch.dict(os.environ, _bare_env({}), clear=True),
        patch("apm_cli.utils.git_env.git_remote_refs", ls_remote),
        patch("apm_cli.deps.anonymous_ref_listing.list_refs_anonymously", return_value=None),
        patch("apm_cli.deps.anonymous_ref_listing.list_refs_authenticated", return_value=None),
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        stale = "github.com has no commit for the default branch; check the repository"
        assert downloader._refs._resolve_by_listing(dep, "HEAD", stale) is None
        (reason,) = downloader.unresolved_commit_repositories().values()

    if inaccessible:
        assert reason.startswith(
            "Repository acme/private was not found on github.com, or it is not accessible"
        )
        assert reason.count("a git credential helper") == 1
        assert "GITHUB_APM_PAT" in reason and "gh auth login" in reason
        assert "git credential helper" in reason and "default branch" not in reason
    else:
        assert reason.startswith(stale) and "network error" in reason


@pytest.mark.parametrize("first", ["dependency", "remote", "fallback"])
def test_a_path_sensitive_helper_answers_one_account_in_any_call_order(first: str) -> None:
    """AUTH #5679 (1): the commits API (dependency scope), the GitLab escalation
    (remote URL) and try_with_fallback share one handle; whichever comes first,
    the helper is asked once, path-scoped to owner/repo, and every caller gets
    the same token (#2545 useHttpPath / GCM multi-account)."""
    from apm_cli.models.dependency.reference import DependencyReference

    resolver, manager = _resolver()
    manager.get_token_for_purpose.return_value = None
    manager.resolve_credential_from_git.side_effect = lambda host, **kw: (
        "repo-account" if kw.get("path") == "grp/rules" else "host-default-account"
    )
    dep = DependencyReference.parse("gitlab.com/grp/rules/instructions/x.instructions.md")
    callers = {
        "dependency": lambda: resolver.resolve_for_dep(dep).token,
        "remote": lambda: (
            resolver.resolve_for_remote(
                "gitlab.com", "https://gitlab.com/grp/rules.git", "grp"
            ).token
        ),
        "fallback": lambda: resolver.try_with_fallback(
            "gitlab.com",
            lambda token, _env: token,
            org="grp",
            path="grp/rules",
        ),
    }
    order = [first, *(name for name in callers if name != first)]
    with patch.dict(os.environ, _bare_env({}), clear=True):
        tokens = [callers[name]() for name in order]

    assert tokens == ["repo-account"] * 3
    assert manager.resolve_credential_from_git.call_count == 1
    assert manager.resolve_credential_from_git.call_args.kwargs["path"] == "grp/rules"


_USERNAME = "fatal: could not read Username for 'https://{h}': terminal prompts disabled\n"
_MISSING = (
    "remote: Repository not found.\nfatal: repository 'https://{h}/acme/private/' not found\n"
)


@pytest.mark.parametrize(
    ("reference", "env_token", "credentialed_stderr", "wording"),
    [
        ("acme/private/prompts/p.prompt.md", None, None, "without a credential"),
        ("acme/private/prompts/p.prompt.md", _TOKEN, _MISSING, "with the credentials tried"),
        (
            "git.example.com/acme/private/prompts/p.prompt.md",
            None,
            None,
            "with the credentials tried",
        ),
    ],
    ids=["anonymous-no-token", "env-token-retry-failed", "generic-host"],
)
def test_the_listing_says_without_a_credential_only_when_none_was_presented(
    reference: str, env_token: str | None, credentialed_stderr: str | None, wording: str
) -> None:
    """AUTH/QL #5679: the listing's "not found or not accessible" reason says "without
    a credential" only when APM presented none (the handle peeked, never resolved);
    an env token that also failed, or a generic host whose git helpers may answer,
    keeps "with the credentials tried"."""
    from apm_cli.deps.github_downloader import GitHubPackageDownloader
    from apm_cli.models.dependency.reference import DependencyReference

    dep = DependencyReference.parse(reference)
    host = dep.host or "github.com"
    envs: list[dict] = []

    def ls_remote(_url, *_patterns, env, **_kwargs):
        envs.append(dict(env))
        credentialed = "Authorization" in "".join(str(v) for v in env.values())
        stderr = credentialed_stderr if credentialed else _USERNAME
        return MagicMock(returncode=128, stdout="", stderr=stderr.format(h=host))

    resolver, manager = _resolver()
    manager.get_token_for_purpose.return_value = env_token
    with (
        patch.dict(os.environ, _bare_env({}), clear=True),
        patch("apm_cli.utils.git_env.git_remote_refs", ls_remote),
        patch("apm_cli.deps.anonymous_ref_listing.list_refs_anonymously", return_value=None),
        patch("apm_cli.deps.anonymous_ref_listing.list_refs_authenticated", return_value=None),
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        assert downloader._refs._resolve_by_listing(dep, "HEAD", "stale") is None
        (reason,) = downloader.unresolved_commit_repositories().values()

    assert reason.startswith(f"Repository acme/private was not found on {host}, or it is not")
    assert wording in reason
    assert reason.count("a git credential helper") == 1
    if env_token is None and dep.host is None:
        assert manager.resolve_credential_from_git.call_count == 1
        assert not any("Authorization" in "".join(map(str, e.values())) for e in envs)
