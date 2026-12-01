"""Unit tests for SHA resolution on single-file (virtual) dependencies.

Workstream A1: ``download_virtual_file_package`` must populate
``PackageInfo.resolved_reference`` with the resolved 40-char commit SHA
on success. A declared ref is fetched by its admitted commit and an
unresolvable declared ref refuses the install; an undeclared ref (the
default branch) falls back to ``None`` on any lookup failure.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from apm_cli.cache.commit_reachability import CommitNotReachableError
from apm_cli.deps.git_file_transport import GitFileFetchResult
from apm_cli.deps.github_downloader import GitHubPackageDownloader
from apm_cli.deps.github_rate_limit import GitHubThrottle, GitHubThrottleError
from apm_cli.models.apm_package import DependencyReference, GitReferenceType

pytestmark = pytest.mark.component


def _make_virtual_file_dep(
    repo_url: str = "owner/repo",
    vpath: str = "prompts/test.prompt.md",
    ref: str | None = "main",
    host: str | None = None,
) -> DependencyReference:
    return DependencyReference(
        repo_url=repo_url,
        host=host,
        reference=ref,
        virtual_path=vpath,
        is_virtual=True,
    )


def _fake_response(status_code: int, text: str = "") -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.text = text
    return resp


def _file_content(body: str = "# Test prompt\n") -> bytes:
    return f"---\ndescription: Test\n---\n\n{body}".encode()


@pytest.fixture(autouse=True)
def _isolated_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep reachability markers out of the developer's cache, and see only scripted refs.

    The cells script ``git ls-remote``. An install attempt another test left
    open would answer ``owner/repo`` from its listing memo, and the in-process
    anonymous listing would ask the real github.com first.
    """
    monkeypatch.setenv("APM_CACHE_DIR", str(tmp_path / "cache"))
    from apm_cli.cache.commit_reachability import open_verdict_stage

    open_verdict_stage().discard()  # closes any attempt another test left open
    monkeypatch.setattr(
        "apm_cli.deps.anonymous_ref_listing.list_refs_anonymously", lambda *a, **k: None
    )


def _assert_installed(root: Path, marker: str = "Test prompt") -> None:
    """The virtual package on disk holds the fetched file's bytes."""
    deployed = list(root.rglob("*.prompt.md"))
    assert len(deployed) == 1, deployed
    assert marker.encode() in deployed[0].read_bytes()


def _ls_remote(stdout: str, returncode: int = 0) -> MagicMock:
    return MagicMock(returncode=returncode, stdout=stdout, stderr="")


@pytest.fixture
def downloader() -> GitHubPackageDownloader:
    """A GitHubPackageDownloader with a stub auth resolver (no token)."""
    auth = MagicMock()
    ctx = MagicMock()
    ctx.token = None
    auth.resolve.return_value = ctx
    return GitHubPackageDownloader(auth_resolver=auth)


# ---------------------------------------------------------------------------
# A1 -- happy path: SHA resolved and propagated
# ---------------------------------------------------------------------------


class TestSingleFileShaResolution:
    SHA = "0123456789abcdef0123456789abcdef01234567"

    def test_resolved_sha_lands_on_package_info(
        self, tmp_path: Path, downloader: GitHubPackageDownloader
    ) -> None:
        dep = _make_virtual_file_dep()

        listing = _ls_remote(f"{self.SHA}\trefs/heads/main\n{'f' * 40}\trefs/tags/heads/main\n")
        with (
            patch.object(downloader._strategies, "resilient_get") as mock_get,
            patch.object(downloader._strategies, "download_github_file") as mock_dl,
            patch("apm_cli.utils.git_env.git_remote_refs", return_value=listing),
        ):
            mock_dl.return_value = _file_content()
            pkg_info = downloader.download_virtual_file_package(dep, tmp_path / "vpkg")

        # A branch name resolves from the exact ref listing, not the commits API.
        assert mock_get.call_count == 0

        rr = pkg_info.resolved_reference
        assert rr is not None
        assert rr.resolved_commit == self.SHA
        assert rr.ref_name == "main"
        assert rr.ref_type == GitReferenceType.BRANCH
        # The file is fetched by the admitted commit, not by the ref name.
        assert mock_dl.call_args.kwargs["ref"] == self.SHA

    def test_explicit_sha_ref_is_preserved_without_extra_call(
        self, tmp_path: Path, downloader: GitHubPackageDownloader
    ) -> None:
        # If the user passes a 40-char SHA as the ref, the resolver short
        # circuits and does NOT need an HTTP round-trip.
        dep = _make_virtual_file_dep(ref=self.SHA)

        with (
            patch.object(downloader._strategies, "resilient_get") as mock_get,
            patch.object(downloader._strategies, "download_github_file") as mock_dl,
        ):
            mock_get.return_value = _fake_response(200, self.SHA)
            mock_dl.return_value = _file_content()
            pkg_info = downloader.download_virtual_file_package(dep, tmp_path / "vpkg")

        # No call to the commits API -- the SHA is already resolved.
        assert mock_get.call_count == 0
        rr = pkg_info.resolved_reference
        assert rr.resolved_commit == self.SHA
        assert rr.ref_type == GitReferenceType.COMMIT

    def test_sparse_throttle_fallback_fetches_the_resolved_commit(
        self, tmp_path: Path, downloader: GitHubPackageDownloader
    ) -> None:
        """#5583: the fallback fetches the resolved commit, which the lock records."""
        dep = _make_virtual_file_dep(ref=None)
        throttle = GitHubThrottleError(GitHubThrottle(429, "http-429"), "github.com")

        with (
            patch.object(downloader._refs, "resolve_commit_sha_for_ref", return_value=self.SHA),
            patch.object(downloader._strategies, "download_github_file", side_effect=throttle),
            patch.object(
                downloader._strategies,
                "download_github_file_via_throttle_fallback",
                return_value=GitFileFetchResult(_file_content(), self.SHA),
            ) as fallback,
        ):
            pkg_info = downloader.download_virtual_file_package(dep, tmp_path / "vpkg")

        assert pkg_info.resolved_reference is not None
        assert pkg_info.resolved_reference.resolved_commit == self.SHA
        fallback.assert_called_once_with(dep, dep.virtual_path, self.SHA, throttle)
        _assert_installed(tmp_path / "vpkg")

    def test_sparse_throttle_fallback_on_another_commit_is_refused(
        self, tmp_path: Path, downloader: GitHubPackageDownloader
    ) -> None:
        """#5583: a fallback that lands elsewhere never relabels the lock row."""
        dep = _make_virtual_file_dep(ref=None)
        throttle = GitHubThrottleError(GitHubThrottle(429, "http-429"), "github.com")

        with (
            patch.object(downloader._refs, "resolve_commit_sha_for_ref", return_value=self.SHA),
            patch.object(downloader._strategies, "download_github_file", side_effect=throttle),
            patch.object(
                downloader._strategies,
                "download_github_file_via_throttle_fallback",
                return_value=GitFileFetchResult(_file_content(), "f" * 40),
            ),
            pytest.raises(RuntimeError, match="not the resolved commit"),
        ):
            downloader.download_virtual_file_package(dep, tmp_path / "vpkg")

        assert not (tmp_path / "vpkg").exists()

    def test_unresolved_default_branch_is_refused_without_a_fetch(
        self, tmp_path: Path, downloader: GitHubPackageDownloader
    ) -> None:
        """D1: a default branch that resolves to no commit is never fetched by name."""
        dep = _make_virtual_file_dep(ref=None)

        with (
            patch.object(downloader._refs, "resolve_commit_sha_for_ref", return_value=None),
            patch.object(downloader._strategies, "download_github_file") as fetch,
            patch.object(
                downloader._strategies, "download_github_file_via_throttle_fallback"
            ) as fallback,
            pytest.raises(CommitNotReachableError, match="cannot be locked"),
        ):
            downloader.download_virtual_file_package(dep, tmp_path / "vpkg")

        fetch.assert_not_called()
        fallback.assert_not_called()
        assert not (tmp_path / "vpkg").exists()

    def test_unpinned_file_is_fetched_at_its_resolved_commit(
        self, tmp_path: Path, downloader: GitHubPackageDownloader
    ) -> None:
        """#5583: the branch moves after resolution; the bytes are the resolved commit's."""
        dep = _make_virtual_file_dep(ref=None)

        def serve(_dep, _path, ref="main", **_kwargs):
            return _file_content("resolved" if ref == self.SHA else "moved")

        with (
            patch.object(downloader._strategies, "resilient_get") as mock_get,
            patch.object(downloader._strategies, "download_github_file", side_effect=serve) as dl,
        ):
            mock_get.return_value = _fake_response(200, self.SHA)
            pkg_info = downloader.download_virtual_file_package(dep, tmp_path / "vpkg")

        assert [c.kwargs["ref"] for c in dl.call_args_list] == [self.SHA]
        assert pkg_info.resolved_reference.resolved_commit == self.SHA
        installed = next((tmp_path / "vpkg").rglob("*.prompt.md")).read_bytes()
        assert b"resolved" in installed

    def test_throttle_fallback_fetches_the_admitted_commit(
        self, tmp_path: Path, downloader: GitHubPackageDownloader
    ) -> None:
        dep = _make_virtual_file_dep(ref="v1")
        throttle = GitHubThrottleError(GitHubThrottle(429, "http-429"), "github.com")

        with (
            patch(
                "apm_cli.utils.git_env.git_remote_refs",
                return_value=_ls_remote(f"{self.SHA}\trefs/tags/v1\n"),
            ),
            patch.object(downloader._strategies, "download_github_file", side_effect=throttle),
            patch.object(
                downloader._strategies,
                "download_github_file_via_throttle_fallback",
                return_value=GitFileFetchResult(_file_content(), self.SHA),
            ) as fallback,
        ):
            downloader.download_virtual_file_package(dep, tmp_path / "vpkg")

        fallback.assert_called_once_with(dep, dep.virtual_path, self.SHA, throttle)
        assert any((tmp_path / "vpkg").rglob("*.prompt.md"))


# ---------------------------------------------------------------------------
# A1 -- error/fallback paths (an undeclared ref must NOT fail the install)
# ---------------------------------------------------------------------------


class TestShaResolutionFallback:
    @pytest.mark.parametrize(
        ("answer", "listing"),
        [
            (_fake_response(404, "Not Found"), 128),
            (ConnectionError("boom"), 0),
        ],
        ids=["404-recorded", "unclassified-error-unrecorded"],
    )
    def test_no_commit_refuses_the_file_and_names_it(
        self, tmp_path: Path, downloader: GitHubPackageDownloader, answer, listing
    ) -> None:
        """D1: recorded or not, an unresolved default branch exits without a fetch or a row."""
        dep = _make_virtual_file_dep(ref=None)

        with (
            patch.object(downloader._strategies, "resilient_get") as mock_get,
            patch.object(downloader._strategies, "download_github_file") as mock_dl,
            patch(
                "apm_cli.utils.git_env.git_remote_refs",
                return_value=_ls_remote("", returncode=listing or 128),
            ),
            pytest.raises(CommitNotReachableError) as refused,
        ):
            if isinstance(answer, Exception):
                mock_get.side_effect = answer
            else:
                mock_get.return_value = answer
            downloader.download_virtual_file_package(dep, tmp_path / "vpkg")

        assert "owner/repo/prompts/test.prompt.md" in str(refused.value)
        mock_dl.assert_not_called()
        assert not (tmp_path / "vpkg").exists()

    def test_unexpected_body_shape_resolves_through_the_listing(
        self, tmp_path: Path, downloader: GitHubPackageDownloader
    ) -> None:
        # If the API returns a JSON blob (Accept negotiation failed for some
        # reason), we should NOT mistake the body for a SHA.
        # R63 (regent 14:42): an unreadable answer falls back to the origin's
        # listing; supersedes "swallowed to None".
        dep = _make_virtual_file_dep(ref=None)
        sha = "0123456789abcdef0123456789abcdef01234567"

        with (
            patch.object(downloader._strategies, "resilient_get") as mock_get,
            patch.object(downloader._strategies, "download_github_file") as mock_dl,
            patch(
                "apm_cli.utils.git_env.git_remote_refs",
                return_value=_ls_remote(
                    f"ref: refs/heads/main\tHEAD\n{sha}\tHEAD\n{sha}\trefs/heads/main\n"
                ),
            ) as ls_remote,
        ):
            mock_get.return_value = _fake_response(200, '{"sha": "...."}')
            mock_dl.return_value = _file_content()
            pkg_info = downloader.download_virtual_file_package(dep, tmp_path / "vpkg")

        rr = pkg_info.resolved_reference
        assert rr.resolved_commit == sha
        assert ls_remote.call_count == 1

    def test_artifactory_dep_falls_back_to_ref_name_only(
        self, tmp_path: Path, downloader: GitHubPackageDownloader
    ) -> None:
        # An Artifactory-hosted dep should never trigger the commits API
        # call (no equivalent endpoint we want to depend on).
        dep = DependencyReference(
            repo_url="owner/repo",
            host="artifactory.example.com",
            artifactory_prefix="api/vcs/git",
            reference="main",
            virtual_path="prompts/p.prompt.md",
            is_virtual=True,
        )

        with (
            patch.object(downloader._strategies, "resilient_get") as mock_get,
            patch.object(downloader._strategies, "download_github_file") as mock_dl,
            patch.object(downloader, "download_raw_file", return_value=_file_content()),
        ):
            mock_get.return_value = _fake_response(200, "f" * 40)
            mock_dl.return_value = _file_content()
            pkg_info = downloader.download_virtual_file_package(dep, tmp_path / "vpkg")

        # No commits API call attempted.
        assert mock_get.call_count == 0
        rr = pkg_info.resolved_reference
        assert rr is not None
        assert rr.resolved_commit is None
        assert rr.ref_name == "main"


# ---------------------------------------------------------------------------
# Declared refs: admitted exactly, fail closed
# ---------------------------------------------------------------------------


class TestAdoUnpinnedFileByCommit:
    SHA = "0123456789abcdef0123456789abcdef01234567"

    def test_unpinned_ado_file_is_fetched_as_a_commit_version(self, tmp_path: Path) -> None:
        """#5583 on Azure DevOps: the items request names the commit, typed as a commit."""
        from urllib.parse import parse_qs, urlsplit

        auth = MagicMock()
        auth.http_authorization_headers.return_value = {}
        auth.try_with_fallback.side_effect = lambda _host, op, **_kw: op(None, {})
        downloader = GitHubPackageDownloader(auth_resolver=auth)
        dep = DependencyReference.parse("dev.azure.com/contoso/proj/repo/prompts/test.prompt.md")
        assert dep.reference is None

        with (
            patch.object(downloader._refs, "resolve_commit_sha_for_ref", return_value=self.SHA),
            patch.object(downloader, "_resilient_get") as get,
        ):
            get.return_value = MagicMock(status_code=200, content=_file_content())
            pkg_info = downloader.download_virtual_file_package(dep, tmp_path / "vpkg")

        query = parse_qs(urlsplit(get.call_args.args[0]).query)
        assert query["versionDescriptor.version"] == [self.SHA]
        assert query["versionDescriptor.versionType"] == ["commit"]
        assert pkg_info.resolved_reference.resolved_commit == self.SHA
        # The existing ADO chain only: no new credential source for the commit fetch.
        assert auth.try_with_fallback.call_count == 1
        auth.resolve_for_dep.assert_not_called()
        auth.resolve.assert_not_called()
        _assert_installed(tmp_path / "vpkg")


_HOST_SPECS = {
    "github": "owner/repo/prompts/test.prompt.md",
    "ghe-cloud": "acme.ghe.com/owner/repo/prompts/test.prompt.md",
    "ghes": "git.corp.example/owner/repo/prompts/test.prompt.md",
    "gitlab": "gitlab.com/owner/repo/prompts/test.prompt.md",
    "generic": "git.example.org/owner/repo/prompts/test.prompt.md",
    "ado": "dev.azure.com/contoso/proj/repo/prompts/test.prompt.md",
    "ado-declared-branch": "dev.azure.com/contoso/proj/repo/prompts/test.prompt.md#dev",
    "ssh": {"git": "git@github.com:owner/repo.git", "path": "prompts/test.prompt.md"},
}


class TestFetchAtResolvedCommitOnEveryHost:
    """X3 (#5583): every host and transport fetches the file at the commit it records."""

    SHA = "89abcdef0123456789abcdef0123456789abcdef"

    @pytest.mark.parametrize("spec", _HOST_SPECS.values(), ids=_HOST_SPECS.keys())
    def test_fetch_ref_is_the_locked_commit(
        self, tmp_path: Path, downloader: GitHubPackageDownloader, spec
    ) -> None:
        dep = (
            DependencyReference.parse_from_dict(spec)
            if isinstance(spec, dict)
            else DependencyReference.parse(spec)
        )

        with (
            patch.object(downloader._refs, "resolve_commit_sha_for_ref", return_value=self.SHA),
            patch.object(downloader, "download_raw_file", return_value=_file_content()) as fetch,
        ):
            pkg_info = downloader.download_virtual_file_package(dep, tmp_path / "vpkg")

        assert fetch.call_args.args[2] == self.SHA
        assert pkg_info.resolved_reference.resolved_commit == self.SHA
        _assert_installed(tmp_path / "vpkg")


def _assert_verbose_names_ref(lines: list[str], ref: str) -> None:
    """``--verbose`` validation output names the ref the probe used, and only that ref."""
    assert any(f'at ref "{ref}"' in line for line in lines), lines
    assert any(f"@{ref}" in line and "[+]" in line for line in lines), lines
    other = "main" if ref == "HEAD" else "HEAD"
    assert not any(f"@{other}" in line for line in lines), lines


def _assert_verbose_names_head(lines: list[str]) -> None:
    """``--verbose`` validation output names the default branch (HEAD), never ``main``."""
    _assert_verbose_names_ref(lines, "HEAD")


class TestUnpinnedResolvesTheDefaultBranch:
    """#5560: an unpinned file resolves the origin's default branch (HEAD), not ``main``."""

    SHA = "fedcba9876543210fedcba9876543210fedcba98"

    @staticmethod
    def _listing(branch: str, sha: str) -> MagicMock:
        return _ls_remote(
            f"ref: refs/heads/{branch}\tHEAD\n{sha}\tHEAD\n{sha}\trefs/heads/{branch}\n"
        )

    def _serve(self, branch: str):
        def serve(_dep, _path, ref="main", **_kwargs):
            if ref in (self.SHA, branch, "HEAD"):
                return _file_content(branch)
            raise RuntimeError(f"File not found at ref {ref!r}")

        return serve

    @pytest.mark.parametrize("branch", ["trunk", "main", "master"])
    def test_rest_path_resolves_head(
        self, tmp_path: Path, downloader: GitHubPackageDownloader, branch: str
    ) -> None:
        def commits(url, *_args, **_kwargs):
            if url.endswith("/commits/HEAD"):
                return _fake_response(200, self.SHA)
            return _fake_response(404, "Not Found")

        with (
            patch.object(downloader._strategies, "resilient_get", side_effect=commits) as api,
            patch.object(downloader._strategies, "download_github_file") as dl,
            patch(
                "apm_cli.utils.git_env.git_remote_refs",
                return_value=self._listing(branch, self.SHA),
            ),
        ):
            dl.side_effect = self._serve(branch)
            pkg_info = downloader.download_virtual_file_package(
                _make_virtual_file_dep(ref=None), tmp_path / "vpkg"
            )

        assert api.call_count == 1  # the happy path keeps one REST call
        assert pkg_info.resolved_reference.resolved_commit == self.SHA
        assert [c.kwargs["ref"] for c in dl.call_args_list] == [self.SHA]
        _assert_installed(tmp_path / "vpkg", marker=branch)

    @pytest.mark.parametrize("branch", ["trunk", "main", "master"])
    def test_ls_remote_fallback_resolves_the_head_symref(
        self, tmp_path: Path, downloader: GitHubPackageDownloader, branch: str
    ) -> None:
        with (
            patch.object(downloader._strategies, "resilient_get") as api,
            patch.object(downloader._strategies, "download_github_file") as dl,
            patch(
                "apm_cli.utils.git_env.git_remote_refs",
                return_value=self._listing(branch, self.SHA),
            ) as listing,
        ):
            api.side_effect = GitHubThrottleError(GitHubThrottle(429, "http-429"), "github.com")
            dl.side_effect = self._serve(branch)
            pkg_info = downloader.download_virtual_file_package(
                _make_virtual_file_dep(ref=None), tmp_path / "vpkg"
            )

        assert pkg_info.resolved_reference.resolved_commit == self.SHA
        assert [c.kwargs["ref"] for c in dl.call_args_list] == [self.SHA]
        assert listing.call_count == 1
        assert "--symref" in listing.call_args.kwargs["options"]
        _assert_installed(tmp_path / "vpkg", marker=branch)

    def test_unpinned_validation_probes_the_default_branch(
        self, downloader: GitHubPackageDownloader
    ) -> None:
        dep = _make_virtual_file_dep(ref=None)

        lines: list[str] = []
        with patch.object(downloader, "download_raw_file", side_effect=self._serve("trunk")):
            assert downloader.validate_virtual_package_exists(dep, verbose_callback=lines.append)

        _assert_verbose_names_head(lines)


class TestArtifactoryUnpinnedResolution:
    """Regent R103c: an unpinned Artifactory route asks the one owner; a single file on a
    proxy route fetches its origin's HEAD commit, any route that cannot answer names
    the branch it assumes."""

    SHA = "1234567890abcdef1234567890abcdef12345678"

    def test_explicit_route_names_its_branch_assumption(
        self, tmp_path: Path, downloader: GitHubPackageDownloader
    ) -> None:
        dep = DependencyReference(
            repo_url="owner/repo",
            host="artifactory.example.com",
            artifactory_prefix="api/vcs/git",
            reference=None,
            virtual_path="prompts/p.prompt.md",
            is_virtual=True,
        )

        with (
            patch.object(downloader._refs, "resolve_commit_sha_for_ref", return_value=None) as rc,
            patch.object(
                downloader, "_download_file_from_artifactory", return_value=_file_content()
            ) as fetch,
            patch("apm_cli.utils.console._rich_warning") as warn,
        ):
            pkg_info = downloader.download_virtual_file_package(dep, tmp_path / "vpkg")

        rc.assert_not_called()  # Artifactory exposes no HEAD: no request is added
        assert fetch.call_args.args[5] == "main"
        assert pkg_info.resolved_reference.resolved_commit is None
        warning = warn.call_args.args[0]
        assert "does not report the default branch" in warning and "'main'" in warning
        assert warn.call_args.kwargs["symbol"] == "warning"
        _assert_installed(tmp_path / "vpkg")

    def test_proxy_route_fetches_the_resolved_default_branch_commit(
        self, tmp_path: Path, downloader: GitHubPackageDownloader
    ) -> None:
        dep = _make_virtual_file_dep(ref=None)

        with (
            patch.object(
                downloader,
                "_parse_artifactory_base_url",
                return_value=("art.example.com", "api/vcs/github", "https"),
            ),
            patch.object(downloader, "_should_use_artifactory_proxy", return_value=True),
            patch.object(
                downloader._refs, "resolve_commit_sha_for_ref", return_value=self.SHA
            ) as rc,
            patch.object(
                downloader, "_download_file_from_artifactory", return_value=_file_content()
            ) as fetch,
            patch("apm_cli.utils.console._rich_warning") as warn,
        ):
            pkg_info = downloader.download_virtual_file_package(dep, tmp_path / "vpkg")

        assert rc.call_args.args[1] == "HEAD"
        assert fetch.call_args.args[5] == self.SHA
        assert pkg_info.resolved_reference.resolved_commit == self.SHA
        warn.assert_not_called()
        _assert_installed(tmp_path / "vpkg")


class TestArtifactoryUnpinnedValidation:
    """An unpinned Artifactory route validates what its download fetches (the named main)."""

    @pytest.mark.parametrize("route", ["explicit", "proxy"])
    def test_main_only_artifactory_route_validates(
        self, downloader: GitHubPackageDownloader, route: str
    ) -> None:
        if route == "explicit":
            dep = DependencyReference(
                repo_url="owner/repo",
                host="artifactory.example.com",
                artifactory_prefix="api/vcs/git",
                reference=None,
                virtual_path="prompts/p.prompt.md",
                is_virtual=True,
            )
        else:
            dep = _make_virtual_file_dep(ref=None)

        def serve(_dep, _path, ref="main", **_kwargs):
            if ref == "main":
                return _file_content()
            raise RuntimeError(f"File not found at ref {ref!r}")

        lines: list[str] = []
        with (
            patch.object(
                downloader,
                "_parse_artifactory_base_url",
                return_value=("art.example.com", "api/vcs/github", "https"),
            ),
            patch.object(downloader, "_should_use_artifactory_proxy", return_value=True),
            patch.object(downloader._refs, "resolve_commit_sha_for_ref", return_value=None),
            patch("apm_cli.utils.console._rich_warning"),
            patch.object(downloader, "download_raw_file", side_effect=serve),
        ):
            assert downloader.validate_virtual_package_exists(dep, verbose_callback=lines.append)

        _assert_verbose_names_ref(lines, "main")


class TestDeclaredRefAdmission:
    SHA = "0123456789abcdef0123456789abcdef01234567"

    def test_api_miss_falls_back_to_exact_ls_remote_tip(
        self, tmp_path: Path, downloader: GitHubPackageDownloader
    ) -> None:
        dep = _make_virtual_file_dep(ref="v1")
        listing = _ls_remote(f"{self.SHA}\trefs/tags/v1\n{'f' * 40}\trefs/pull/1/head\n")

        with (
            patch.object(downloader._strategies, "resilient_get") as mock_get,
            patch.object(downloader._strategies, "download_github_file") as mock_dl,
            patch("apm_cli.utils.git_env.git_remote_refs", return_value=listing),
        ):
            mock_get.return_value = _fake_response(404, "Not Found")
            mock_dl.return_value = _file_content()
            pkg_info = downloader.download_virtual_file_package(dep, tmp_path / "vpkg")

        assert pkg_info.resolved_reference.resolved_commit == self.SHA
        assert mock_dl.call_args.kwargs["ref"] == self.SHA
        assert any((tmp_path / "vpkg").rglob("*.prompt.md"))

    @pytest.mark.parametrize("ref", ["main", "pull/1/head"])
    def test_unresolvable_declared_ref_refuses_without_fetch(
        self, ref: str, tmp_path: Path, downloader: GitHubPackageDownloader
    ) -> None:
        from apm_cli.cache.commit_reachability import CommitNotReachableError

        dep = _make_virtual_file_dep(ref=ref)
        listing = _ls_remote(f"{'f' * 40}\trefs/pull/1/head\n")

        with (
            patch.object(downloader._strategies, "resilient_get") as mock_get,
            patch.object(downloader._strategies, "download_github_file") as mock_dl,
            patch("apm_cli.utils.git_env.git_remote_refs", return_value=listing),
            pytest.raises(CommitNotReachableError),
        ):
            mock_get.side_effect = ConnectionError("boom")
            downloader.download_virtual_file_package(dep, tmp_path / "vpkg")

        assert mock_dl.call_count == 0
        assert not (tmp_path / "vpkg").exists()


# ---------------------------------------------------------------------------
# Accepted residual: proxy (Artifactory) routes have no Git origin to admit
# against; the proxy's upstream configuration is the trust boundary. Pinned
# here so a change is deliberate.
# ---------------------------------------------------------------------------


class TestProxyRouteResidual:
    SHA = "0123456789abcdef0123456789abcdef01234567"

    @pytest.fixture(autouse=True)
    def _origin_contacts(self, monkeypatch: pytest.MonkeyPatch) -> list[str]:
        # Every admission contacts the origin through the clone transport plan.
        calls: list[str] = []
        monkeypatch.setattr(
            "apm_cli.deps.clone_engine.CloneEngine.execute",
            lambda _engine, base, *_args, **_kwargs: calls.append(base),
        )
        self.calls = calls
        return calls

    def test_a_commit_pinned_file_through_artifactory_installs_without_admission(
        self, tmp_path: Path, downloader: GitHubPackageDownloader
    ) -> None:
        dep = DependencyReference(
            repo_url="owner/repo",
            host="artifactory.example.com",
            artifactory_prefix="api/vcs/git",
            reference=self.SHA,
            virtual_path="prompts/p.prompt.md",
            is_virtual=True,
        )

        with patch.object(downloader, "download_raw_file", return_value=_file_content()) as raw:
            downloader.download_virtual_file_package(dep, tmp_path / "vpkg")

        assert raw.call_args.args[2] == self.SHA
        assert any((tmp_path / "vpkg").rglob("*.prompt.md"))
        assert self.calls == []

    def test_a_commit_pinned_package_through_artifactory_installs_without_admission(
        self, tmp_path: Path, downloader: GitHubPackageDownloader
    ) -> None:
        dep = DependencyReference(
            repo_url="owner/repo",
            host="artifactory.example.com",
            artifactory_prefix="api/vcs/git",
            reference=self.SHA,
        )
        target = tmp_path / "pkg"

        def _download(_orchestrator, _dep, path, **_kwargs):
            path.mkdir(parents=True)
            (path / "apm.yml").write_text("name: pkg\nversion: 1.0.0\n", encoding="utf-8")
            return MagicMock()

        with patch(
            "apm_cli.deps.artifactory_orchestrator.ArtifactoryOrchestrator.download_package",
            autospec=True,
            side_effect=_download,
        ):
            downloader.download_package(dep, target)

        assert (target / "apm.yml").is_file()
        assert self.calls == []
