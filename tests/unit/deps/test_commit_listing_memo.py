"""#5552 memo and listing cluster: one ls-remote per origin per run, never shared wrongly.

M1: the run's listing memo is keyed by the endpoint (transport, SSH user, host,
port, repository, provider) and the credential presented (a digest, never the
secret), so a listing never answers another transport, user or credential.
M2: a package and the files of its repository share that one listing; commit
admission reuses it instead of listing again.
M3: a GHE Cloud or GHES commits API that answers 5xx recovers through the one
memoized listing of its own Git host.
M4: a commit replayed from the lockfile, or pinned, adds no listing.
No real network: every listing reaches the patched ``git_remote_refs``.
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import urlparse

import pytest

from apm_cli.cache import commit_reachability as _admission
from apm_cli.core.auth import AuthResolver
from apm_cli.core.invocation_memo import invocation_scope
from apm_cli.core.token_manager import GitHubTokenManager
from apm_cli.deps.github_downloader import GitHubPackageDownloader
from apm_cli.models.apm_package import DependencyReference

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise(
        "P-OWN-github-api-throttle-classification",
        "P-LAW-auth.credentials_isolated",
    ),
]

_SHA = "0123456789abcdef0123456789abcdef01234567"
_SECRET = "glpat-" + "ListingMemoSentinel".ljust(20, "0")
# The package conftest stubs admission; these cells count its real listing.
_REAL_ADMISSION = _admission.require_reachable_commit


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APM_CACHE_DIR", str(tmp_path / "cache"))
    from apm_cli.cache.commit_reachability import open_verdict_stage

    open_verdict_stage().discard()
    monkeypatch.setattr(_admission, "require_reachable_commit", _REAL_ADMISSION)
    monkeypatch.setattr(
        "apm_cli.deps.anonymous_ref_listing.list_refs_anonymously", lambda *a, **k: None
    )
    monkeypatch.setattr(
        "apm_cli.deps.anonymous_ref_listing.list_refs_authenticated", lambda *a, **k: None
    )


def _resolver(token: str | None = _SECRET) -> AuthResolver:
    manager = MagicMock(spec=GitHubTokenManager)
    manager.setup_environment.return_value = {}
    manager.get_token_for_purpose.return_value = token
    manager.resolve_credential_from_gh_cli.return_value = None
    manager.resolve_credential_from_git.return_value = None
    return AuthResolver(token_manager=manager)


def _response(status: int, body: bytes = b"") -> MagicMock:
    resp = MagicMock()
    resp.status_code = status
    resp.headers = {}
    resp.content = body
    resp.text = body.decode()
    return resp


@contextmanager
def _http(**kwargs):
    """Patch both HTTP seams (plain and the credential-scoped session) with one mock."""
    get = MagicMock(**kwargs)
    with patch("requests.get", get), patch("requests.Session.get", get):
        yield get


def _listing(sha: str = _SHA) -> MagicMock:
    return MagicMock(returncode=0, stdout=f"{sha}\trefs/heads/main\n", stderr="")


def _file(host: str, path: str = "rules/a.instructions.md", **fields) -> DependencyReference:
    return DependencyReference(
        repo_url="team/rules", host=host, virtual_path=path, is_virtual=True, **fields
    )


# -- M1: endpoint and credential identity ---------------------------------------


def test_listing_memo_never_crosses_transport_or_ssh_user() -> None:
    """HTTPS, SSH as ``git`` and SSH as ``deploy`` each list; a second HTTPS file reuses."""
    urls: list[str] = []

    def ls_remote(url: str, *, env: dict[str, str], options: tuple[str, ...]) -> MagicMock:
        urls.append(url)
        return _listing()

    deps = (
        _file("git.example.com"),
        _file("git.example.com", explicit_scheme="ssh", ssh_user="git"),
        _file("git.example.com", explicit_scheme="ssh", ssh_user="deploy"),
        _file("git.example.com", "rules/b.instructions.md"),
    )
    with (
        patch.dict(os.environ, {}, clear=True),
        _http() as get,
        patch("apm_cli.utils.git_env.git_remote_refs", side_effect=ls_remote),
        invocation_scope(),
    ):
        for dep in deps:
            downloader = GitHubPackageDownloader(auth_resolver=_resolver(None))
            assert downloader._resolve_commit_sha_for_ref(dep, "main") == _SHA

    assert get.call_args_list == []
    assert len(urls) == 3, urls
    assert len(set(urls)) == 3, urls
    assert sum(1 for url in urls if "deploy@" in url) == 1, urls


def test_listing_memo_keys_the_credential_digest_never_the_secret() -> None:
    """Two tokens and no token are three identities; the memo holds no secret."""
    dep = _file("gitlab.com")
    with (
        patch.dict(os.environ, {}, clear=True),
        _http() as get,
        patch("apm_cli.utils.git_env.git_remote_refs", return_value=_listing()) as ls_remote,
    ):
        refs = GitHubPackageDownloader(auth_resolver=_resolver())._refs
        for attempt in ((_SECRET, None), ("glpat-other", None), (None, None), (_SECRET, None)):
            assert refs._memoized_listing(dep, attempt)
        keys = repr(list(refs._listings))

    assert get.call_args_list == []
    assert ls_remote.call_count == 3
    assert _SECRET not in keys and "glpat-other" not in keys


# -- M2: a package and its files share one listing ------------------------------


def _throttled(url: str, **_kwargs: object) -> MagicMock:
    assert urlparse(url).hostname == "api.github.com"
    return _response(429)


@pytest.mark.parametrize("package_first", (True, False), ids=("package-first", "file-first"))
def test_package_and_file_of_one_repository_share_one_listing(package_first: bool) -> None:
    """The commits-API tier's exact listing and the throttle fallback list once per run."""
    from apm_cli.deps.tiered_ref_resolver import L1CommitsAPI

    package = DependencyReference(repo_url="acme/widgets", reference="main")
    file = DependencyReference(
        repo_url="acme/widgets", virtual_path="prompts/p.prompt.md", is_virtual=True
    )

    def resolve_package() -> str | None:
        downloader = GitHubPackageDownloader(auth_resolver=_resolver(None))
        return L1CommitsAPI(host=downloader).try_resolve(package, "main")

    def resolve_file() -> str | None:
        downloader = GitHubPackageDownloader(auth_resolver=_resolver(None))
        return downloader._resolve_commit_sha_for_ref(file, "main")

    order = (resolve_package, resolve_file) if package_first else (resolve_file, resolve_package)
    with (
        patch.dict(os.environ, {}, clear=True),
        _http(side_effect=_throttled),
        patch("apm_cli.utils.git_env.git_remote_refs", return_value=_listing()) as ls_remote,
        invocation_scope(),
    ):
        assert [step() for step in order] == [_SHA, _SHA]

    assert ls_remote.call_count == 1


@pytest.mark.parametrize("package_first", (True, False), ids=("package-first", "file-first"))
def test_admission_of_a_cloned_commit_reuses_the_runs_listing(package_first: bool) -> None:
    """R-d: an undeclared package's cloned commit is admitted from the one run listing."""
    from apm_cli.cache.commit_reachability import admit_pinned_commit
    from apm_cli.models.dependency.types import GitReferenceType, ResolvedReference

    package = DependencyReference(repo_url="team/rules", host="gitlab.com")
    resolved = ResolvedReference(
        original_ref="gitlab.com/team/rules",
        ref_type=GitReferenceType.BRANCH,
        resolved_commit=_SHA,
        ref_name="main",
    )

    def admit() -> None:
        downloader = GitHubPackageDownloader(auth_resolver=_resolver())
        downloader._tiered_resolver = MagicMock()
        downloader._tiered_resolver.remotely_resolved.return_value = False
        admit_pinned_commit(downloader, package, None, resolved=resolved)

    def resolve_file() -> None:
        downloader = GitHubPackageDownloader(auth_resolver=_resolver())
        assert downloader._resolve_commit_sha_for_ref(_file("gitlab.com"), "main") == _SHA

    order = (admit, resolve_file) if package_first else (resolve_file, admit)
    with (
        patch.dict(os.environ, {}, clear=True),
        _http(return_value=_response(500)),
        patch("apm_cli.utils.git_env.git_remote_refs", return_value=_listing()) as ls_remote,
        invocation_scope(),
    ):
        for step in order:
            step()

    assert ls_remote.call_count == 1


# -- M3: GHE Cloud / GHES 5xx recovers through the one same-host listing ---------


@pytest.mark.parametrize(
    ("host", "env"),
    (("acme.ghe.com", {}), ("ghes.example.com", {"GITHUB_HOST": "ghes.example.com"})),
    ids=("ghe-cloud", "ghes"),
)
def test_enterprise_commits_api_5xx_recovers_through_one_listing(host: str, env) -> None:
    """D-a: a 5xx on the enterprise commits API lists the dependency's own Git host, once."""
    listed_hosts: list[str | None] = []

    def ls_remote(url: str, *, env: dict[str, str], options: tuple[str, ...]) -> MagicMock:
        listed_hosts.append(urlparse(url).hostname)
        return _listing()

    with (
        patch.dict(os.environ, env, clear=True),
        _http(return_value=_response(503)) as get,
        patch("apm_cli.utils.git_env.git_remote_refs", side_effect=ls_remote),
        invocation_scope(),
    ):
        for path in ("rules/a.instructions.md", "rules/b.instructions.md"):
            downloader = GitHubPackageDownloader(auth_resolver=_resolver())
            assert downloader._resolve_commit_sha_for_ref(_file(host, path), "main") == _SHA
            assert not downloader.unresolved_commit_repositories()

    assert get.call_count == 2
    assert listed_hosts == [host]


# -- M4: replayed and pinned commits add no listing -----------------------------


def test_a_replayed_commit_only_looks_at_the_runs_listing() -> None:
    """A lockfile-replayed commit never lists to prove a tip: 0 ls-remote on an empty run."""
    from apm_cli.deps.git_reference_resolver import listed_origin_commits

    dep = _file("gitlab.com")
    with (
        patch.dict(os.environ, {}, clear=True),
        patch("apm_cli.utils.git_env.git_remote_refs", return_value=_listing()) as ls_remote,
        invocation_scope(),
    ):
        downloader = GitHubPackageDownloader(auth_resolver=_resolver())
        assert listed_origin_commits(dep, downloader._protocol_pref) == frozenset()
        assert ls_remote.call_count == 0
        assert downloader._refs.memoized_remote_refs(dep)
        assert downloader._refs.memoized_remote_refs(dep)
        assert listed_origin_commits(dep, downloader._protocol_pref) == {_SHA}
        assert ls_remote.call_count == 1
