"""#5552: a throttled anonymous commits API never yields a lock row without its commit.

Order (D1 ruling, #3185 policy kept): anonymous REST; on a confirmed throttle,
``git ls-remote`` (smart HTTP, not the REST quota); if that also fails, a typed
error that names the dependency and ``APM_GITHUB_AUTH_FIRST``. A throttle alone
never resolves or sends the user's credential. No real network calls.
"""

from __future__ import annotations

import os
import subprocess
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import urlparse

import pytest
import requests

from apm_cli.core.auth import AuthResolver
from apm_cli.core.token_manager import GitHubTokenManager
from apm_cli.deps.github_downloader import GitHubPackageDownloader
from apm_cli.deps.github_rate_limit import CommitResolutionThrottledError, GitHubThrottleError
from apm_cli.models.apm_package import DependencyReference
from apm_cli.utils.git_credential_origin import GitCredentialOriginError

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
    # Both in-process listing seams answer None, so every listing reaches the
    # patched ``git_remote_refs``: no test can touch the network.
    monkeypatch.setattr(
        "apm_cli.deps.anonymous_ref_listing.list_refs_anonymously", lambda *a, **k: None
    )
    monkeypatch.setattr(
        "apm_cli.deps.anonymous_ref_listing.list_refs_authenticated", lambda *a, **k: None
    )


def _dep(ref: str | None = None) -> DependencyReference:
    return DependencyReference(
        repo_url="acme/widgets",
        reference=ref,
        virtual_path="prompts/example.prompt.md",
        is_virtual=True,
    )


@contextmanager
def _patch_get(new=None, **kwargs):
    """One mock behind both HTTP seams: ``requests.get`` and the credential-scoped
    session a token-bearing request uses (no redirect carries the credential)."""
    get = MagicMock(side_effect=new, **kwargs) if new is not None else MagicMock(**kwargs)
    with patch("requests.get", get), patch("requests.Session.get", get):
        yield get


def _response(status: int, headers: dict[str, str] | None = None, body: bytes = b"") -> MagicMock:
    resp = MagicMock()
    resp.status_code = status
    resp.headers = headers or {}
    resp.content = body
    resp.text = body.decode()
    return resp


def _real_response(url: str, status: int, body: bytes) -> requests.Response:
    """A real Response, so ``raise_for_status`` raises as in production."""
    resp = requests.Response()
    resp.status_code = status
    resp.url = url
    resp._content = body
    resp.headers["Content-Type"] = "application/json"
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


def _assert_requests(
    get: MagicMock,
    *,
    authorized: bool | None,
    hosts: frozenset[str] = frozenset({"api.github.com", "raw.githubusercontent.com"}),
) -> None:
    """Egress oracle over every captured HTTP request: GitHub hosts only, and
    ``Authorization`` on none (``False``), on all (``True``), or first anonymous
    then credentialed (``None``, the 404 escalation)."""
    calls = get.call_args_list
    assert calls, "no request reached the GitHub API"
    for call in calls:
        assert urlparse(call.args[0]).hostname in hosts
    sent = [
        bool({"Authorization", "PRIVATE-TOKEN"} & set(call.kwargs.get("headers") or {}))
        for call in calls
    ]
    if authorized is None:
        assert sent[0] is False and True in sent, sent
    else:
        assert all(flag is authorized for flag in sent), sent


def _assert_no_api_requests(get: MagicMock) -> None:
    """Egress oracle: no HTTP request reached any commits or contents API."""
    assert get.call_args_list == [], [call.args[:1] for call in get.call_args_list]


def _ls_remote(stdout: str = "", returncode: int = 0, stderr: str = "") -> MagicMock:
    return MagicMock(returncode=returncode, stdout=stdout, stderr=stderr)


@contextmanager
def _no_credential(resolver: AuthResolver):
    """Fail if a credential is resolved, even when a caller swallows the error."""
    with (
        patch.object(resolver, "resolve", side_effect=AssertionError("resolve")) as resolve,
        patch.object(
            resolver, "resolve_for_dep", side_effect=AssertionError("resolve_for_dep")
        ) as resolve_for_dep,
    ):
        yield
    assert not resolve.called, "a throttle alone must not resolve a credential"
    assert not resolve_for_dep.called, "a throttle alone must not resolve a credential"


@pytest.mark.parametrize("throttle", _THROTTLES.values(), ids=_THROTTLES.keys())
def test_throttled_unpinned_file_resolves_commit_through_ls_remote(
    tmp_path: Path, throttle: tuple[int, dict[str, str]]
) -> None:
    resolver, manager = _resolver()
    envs: list[dict[str, str]] = []

    def ls_remote(
        url: str, *_patterns: str, env: dict[str, str], options: tuple[str, ...]
    ) -> MagicMock:
        envs.append(dict(env))
        assert urlparse(url).hostname == "github.com"
        assert urlparse(url).username is None and urlparse(url).password is None
        return _ls_remote(
            f"ref: refs/heads/main\tHEAD\n{_SHA}\tHEAD\n{_SHA}\trefs/heads/main\n{_OTHER}\trefs/tags/v1\n"
        )

    with (
        patch.dict(os.environ, {"GITHUB_TOKEN": _SECRET}, clear=True),
        _patch_get(side_effect=_http(throttle)) as get,
        patch("apm_cli.utils.git_env.git_remote_refs", side_effect=ls_remote),
        _no_credential(resolver),
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        package = downloader.download_virtual_file_package(_dep(), tmp_path / "pkg")

    assert package.resolved_reference.resolved_commit == _SHA
    deployed = list((tmp_path / "pkg").rglob("example.prompt.md"))
    assert len(deployed) == 1 and deployed[0].read_bytes() == _PAYLOAD
    _assert_requests(get, authorized=False)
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
        _patch_get(side_effect=_http(throttle)),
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


@pytest.mark.parametrize("branch", ("master", "trunk"))
def test_throttled_undeclared_ref_resolves_the_head_symref(branch: str) -> None:
    """The default branch is the origin's HEAD symref, never a guessed ``main`` (#5560)."""
    resolver, _manager = _resolver()
    listing = (
        f"ref: refs/heads/{branch}\tHEAD\n{_SHA}\tHEAD\n"
        f"{_OTHER}\trefs/heads/main\n{_SHA}\trefs/heads/{branch}\n"
    )
    with (
        patch.dict(os.environ, {}, clear=True),
        _patch_get(side_effect=_http(_THROTTLES["429"])) as get,
        patch("apm_cli.utils.git_env.git_remote_refs", return_value=_ls_remote(listing)),
        _no_credential(resolver),
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        assert downloader._resolve_commit_sha_for_ref(_dep(), "HEAD") == _SHA

    _assert_requests(get, authorized=False)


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
        _patch_get(side_effect=_http(_THROTTLES["429"])),
        patch(
            "apm_cli.utils.git_env.git_remote_refs",
            return_value=_ls_remote(f"{_SHA}\trefs/heads/trunk\n"),
        ),
        _no_credential(resolver),
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        with pytest.raises(CommitResolutionThrottledError, match="APM_GITHUB_AUTH_FIRST"):
            downloader._resolve_commit_sha_for_ref(dep, query)
        assert set(downloader.unresolved_commit_repositories()) == {("github.com", "acme/widgets")}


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
        _patch_get(side_effect=_http(_THROTTLES["403-remaining-0"])),
        patch(
            "apm_cli.utils.git_env.git_remote_refs",
            return_value=_ls_remote(returncode=128, stderr=stderr),
        ) as ls_remote,
        _no_credential(resolver),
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
        _patch_get(side_effect=_http(_THROTTLES["429"])),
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

    envs: list[dict[str, str]] = []

    def ls_remote(
        url: str, *_patterns: str, env: dict[str, str], options: tuple[str, ...]
    ) -> MagicMock:
        envs.append(dict(env))
        return _ls_remote(f"{_SHA}\trefs/heads/main\n")

    with (
        patch.dict(os.environ, {"APM_GITHUB_AUTH_FIRST": "1"}, clear=True),
        _patch_get(side_effect=get) as captured,
        patch("apm_cli.utils.git_env.git_remote_refs", side_effect=ls_remote),
        patch.object(resolver, "resolve", wraps=resolver.resolve) as resolve,
        patch.object(resolver, "resolve_for_dep", wraps=resolver.resolve_for_dep) as for_dep,
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        ctx = resolver.resolve("github.com", "acme")
        expected_env = resolver.git_env_for_context(ctx, base_env=downloader.git_env)
        resolve.reset_mock()
        assert downloader._resolve_commit_sha_for_ref(_dep(), "main") == _SHA

    # The listing reuses the throttled call's AuthContext: one resolve for the
    # REST call, none for the listing, env built like the token listing branch.
    assert resolve.call_count == 1
    assert not for_dep.called
    assert envs and all(env.items() >= expected_env.items() for env in envs)
    _assert_requests(captured, authorized=True)


def test_authenticated_throttle_error_does_not_suggest_auth_first() -> None:
    resolver, _manager = _resolver()
    with (
        patch.dict(os.environ, {"APM_GITHUB_AUTH_FIRST": "1"}, clear=True),
        _patch_get(return_value=_response(429)),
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
        _patch_get(side_effect=_http(_THROTTLES["403-remaining-0"])) as get,
        patch("apm_cli.utils.git_env.git_remote_refs", return_value=_ls_remote(listing)),
        _no_credential(resolver),
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        assert downloader._resolve_commit_sha_for_ref(_dep(), query) == expected

    _assert_requests(get, authorized=False)


def test_throttled_abbreviated_commit_cannot_expand_and_raises() -> None:
    """ls-remote lists refs only; an abbreviated commit stays unresolved and fails closed."""
    resolver, _manager = _resolver()
    with (
        patch.dict(os.environ, {}, clear=True),
        _patch_get(side_effect=_http(_THROTTLES["429"])),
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
    """A REST 404 for a declared ref is unchanged: no ls-remote fallback, no new error.

    R63 (Copilot review, #5591): an undeclared ref's 404 now lists the default
    branch; see test_undeclared_default_branch_404_resolves_master_through_the_listing.
    """
    resolver, _manager = _resolver()

    def get(url: str, **kwargs: object) -> MagicMock:
        return _response(404)

    with (
        patch.dict(os.environ, {}, clear=True),
        _patch_get(side_effect=get) as captured,
        patch("apm_cli.utils.git_env.git_remote_refs") as ls_remote,
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        assert downloader._resolve_commit_sha_for_ref(_dep("v1"), "heads/v1") is None

    ls_remote.assert_not_called()
    _assert_requests(captured, authorized=None)


@pytest.mark.parametrize(
    "body",
    (
        b"You have exceeded a secondary rate limit.",
        b'{"message":"You have EXCEEDED a Secondary Rate Limit. Please wait."}',
        b"API rate limit exceeded for 203.0.113.7.",
        b"You have triggered an abuse detection mechanism.",
    ),
    ids=("secondary", "json-mixed-case", "primary", "abuse"),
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
        _patch_get(side_effect=get) as captured,
        patch(
            "apm_cli.utils.git_env.git_remote_refs",
            return_value=_ls_remote(f"{_SHA}\trefs/heads/main\n"),
        ) as ls_remote,
        _no_credential(resolver),
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        assert downloader._resolve_commit_sha_for_ref(_dep(), "main") == _SHA

    assert sent_headers and all("Authorization" not in h for h in sent_headers)
    _assert_requests(captured, authorized=False)
    manager.resolve_credential_from_gh_cli.assert_not_called()
    manager.resolve_credential_from_git.assert_not_called()
    ls_remote.assert_called()
    for call in ls_remote.call_args_list:
        assert _SECRET not in "".join(call.kwargs["env"].values())


@pytest.mark.parametrize("throttle", _THROTTLES.values(), ids=_THROTTLES.keys())
def test_insteadof_ssh_rewrite_keeps_the_fallback_credential_free(
    throttle: tuple[int, dict[str, str]],
) -> None:
    """An HTTPS->SSH ``insteadOf`` rewrite must not resolve a credential for the listing."""
    resolver, manager = _resolver()
    rewrite = {
        "GITHUB_APM_PAT": _SECRET,
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "url.git@github.com:.insteadOf",
        "GIT_CONFIG_VALUE_0": "https://github.com/",
    }
    envs: list[dict[str, str]] = []

    def ls_remote(
        url: str, *_patterns: str, env: dict[str, str], options: tuple[str, ...]
    ) -> MagicMock:
        envs.append(dict(env))
        return _ls_remote(f"{_SHA}\trefs/heads/main\n")

    with (
        patch.dict(os.environ, rewrite, clear=True),
        _patch_get(side_effect=_http(throttle)) as get,
        patch("apm_cli.utils.git_env.git_remote_refs", side_effect=ls_remote),
        _no_credential(resolver),
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        with (
            patch.object(
                downloader, "_resolve_dep_token", side_effect=AssertionError("token")
            ) as token,
            patch.object(
                downloader, "_resolve_dep_auth_ctx", side_effect=AssertionError("auth ctx")
            ) as auth_ctx,
        ):
            sha = downloader._resolve_commit_sha_for_ref(_dep(), "main")

    assert sha == _SHA
    assert not token.called and not auth_ctx.called
    manager.resolve_credential_from_gh_cli.assert_not_called()
    manager.resolve_credential_from_git.assert_not_called()
    assert envs and all(_SECRET not in "".join(env.values()) for env in envs)
    _assert_requests(get, authorized=False)


@pytest.mark.parametrize("host", ("acme.ghe.com",))
def test_ghe_throttle_with_a_failing_listing_fails_closed(host: str) -> None:
    """A GHE commits-API throttle never yields a silent ``None`` (listing fallback: #5567)."""
    resolver, _manager = _resolver()
    dep = DependencyReference(
        repo_url="acme/widgets",
        host=host,
        virtual_path="prompts/example.prompt.md",
        is_virtual=True,
    )
    with (
        patch.dict(os.environ, {}, clear=True),
        _patch_get(return_value=_response(429)),
        patch(
            "apm_cli.utils.git_env.git_remote_refs",
            return_value=_ls_remote(returncode=128, stderr="fatal: unable to access"),
        ) as ls_remote,
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        with pytest.raises(CommitResolutionThrottledError, match=r"acme/widgets"):
            downloader._resolve_commit_sha_for_ref(dep, "main")
        assert set(downloader.unresolved_commit_repositories()) == {(host, "acme/widgets")}

    ls_remote.assert_called()


@pytest.mark.parametrize(
    "response",
    (_response(500), _response(503), _response(200, body=b'{"sha": "..."}')),
    ids=("500", "503", "garbage-200"),
)
def test_indeterminate_commits_failure_is_recorded_for_the_lock_guard(response) -> None:
    """A 5xx or unreadable answer keeps ``None`` here, but the lock owner refuses the row."""
    resolver, _manager = _resolver()
    with (
        patch.dict(os.environ, {}, clear=True),
        _patch_get(return_value=response) as get,
        patch(
            "apm_cli.utils.git_env.git_remote_refs",
            return_value=_ls_remote(returncode=128, stderr="fatal: unable to access"),
        ) as ls_remote,
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        assert downloader._resolve_commit_sha_for_ref(_dep(), "main") is None
        assert set(downloader.unresolved_commit_repositories()) == {("github.com", "acme/widgets")}
    assert ls_remote.call_count == 1

    _assert_requests(get, authorized=False)


def test_not_found_is_not_recorded_for_a_declared_ref() -> None:
    """A 404 for a declared ref is an answer (the existing ``None`` contract)."""
    resolver, _manager = _resolver()
    with (
        patch.dict(os.environ, {}, clear=True),
        _patch_get(return_value=_response(404)) as get,
        patch("apm_cli.utils.git_env.git_remote_refs") as ls_remote,
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        assert downloader._resolve_commit_sha_for_ref(_dep("v1"), "heads/v1") is None
        assert not downloader.unresolved_commit_repositories()

    ls_remote.assert_not_called()
    _assert_requests(get, authorized=None)


@pytest.mark.parametrize(("listing", "resolved"), (("trunk", _SHA), ("none", None)))
def test_undeclared_default_branch_404_resolves_head_through_the_listing(listing, resolved) -> None:
    """The default branch is the listed HEAD symref (``trunk``), never a guessed name (#5560)."""
    resolver, _manager = _resolver()
    listed = (
        _ls_remote(f"ref: refs/heads/trunk\tHEAD\n{_SHA}\tHEAD\n{_SHA}\trefs/heads/trunk\n")
        if listing == "trunk"
        else _ls_remote(f"{_OTHER}\trefs/heads/main\n{_SHA}\trefs/heads/master\n")
    )
    with (
        patch.dict(os.environ, {}, clear=True),
        _patch_get(return_value=_response(404)) as get,
        patch("apm_cli.utils.git_env.git_remote_refs", return_value=listed) as ls_remote,
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        assert downloader._resolve_commit_sha_for_ref(_dep(), "HEAD") == resolved
        unresolved = dict(downloader.unresolved_commit_repositories())

    assert ls_remote.call_count == 1
    assert bool(unresolved) is (resolved is None)
    _assert_requests(get, authorized=None)


def test_lock_write_guard_reads_a_real_downloader() -> None:
    """Pins the accessor the guard depends on: a rename cannot silently disable it."""
    from apm_cli.install.phases.lockfile_commit_guard import refuse_throttle_unresolved_rows

    resolver, _manager = _resolver()
    with (
        patch.dict(os.environ, {}, clear=True),
        _patch_get(return_value=_response(500)),
        patch(
            "apm_cli.utils.git_env.git_remote_refs",
            return_value=_ls_remote(returncode=128, stderr="fatal: unable to access"),
        ),
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        downloader._resolve_commit_sha_for_ref(_dep(), "main")
    ctx = MagicMock()
    ctx.downloader = downloader
    ctx.installed_packages = [MagicMock(dep_ref=_dep(), resolved_commit=None)]
    with pytest.raises(RuntimeError, match=r"acme/widgets.*HTTP 500; retry later") as error:
        refuse_throttle_unresolved_rows(ctx)
    assert "APM_GITHUB_AUTH_FIRST" not in str(error.value)


def test_contents_api_body_only_throttle_never_sends_the_token(tmp_path: Path) -> None:
    """The raw CDN misses; a body-only 403 on the contents API must not unlock the token."""
    resolver, manager = _resolver()
    sent: list[dict[str, str]] = []

    def get(url: str, **kwargs: object) -> requests.Response:
        sent.append(dict(kwargs.get("headers") or {}))
        if urlparse(url).hostname == "raw.githubusercontent.com":
            return _real_response(url, 404, b"Not Found")
        return _real_response(url, 403, b'{"message":"You have exceeded a secondary rate limit."}')

    with (
        patch.dict(os.environ, {"GITHUB_APM_PAT": _SECRET}, clear=True),
        _patch_get(side_effect=get),
        _no_credential(resolver),
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        with pytest.raises(GitHubThrottleError):
            downloader.download_raw_file(_dep(_SHA), "prompts/example.prompt.md", _SHA)

    assert sent and all("Authorization" not in headers for headers in sent)
    manager.resolve_credential_from_gh_cli.assert_not_called()
    manager.resolve_credential_from_git.assert_not_called()


@pytest.mark.parametrize(
    "body",
    (
        b"Resource not accessible by integration",
        b"Resource protected by organization SAML enforcement. You must grant your "
        b"Personal Access token access to this organization.",
    ),
    ids=("integration", "saml"),
)
def test_a_non_throttle_403_still_escalates_to_the_credential(body: bytes) -> None:
    """An anonymous 403 that is not a throttle is an auth challenge: the credential is tried."""
    resolver, _manager = _resolver()
    sent: list[bool] = []

    def get(url: str, **kwargs: object) -> MagicMock:
        authorized = "Authorization" in (kwargs.get("headers") or {})
        sent.append(authorized)
        return _response(200, body=_SHA.encode()) if authorized else _response(403, {}, body)

    with (
        patch.dict(os.environ, {"GITHUB_APM_PAT": _SECRET}, clear=True),
        _patch_get(side_effect=get) as captured,
        patch("apm_cli.utils.git_env.git_remote_refs") as ls_remote,
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        assert downloader._resolve_commit_sha_for_ref(_dep(), "main") == _SHA

    assert sent[0] is False and True in sent, sent
    _assert_requests(captured, authorized=None)
    ls_remote.assert_not_called()


@pytest.mark.parametrize(
    "failure",
    (
        requests.exceptions.ConnectionError("Connection reset by peer"),
        requests.exceptions.Timeout("read timed out"),
    ),
    ids=("reset", "timeout"),
)
def test_unreachable_github_api_is_refused_at_lock_write(failure: Exception) -> None:
    """R37: raw reachable, api.github.com reset -> no null row; the remedy names proxy access."""
    from apm_cli.install.phases.lockfile_commit_guard import refuse_throttle_unresolved_rows

    resolver, _manager = _resolver()
    with (
        patch.dict(os.environ, {}, clear=True),
        _patch_get(side_effect=failure),
        patch(
            "apm_cli.utils.git_env.git_remote_refs",
            return_value=_ls_remote(returncode=128, stderr="fatal: unable to access"),
        ),
        _no_credential(resolver),
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        assert downloader._resolve_commit_sha_for_ref(_dep(), "main") is None
    ctx = MagicMock()
    ctx.downloader = downloader
    ctx.installed_packages = [MagicMock(dep_ref=_dep(), resolved_commit=None)]
    with pytest.raises(RuntimeError, match=r"check proxy access to github\.com") as error:
        refuse_throttle_unresolved_rows(ctx)
    assert "acme/widgets/prompts/example.prompt.md" in str(error.value)
    assert "APM_GITHUB_AUTH_FIRST" not in str(error.value)


def _gitlab_dep() -> DependencyReference:
    return DependencyReference(
        repo_url="acme/loose-prompts",
        host="gitlab.com",
        virtual_path="prompts/loose.prompt.md",
        is_virtual=True,
    )


def _listing(sha: str = _SHA) -> MagicMock:
    return _ls_remote(f"{sha}\trefs/heads/main\n")


@pytest.mark.parametrize(
    ("listing", "resolved"),
    (("ok", _SHA), ("fails", None)),
)
def test_unreachable_gitlab_api_resolves_through_the_listing(listing: str, resolved) -> None:
    # R63 (regent 14:42): every-host lockfile; supersedes the #5525 GitLab split.
    resolver, _manager = _resolver()
    listed = _listing() if listing == "ok" else _ls_remote(returncode=128, stderr="fatal: refused")
    with (
        patch.dict(os.environ, {}, clear=True),
        _patch_get(side_effect=requests.exceptions.ConnectionError("reset")) as get,
        patch("apm_cli.utils.git_env.git_remote_refs", return_value=listed) as ls_remote,
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        assert downloader._resolve_commit_sha_for_ref(_gitlab_dep(), "main") == resolved
        unresolved = dict(downloader.unresolved_commit_repositories())

    assert ls_remote.call_count == 1
    if resolved is None:
        assert unresolved == {
            ("gitlab.com", "acme/loose-prompts"): unresolved[("gitlab.com", "acme/loose-prompts")]
        }
        assert "could not reach the gitlab.com API" in next(iter(unresolved.values()))
    else:
        assert not unresolved
    _assert_requests(get, authorized=True, hosts=frozenset({"gitlab.com"}))


@pytest.mark.parametrize(
    ("response", "listed", "resolved"),
    (
        (
            _response(200, body=b'{"id": "' + _SHA.encode() + b'", "short_id": "0123456"}'),
            None,
            _SHA,
        ),
        (_response(500), _SHA, _SHA),
        (_response(429), _SHA, _SHA),
        (_response(403, {"X-RateLimit-Remaining": "0"}), _SHA, _SHA),
    ),
    ids=("json-commit", "500", "429", "403-remaining-0"),
)
def test_gitlab_unpinned_file_locks_its_commit(response, listed, resolved) -> None:
    # R63 (regent 14:42): GitLab parses its JSON id and recovers through one
    # listing; supersedes R49(a) and R57 (GitLab warn-and-lock).
    resolver, _manager = _resolver()
    with (
        patch.dict(os.environ, {}, clear=True),
        _patch_get(return_value=response) as get,
        patch(
            "apm_cli.utils.git_env.git_remote_refs",
            return_value=_listing(listed) if listed else _ls_remote(returncode=128),
        ) as ls_remote,
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        assert downloader._resolve_commit_sha_for_ref(_gitlab_dep(), "main") == resolved
        assert not downloader.unresolved_commit_repositories()

    assert ls_remote.call_count == (0 if listed is None else 1)
    _assert_requests(get, authorized=True, hosts=frozenset({"gitlab.com"}))


@pytest.mark.parametrize(
    ("dep", "status", "headers"),
    (
        (_gitlab_dep(), 429, {}),
        (_gitlab_dep(), 403, {"X-RateLimit-Remaining": "0"}),
    ),
    ids=("gitlab-429", "gitlab-403-remaining-0"),
)
@pytest.mark.parametrize("token", (None, _SECRET), ids=("anonymous", "token"))
def test_non_github_throttle_listing_resolves_no_credential(dep, status, headers, token) -> None:
    """B1: a throttle never reaches the baseline listing; the attempt's state is reused."""
    from apm_cli.core.auth import AuthContext

    manager = MagicMock(spec=GitHubTokenManager)
    manager.setup_environment.return_value = {}
    manager.get_token_for_purpose.return_value = token
    manager.resolve_credential_from_gh_cli.return_value = None
    manager.resolve_credential_from_git.return_value = None
    resolver = AuthResolver(token_manager=manager)
    envs: list[dict[str, str]] = []

    def ls_remote(
        url: str, *_patterns: str, env: dict[str, str], options: tuple[str, ...]
    ) -> MagicMock:
        envs.append(dict(env))
        assert urlparse(url).hostname == dep.host
        return _listing()

    real_resolve = resolver.resolve
    with (
        patch.dict(os.environ, {}, clear=True),
        _patch_get(return_value=_response(status, headers)) as get,
        patch("apm_cli.utils.git_env.git_remote_refs", side_effect=ls_remote),
        patch.object(resolver, "resolve", wraps=real_resolve) as resolve,
        patch.object(resolver, "resolve_for_dep", side_effect=AssertionError("for_dep")),
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        with (
            patch.object(downloader, "_resolve_dep_token", side_effect=AssertionError("token")),
            patch.object(downloader, "_resolve_dep_auth_ctx", side_effect=AssertionError("ctx")),
        ):
            assert downloader._resolve_commit_sha_for_ref(dep, "main") == _SHA

    # Only the pre-throttle REST attempt resolves; the listing resolves nothing.
    assert resolve.call_count == 1, "only the REST attempt resolves"
    rest_gh = manager.resolve_credential_from_gh_cli.call_count
    rest_fill = manager.resolve_credential_from_git.call_count
    ctx = real_resolve(dep.host, "acme")
    assert isinstance(ctx, AuthContext)
    assert rest_gh <= 1 and rest_fill <= 1
    assert len(envs) == 1
    env = envs[0]
    if token is None:
        assert "credential.helper" in env.values()
        assert not any("Authorization" in value for value in env.values())
    else:
        expected = resolver.git_env_for_context(ctx, base_env=downloader.git_env)
        assert env.items() >= expected.items()
    _assert_requests(get, authorized=token is not None, hosts=frozenset({dep.host}))


def test_baseline_listing_env_is_noninteractive_and_carries_no_token() -> None:
    """B2: a no-API host lists with the owner's non-interactive env and no token."""
    resolver, _manager = _resolver()
    dep = DependencyReference(
        repo_url="team/rules",
        host="git.example.com",
        virtual_path="rules/a.instructions.md",
        is_virtual=True,
    )
    envs: list[dict[str, str]] = []

    def ls_remote(
        url: str, *_patterns: str, env: dict[str, str], options: tuple[str, ...]
    ) -> MagicMock:
        envs.append(dict(env))
        assert urlparse(url).username is None and urlparse(url).password is None
        return _listing()

    with (
        patch.dict(os.environ, {"GITHUB_TOKEN": _SECRET}, clear=True),
        _patch_get() as get,
        patch("apm_cli.utils.git_env.git_remote_refs", side_effect=ls_remote),
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        assert downloader._resolve_commit_sha_for_ref(dep, "main") == _SHA

    _assert_no_api_requests(get)
    assert len(envs) == 1 and envs[0].get("GIT_TERMINAL_PROMPT") == "0"
    assert _SECRET not in "".join(envs[0].values())
    assert not any("Authorization" in value for value in envs[0].values())


@pytest.mark.parametrize(
    "dep",
    (
        DependencyReference(
            repo_url="team/rules",
            host="bitbucket.org",
            virtual_path="rules/a.instructions.md",
            is_virtual=True,
        ),
        DependencyReference.parse("dev.azure.com/org/project/_git/rules/rules/a.instructions.md"),
    ),
    ids=("generic", "ado"),
)
@pytest.mark.parametrize("listing", ("ok", "fails"))
def test_no_api_host_resolves_through_one_listing(dep, listing: str) -> None:
    resolver, _manager = _resolver()
    listed = _listing() if listing == "ok" else _ls_remote(returncode=128, stderr="fatal: refused")
    with (
        patch.dict(os.environ, {}, clear=True),
        _patch_get() as get,
        patch("apm_cli.utils.git_env.git_remote_refs", return_value=listed) as ls_remote,
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        sha = downloader._resolve_commit_sha_for_ref(dep, "main")
        unresolved = dict(downloader.unresolved_commit_repositories())

    _assert_no_api_requests(get)
    assert ls_remote.call_count == 1
    if listing == "ok":
        assert sha == _SHA and not unresolved
        # A rerun in the same downloader answers from the memo: no new listing.
        with patch("apm_cli.utils.git_env.git_remote_refs") as rerun:
            assert downloader._resolve_commit_sha_for_ref(dep, "main") == _SHA
        assert rerun.call_count == 0
    else:
        assert sha is None and len(unresolved) == 1
        assert "git ls-remote" in next(iter(unresolved.values()))


def test_listing_is_memoized_per_repository_and_credential_state() -> None:
    """N dependencies of one repository list once; another repository lists again."""
    resolver, _manager = _resolver()

    def dep(repo: str, path: str) -> DependencyReference:
        return DependencyReference(
            repo_url=repo, host="git.example.com", virtual_path=path, is_virtual=True
        )

    with (
        patch.dict(os.environ, {}, clear=True),
        _patch_get() as get,
        patch("apm_cli.utils.git_env.git_remote_refs", return_value=_listing()) as ls_remote,
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        for path in ("a/x.prompt.md", "b/y.prompt.md", "c/z.prompt.md"):
            assert downloader._resolve_commit_sha_for_ref(dep("team/one", path), "main") == _SHA
        assert ls_remote.call_count == 1
        assert downloader._resolve_commit_sha_for_ref(dep("team/two", "a.prompt.md"), "main")
        assert ls_remote.call_count == 2
        fresh = GitHubPackageDownloader(auth_resolver=resolver)
        assert fresh._resolve_commit_sha_for_ref(dep("team/one", "a/x.prompt.md"), "main")
        assert ls_remote.call_count == 3
    _assert_no_api_requests(get)


def test_artifactory_route_keeps_the_named_exclusion() -> None:
    """Artifactory has no Git origin to list: no request, no listing, no record."""
    resolver, _manager = _resolver()
    dep = DependencyReference(
        repo_url="owner/repo",
        host="artifactory.example.com",
        artifactory_prefix="api/vcs/git",
        virtual_path="prompts/p.prompt.md",
        is_virtual=True,
    )
    with (
        patch.dict(os.environ, {}, clear=True),
        _patch_get() as get,
        patch("apm_cli.utils.git_env.git_remote_refs") as ls_remote,
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        assert downloader._resolve_commit_sha_for_ref(dep, "main") is None
        assert not downloader.unresolved_commit_repositories()
    _assert_no_api_requests(get)
    ls_remote.assert_not_called()


def test_transparent_artifactory_route_keeps_the_named_exclusion() -> None:
    """A shorthand dependency the configured proxy serves has no Git origin to list either."""
    resolver, _manager = _resolver()
    proxy = {"PROXY_REGISTRY_URL": "https://art.example.com/artifactory/github"}
    with (
        patch.dict(os.environ, proxy, clear=True),
        _patch_get(return_value=_response(429)) as get,
        patch("apm_cli.utils.git_env.git_remote_refs") as ls_remote,
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        assert downloader._should_use_artifactory_proxy(_dep())
        assert downloader._resolve_commit_sha_for_ref(_dep(), "main") is None
        assert not downloader.unresolved_commit_repositories()
    _assert_no_api_requests(get)
    ls_remote.assert_not_called()


@pytest.mark.parametrize(
    "failure",
    (
        requests.exceptions.ChunkedEncodingError("Connection broken: IncompleteRead"),
        requests.exceptions.ContentDecodingError("Received response with content-encoding: gzip"),
    ),
    ids=("chunked", "decoding"),
)
def test_broken_commits_body_is_refused_at_lock_write(failure: Exception) -> None:
    """A truncated or undecodable commits answer is indeterminate, not "no commit"."""
    from apm_cli.install.phases.lockfile_commit_guard import refuse_throttle_unresolved_rows

    resolver, _manager = _resolver()
    with (
        patch.dict(os.environ, {}, clear=True),
        _patch_get(side_effect=failure) as get,
        patch(
            "apm_cli.utils.git_env.git_remote_refs",
            return_value=_ls_remote(returncode=128, stderr="fatal: unable to access"),
        ),
        _no_credential(resolver),
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        assert downloader._resolve_commit_sha_for_ref(_dep(), "main") is None
    ctx = MagicMock()
    ctx.downloader = downloader
    ctx.installed_packages = [MagicMock(dep_ref=_dep(), resolved_commit=None)]
    with pytest.raises(RuntimeError, match=r"acme/widgets.*unreadable answer; retry later"):
        refuse_throttle_unresolved_rows(ctx)
    _assert_requests(get, authorized=False)


@pytest.mark.parametrize(
    "dep",
    (
        _dep(_SHA),
        DependencyReference(
            repo_url="team/rules",
            host="git.example.com",
            reference=_SHA,
            virtual_path="rules/a.instructions.md",
            is_virtual=True,
        ),
    ),
    ids=("github", "generic"),
)
def test_pinned_commit_costs_no_request_and_no_listing(dep) -> None:
    """Perf: a pinned or locked full SHA resolves with 0 HTTP requests and 0 ls-remote."""
    resolver, _manager = _resolver()
    with (
        patch.dict(os.environ, {}, clear=True),
        _patch_get() as get,
        patch("apm_cli.utils.git_env.git_remote_refs") as ls_remote,
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        assert downloader._resolve_commit_sha_for_ref(dep, _SHA) == _SHA
    _assert_no_api_requests(get)
    assert ls_remote.call_count == 0


@pytest.mark.parametrize("host", ("gitlab.com", "github.com"))
def test_ssh_remote_resolves_through_a_tokenless_listing(host: str) -> None:
    """R63 cell E: an SSH dependency skips the HTTPS API and lists over SSH, no token."""
    resolver, _manager = _resolver()
    dep = DependencyReference(
        repo_url="team/rules",
        host=host,
        explicit_scheme="ssh",
        virtual_path="rules/a.instructions.md",
        is_virtual=True,
    )
    calls: list[tuple[str, dict[str, str]]] = []

    def ls_remote(
        url: str, *_patterns: str, env: dict[str, str], options: tuple[str, ...]
    ) -> MagicMock:
        calls.append((url, dict(env)))
        return _listing()

    with (
        patch.dict(os.environ, {"GITHUB_APM_PAT": _SECRET, "GITLAB_TOKEN": _SECRET}, clear=True),
        _patch_get() as get,
        patch("apm_cli.utils.git_env.git_remote_refs", side_effect=ls_remote),
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        assert downloader._resolve_commit_sha_for_ref(dep, "main") == _SHA

    _assert_no_api_requests(get)
    assert len(calls) == 1
    url, env = calls[0]
    assert url.startswith("git@") or urlparse(url).scheme == "ssh", url
    assert _SECRET not in url and _SECRET not in "".join(env.values())


def test_listing_memo_is_shared_by_every_downloader_of_one_run() -> None:
    """G-B: at most one ls-remote per repository per run, across downloader instances."""
    from apm_cli.core.invocation_memo import invocation_scope

    resolver, _manager = _resolver()
    dep = DependencyReference(
        repo_url="team/one", host="git.example.com", virtual_path="a.prompt.md", is_virtual=True
    )
    with (
        patch.dict(os.environ, {}, clear=True),
        _patch_get() as get,
        patch("apm_cli.utils.git_env.git_remote_refs", return_value=_listing()) as ls_remote,
    ):
        with invocation_scope():
            for _ in range(3):
                downloader = GitHubPackageDownloader(auth_resolver=resolver)
                assert downloader._resolve_commit_sha_for_ref(dep, "main") == _SHA
        assert ls_remote.call_count == 1
        with invocation_scope():
            assert GitHubPackageDownloader(auth_resolver=resolver)._resolve_commit_sha_for_ref(
                dep, "main"
            )
        assert ls_remote.call_count == 2
    _assert_no_api_requests(get)


@pytest.mark.parametrize(
    "answer",
    (_response(429), _response(500), requests.exceptions.ConnectionError("reset")),
    ids=("429", "500", "unreachable"),
)
def test_two_files_of_one_gitlab_repo_share_one_listing(answer) -> None:
    """G-B, the lifecycle GitLab B sequence: two files, a degraded API, one ls-remote."""
    from apm_cli.core.invocation_memo import invocation_scope

    resolver, _manager = _resolver()
    deps = [
        DependencyReference(
            repo_url="acme/loose-prompts", host="gitlab.com", virtual_path=path, is_virtual=True
        )
        for path in ("prompts/a.prompt.md", "prompts/b.prompt.md")
    ]
    get_kwargs = (
        {"side_effect": answer} if isinstance(answer, Exception) else {"return_value": answer}
    )
    with (
        patch.dict(os.environ, {}, clear=True),
        _patch_get(**get_kwargs) as get,
        patch("apm_cli.utils.git_env.git_remote_refs", return_value=_listing()) as ls_remote,
        invocation_scope(),
    ):
        for dep in deps:
            downloader = GitHubPackageDownloader(auth_resolver=resolver)
            assert downloader._resolve_commit_sha_for_ref(dep, "main") == _SHA

    assert get.call_count == 2
    assert ls_remote.call_count == 1
    _assert_requests(get, authorized=True, hosts=frozenset({"gitlab.com"}))


@pytest.mark.parametrize("throttle", _THROTTLES.values(), ids=_THROTTLES.keys())
def test_throttle_on_the_retry_after_an_anonymous_404_never_escalates(throttle) -> None:
    """T1: anonymous 404, then the authenticated retry is throttled.

    The throttle must not reach the secondary chain (gh auth token, git
    credential fill); the listing reuses the credential the throttled call
    carried (#3185, D1(a)).
    """
    resolver, manager = _resolver()
    answers = iter([_response(404), _response(*throttle)])
    with (
        patch.dict(os.environ, {}, clear=True),
        _patch_get(side_effect=lambda *_a, **_k: next(answers)) as get,
        patch("apm_cli.utils.git_env.git_remote_refs", return_value=_listing()) as ls_remote,
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        assert downloader._resolve_commit_sha_for_ref(_dep(), "main") == _SHA

    assert get.call_count == 2
    assert manager.resolve_credential_from_gh_cli.call_count == 0
    assert manager.resolve_credential_from_git.call_count == 0
    assert ls_remote.call_count == 1
    _assert_requests(get, authorized=None)


@pytest.mark.parametrize("status", (401, 403, 410, 422))
@pytest.mark.parametrize(
    ("listing", "resolved"), (("ok", _SHA), ("fails", None)), ids=("listed", "unlisted")
)
def test_gitlab_api_refusal_resolves_through_the_listing(status, listing, resolved) -> None:
    """T2: a 401 or non-throttle 403 is no commit answer; the listing names it or records it."""
    resolver, _manager = _resolver()
    listed = _listing() if listing == "ok" else _ls_remote(returncode=128, stderr="fatal: denied")
    with (
        patch.dict(os.environ, {}, clear=True),
        _patch_get(return_value=_response(status)) as get,
        patch("apm_cli.utils.git_env.git_remote_refs", return_value=listed) as ls_remote,
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        assert downloader._resolve_commit_sha_for_ref(_gitlab_dep(), "main") == resolved
        unresolved = dict(downloader.unresolved_commit_repositories())

    assert ls_remote.call_count == 1
    if resolved is None:
        assert list(unresolved) == [("gitlab.com", "acme/loose-prompts")]
        assert f"HTTP {status}" in next(iter(unresolved.values()))
    else:
        assert not unresolved
    _assert_requests(get, authorized=True, hosts=frozenset({"gitlab.com"}))


_GITHUB_FAMILY = {
    "github-anonymous-first": ("github.com", {}),
    "github-auth-first": ("github.com", {"APM_GITHUB_AUTH_FIRST": "1"}),
    "ghe-cloud": ("acme.ghe.com", {}),
    "ghes": ("ghes.example.com", {"GITHUB_HOST": "ghes.example.com"}),
}


@pytest.mark.parametrize("status", (401, 403, 410, 422))
@pytest.mark.parametrize(
    ("listing", "resolved"), (("ok", _SHA), ("fails", None)), ids=("listed", "unlisted")
)
@pytest.mark.parametrize(("host", "env"), _GITHUB_FAMILY.values(), ids=_GITHUB_FAMILY.keys())
def test_github_family_api_refusal_resolves_through_the_listing(
    host, env, status, listing, resolved
) -> None:
    """T2 twin on GitHub-class hosts: a non-throttle refusal locks the listed commit or
    records the repository; never an unrecorded ``None`` (a row without its commit)."""
    resolver, _manager = _resolver()
    dep = DependencyReference(
        repo_url="acme/widgets",
        host=host,
        virtual_path="prompts/example.prompt.md",
        is_virtual=True,
    )
    listed = _listing() if listing == "ok" else _ls_remote(returncode=128, stderr="fatal: denied")
    with (
        patch.dict(os.environ, env, clear=True),
        _patch_get(return_value=_response(status, body=b'{"message":"Bad credentials"}')) as get,
        patch("apm_cli.utils.git_env.git_remote_refs", return_value=listed) as ls_remote,
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        assert downloader._resolve_commit_sha_for_ref(dep, "main") == resolved
        unresolved = dict(downloader.unresolved_commit_repositories())

    assert ls_remote.call_count >= 1
    if resolved is None:
        assert list(unresolved) == [(host, "acme/widgets")]
        assert f"HTTP {status}" in next(iter(unresolved.values()))
    else:
        assert not unresolved
    # Anonymous-first github.com escalates only an auth challenge (401/403).
    anonymous_first = not env and host == "github.com"
    authorized = (None if status in (401, 403) else False) if anonymous_first else True
    _assert_requests(get, authorized=authorized, hosts=frozenset({f"api.{host}", host}))


def test_listing_memo_keeps_each_transport_and_ssh_user_apart() -> None:
    """T3: the same repository over HTTPS, HTTP or another SSH user is another endpoint."""
    from apm_cli.core.invocation_memo import invocation_scope

    resolver, _manager = _resolver()
    remotes = (
        "https://git.example.com/team/one.git",
        "git@git.example.com:team/one.git",
        "ssh://deploy@git.example.com/team/one.git",
    )
    with (
        patch.dict(os.environ, {}, clear=True),
        _patch_get() as get,
        patch("apm_cli.utils.git_env.git_remote_refs", return_value=_listing()) as ls_remote,
        invocation_scope(),
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        for remote in remotes + remotes:
            dep = DependencyReference.parse(remote)
            assert downloader._resolve_commit_sha_for_ref(dep, "main") == _SHA

    assert ls_remote.call_count == len(remotes)
    _assert_no_api_requests(get)


@pytest.mark.parametrize(
    ("host", "env"),
    (
        ("acme.ghe.com", {}),
        ("github.com", {"APM_GITHUB_AUTH_FIRST": "1"}),
        ("gitlab.com", {}),
    ),
    ids=("ghe-cloud-auth-only", "github-auth-first", "gitlab-token-first"),
)
@pytest.mark.parametrize("throttled", (True, False), ids=("throttle", "control-error"))
def test_a_throttled_credentialed_attempt_never_reaches_the_secondary_chain(
    host, env, throttled
) -> None:
    """F2: the auth owner re-raises a throttle typed; gh and credential fill never run.

    The control shows the same chain still escalates on an ordinary failure.
    """
    from apm_cli.deps.github_rate_limit import GitHubThrottle

    resolver, manager = _resolver()
    manager.resolve_credential_from_gh_cli.return_value = None
    manager.resolve_credential_from_git.return_value = None
    failure = (
        GitHubThrottleError(GitHubThrottle(429, "retry-after"), host)
        if throttled
        else RuntimeError("boom")
    )
    operation = MagicMock(side_effect=failure)
    with patch.dict(os.environ, env, clear=True):
        with pytest.raises(type(failure)):
            resolver.try_with_fallback(host, operation, org="acme", path="acme/widgets")

    escalated = manager.resolve_credential_from_git.call_count
    if throttled:
        assert operation.call_count == 1
        assert manager.resolve_credential_from_gh_cli.call_count == 0
        assert escalated == 0
    else:
        assert escalated == 1


def _http_403(host: str, *, remaining_zero: bool) -> requests.HTTPError:
    """An operation's raw ``HTTPError`` carrying a GitHub 403 rate-limit response."""
    body = b"{}" if remaining_zero else b'{"message":"You have exceeded a secondary rate limit."}'
    response = _real_response(f"https://api.{host}/repos/acme/widgets/commits/main", 403, body)
    if remaining_zero:
        response.headers["X-RateLimit-Remaining"] = "0"
    return requests.HTTPError("403", response=response)


@pytest.mark.parametrize("remaining_zero", (True, False), ids=("remaining-0", "secondary-body"))
@pytest.mark.parametrize(
    ("host", "env"),
    (("acme.ghe.com", {}), ("github.com", {"APM_GITHUB_AUTH_FIRST": "1"})),
    ids=("ghe-cloud-auth-only", "github-auth-first"),
)
def test_a_raw_github_403_rate_limit_never_reaches_the_secondary_chain(
    host, env, remaining_zero
) -> None:
    """F2: the owner classifies with the host, so a GitHub 403 rate limit is a throttle."""
    resolver, manager = _resolver()
    operation = MagicMock(side_effect=_http_403(host, remaining_zero=remaining_zero))
    with patch.dict(os.environ, env, clear=True), pytest.raises(requests.HTTPError):
        resolver.try_with_fallback(host, operation, org="acme", path="acme/widgets")

    assert operation.call_count == 1
    assert manager.resolve_credential_from_gh_cli.call_count == 0
    assert manager.resolve_credential_from_git.call_count == 0


@pytest.mark.parametrize("throttle", _THROTTLES.values(), ids=_THROTTLES.keys())
def test_reuse_listing_triggers_no_new_credential_resolution(throttle) -> None:
    """The throttle fallback adds 0 resolutions, gh calls and credential fills."""
    resolver, manager = _resolver()
    with (
        patch.dict(os.environ, {"APM_GITHUB_AUTH_FIRST": "1"}, clear=True),
        _patch_get(return_value=_response(*throttle)) as get,
        patch("apm_cli.utils.git_env.git_remote_refs", return_value=_listing()) as ls_remote,
        patch.object(resolver, "resolve", wraps=resolver.resolve) as resolve,
        patch.object(resolver, "resolve_for_dep", wraps=resolver.resolve_for_dep) as for_dep,
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        assert downloader._resolve_commit_sha_for_ref(_dep(), "main") == _SHA

    rest_only = 1
    assert resolve.call_count == rest_only
    assert for_dep.call_count == 0
    assert manager.resolve_credential_from_git.call_count == 0
    assert ls_remote.call_count == 1
    _assert_requests(get, authorized=True)


def test_gitlab_commits_lookup_sends_the_gitlab_token_header() -> None:
    """A private GitLab lookup authenticates with ``PRIVATE-TOKEN``, not GitHub's header."""
    resolver, _manager = _resolver()
    with (
        patch.dict(os.environ, {}, clear=True),
        _patch_get(return_value=_response(200, body=b'{"id": "' + _SHA.encode() + b'"}')) as get,
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        assert downloader._resolve_commit_sha_for_ref(_gitlab_dep(), "main") == _SHA

    headers = get.call_args.kwargs["headers"]
    assert headers.get("PRIVATE-TOKEN") == _SECRET
    assert "Authorization" not in headers
    _assert_requests(get, authorized=True, hosts=frozenset({"gitlab.com"}))


def test_gitlab_commits_token_never_follows_a_redirect_to_another_origin() -> None:
    """F1: a commits lookup redirected off gitlab.com reaches the other origin without the token."""
    from requests.adapters import HTTPAdapter

    resolver, _manager = _resolver()
    seen: list[tuple[str, dict[str, str]]] = []

    def send(_adapter, request, **_kwargs):
        host = urlparse(request.url).hostname
        seen.append((host, dict(request.headers)))
        response = requests.Response()
        response.url = request.url
        response.request = request
        if host == "gitlab.com":
            response.status_code = 302
            response.headers["Location"] = "https://other.example.test/landing"
        else:
            response.status_code = 200
            response._content = b'{"id": "' + _SHA.encode() + b'"}'
        return response

    with (
        patch.dict(os.environ, {}, clear=True),
        patch.object(HTTPAdapter, "send", send),
        patch("apm_cli.utils.git_env.git_remote_refs", return_value=_listing()),
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        downloader._resolve_commit_sha_for_ref(_gitlab_dep(), "main")

    assert [host for host, _ in seen][:2] == ["gitlab.com", "other.example.test"]
    assert seen[0][1].get("PRIVATE-TOKEN") == _SECRET
    _assert_credential_stays_on(seen, "gitlab.com")


def _assert_credential_stays_on(seen: list[tuple[str, dict[str, str]]], origin: str) -> None:
    """Egress oracle: no request to another host carries a credential header."""
    leaked = [
        host
        for host, headers in seen
        if host != origin and {"PRIVATE-TOKEN", "Authorization"} & set(headers)
    ]
    assert leaked == [], leaked


# -- #5591 GitLab cluster G2/G3: credential events versus the 200 control ------

_GITLAB_ID = _response(200, body=b'{"id": "' + _SHA.encode() + b'"}')
_GITLAB_DEGRADED = {
    "429": _response(429),
    "403-remaining-0": _response(403, {"X-RateLimit-Remaining": "0"}),
    "500": _response(500),
    "502": _response(502),
    "unreachable": requests.exceptions.ConnectionError("reset"),
    "401": _response(401),
    "403": _response(403),
}
_HELPER_FILL = "glpat-" + "HelperFill5591".ljust(20, "0")


def _gitlab_run(answer, *, fill: str | None, during=(), refill: bool = False):
    """Resolve the GitLab file once while the git credential helper supplies *fill*.

    Returns ``(sha, credential_events, listing_envs, get)``; credential events
    count ``git credential fill`` and ``gh auth token`` calls.
    """
    from contextlib import ExitStack

    manager = MagicMock(spec=GitHubTokenManager)
    manager.setup_environment.return_value = {}
    manager.get_token_for_purpose.return_value = None
    manager.resolve_credential_from_gh_cli.return_value = None
    manager.resolve_credential_from_git.return_value = fill
    resolver = AuthResolver(token_manager=manager)
    envs: list[dict[str, str]] = []

    def ls_remote(
        url: str, *_patterns: str, env: dict[str, str], options: tuple[str, ...]
    ) -> MagicMock:
        assert urlparse(url).hostname == "gitlab.com"
        envs.append(dict(env))
        if refill:
            # Negative control: a listing that resolves a credential afresh.
            manager.resolve_credential_from_git("gitlab.com")
        return _listing()

    get_kwargs = (
        {"side_effect": answer} if isinstance(answer, Exception) else {"return_value": answer}
    )
    with ExitStack() as stack:
        stack.enter_context(patch.dict(os.environ, {}, clear=True))
        get = stack.enter_context(_patch_get(**get_kwargs))
        stack.enter_context(patch("apm_cli.utils.git_env.git_remote_refs", side_effect=ls_remote))
        for context in during:
            stack.enter_context(context)
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        sha = downloader._resolve_commit_sha_for_ref(_gitlab_dep(), "main")
    events = (
        manager.resolve_credential_from_git.call_count
        + manager.resolve_credential_from_gh_cli.call_count
    )
    return sha, events, envs, get


@pytest.mark.parametrize("fill", (None, _HELPER_FILL), ids=("anonymous", "helper-token"))
@pytest.mark.parametrize("answer", _GITLAB_DEGRADED.values(), ids=_GITLAB_DEGRADED.keys())
def test_gitlab_degraded_lookup_adds_no_credential_event(answer, fill) -> None:
    """G2/G3 (auth F3, QL R-a/R-b, regent R73 causal rule): versus the same
    command's 200 control, a throttled, failing or refused GitLab lookup adds 0
    credential fills, and its one listing presents only the credential the
    REST attempt already carried (or none)."""
    import base64

    _sha, control, _envs, _get = _gitlab_run(_GITLAB_ID, fill=fill)
    sha, events, envs, get = _gitlab_run(answer, fill=fill)

    assert sha == _SHA
    _assert_credential_events(events, control, extra=False)
    if fill:
        assert control >= 1, "the oracle is live: the REST attempt consulted the helper"
    assert len(envs) == 1
    assert (get.call_args.kwargs.get("headers") or {}).get("PRIVATE-TOKEN") == fill
    listing_env = "\n".join(envs[0].values())
    if fill:
        assert base64.b64encode(f"oauth2:{fill}".encode()).decode() in listing_env
    else:
        assert "authorization" not in listing_env.lower()
    throttled = getattr(answer, "status_code", None) == 429 or "X-RateLimit-Remaining" in (
        getattr(answer, "headers", None) or {}
    )
    if throttled and not fill:
        # A reused anonymous attempt: no credential helper may answer the listing.
        assert "credential.helper" in envs[0].values()


def test_credential_event_oracle_sees_one_extra_fill() -> None:
    """Negative control: a listing that resolves afresh counts beyond the control."""
    _sha, control, _envs, _get = _gitlab_run(_GITLAB_ID, fill=_HELPER_FILL)
    _sha, events, _envs, _get = _gitlab_run(
        _response(500),
        fill=_HELPER_FILL,
        refill=True,
    )
    _assert_credential_events(events, control, extra=True)


def _assert_credential_events(events: int, control: int, *, extra: bool) -> None:
    """Credential oracle: fills and gh calls beyond the same command's 200 control."""
    if extra:
        assert events > control, "the oracle must see a fresh credential resolution"
    else:
        assert events == control, f"{events - control} credential event(s) beyond the control"


@pytest.mark.parametrize("status", (401, 403))
def test_gitlab_refusal_with_a_failed_listing_fails_at_lock_write(status: int) -> None:
    """G1 end to end: the recorded refusal makes the lock guard exit naming the dependency."""
    from apm_cli.install.phases.lockfile_commit_guard import refuse_throttle_unresolved_rows

    resolver, _manager = _resolver()
    with (
        patch.dict(os.environ, {}, clear=True),
        _patch_get(return_value=_response(status)),
        patch(
            "apm_cli.utils.git_env.git_remote_refs",
            return_value=_ls_remote(returncode=128, stderr="fatal: denied"),
        ),
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        assert downloader._resolve_commit_sha_for_ref(_gitlab_dep(), "main") is None
    ctx = MagicMock()
    ctx.downloader = downloader
    ctx.installed_packages = [MagicMock(dep_ref=_gitlab_dep(), resolved_commit=None)]
    with pytest.raises(RuntimeError, match=rf"acme/loose-prompts.*HTTP {status}") as error:
        refuse_throttle_unresolved_rows(ctx)
    assert "APM_GITHUB_AUTH_FIRST" not in str(error.value)


def _moving_git(location: str):
    """Process-boundary fake: git's traced probe sees one move to *location*; other
    processes run for real."""
    real_run = subprocess.run

    def run(command, *args, **kwargs):
        argv = [str(part) for part in command]
        trace = (kwargs.get("env") or {}).get("GIT_TRACE_CURL")
        if "--version" in argv:
            return subprocess.CompletedProcess(argv, 0, "git version 2.45.0\n", "")
        if "fetch" in argv:
            stderr = "fatal: unable to access: The requested URL returned error: 302"
            return subprocess.CompletedProcess(argv, 128, "", stderr)
        if "ls-remote" in argv and trace:
            Path(trace).write_text(
                "== Info: SSL connection using TLSv1.3\n"
                "=> Send header: GET /acme/widgets/info/refs?service=git-upload-pack HTTP/1.1\n"
                "=> Send header: Host: github.com\n"
                f"<= Recv header: Location: {location}/info/refs\n",
                encoding="utf-8",
            )
            return subprocess.CompletedProcess(argv, 128, "", "fatal: error: 302")
        return real_run(command, *args, **kwargs)

    return run


def test_cross_host_listing_refusal_reaches_the_user_in_full() -> None:
    """A throttle-fallback listing moved to another host: the error carries the whole
    refusal line (both hosts and the remedy), never a truncated git error."""
    other = "mirror-" + "x" * 40 + ".example"
    noise = "fatal: " + "n" * 400 + " The requested URL returned error: 302"
    resolver, _manager = _resolver()
    with (
        patch.dict(os.environ, {"APM_GITHUB_AUTH_FIRST": "1"}, clear=True),
        _patch_get(return_value=_response(429)),
        patch(
            "apm_cli.utils.git_env._git_remote_refs_once",
            return_value=_ls_remote(returncode=128, stderr=noise),
        ),
        patch("subprocess.run", side_effect=_moving_git(f"https://{other}/acme/widgets.git")),
        pytest.raises(CommitResolutionThrottledError) as error,
    ):
        GitHubPackageDownloader(auth_resolver=resolver)._resolve_commit_sha_for_ref(_dep(), "main")

    line = (
        f"[x] github.com/acme/widgets: github.com redirected to {other}; "
        "not following with credentials. Pin the final URL."
    )
    assert line in str(error.value)
    assert isinstance(error.value.__cause__, GitCredentialOriginError)
    assert _SECRET not in str(error.value)


def test_marketplace_commit_probe_reports_a_cross_host_move_in_full() -> None:
    """A marketplace commit probe moved to another host raises the refusal line (both
    hosts and the remedy) instead of reporting the commit as unreachable."""
    from apm_cli.marketplace.errors import GitLsRemoteError
    from apm_cli.marketplace.ref_resolver import RefResolver

    other = "mirror.example"
    resolver = RefResolver(host="github.com", token=_SECRET)
    with (
        patch("subprocess.run", side_effect=_moving_git(f"https://{other}/acme/widgets.git")),
        pytest.raises(GitLsRemoteError) as error,
    ):
        resolver.commit_exists("acme/widgets", "a" * 40)

    line = (
        f"[x] github.com/acme/widgets: github.com redirected to {other}; "
        "not following with credentials. Pin the final URL."
    )
    assert line in str(error.value)
    assert _SECRET not in str(error.value)
