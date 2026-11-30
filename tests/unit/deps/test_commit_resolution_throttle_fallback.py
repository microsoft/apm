"""#5552: a throttled anonymous commits API never yields a lock row without its commit.

Order (D1 ruling, #3185 policy kept): anonymous REST; on a confirmed throttle,
``git ls-remote`` (smart HTTP, not the REST quota); if that also fails, a typed
error that names the dependency and ``APM_GITHUB_AUTH_FIRST``. A throttle alone
never resolves or sends the user's credential. No real network calls.
"""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import urlparse

import pytest

from apm_cli.core.auth import AuthResolver
from apm_cli.core.token_manager import GitHubTokenManager
from apm_cli.deps.github_downloader import GitHubPackageDownloader
from apm_cli.deps.github_rate_limit import CommitResolutionThrottledError
from apm_cli.models.apm_package import DependencyReference

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-OWN-github-api-throttle-classification"),
]

_SHA = "0123456789abcdef0123456789abcdef01234567"
_OTHER = "f" * 40
_PAYLOAD = b"---\ndescription: Example\n---\n# Example\n"
_THROTTLES = {
    "403-remaining-0": (403, {"X-RateLimit-Remaining": "0"}),
    "429": (429, {}),
}
_SECRET = "user-token-must-not-be-resolved"


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APM_CACHE_DIR", str(tmp_path / "cache"))
    from apm_cli.cache.commit_reachability import open_verdict_stage

    open_verdict_stage().discard()
    monkeypatch.setattr(
        "apm_cli.deps.anonymous_ref_listing.list_refs_anonymously", lambda *a, **k: None
    )


def _dep(ref: str | None = None) -> DependencyReference:
    return DependencyReference(
        repo_url="acme/widgets",
        reference=ref,
        virtual_path="prompts/example.prompt.md",
        is_virtual=True,
    )


def _response(status: int, headers: dict[str, str] | None = None, body: bytes = b"") -> MagicMock:
    resp = MagicMock()
    resp.status_code = status
    resp.headers = headers or {}
    resp.content = body
    resp.text = body.decode()
    return resp


def _resolver() -> tuple[AuthResolver, MagicMock]:
    manager = MagicMock(spec=GitHubTokenManager)
    manager.setup_environment.return_value = {}
    manager.get_token_for_purpose.return_value = _SECRET
    manager.resolve_credential_from_gh_cli.return_value = _SECRET
    return AuthResolver(token_manager=manager), manager


def _http(throttle: tuple[int, dict[str, str]]):
    def get(url: str, **kwargs: object) -> MagicMock:
        headers = kwargs.get("headers") or {}
        assert "Authorization" not in headers, "a throttle alone must never send a credential"
        host = urlparse(url).hostname
        if host == "api.github.com" and "/commits/" in urlparse(url).path:
            return _response(*throttle)
        return _response(200, body=_PAYLOAD)

    return get


def _ls_remote(stdout: str = "", returncode: int = 0, stderr: str = "") -> MagicMock:
    return MagicMock(returncode=returncode, stdout=stdout, stderr=stderr)


def _no_credential(resolver: AuthResolver):
    return patch.object(
        resolver,
        "resolve",
        side_effect=AssertionError("a throttle alone must not resolve a credential"),
    )


@pytest.mark.parametrize("throttle", _THROTTLES.values(), ids=_THROTTLES.keys())
def test_throttled_unpinned_file_resolves_commit_through_ls_remote(
    tmp_path: Path, throttle: tuple[int, dict[str, str]]
) -> None:
    resolver, manager = _resolver()
    envs: list[dict[str, str]] = []

    def ls_remote(url: str, *, env: dict[str, str], options: tuple[str, ...]) -> MagicMock:
        envs.append(dict(env))
        assert urlparse(url).hostname == "github.com"
        assert urlparse(url).username is None and urlparse(url).password is None
        return _ls_remote(f"{_SHA}\trefs/heads/main\n{_OTHER}\trefs/tags/v1\n")

    with (
        patch.dict(os.environ, {"GITHUB_TOKEN": _SECRET}, clear=True),
        patch("requests.get", side_effect=_http(throttle)),
        patch("apm_cli.utils.git_env.git_remote_refs", side_effect=ls_remote),
        _no_credential(resolver),
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        package = downloader.download_virtual_file_package(_dep(), tmp_path / "pkg")

    assert package.resolved_reference.resolved_commit == _SHA
    assert envs, "the throttle must fall back to git ls-remote"
    for env in envs:
        assert _SECRET not in "".join(env.values())
    manager.resolve_credential_from_gh_cli.assert_not_called()
    manager.resolve_credential_from_git.assert_not_called()


@pytest.mark.parametrize("throttle", _THROTTLES.values(), ids=_THROTTLES.keys())
def test_throttle_and_failed_ls_remote_raise_actionable_error(
    tmp_path: Path, throttle: tuple[int, dict[str, str]]
) -> None:
    resolver, manager = _resolver()

    with (
        patch.dict(os.environ, {}, clear=True),
        patch("requests.get", side_effect=_http(throttle)),
        patch(
            "apm_cli.utils.git_env.git_remote_refs",
            return_value=_ls_remote(returncode=128, stderr="fatal: unable to access"),
        ),
        _no_credential(resolver),
        pytest.raises(CommitResolutionThrottledError) as error,
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        downloader.download_virtual_file_package(_dep(), tmp_path / "pkg")

    message = str(error.value)
    assert "acme/widgets/prompts/example.prompt.md" in message
    assert "APM_GITHUB_AUTH_FIRST" in message
    assert f"HTTP {throttle[0]}" in message
    assert not (tmp_path / "pkg").exists()
    manager.resolve_credential_from_gh_cli.assert_not_called()
    manager.resolve_credential_from_git.assert_not_called()


@pytest.mark.parametrize(
    ("listing", "expected"),
    (
        (f"{_SHA}\trefs/heads/master\n", _SHA),
        (f"{_SHA}\trefs/heads/main\n{_OTHER}\trefs/heads/master\n", _SHA),
    ),
)
def test_throttled_undeclared_ref_mirrors_the_main_then_master_download(
    listing: str, expected: str
) -> None:
    """The default branch resolves like the file download: ``main``, then ``master``."""
    resolver, _manager = _resolver()
    with (
        patch.dict(os.environ, {}, clear=True),
        patch("requests.get", side_effect=_http(_THROTTLES["429"])),
        patch("apm_cli.utils.git_env.git_remote_refs", return_value=_ls_remote(listing)),
        _no_credential(resolver),
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        assert downloader._resolve_commit_sha_for_ref(_dep(), "main") == expected


@pytest.mark.parametrize(
    ("dep", "query"),
    ((_dep(), "main"), (_dep("dev"), "heads/dev")),
    ids=("undeclared", "declared"),
)
def test_throttle_with_listing_that_lacks_the_ref_never_returns_none(
    dep: DependencyReference, query: str
) -> None:
    """On the throttled path an absent ref fails closed instead of a silent ``None``."""
    resolver, _manager = _resolver()
    with (
        patch.dict(os.environ, {}, clear=True),
        patch("requests.get", side_effect=_http(_THROTTLES["429"])),
        patch(
            "apm_cli.utils.git_env.git_remote_refs",
            return_value=_ls_remote(f"{_SHA}\trefs/heads/trunk\n"),
        ),
        _no_credential(resolver),
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        with pytest.raises(CommitResolutionThrottledError, match="APM_GITHUB_AUTH_FIRST"):
            downloader._resolve_commit_sha_for_ref(dep, query)
        assert downloader._refs.throttle_unresolved_repositories() == {
            ("github.com", "acme/widgets")
        }


@pytest.mark.parametrize(
    "stderr",
    (
        "fatal: unable to access 'https://github.com/acme/widgets.git/': Could not resolve host",
        "fatal: unable to access: Operation timed out after 30000 milliseconds",
        "error: RPC failed; HTTP 429 curl 22 The requested URL returned error: 429",
    ),
    ids=("dns", "timeout", "git-429"),
)
def test_non_auth_ls_remote_failure_after_throttle_never_resolves_a_credential(
    stderr: str,
) -> None:
    resolver, manager = _resolver()
    with (
        patch.dict(os.environ, {"GITHUB_TOKEN": _SECRET}, clear=True),
        patch("requests.get", side_effect=_http(_THROTTLES["403-remaining-0"])),
        patch(
            "apm_cli.utils.git_env.git_remote_refs",
            return_value=_ls_remote(returncode=128, stderr=stderr),
        ) as ls_remote,
        _no_credential(resolver),
        patch.object(
            resolver,
            "resolve_for_dep",
            side_effect=AssertionError("a throttle alone must not resolve a credential"),
        ),
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        with pytest.raises(CommitResolutionThrottledError):
            downloader._resolve_commit_sha_for_ref(_dep(), "main")

    manager.resolve_credential_from_gh_cli.assert_not_called()
    manager.resolve_credential_from_git.assert_not_called()
    for call in ls_remote.call_args_list:
        env = call.kwargs["env"]
        assert _SECRET not in "".join(env.values())
        assert "credential.helper" in env.values()


def test_error_reason_is_sanitized() -> None:
    """The ls-remote reason never carries a token or URL userinfo."""
    resolver, _manager = _resolver()
    leaked = (
        f"fatal: unable to access 'https://x-access-token:{_SECRET}@github.com/acme/widgets.git/'"
    )
    with (
        patch.dict(os.environ, {}, clear=True),
        patch("requests.get", side_effect=_http(_THROTTLES["429"])),
        patch(
            "apm_cli.utils.git_env.git_remote_refs",
            return_value=_ls_remote(returncode=128, stderr=leaked),
        ),
        _no_credential(resolver),
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        with pytest.raises(CommitResolutionThrottledError) as error:
            downloader._resolve_commit_sha_for_ref(_dep(), "main")

    assert _SECRET not in str(error.value)
    assert "x-access-token:" not in str(error.value)


def test_authenticated_throttle_also_falls_back_to_the_listing() -> None:
    """APM_GITHUB_AUTH_FIRST=1 with an exhausted authenticated quota still locks the commit."""
    resolver, _manager = _resolver()

    def get(url: str, **kwargs: object) -> MagicMock:
        assert (kwargs.get("headers") or {}).get("Authorization"), "auth-first sends the token"
        return _response(403, {"X-RateLimit-Remaining": "0"})

    with (
        patch.dict(os.environ, {"APM_GITHUB_AUTH_FIRST": "1"}, clear=True),
        patch("requests.get", side_effect=get),
        patch(
            "apm_cli.utils.git_env.git_remote_refs",
            return_value=_ls_remote(f"{_SHA}\trefs/heads/main\n"),
        ),
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        assert downloader._resolve_commit_sha_for_ref(_dep(), "main") == _SHA


def test_authenticated_throttle_error_does_not_suggest_auth_first() -> None:
    resolver, _manager = _resolver()
    with (
        patch.dict(os.environ, {"APM_GITHUB_AUTH_FIRST": "1"}, clear=True),
        patch("requests.get", return_value=_response(429)),
        patch(
            "apm_cli.utils.git_env.git_remote_refs",
            return_value=_ls_remote(returncode=128, stderr="fatal: timed out"),
        ),
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        with pytest.raises(CommitResolutionThrottledError) as error:
            downloader._resolve_commit_sha_for_ref(_dep(), "main")

    assert "APM_GITHUB_AUTH_FIRST" not in str(error.value)
    assert "anonymous" not in str(error.value)


@pytest.mark.parametrize(
    ("query", "listing", "expected"),
    (
        ("heads/dev", f"{_SHA}\trefs/heads/dev\n{_OTHER}\trefs/tags/dev\n", _SHA),
        ("tags/v1", f"{_OTHER}\trefs/heads/v1\n{_SHA}\trefs/tags/v1\n", _SHA),
        ("v1", f"{_SHA}\trefs/tags/v1\n", _SHA),
    ),
)
def test_throttle_fallback_honours_the_query_namespace(
    query: str, listing: str, expected: str
) -> None:
    resolver, _manager = _resolver()
    with (
        patch.dict(os.environ, {}, clear=True),
        patch("requests.get", side_effect=_http(_THROTTLES["403-remaining-0"])),
        patch("apm_cli.utils.git_env.git_remote_refs", return_value=_ls_remote(listing)),
        _no_credential(resolver),
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        assert downloader._resolve_commit_sha_for_ref(_dep(), query) == expected


def test_throttled_abbreviated_commit_cannot_expand_and_raises() -> None:
    """ls-remote lists refs only; an abbreviated commit stays unresolved and fails closed."""
    resolver, _manager = _resolver()
    with (
        patch.dict(os.environ, {}, clear=True),
        patch("requests.get", side_effect=_http(_THROTTLES["429"])),
        patch(
            "apm_cli.utils.git_env.git_remote_refs",
            return_value=_ls_remote(f"{_SHA}\trefs/heads/main\n"),
        ),
        _no_credential(resolver),
        pytest.raises(CommitResolutionThrottledError, match="APM_GITHUB_AUTH_FIRST"),
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        downloader._resolve_commit_sha_for_ref(_dep(), "0123abc")


def test_non_throttle_failure_keeps_the_existing_none_outcome() -> None:
    """A REST 404 is unchanged: no ls-remote fallback, no new error."""
    resolver, _manager = _resolver()

    def get(url: str, **kwargs: object) -> MagicMock:
        return _response(404)

    with (
        patch.dict(os.environ, {}, clear=True),
        patch("requests.get", side_effect=get),
        patch("apm_cli.utils.git_env.git_remote_refs") as ls_remote,
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        with patch.object(resolver, "resolve", wraps=resolver.resolve):
            assert downloader._resolve_commit_sha_for_ref(_dep(), "main") is None

    ls_remote.assert_not_called()


@pytest.mark.parametrize(
    "body",
    (
        b"You have exceeded a secondary rate limit.",
        b"API rate limit exceeded for 203.0.113.7.",
        b"You have triggered an abuse detection mechanism.",
    ),
    ids=("secondary", "primary", "abuse"),
)
def test_body_only_throttle_never_unlocks_a_credential(body: bytes) -> None:
    """A 403 whose only throttle evidence is its body is a throttle, not an auth challenge."""
    resolver, manager = _resolver()
    sent_headers: list[dict[str, str]] = []

    def get(url: str, **kwargs: object) -> MagicMock:
        sent_headers.append(dict(kwargs.get("headers") or {}))
        return _response(403, {}, body)

    poisoned = {
        "GITHUB_APM_PAT": _SECRET,
        "GH_TOKEN": _SECRET,
        "GITHUB_TOKEN": _SECRET,
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "http.extraHeader",
        "GIT_CONFIG_VALUE_0": f"Authorization: Bearer {_SECRET}",
    }
    with (
        patch.dict(os.environ, poisoned, clear=True),
        patch("requests.get", side_effect=get),
        patch(
            "apm_cli.utils.git_env.git_remote_refs",
            return_value=_ls_remote(f"{_SHA}\trefs/heads/main\n"),
        ) as ls_remote,
        _no_credential(resolver),
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        assert downloader._resolve_commit_sha_for_ref(_dep(), "main") == _SHA

    assert sent_headers and all("Authorization" not in h for h in sent_headers)
    manager.resolve_credential_from_gh_cli.assert_not_called()
    manager.resolve_credential_from_git.assert_not_called()
    ls_remote.assert_called()
    for call in ls_remote.call_args_list:
        assert _SECRET not in "".join(call.kwargs["env"].values())


def _ctx(unresolved: frozenset, *rows: tuple[DependencyReference, str | None]) -> MagicMock:
    ctx = MagicMock()
    ctx.downloader._refs.throttle_unresolved_repositories.return_value = unresolved
    ctx.installed_packages = [MagicMock(dep_ref=dep, resolved_commit=sha) for dep, sha in rows]
    return ctx


def test_lock_write_guard_refuses_a_null_row_for_a_throttled_repository() -> None:
    """Whatever path swallowed the typed error, the lock owner refuses the null row."""
    from apm_cli.install.phases.lockfile import refuse_throttle_unresolved_rows

    throttled = frozenset({("github.com", "acme/widgets")})
    with pytest.raises(RuntimeError, match="APM_GITHUB_AUTH_FIRST"):
        refuse_throttle_unresolved_rows(_ctx(throttled, (_dep(), None)))


@pytest.mark.parametrize(
    ("unresolved", "sha"),
    (
        (frozenset({("github.com", "acme/widgets")}), _SHA),
        (frozenset({("github.com", "other/repo")}), None),
        (frozenset(), None),
    ),
    ids=("row-has-commit", "other-repository", "no-throttle"),
)
def test_lock_write_guard_admits_rows_it_does_not_own(
    unresolved: frozenset, sha: str | None
) -> None:
    from apm_cli.install.phases.lockfile import refuse_throttle_unresolved_rows

    refuse_throttle_unresolved_rows(_ctx(unresolved, (_dep(), sha)))
