"""#5672 (R152): the pre-fallback callers resolve no credential early and share one per origin.

An anonymous-first flow (public github.com) resolves nothing when its anonymous
attempts succeed, whatever the dependency form. An auth-first host (GHES,
GitLab) resolves its credential exactly once per dependency origin across the
commits API, the ref listing and the listing memo. Every credential source is
counted at the token-manager boundary (environment, gh, git credential fill).
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import requests

from apm_cli.core.auth import AuthResolver
from apm_cli.core.invocation_memo import invocation_scope
from apm_cli.core.token_manager import GitHubTokenManager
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


def _resolver() -> tuple[AuthResolver, MagicMock]:
    manager = MagicMock(spec=GitHubTokenManager)
    manager.setup_environment.return_value = {}
    manager.get_token_for_purpose.return_value = _TOKEN
    manager.resolve_credential_from_gh_cli.return_value = None
    manager.resolve_credential_from_git.return_value = None
    manager.resolve_git_helper_credential.return_value = None
    return AuthResolver(token_manager=manager), manager


def _resolutions(manager: MagicMock) -> int:
    return (
        manager.get_token_for_purpose.call_count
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


_AUTH_FIRST = {
    # Excluded rows (AUTH binding scope): auth-first by code, exactly 1 resolve, up front.
    "ghes": (
        DependencyReference(
            repo_url="acme/widgets",
            host=_GHES,
            virtual_path="prompts/p.prompt.md",
            is_virtual=True,
        ),
        {"GITHUB_HOST": _GHES},
    ),
    "ghe-cloud": (
        DependencyReference(
            repo_url="acme/widgets",
            host="acme.ghe.com",
            virtual_path="prompts/p.prompt.md",
            is_virtual=True,
        ),
        {},
    ),
    "ado": (
        DependencyReference.parse("dev.azure.com/org/project/_git/rules/rules/a.instructions.md"),
        {},
    ),
}


@pytest.mark.parametrize("host", _AUTH_FIRST, ids=list(_AUTH_FIRST))
def test_an_auth_first_origin_resolves_its_credential_once(host: str) -> None:
    """GHES / GHE Cloud (#5573) / Azure DevOps: the commits API (where there is one), the
    listing and the memo key share ONE resolution, made before the first request."""
    dep, env = _AUTH_FIRST[host]
    resolver, manager = _resolver()
    no_bearer = MagicMock()
    no_bearer.is_available.return_value = False
    with (
        patch.dict(os.environ, env, clear=True),
        _http(_SHA.encode()) as get,
        patch("apm_cli.utils.git_env.git_remote_refs", side_effect=_ls_remote),
        patch("apm_cli.core.azure_cli.get_bearer_provider", return_value=no_bearer),
        invocation_scope(),
    ):
        for _ in range(2):
            downloader = GitHubPackageDownloader(auth_resolver=resolver)
            assert downloader._resolve_commit_sha_for_ref(dep, "main") == _SHA
            assert downloader._refs.memoized_remote_refs(dep)

    assert _resolutions(manager) == 1
    if get.call_args_list:  # Azure DevOps has no commits API: the listing answers
        first = get.call_args_list[0].kwargs.get("headers") or {}
        assert "Authorization" in first, "an auth-first host never sends an anonymous request first"


def test_an_anonymous_gitlab_file_download_resolves_no_credential() -> None:
    """GitLab is anonymous-first: a public file fetched anonymously resolves nothing."""
    dep = DependencyReference(
        repo_url="acme/widgets",
        host="gitlab.com",
        virtual_path="prompts/p.prompt.md",
        is_virtual=True,
    )
    resolver, manager = _resolver()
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


def test_a_challenged_gitlab_file_download_resolves_once_and_retries_with_the_token() -> None:
    """The anonymous attempt is challenged (401): exactly 1 resolution, then a token attempt."""
    from apm_cli.deps.git_file_transport import GitFileTransportError

    dep = DependencyReference(
        repo_url="acme/private",
        host="gitlab.com",
        virtual_path="prompts/p.prompt.md",
        is_virtual=True,
    )
    modes: list[str] = []

    def fetch(_self, _dep, _path, _ref, *, auth_mode: str, **_kwargs) -> bytes:
        modes.append(auth_mode)
        if auth_mode == "native":
            raise GitFileTransportError(
                "fatal: unable to access 'https://gitlab.com/acme/private.git/': "
                "The requested URL returned error: 401"
            )
        return b"# private\n"

    resolver, manager = _resolver()
    with (
        patch.dict(os.environ, {}, clear=True),
        patch(
            "apm_cli.deps.download_strategies.DownloadDelegate._download_gitlab_file_via_git",
            fetch,
        ),
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        content = downloader._strategies.download_gitlab_file(dep, "prompts/p.prompt.md", "main")

    assert content == b"# private\n"
    assert modes[0] == "native" and modes[-1] == "managed"
    assert _resolutions(manager) == 1


def test_a_throttled_gitlab_file_download_resolves_nothing() -> None:
    """D1: a rate-limited anonymous attempt never resolves or sends a credential."""
    from apm_cli.deps.git_file_transport import GitFileTransportError

    dep = DependencyReference(
        repo_url="acme/widgets",
        host="gitlab.com",
        virtual_path="prompts/p.prompt.md",
        is_virtual=True,
    )
    modes: list[str] = []

    def fetch(_self, _dep, _path, _ref, *, auth_mode: str, **_kwargs) -> bytes:
        modes.append(auth_mode)
        raise GitFileTransportError(
            "fatal: unable to access 'https://gitlab.com/acme/widgets.git/': "
            "The requested URL returned error: 429"
        )

    resolver, manager = _resolver()
    with (
        patch.dict(os.environ, {}, clear=True),
        patch(
            "apm_cli.deps.download_strategies.DownloadDelegate._download_gitlab_file_via_git",
            fetch,
        ),
        patch("requests.get", side_effect=requests.exceptions.ConnectionError("down")),
        patch("requests.Session.get", side_effect=requests.exceptions.ConnectionError("down")),
        patch("apm_cli.deps.download_strategies._backoff_sleep"),
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        with pytest.raises(RuntimeError):
            downloader._strategies.download_gitlab_file(dep, "prompts/p.prompt.md", "main")

    assert "managed" not in modes
    assert _resolutions(manager) == 0
