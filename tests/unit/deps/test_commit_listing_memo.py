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
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import urlparse

import pytest

from apm_cli.core import invocation_memo as memo_module
from apm_cli.core.auth import AuthResolver
from apm_cli.core.invocation_memo import invocation_scope
from apm_cli.core.token_manager import GitHubTokenManager
from apm_cli.deps import git_reference_resolver as grr
from apm_cli.deps.github_downloader import GitHubPackageDownloader
from apm_cli.models.apm_package import DependencyReference

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise(
        "P-OWN-github-api-throttle-classification",
        "P-LAW-auth.credentials_isolated",
    ),
]

_SHA = "0123456789abcdef0123456789abcdef01234567"
_SECRET = "glpat-" + "ListingMemoSentinel".ljust(20, "0")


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


def _resolver(token: str | None = _SECRET) -> AuthResolver:
    manager = MagicMock(spec=GitHubTokenManager)
    manager.setup_environment.return_value = {}
    manager.get_token_for_purpose.return_value = token
    manager.resolve_credential_from_gh_cli.return_value = None
    manager.resolve_credential_from_git.return_value = None
    manager.resolve_git_helper_credential.return_value = None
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

    def ls_remote(
        url: str, *_patterns: str, env: dict[str, str], options: tuple[str, ...]
    ) -> MagicMock:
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

    resolver = _resolver()  # one AuthResolver per command, as install builds it

    def admit() -> None:
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        downloader._tiered_resolver = MagicMock()
        downloader._tiered_resolver.remotely_resolved.return_value = False
        admit_pinned_commit(downloader, package, None, resolved=resolved)

    def resolve_file() -> None:
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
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


_SYMREF_LISTING = f"ref: refs/heads/main\tHEAD\n{_SHA}\tHEAD\n{_SHA}\trefs/heads/main\n"


@pytest.mark.parametrize("token", (_SECRET, None), ids=("token", "no-token"))
@pytest.mark.parametrize("order", ("package-first", "file-first", "racing", "racing-file-first"))
def test_a_default_branch_package_and_a_throttled_file_of_one_origin_list_once(
    order: str, token: str | None
) -> None:
    """#6014 option D: a no-ref package (default branch from the listing) and a file
    whose commits API is throttled share one listing of their origin, in either order
    and when two workers resolve them at once, with or without a token."""
    import threading
    import time

    package = DependencyReference(repo_url="team/rules", host="gitlab.com")
    listing_started = threading.Event()

    def ls_remote(*_args: object, **_kwargs: object) -> MagicMock:
        listing_started.set()
        if order.startswith("racing"):
            time.sleep(0.3)  # still in flight when the other worker looks up
        return MagicMock(returncode=0, stdout=_SYMREF_LISTING, stderr="")

    resolver = _resolver(token)  # one AuthResolver per command, as install builds it
    answers: dict[str, object] = {}

    def resolve_package() -> None:
        if order == "racing-file-first":
            assert listing_started.wait(5)
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        answers["package"] = downloader.resolve_git_reference(package)

    def resolve_file() -> None:
        if order == "racing":
            assert listing_started.wait(5)
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        answers["file"] = downloader._resolve_commit_sha_for_ref(_file("gitlab.com"), "main")

    steps = (
        (resolve_file, resolve_package)
        if order == "file-first"
        else (
            resolve_package,
            resolve_file,
        )
    )
    with (
        patch.dict(os.environ, {}, clear=True),
        _http(return_value=_response(429)),
        patch("apm_cli.utils.git_env.git_remote_refs", side_effect=ls_remote) as listing,
        invocation_scope(),
    ):
        if order.startswith("racing"):
            workers = [threading.Thread(target=step) for step in steps]
            for worker in workers:
                worker.start()
            for worker in workers:
                worker.join(30)
        else:
            for step in steps:
                step()

    assert answers["file"] == _SHA
    assert answers["package"].resolved_commit == _SHA
    assert answers["package"].ref_name == "main"
    assert listing.call_count == 1


def test_a_credentialed_lookup_waiting_on_the_origin_reads_the_credential_free_listing() -> None:
    """AUD R86b race: a credentialed lookup that missed the credential-free entry,
    then waited on the origin lock while that listing ran, reads it afterwards: no
    second listing and no credential presented."""
    import threading

    from apm_cli.core.invocation_memo import invocation_memo
    from apm_cli.deps.git_reference_resolver import (
        _HEAD_LISTING,
        _LISTING_MEMO,
        _listing_origin,
    )

    dep = DependencyReference(repo_url="team/rules", host="gitlab.com")
    listing_running = threading.Event()
    waiter_at_origin = threading.Event()
    envs: list[dict[str, str]] = []

    def ls_remote(*_args: object, env: dict[str, str], **_kwargs: object) -> MagicMock:
        envs.append(dict(env))
        listing_running.set()
        return MagicMock(returncode=0, stdout=_SYMREF_LISTING, stderr="")

    class _OriginLock:
        """The origin lock; the credentialed lookup enters only once the listing runs."""

        def __init__(self) -> None:
            self._lock = threading.RLock()

        def __enter__(self) -> _OriginLock:
            if threading.current_thread().name == "credentialed":
                waiter_at_origin.set()  # past its credential-free read, which missed
                assert listing_running.wait(5)
            self._lock.acquire()
            return self

        def __exit__(self, *_exc: object) -> None:
            self._lock.release()

    resolver = _resolver(_SECRET)
    answers: dict[str, object] = {}
    with (
        patch.dict(os.environ, {}, clear=True),
        patch("apm_cli.utils.git_env.git_remote_refs", side_effect=ls_remote) as listing,
        invocation_scope(),
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        refs = downloader._refs
        origin = (*_listing_origin(dep, refs._host._protocol_pref), _HEAD_LISTING)
        invocation_memo(_LISTING_MEMO)[("origin-lock", *origin)] = _OriginLock()

        def credentialed() -> None:
            answers["credentialed"] = refs._memoized_listing(dep, (_SECRET, None))

        def credential_free() -> None:
            assert waiter_at_origin.wait(5)
            answers["free"] = refs._memoized_listing(dep, (None, None))

        waiter = threading.Thread(target=credentialed, name="credentialed")
        waiter.start()
        lister = threading.Thread(target=credential_free, name="credential-free")
        lister.start()
        for worker in (lister, waiter):
            worker.join(30)

    assert listing.call_count == 1
    assert answers["credentialed"] is answers["free"]
    assert "authorization" not in "\n".join(envs[0].values()).lower()


# -- M3: GHE Cloud / GHES 5xx recovers through the one same-host listing ---------


@pytest.mark.parametrize(
    ("host", "env"),
    (("acme.ghe.com", {}), ("ghes.example.com", {"GITHUB_HOST": "ghes.example.com"})),
    ids=("ghe-cloud", "ghes"),
)
def test_enterprise_commits_api_5xx_recovers_through_one_listing(host: str, env) -> None:
    """D-a: a 5xx on the enterprise commits API lists the dependency's own Git host, once."""
    listed_hosts: list[str | None] = []

    def ls_remote(
        url: str, *_patterns: str, env: dict[str, str], options: tuple[str, ...]
    ) -> MagicMock:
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


# -- M1 (QL 19:20, regent): the memo keys the credential that PRODUCED a listing --
_TOKEN_A = "ghp_" + "ListingOwnerA".ljust(36, "0")
_TOKEN_B = "ghp_" + "ListingOwnerB".ljust(36, "0")
_SHA_A = "a" * 40
_SHA_B = "b" * 40
_SHA_PUBLIC = "c" * 40
_CHALLENGE = "fatal: could not read Username for 'https://github.com': terminal prompts disabled"


def _sender(env: dict[str, str]) -> str | None:
    """Which test token a git env presents (raw, Basic or bare base64), or None."""
    import base64

    joined = "\n".join(f"{k}={v}" for k, v in env.items())
    for name, token in (("A", _TOKEN_A), ("B", _TOKEN_B)):
        forms = {token, base64.b64encode(token.encode()).decode()}
        forms.update(
            base64.b64encode(f"{user}:{token}".encode()).decode()
            for user in ("x-access-token", "oauth2", "")
        )
        if any(form in joined for form in forms):
            return name
    return None


def _private_origin(public: bool = False):
    """``git ls-remote`` double: each token sees its own refs; anonymous is challenged."""
    seen: list[str | None] = []

    def ls_remote(
        url: str, *_patterns: str, env: dict[str, str], options: tuple[str, ...]
    ) -> MagicMock:
        who = _sender(env)
        seen.append(who)
        if who is None:
            if public:
                return _listing(_SHA_PUBLIC)
            return MagicMock(returncode=128, stdout="", stderr=_CHALLENGE)
        return _listing(_SHA_A if who == "A" else _SHA_B)

    return ls_remote, seen


def _github_file() -> DependencyReference:
    return DependencyReference(
        repo_url="acme/private", virtual_path="prompts/p.prompt.md", is_virtual=True
    )


def _resolve_as(token: str | None) -> str | None:
    downloader = GitHubPackageDownloader(auth_resolver=_resolver(token))
    return downloader._resolve_commit_sha_for_ref(_github_file(), "main")


@pytest.mark.parametrize(
    ("second", "expected"),
    ((None, None), (_TOKEN_B, _SHA_B)),
    ids=("A-then-anonymous", "A-then-B"),
)
def test_a_challenged_listing_never_answers_another_credential(second, expected) -> None:
    """A listing obtained with token A after a challenge serves only token A."""
    ls_remote, seen = _private_origin()
    with (
        patch.dict(os.environ, {}, clear=True),
        _http(return_value=_response(500)),
        patch("apm_cli.utils.git_env.git_remote_refs", side_effect=ls_remote),
        invocation_scope(),
    ):
        assert _resolve_as(_TOKEN_A) == _SHA_A
        first = list(seen)
        assert _resolve_as(second) == expected

    assert first == [None, "A"], first
    later = seen[len(first) :]
    # The second downloader ran its own chain: anonymous first, then its own token.
    assert later[0] is None, seen
    assert "A" not in later, seen


def _refs(token: str | None):
    return GitHubPackageDownloader(auth_resolver=_resolver(token))._refs


def _commits(listed) -> set[str]:
    return {r.commit_sha for r in listed}


def test_a_token_lookup_reuses_a_successful_anonymous_listing() -> None:
    """R86b cell 1: anonymous OK, then token A: one listing, A reads the anonymous refs."""
    ls_remote, seen = _private_origin(public=True)
    file = _github_file()
    with (
        patch.dict(os.environ, {}, clear=True),
        patch("apm_cli.utils.git_env.git_remote_refs", side_effect=ls_remote),
        invocation_scope(),
    ):
        assert _commits(_refs(None).memoized_remote_refs(file)) == {_SHA_PUBLIC}
        assert _commits(_refs(_TOKEN_A)._memoized_listing(file, (_TOKEN_A, None))) == {_SHA_PUBLIC}

    assert seen == [None], seen


def test_a_failed_anonymous_listing_is_never_reused_and_never_upgraded() -> None:
    """R86b cell 2: anonymous FAILED, then token A lists under A only; anonymous never reads it."""
    ls_remote, seen = _private_origin()
    file = _github_file()
    with (
        patch.dict(os.environ, {}, clear=True),
        patch("apm_cli.utils.git_env.git_remote_refs", side_effect=ls_remote),
        invocation_scope(),
    ):
        with pytest.raises(RuntimeError):
            _refs(None).memoized_remote_refs(file)
        assert _commits(_refs(_TOKEN_A)._memoized_listing(file, (_TOKEN_A, None))) == {_SHA_A}
        with pytest.raises(RuntimeError):
            _refs(None).memoized_remote_refs(file)

    assert seen == [None, "A", None], seen


def test_an_anonymous_lookup_never_reads_a_token_listing() -> None:
    """R86b cell 3: token A first, then anonymous: anonymous lists its own refs."""
    ls_remote, seen = _private_origin(public=True)
    file = _github_file()
    with (
        patch.dict(os.environ, {}, clear=True),
        patch("apm_cli.utils.git_env.git_remote_refs", side_effect=ls_remote),
        invocation_scope(),
    ):
        assert _commits(_refs(_TOKEN_A)._memoized_listing(file, (_TOKEN_A, None))) == {_SHA_A}
        assert _commits(_refs(None).memoized_remote_refs(file)) == {_SHA_PUBLIC}
        assert _commits(_refs(_TOKEN_A)._memoized_listing(file, (_TOKEN_A, None))) == {_SHA_A}

    assert seen == ["A", None], seen


def test_an_anonymous_answer_is_shared_by_every_anonymous_first_chain() -> None:
    """A genuinely anonymous listing answers every chain, with or without a token: 1 listing."""
    ls_remote, seen = _private_origin(public=True)
    with (
        patch.dict(os.environ, {}, clear=True),
        _http(return_value=_response(500)),
        patch("apm_cli.utils.git_env.git_remote_refs", side_effect=ls_remote),
        invocation_scope(),
    ):
        assert _resolve_as(None) == _SHA_PUBLIC
        assert _resolve_as(_TOKEN_A) == _SHA_PUBLIC

    assert seen == [None], seen


# -- QL 20:10 budget threads: a chain reuses what it would present itself ---------


def test_a_challenged_listing_is_reused_by_the_same_token() -> None:
    """(a) Private github.com, A after a challenge, then the same A: 1 listing."""
    ls_remote, seen = _private_origin()
    resolver = _resolver(_TOKEN_A)
    with (
        patch.dict(os.environ, {}, clear=True),
        patch("apm_cli.utils.git_env.git_remote_refs", side_effect=ls_remote),
        invocation_scope(),
    ):
        for _ in range(2):
            refs = GitHubPackageDownloader(auth_resolver=resolver)._refs
            assert _commits(refs.memoized_remote_refs(_github_file())) == {_SHA_A}

    assert seen == [None, "A"], seen


def test_two_files_of_a_private_repository_list_once_with_one_token() -> None:
    """(c) Two files, one token, a challenged listing: 1 listing, both lock A's commit."""
    ls_remote, seen = _private_origin()
    resolver = _resolver(_TOKEN_A)
    files = [
        DependencyReference(repo_url="acme/private", virtual_path=path, is_virtual=True)
        for path in ("prompts/a.prompt.md", "prompts/b.prompt.md")
    ]
    with (
        patch.dict(os.environ, {}, clear=True),
        _http(return_value=_response(500)),
        patch("apm_cli.utils.git_env.git_remote_refs", side_effect=ls_remote),
        invocation_scope(),
    ):
        for file in files:
            downloader = GitHubPackageDownloader(auth_resolver=resolver)
            assert downloader._resolve_commit_sha_for_ref(file, "main") == _SHA_A

    assert seen == [None, "A"], seen


def test_an_ssh_rewritten_origin_lists_once() -> None:
    """(b) ``url.git@github.com:.insteadOf=https://github.com/``: 2 lookups, 1 SSH listing."""
    urls: list[str] = []

    def ls_remote(
        url: str, *_patterns: str, env: dict[str, str], options: tuple[str, ...]
    ) -> MagicMock:
        urls.append(url)
        return _listing()

    rewrite = {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "url.git@github.com:.insteadOf",
        "GIT_CONFIG_VALUE_0": "https://github.com/",
    }
    with (
        patch.dict(os.environ, rewrite, clear=True),
        patch("apm_cli.utils.git_env.git_remote_refs", side_effect=ls_remote),
        invocation_scope(),
    ):
        for _ in range(2):
            refs = GitHubPackageDownloader(auth_resolver=_resolver(None))._refs
            assert _commits(refs.memoized_remote_refs(_github_file())) == {_SHA}

    assert len(urls) == 1, urls


def test_an_azure_devops_chain_lists_once_from_one_starting_credential() -> None:
    """(c) ADO: the PAT is refused, the bearer lists; a second lookup reuses it: 1 success."""
    bearer = "eyJ" + "ListingMemoBearer".ljust(120, "x")
    provider = MagicMock()
    provider.is_available.return_value = True
    provider.get_bearer_token.return_value = bearer
    calls: list[bool] = []

    def ls_remote(
        url: str, *_patterns: str, env: dict[str, str], options: tuple[str, ...]
    ) -> MagicMock:
        joined = "\n".join(f"{k}={v}" for k, v in env.items())
        ok = bearer in joined or "Bearer" in joined
        calls.append(ok)
        if ok:
            return _listing()
        return MagicMock(returncode=128, stdout="", stderr="fatal: Authentication failed")

    resolver = _resolver("stale-ado-pat")
    dep = DependencyReference.parse("dev.azure.com/org/project/_git/rules/rules/a.instructions.md")
    with (
        patch.dict(os.environ, {}, clear=True),
        patch("apm_cli.core.azure_cli.get_bearer_provider", return_value=provider),
        patch("apm_cli.utils.git_env.git_remote_refs", side_effect=ls_remote),
        invocation_scope(),
    ):
        for _ in range(2):
            refs = GitHubPackageDownloader(auth_resolver=resolver)._refs
            assert _commits(refs.memoized_remote_refs(dep)) == {_SHA}

    assert calls.count(True) == 1, calls


# -- #5672 (R152): keying the memo never resolves a credential ------------------


def test_the_memo_key_never_resolves_a_credential() -> None:
    """A GHES baseline lookup is keyed without resolving; once the auth cache
    holds the dependency's credential, it names the entry without a new lookup."""
    manager = MagicMock(spec=GitHubTokenManager)
    manager.setup_environment.return_value = {}
    manager.get_token_for_purpose.return_value = _TOKEN_A
    manager.resolve_credential_from_gh_cli.return_value = None
    manager.resolve_credential_from_git.return_value = None
    dep = DependencyReference(repo_url="acme/private", host="ghes.example.com")

    def resolutions() -> int:
        return (
            sum(
                1
                for c in manager.get_token_for_purpose.call_args_list
                if len(c.args) < 2  # the downloader's env snapshot passes env
            )
            + manager.resolve_credential_from_gh_cli.call_count
            + manager.resolve_credential_from_git.call_count
        )

    with patch.dict(os.environ, {"GITHUB_HOST": "ghes.example.com"}, clear=True):
        resolver = AuthResolver(token_manager=manager)
        refs = GitHubPackageDownloader(auth_resolver=resolver)._refs
        identity, chained = refs._credential_identity(dep, None)
        assert (identity, chained) == ("pending", True)
        assert resolutions() == 0
        resolver.resolve_for_dep(dep)  # the listing's own plan resolves it
        resolved = resolutions()
        identity, _chained = refs._credential_identity(dep, None)
        assert identity.startswith("token:") and _TOKEN_A not in identity
        assert resolutions() == resolved


# -- QL bar (3): the R86b race for both memo callers (Gate B) -----------------

_RACE_PUBLIC = "c" * 40
_RACE_PRIVATE = "a" * 40


def _race_symref(sha: str) -> MagicMock:
    stdout = f"ref: refs/heads/main\tHEAD\n{sha}\tHEAD\n{sha}\trefs/heads/main\n"
    return MagicMock(returncode=0, stdout=stdout, stderr="")


def _file_path():
    file = _github_file()
    return (
        lambda: {r.commit_sha for r in _refs(None).memoized_remote_refs(file)},
        lambda: {r.commit_sha for r in _refs(_TOKEN_A)._memoized_listing(file, (_TOKEN_A, None))},
        {_RACE_PUBLIC},
    )


def _default_branch_path():
    package = DependencyReference(repo_url="team/rules", host="gitlab.com")
    return (
        lambda: _refs(None)._listed_default_branch(package),
        lambda: _refs(_TOKEN_A)._listed_default_branch(package),
        ("main", _RACE_PUBLIC),
    )


@pytest.mark.parametrize("path", (_file_path, _default_branch_path), ids=("file", "default-branch"))
def test_a_token_lookup_waiting_on_the_origin_reuses_the_anonymous_listing_stored_meanwhile(path):
    anonymous_lookup, token_lookup, public_answer = path()
    seen: list[str | None] = []

    def ls_remote(url, *_patterns, env, options):
        who = _sender(env)
        seen.append(who)
        return _race_symref(_RACE_PUBLIC if who is None else _RACE_PRIVATE)

    token_thread: dict[str, int] = {}
    answers: dict[str, object] = {}
    errors: list[BaseException] = []

    def run(name, lookup):
        def body():
            if name == "token":
                token_thread["id"] = threading.get_ident()
            try:
                answers[name] = lookup()
            except BaseException as exc:  # surfaced below
                errors.append(exc)

        return threading.Thread(target=body)

    anonymous = run("anonymous", anonymous_lookup)

    class GatedOriginLock:
        """The run's per-origin RLock; the token lookup's first entry lets the
        anonymous lookup take it first, after the token lookup's pre-lock reads."""

        fired = False

        def __init__(self) -> None:
            self.inner = threading.RLock()

        def acquire(self, *args, **kwargs):
            if not GatedOriginLock.fired and threading.get_ident() == token_thread.get("id"):
                GatedOriginLock.fired = True
                anonymous.start()
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    if not self.inner.acquire(blocking=False):
                        break  # the anonymous lookup holds the origin lock
                    self.inner.release()
                    time.sleep(0.001)
                else:
                    raise AssertionError("the anonymous lookup never took the origin lock")
            return self.inner.acquire(*args, **kwargs)

        def release(self) -> None:
            self.inner.release()

        def __enter__(self):
            self.acquire()
            return self

        def __exit__(self, *exc) -> None:
            self.release()

    class Interleaving(dict):
        def setdefault(self, key, default=None):
            if isinstance(key, tuple) and key and key[0] == "origin-lock" and key not in self:
                default = GatedOriginLock()
            return super().setdefault(key, default)

    with (
        patch.dict(os.environ, {}, clear=True),
        patch("apm_cli.utils.git_env.git_remote_refs", side_effect=ls_remote),
        invocation_scope(),
    ):
        memo_module._memos[grr._LISTING_MEMO] = Interleaving()
        token = run("token", token_lookup)
        token.start()
        token.join(30)
        anonymous.join(30)

    assert not errors, errors
    assert GatedOriginLock.fired
    assert answers["anonymous"] == public_answer
    assert answers["token"] == public_answer
    assert seen == [None], seen  # one listing, no credential presented


def test_concurrent_callers_of_one_key_compute_it_once() -> None:
    """VerdictStage.remember is computed once per attempt even under parallel workers:
    a caller that finds the key in flight waits for it (the update journey's git.config
    count was 7 or 8 when four workers raced the includeIf probe, #6839)."""
    from apm_cli.cache.commit_reachability import VerdictStage

    stage = VerdictStage()
    calls: list[int] = []
    start = threading.Barrier(8, timeout=10)  # a missing worker breaks it, never hangs

    def compute() -> str:
        calls.append(1)
        time.sleep(0.05)
        return "value"

    def worker(out: list[str]) -> None:
        start.wait()
        out.append(stage.remember("key", compute))

    results: list[str] = []
    threads = [threading.Thread(target=worker, args=(results,), daemon=True) for _ in range(8)]
    for thread in threads:
        thread.start()
    deadline = time.monotonic() + 30  # one budget for all joins, never an unbounded wait
    for thread in threads:
        thread.join(max(0.0, deadline - time.monotonic()))

    assert not [t.name for t in threads if t.is_alive()], "a worker never returned"
    assert results == ["value"] * 8
    assert len(calls) == 1, len(calls)
