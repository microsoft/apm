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
    "ghes": (
        DependencyReference(
            repo_url="acme/widgets",
            host=_GHES,
            virtual_path="prompts/p.prompt.md",
            is_virtual=True,
        ),
        {"GITHUB_HOST": _GHES},
        _SHA.encode(),
    ),
    "gitlab": (
        DependencyReference(
            repo_url="acme/widgets",
            host="gitlab.com",
            virtual_path="prompts/p.prompt.md",
            is_virtual=True,
        ),
        {},
        b'{"id": "' + _SHA.encode() + b'"}',
    ),
}


@pytest.mark.parametrize("host", _AUTH_FIRST, ids=list(_AUTH_FIRST))
def test_an_auth_first_origin_resolves_its_credential_once(host: str) -> None:
    """GHES / GitLab: the commits API, the listing and the memo key share ONE resolution."""
    dep, env, body = _AUTH_FIRST[host]
    resolver, manager = _resolver()
    with (
        patch.dict(os.environ, env, clear=True),
        _http(body),
        patch("apm_cli.utils.git_env.git_remote_refs", side_effect=_ls_remote),
        invocation_scope(),
    ):
        for _ in range(2):
            downloader = GitHubPackageDownloader(auth_resolver=resolver)
            assert downloader._resolve_commit_sha_for_ref(dep, "main") == _SHA
            assert downloader._refs.memoized_remote_refs(dep)

    assert _resolutions(manager) == 1
