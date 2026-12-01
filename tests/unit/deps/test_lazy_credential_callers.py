"""#5672 (R152): the pre-fallback callers resolve no credential early and share one per origin.

An anonymous-first flow (public github.com) resolves nothing when its anonymous
attempts succeed, whatever the dependency form. An auth-first host (GHES,
*.ghe.com, Azure DevOps) resolves its credential exactly once per dependency
origin, up front, across the commits API, the ref listing and the listing memo.
GitLab file downloads start anonymously and resolve only on a challenge. Every credential source is
counted at the token-manager boundary (environment, gh, git credential fill).
"""

from __future__ import annotations

import os
import re
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import requests

from apm_cli.core.auth import AuthResolver
from apm_cli.core.invocation_memo import invocation_scope
from apm_cli.core.token_manager import GitHubTokenManager, inaccessible_repository_message
from apm_cli.deps.github_downloader import GitHubPackageDownloader
from apm_cli.models.apm_package import DependencyReference

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-OWN-host-credential-resolution", "P-LAW-auth.credentials_isolated"),
]

_SHA = "0123456789abcdef0123456789abcdef01234567"
_TOKEN = "glpat-" + "LazyCallerSentinel".ljust(20, "0")
_GHES = "ghes.example.com"


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APM_CACHE_DIR", str(tmp_path / "cache"))
    from apm_cli.cache.commit_reachability import open_verdict_stage

    open_verdict_stage().discard()
    monkeypatch.setattr(
        "apm_cli.deps.anonymous_ref_listing.list_refs_anonymously", lambda *a, **k: None
    )
    monkeypatch.setattr(
        "apm_cli.deps.anonymous_ref_listing.list_refs_authenticated", lambda *a, **k: None
    )


def _walks(manager: MagicMock) -> int:
    """Credential-chain walks: each reads the environment once through the resolver
    (one argument); a downloader's environment setup passes an explicit env."""
    return sum(1 for call in manager.get_token_for_purpose.call_args_list if len(call.args) == 1)


def _resolver() -> tuple[AuthResolver, MagicMock]:
    manager = MagicMock(spec=GitHubTokenManager)
    manager.setup_environment.return_value = {}
    manager.get_token_for_purpose.return_value = _TOKEN
    manager.resolve_credential_from_gh_cli.return_value = None
    manager.resolve_credential_from_git.return_value = None
    manager.resolve_git_helper_credential.return_value = None
    return AuthResolver(token_manager=manager), manager


def _resolver_reads(method: MagicMock) -> int:
    """Reads by AuthResolver; the downloader's construction-time env snapshot
    (``get_token_for_purpose(purpose, env)``, v0.39.2 behaviour) is not a resolution."""
    return sum(1 for c in method.call_args_list if len(c.args) < 2 and "env" not in c.kwargs)


def _helper_only(manager: MagicMock) -> MagicMock:
    """No env token for any host: only the credential helper (fill) yields one."""
    manager.get_token_env_var_for_purpose.return_value = None
    manager.get_token_for_purpose.return_value = None
    manager.resolve_credential_from_git.return_value = _TOKEN
    return manager


def _resolutions(manager: MagicMock) -> int:
    """Sources that yield a token or run a process; an absent env var is not one (AUTH)."""
    env_present = manager.get_token_for_purpose.return_value is not None
    return (
        (_resolver_reads(manager.get_token_for_purpose) if env_present else 0)
        + manager.resolve_credential_from_gh_cli.call_count
        + manager.resolve_credential_from_git.call_count
        + manager.resolve_git_helper_credential.call_count
    )


def _response(body: bytes) -> MagicMock:
    resp = MagicMock()
    resp.status_code = 200
    resp.headers = {}
    resp.content = body
    resp.text = body.decode()
    return resp


@contextmanager
def _http(body: bytes):
    """Both HTTP seams (plain and the credential-scoped session) answer 200 with *body*."""
    get = MagicMock(return_value=_response(body))
    with patch("requests.get", get), patch("requests.Session.get", get):
        yield get


def _ls_remote(url: str, *_patterns: str, env: dict[str, str], options: tuple[str, ...]):
    return MagicMock(
        returncode=0,
        stdout=f"ref: refs/heads/main\tHEAD\n{_SHA}\tHEAD\n{_SHA}\trefs/heads/main\n",
        stderr="",
    )


_GITHUB_FORMS = {
    "package": DependencyReference(repo_url="acme/widgets", reference="main"),
    "file": DependencyReference(
        repo_url="acme/widgets", virtual_path="prompts/p.prompt.md", is_virtual=True
    ),
    "dict": DependencyReference.parse_from_dict(
        {"git": "https://github.com/acme/widgets.git", "path": "prompts/p.prompt.md"}
    ),
}


@pytest.mark.parametrize("form", _GITHUB_FORMS, ids=list(_GITHUB_FORMS))
def test_an_anonymous_first_success_resolves_no_credential(form: str) -> None:
    """github.com: the commits API and the listing answer anonymously -> 0 resolutions."""
    dep = _GITHUB_FORMS[form]
    resolver, manager = _resolver()
    with (
        patch.dict(os.environ, {}, clear=True),
        _http(_SHA.encode()),
        patch("apm_cli.utils.git_env.git_remote_refs", side_effect=_ls_remote),
        invocation_scope(),
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        assert downloader._resolve_commit_sha_for_ref(dep, "main") == _SHA
        assert downloader._refs.memoized_remote_refs(dep)

    assert _resolutions(manager) == 0


def _ghes_file() -> DependencyReference:
    return DependencyReference(
        repo_url="acme/widgets", host=_GHES, virtual_path="prompts/p.prompt.md", is_virtual=True
    )


def _no_bearer() -> MagicMock:
    provider = MagicMock()
    provider.is_available.return_value = False
    return provider


# QL (R166 matrix): GHES is auth-first ONLY for these four callers; each resolves the
# dependency's credential exactly once, before its first request.
def _ghes_commits(downloader: GitHubPackageDownloader) -> None:
    assert downloader._resolve_commit_sha_for_ref(_ghes_file(), "main") == _SHA


def _ghes_file_download(downloader: GitHubPackageDownloader) -> None:
    assert downloader._strategies.download_github_file(_ghes_file(), "prompts/p.prompt.md", "main")


def _ghes_cache_env(downloader: GitHubPackageDownloader) -> None:
    assert isinstance(downloader._cache_git_env(_ghes_file()), dict)


_GHES_AUTH_FIRST = {
    "resolve_commit_sha_for_ref": _ghes_commits,
    "download_github_file": _ghes_file_download,
    "cache_git_env": _ghes_cache_env,
}


@pytest.mark.parametrize("caller", _GHES_AUTH_FIRST, ids=list(_GHES_AUTH_FIRST))
def test_a_ghes_auth_first_caller_resolves_once_up_front(caller: str) -> None:
    """GHES (#5573): this caller resolves exactly once, and its first request carries it."""
    resolver, manager = _resolver()
    with (
        patch.dict(os.environ, {"GITHUB_HOST": _GHES}, clear=True),
        _http(_SHA.encode()) as get,
        invocation_scope(),
    ):
        for _ in range(2):
            _GHES_AUTH_FIRST[caller](GitHubPackageDownloader(auth_resolver=resolver))

    assert _resolutions(manager) == 1
    if get.call_args_list:
        first = get.call_args_list[0].kwargs.get("headers") or {}
        assert "Authorization" in first, "an auth-first caller never sends anonymously first"


def test_a_ghes_listing_and_its_memo_resolve_once_up_front() -> None:
    """By code, GHES has no anonymous-first caller: the listing plan resolves before its
    first request (git_reference_resolver._listing_plan; v0.39.2
    git_reference_resolver.py:194). Two listings and the memo key share that ONE."""
    resolver, manager = _resolver()
    envs: list[dict[str, str]] = []

    def ls_remote(url: str, *patterns: str, env: dict[str, str], options: tuple[str, ...]):
        envs.append(dict(env))
        return _ls_remote(url, *patterns, env=env, options=options)

    with (
        patch.dict(os.environ, {"GITHUB_HOST": _GHES}, clear=True),
        patch("apm_cli.utils.git_env.git_remote_refs", side_effect=ls_remote),
        invocation_scope(),
    ):
        for _ in range(2):
            refs = GitHubPackageDownloader(auth_resolver=resolver)._refs
            assert refs.memoized_remote_refs(_ghes_file())

    assert _resolutions(manager) == 1
    assert len(envs) == 1


def test_github_auth_first_opt_in_resolves_once_up_front() -> None:
    """APM_GITHUB_AUTH_FIRST=1 on github.com: the commits API resolves once, before sending."""
    dep = DependencyReference(
        repo_url="acme/widgets", virtual_path="prompts/p.prompt.md", is_virtual=True
    )
    resolver, manager = _resolver()
    with (
        patch.dict(os.environ, {"APM_GITHUB_AUTH_FIRST": "1"}, clear=True),
        _http(_SHA.encode()) as get,
        invocation_scope(),
    ):
        for _ in range(2):
            downloader = GitHubPackageDownloader(auth_resolver=resolver)
            assert downloader._resolve_commit_sha_for_ref(dep, "main") == _SHA

    assert _resolutions(manager) == 1
    first = get.call_args_list[0].kwargs.get("headers") or {}
    assert "Authorization" in first


# Excluded rows (AUTH binding scope): auth-first by code on every caller.
_AUTH_ONLY = {
    "ghe-cloud": DependencyReference(
        repo_url="acme/widgets",
        host="acme.ghe.com",
        virtual_path="prompts/p.prompt.md",
        is_virtual=True,
    ),
    "ado": DependencyReference.parse(
        "dev.azure.com/org/project/_git/rules/rules/a.instructions.md"
    ),
}


@pytest.mark.parametrize("host", _AUTH_ONLY, ids=list(_AUTH_ONLY))
def test_an_auth_only_origin_resolves_its_credential_once(host: str) -> None:
    """*.ghe.com / Azure DevOps: commits API (where there is one), listing and memo key
    share ONE resolution, made before the first request."""
    dep = _AUTH_ONLY[host]
    resolver, manager = _resolver()
    bearer = MagicMock()
    bearer.is_available.return_value = True
    bearer.get_bearer_token.return_value = "ado-bearer-sentinel"
    with (
        patch.dict(os.environ, {}, clear=True),
        _http(_SHA.encode()) as get,
        patch("apm_cli.utils.git_env.git_remote_refs", side_effect=_ls_remote),
        patch("apm_cli.core.azure_cli.get_bearer_provider", return_value=bearer),
        invocation_scope(),
    ):
        for _ in range(2):
            downloader = GitHubPackageDownloader(auth_resolver=resolver)
            assert downloader._resolve_commit_sha_for_ref(dep, "main") == _SHA
            assert downloader._refs.memoized_remote_refs(dep)

    # Azure DevOps resolve() reads ADO_APM_PAT from the environment, then acquires
    # the az bearer: one bearer acquisition is its one resolution (availability
    # checks for diagnostics acquire nothing).
    assert _resolutions(manager) + bearer.get_bearer_token.call_count == 1
    if get.call_args_list:  # Azure DevOps has no commits API: the listing answers
        first = get.call_args_list[0].kwargs.get("headers") or {}
        assert "Authorization" in first, "an auth-only host never sends anonymously first"


def test_an_anonymous_gitlab_file_download_resolves_no_credential() -> None:
    """Helper-only GitLab is anonymous-first: a public file resolves nothing (R152)."""
    dep = DependencyReference(
        repo_url="acme/widgets",
        host="gitlab.com",
        virtual_path="prompts/p.prompt.md",
        is_virtual=True,
    )
    resolver, manager = _resolver()
    _helper_only(manager)
    with (
        patch.dict(os.environ, {}, clear=True),
        patch(
            "apm_cli.deps.download_strategies.DownloadDelegate._download_gitlab_file_via_git",
            return_value=b"# prompt\n",
        ),
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        content = downloader._strategies.download_gitlab_file(dep, "prompts/p.prompt.md", "main")

    assert content == b"# prompt\n"
    assert _resolutions(manager) == 0


def _gitlab_private_file() -> DependencyReference:
    return DependencyReference(
        repo_url="acme/private",
        host="gitlab.com",
        virtual_path="prompts/p.prompt.md",
        is_virtual=True,
    )


_URL = "https://gitlab.com/acme/private.git/"
# An anonymous HTTPS git attempt that fails without an authentication challenge.
_NOT_A_CHALLENGE = {
    "dns": f"fatal: unable to access '{_URL}': Could not resolve host: gitlab.com",
    "tls": f"fatal: unable to access '{_URL}': SSL certificate problem: self-signed certificate",
    "timeout": f"fatal: unable to access '{_URL}': Failed to connect to gitlab.com port 443: "
    "Connection timed out",
    "http-500": f"fatal: unable to access '{_URL}': The requested URL returned error: 500",
    "http-429": f"fatal: unable to access '{_URL}': The requested URL returned error: 429",
}
# The same origin challenged the anonymous attempt (AUTH challenge-only ruling).
_CHALLENGE = {
    "http-401": f"fatal: unable to access '{_URL}': The requested URL returned error: 401",
    "could-not-read-username": "fatal: could not read Username for 'https://gitlab.com': "
    "terminal prompts disabled",
}
# QL R185: GitLab answers an anonymous request for a private project with a 404.
_MASKED_404 = (
    "remote: The project you were looking for could not be found or you don't have "
    f"permission to view it.\nfatal: repository '{_URL}' not found"
)


def _gitlab_download(
    anonymous_error: str,
    managed: bytes | str,
    rest_anonymous: int = 404,
    rest_requests: list[dict[str, str]] | None = None,
    rest_with_token: int = 200,
):
    """Run download_gitlab_file; the anonymous attempt fails with *anonymous_error*.

    *managed* is the token attempt's answer: bytes, or an error message.
    Returns ``(outcome, attempt modes, resolutions)``.
    """
    from apm_cli.deps.git_file_transport import GitFileTransportError

    modes: list[str] = []

    def fetch(_self, _dep, _path, _ref, *, auth_mode: str, **_kwargs) -> bytes:
        modes.append(auth_mode)
        if auth_mode == "native":
            raise GitFileTransportError(anonymous_error)
        if isinstance(managed, bytes):
            return managed
        raise GitFileTransportError(managed)

    def rest(url, **kwargs):
        headers = dict(kwargs.get("headers") or {})
        if rest_requests is not None:
            rest_requests.append(headers)
        status = rest_with_token if "PRIVATE-TOKEN" in headers else rest_anonymous
        response = MagicMock(status_code=status, headers={}, content=b"# rest\n")
        if status != 200:
            response.raise_for_status.side_effect = requests.exceptions.HTTPError(response=response)
        return response

    resolver, manager = _resolver()
    _helper_only(manager)
    # One credential-chain walk is one resolution (one env read through the
    # resolver); the mocked gh lookup is called for gitlab.com too, but the real
    # one runs no process there.
    with (
        patch.dict(os.environ, {}, clear=True),
        patch(
            "apm_cli.deps.download_strategies.DownloadDelegate._download_gitlab_file_via_git",
            fetch,
        ),
        patch("requests.get", side_effect=rest),
        patch("requests.Session.get", side_effect=rest),
        patch("apm_cli.deps.download_strategies._backoff_sleep"),
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        try:
            outcome: bytes | Exception = downloader._strategies.download_gitlab_file(
                _gitlab_private_file(), "prompts/p.prompt.md", "main"
            )
        except RuntimeError as exc:
            outcome = exc
    assert manager.resolve_credential_from_git.call_count == _walks(manager)
    return outcome, modes, _walks(manager)


@pytest.mark.parametrize("failure", _NOT_A_CHALLENGE, ids=list(_NOT_A_CHALLENGE))
def test_a_gitlab_failure_that_is_not_a_challenge_resolves_nothing(failure: str) -> None:
    """Challenge-only: DNS, TLS, timeout, 5xx and 429 never resolve or send a credential."""
    outcome, modes, resolutions = _gitlab_download(
        _NOT_A_CHALLENGE[failure], b"unused", rest_anonymous=500
    )

    assert isinstance(outcome, RuntimeError)
    assert "managed" not in modes
    assert resolutions == 0


@pytest.mark.parametrize("challenge", _CHALLENGE, ids=list(_CHALLENGE))
def test_a_gitlab_challenge_resolves_once_then_retries_with_the_token(challenge: str) -> None:
    outcome, modes, resolutions = _gitlab_download(_CHALLENGE[challenge], b"# private\n")

    assert outcome == b"# private\n"
    assert modes[0] == "native" and modes[-1] == "managed"
    assert resolutions == 1


def test_a_masked_404_on_a_private_gitlab_project_resolves_once_then_succeeds() -> None:
    """QL R185: a 404 that may hide a private project is a challenge on GitLab."""
    outcome, modes, resolutions = _gitlab_download(_MASKED_404, b"# private\n")

    assert outcome == b"# private\n"
    assert modes == ["native", "managed"]
    assert resolutions == 1


def test_v1b_a_helper_only_private_gitlab_project_fills_once_then_installs() -> None:
    """V1b: anonymous 401, then exactly 1 credential fill (no env read), then success."""
    outcome, modes, resolutions = _gitlab_download(_CHALLENGE["http-401"], b"# private\n")

    assert outcome == b"# private\n"
    assert modes == ["native", "managed"]
    assert resolutions == 1


def test_v9_an_env_pat_makes_gitlab_token_first_with_one_shared_context() -> None:
    """V9/V1a: GITLAB_APM_PAT is an auth-first opt-in: attempt 0 is managed, the first
    REST read carries PRIVATE-TOKEN, and git and REST share one env resolution."""
    from apm_cli.deps.git_file_transport import GitFileTransportError

    modes: list[str] = []

    def fetch(_self, _dep, _path, _ref, *, auth_mode: str, **_kwargs) -> bytes:
        modes.append(auth_mode)
        raise GitFileTransportError("unavailable")

    resolver, manager = _resolver()
    manager.get_token_env_var_for_purpose.return_value = "GITLAB_APM_PAT"
    with (
        patch.dict(os.environ, {}, clear=True),
        patch(
            "apm_cli.deps.download_strategies.DownloadDelegate._download_gitlab_file_via_git",
            fetch,
        ),
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        with patch.object(
            downloader, "_resilient_get", return_value=_response(b"# private\n")
        ) as get:
            content = downloader._strategies.download_gitlab_file(
                _gitlab_private_file(), "prompts/p.prompt.md", "main"
            )

    assert content == b"# private\n"
    assert modes[0] == "managed"
    assert get.call_args_list[0].kwargs["headers"]["PRIVATE-TOKEN"] == _TOKEN
    assert _resolutions(manager) == 1
    assert manager.resolve_credential_from_gh_cli.call_count == 0
    assert manager.resolve_credential_from_git.call_count == 0


_UNAVAILABLE = f"fatal: unable to access '{_URL}': The requested URL returned error: 500"


@pytest.mark.parametrize("status", [401, 404], ids=["rest-401", "rest-masked-404"])
def test_a_challenged_anonymous_gitlab_rest_read_resolves_once_then_retries(
    status: int,
) -> None:
    """AUTH #5679 (2): helper-only private project, sparse git fails without a
    challenge; the anonymous REST read is challenged, so 1 resolution, then one
    retry with PRIVATE-TOKEN (v0.39.2 parity)."""
    sent: list[dict[str, str]] = []
    outcome, modes, resolutions = _gitlab_download(
        _UNAVAILABLE, b"unused", rest_anonymous=status, rest_requests=sent
    )

    assert outcome == b"# rest\n"
    assert modes == ["native"]
    assert resolutions == 1
    assert ["PRIVATE-TOKEN" in headers for headers in sent] == [False, True]
    assert sent[1]["PRIVATE-TOKEN"] == _TOKEN


@pytest.mark.parametrize("status", [429, 500, 502], ids=["rest-429", "rest-500", "rest-502"])
def test_an_unchallenged_anonymous_gitlab_rest_failure_resolves_nothing(status: int) -> None:
    """A rate limit or server error on the anonymous REST read never resolves."""
    sent: list[dict[str, str]] = []
    outcome, _modes, resolutions = _gitlab_download(
        _UNAVAILABLE, b"unused", rest_anonymous=status, rest_requests=sent
    )

    assert isinstance(outcome, RuntimeError)
    assert resolutions == 0
    assert sent and not any("PRIVATE-TOKEN" in headers for headers in sent)


def test_a_truly_missing_gitlab_project_resolves_once_then_fails_by_name() -> None:
    """QL R185: still 404 with the credential: exactly 1 resolution, a named failure."""
    outcome, modes, resolutions = _gitlab_download(_MASKED_404, _MASKED_404, rest_with_token=404)

    assert isinstance(outcome, RuntimeError)
    assert "prompts/p.prompt.md" in str(outcome)
    assert modes == ["native", "managed"]
    assert resolutions == 1


def test_an_azure_devops_not_found_unlocks_no_credential_fill() -> None:
    """AUTH (R185): Azure DevOps is excluded; a not-found never reaches git credential fill."""
    dep = DependencyReference.parse("dev.azure.com/org/project/_git/rules/rules/a.instructions.md")

    def not_found(url: str, *_patterns: str, env: dict[str, str], options: tuple[str, ...]):
        return MagicMock(
            returncode=128,
            stdout="",
            stderr="remote: TF401019: The Git repository with name or identifier rules "
            "does not exist or you do not have permissions for the operation you are "
            "attempting.\nfatal: repository 'https://dev.azure.com/org/project/_git/rules/' "
            "not found",
        )

    resolver, manager = _resolver()
    with (
        patch.dict(os.environ, {}, clear=True),
        patch("apm_cli.utils.git_env.git_remote_refs", side_effect=not_found),
        patch("apm_cli.core.azure_cli.get_bearer_provider", return_value=_no_bearer()),
        invocation_scope(),
    ):
        refs = GitHubPackageDownloader(auth_resolver=resolver)._refs
        with pytest.raises(RuntimeError):
            refs.memoized_remote_refs(dep)

    assert manager.resolve_credential_from_git.call_count == 0
    assert manager.resolve_git_helper_credential.call_count == 0


@pytest.mark.parametrize("shorthand", ["acme/widgets", "acme/widgets#main"])
def test_ghes_shorthand_validation_never_reaches_the_github_com_anonymous_probe(
    shorthand: str,
) -> None:
    """AUTH (i): with GITHUB_HOST on GHES, a shorthand parses to the GHES host,
    so validation runs the auth-first git probe against GHES and never the
    github.com anonymous-first REST probe."""
    from types import SimpleNamespace

    from apm_cli.install.validation import _validate_package_exists

    resolver, _manager = _resolver()
    probed: list[str] = []

    def ls_remote(url: str, **_kwargs):
        probed.append(url)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    rest = MagicMock(side_effect=AssertionError("github.com REST probe"))
    with (
        patch.dict(os.environ, {"GITHUB_HOST": _GHES}, clear=True),
        patch("apm_cli.utils.git_env.git_remote_refs", ls_remote),
        patch("requests.get", rest),
        patch("requests.Session.request", rest),
    ):
        assert DependencyReference.parse(shorthand).host == _GHES
        assert _validate_package_exists(shorthand, auth_resolver=resolver)

    assert probed and all(_GHES in url for url in probed)
    rest.assert_not_called()


# AUTH D1 2(d): anonymously a missing and a private github.com repository look the
# same (git asks for a username), so both get exactly 1 resolution.
_ANON_CHALLENGE = (
    "fatal: could not read Username for 'https://github.com': terminal prompts disabled"
)
_NOT_FOUND = (
    "remote: Repository not found.\n"
    "fatal: repository 'https://github.com/acme/private.git/' not found"
)


def _github_clone(credentialed_answer: str | None, token: str | None):
    """Clone ``acme/private`` from github.com; anonymous attempts are challenged.

    *credentialed_answer* is the stderr a credentialed clone fails with (None:
    it succeeds). Returns ``(outcome, presented, chain walks, manager)``.
    """
    import subprocess

    presented: list[bool] = []

    def clone(url: str, env: dict[str, str], _target: Path) -> None:
        credentialed = any(str(v).startswith("Authorization: ") for v in env.values())
        presented.append(credentialed)
        if not credentialed:
            raise subprocess.CalledProcessError(128, ["git", "clone"], stderr=_ANON_CHALLENGE)
        if credentialed_answer is not None:
            raise subprocess.CalledProcessError(128, ["git", "clone"], stderr=credentialed_answer)

    resolver, manager = _resolver()
    manager.get_token_for_purpose.return_value = token
    with patch.dict(os.environ, {}, clear=True), invocation_scope():
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        try:
            outcome: Exception | None = downloader._execute_transport_plan(
                "acme/private",
                Path("unused-target"),
                dep_ref=DependencyReference(repo_url="acme/private", reference="main"),
                clone_action=clone,
            )
        except RuntimeError as exc:
            outcome = exc
    return outcome, presented, _walks(manager), manager


def test_a_private_github_package_resolves_once_then_installs() -> None:
    outcome, presented, walks, manager = _github_clone(None, _TOKEN)

    assert outcome is None
    assert presented == [False, True]
    assert walks == 1 and _resolutions(manager) == 1


def test_a_missing_github_package_with_a_credential_resolves_once_then_fails_not_found() -> None:
    """A 404 with the credential is the not-found [x], with no second resolve."""
    from apm_cli.core.auth_outcome import RepositoryNotFoundError

    outcome, presented, walks, manager = _github_clone(_NOT_FOUND, _TOKEN)

    assert isinstance(outcome, RepositoryNotFoundError)
    assert "acme/private not found" in str(outcome)
    assert presented == [False, True]
    assert walks == 1
    # #3185 wins (AUTH v1.4 2(d)): one gh, then at most one fill, then one [x].
    assert manager.resolve_credential_from_gh_cli.call_count == 1
    assert manager.resolve_credential_from_git.call_count <= 1


_ANON_NOT_FOUND = (
    "remote: Repository not found.\n"
    "fatal: repository 'https://github.com/acme/private.git/' not found"
)


@pytest.mark.parametrize(
    ("anonymous_error", "remedy"),
    [
        (_ANON_CHALLENGE, "or a git credential helper)."),
        (_ANON_NOT_FOUND, "or a git credential helper)."),
    ],
    ids=["could-not-read-username", "masked-404"],
)
def test_an_unanswered_github_clone_names_one_failure_after_one_resolution(
    anonymous_error: str, remedy: str
) -> None:
    """AUTH 2(d) regression: with nothing presented, the anonymous leg classifies through
    anonymous_leg (the retired kwarg raised TypeError), prints one [x] with the owner's
    remedy, and the single resolution is the only gh/fill walk."""
    import subprocess

    presented: list[bool] = []

    def clone(url: str, env: dict[str, str], _target: Path) -> None:
        presented.append(any(str(v).startswith("Authorization: ") for v in env.values()))
        raise subprocess.CalledProcessError(128, ["git", "clone"], stderr=anonymous_error)

    resolver, manager = _resolver()
    manager.get_token_for_purpose.return_value = None
    with patch.dict(os.environ, {}, clear=True), invocation_scope():
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        with pytest.raises(RuntimeError) as failure:
            downloader._execute_transport_plan(
                "acme/private",
                Path("unused-target"),
                dep_ref=DependencyReference(repo_url="acme/private", reference="main"),
                clone_action=clone,
            )

    message = str(failure.value)
    assert "acme/private" in message
    assert re.search(r"(?<![\w.-])github\.com(?![\w.-])", message), message  # a host named
    assert message.count(remedy) == 1
    assert presented == [False]
    assert _walks(manager) == 1
    assert manager.resolve_credential_from_gh_cli.call_count <= 1
    assert manager.resolve_credential_from_git.call_count <= 1


def test_a_github_package_with_no_credential_sends_none_and_says_not_accessible() -> None:
    """Nothing resolves: 0 sends, and the [x] names both causes plus the owner's remedy."""
    outcome, presented, walks, _manager = _github_clone(None, None)

    assert isinstance(outcome, RuntimeError)
    message = str(outcome)
    # One remedy owner for the clone and the listing (QL R132r / R185h).
    assert message == inaccessible_repository_message(
        "acme/private", "github.com", credential_presented=False
    )
    assert "without a credential" in message
    assert "credentials tried" not in message  # nothing was presented (AUTH nit)
    assert message.count("a git credential helper") == 1
    assert message.count("gh auth login") == 1
    assert "via plain HTTPS" not in message
    assert not any(presented)
    assert walks == 1


# AUTH D1 v1.4 2(d), #3185: after a PRESENTED token's failure, ONE gh attempt then ONE
# git credential fill, same origin, capped per (origin, path); never after a throttle.
_GH_TOKEN = "gho_" + "LazyCallerGhSentinel".ljust(20, "0")
_THROTTLED = (
    "remote: API rate limit exceeded for user ID 1.\n"
    "fatal: unable to access 'https://github.com/acme/private.git/': "
    "The requested URL returned error: 403"
)


def _presented_token(env: dict[str, str]) -> str | None:
    import base64

    for value in env.values():
        if str(value).startswith("Authorization: Basic "):
            decoded = base64.b64decode(str(value).split(" ", 2)[2]).decode()
            return decoded.split(":", 1)[1]
    return None


def _secondary_walk(answers: dict[str, str | None], *, gh: str | None, deps: int = 1):
    """Clone github.com ``acme/private`` *deps* times in one command.

    The anonymous attempt is challenged; *answers* maps each token to the stderr
    its clone fails with (None: success). Returns ``(outcomes, manager)``.
    """
    import subprocess

    def clone(url: str, env: dict[str, str], _target: Path) -> None:
        token = _presented_token(env)
        answer = _ANON_CHALLENGE if token is None else answers.get(token)
        if answer is not None:
            raise subprocess.CalledProcessError(128, ["git", "clone"], stderr=answer)

    resolver, manager = _resolver()
    manager.resolve_credential_from_gh_cli.return_value = gh
    outcomes: list[Exception | None] = []
    with patch.dict(os.environ, {}, clear=True), invocation_scope():
        for _ in range(deps):
            downloader = GitHubPackageDownloader(auth_resolver=resolver)
            try:
                downloader._execute_transport_plan(
                    "acme/private",
                    Path("unused-target"),
                    dep_ref=DependencyReference(repo_url="acme/private", reference="main"),
                    clone_action=clone,
                )
                outcomes.append(None)
            except RuntimeError as exc:
                outcomes.append(exc)
    return outcomes, manager


def test_b1_an_env_token_404_recovers_through_gh_without_a_fill() -> None:
    outcomes, manager = _secondary_walk({_TOKEN: _NOT_FOUND, _GH_TOKEN: None}, gh=_GH_TOKEN)

    assert outcomes == [None]
    assert manager.resolve_credential_from_gh_cli.call_count == 1
    assert manager.resolve_credential_from_git.call_count == 0


def test_b2_an_env_token_404_walks_one_gh_and_at_most_one_fill_then_one_error() -> None:
    outcomes, manager = _secondary_walk({_TOKEN: _NOT_FOUND}, gh=None)

    assert len(outcomes) == 1 and isinstance(outcomes[0], RuntimeError)
    assert manager.resolve_credential_from_gh_cli.call_count == 1
    assert manager.resolve_credential_from_git.call_count <= 1


def test_b3_a_second_dependency_on_the_same_origin_and_path_walks_nothing_more() -> None:
    outcomes, manager = _secondary_walk({_TOKEN: _NOT_FOUND}, gh=None, deps=2)

    assert len(outcomes) == 2 and all(isinstance(o, RuntimeError) for o in outcomes)
    assert manager.resolve_credential_from_gh_cli.call_count == 1
    assert manager.resolve_credential_from_git.call_count <= 1


def test_b4_a_throttled_presented_token_walks_no_gh_and_no_fill() -> None:
    outcomes, manager = _secondary_walk({_TOKEN: _THROTTLED}, gh=_GH_TOKEN)

    assert len(outcomes) == 1 and isinstance(outcomes[0], RuntimeError)
    assert manager.resolve_credential_from_gh_cli.call_count == 0
    assert manager.resolve_credential_from_git.call_count == 0
