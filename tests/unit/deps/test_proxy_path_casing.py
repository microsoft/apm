"""A registry proxy's case-sensitive path never strands a case-insensitive identity (#5984).

Drives ``ArtifactoryOrchestrator.download_package`` through the real
``DownloadDelegate`` against a fake proxy that publishes one package under its
lowercase path, as publishers commonly do, and records every request.
"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from urllib.parse import urlparse

import pytest
import requests

from apm_cli.deps.artifactory_orchestrator import ArtifactoryOrchestrator
from apm_cli.deps.download_strategies import DownloadDelegate
from apm_cli.models.dependency.reference import DependencyReference

pytestmark = [pytest.mark.component, pytest.mark.promise("P-OWN-artifactory-netrc-isolation")]

PROXY = ("art.example.com", "artifactory/github", "https")
PUBLISHED = "/artifactory/github/myorg/my-package/zip/refs/tags/"
LITERAL = "/artifactory/github/MyOrg/My-Package/zip/refs/tags/"
HEADERS = {"Authorization": "Bearer registry-token"}


def _zip(root: str, *, extra: bool = True) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.mkdir(f"{root}/")
        zf.writestr(f"{root}/apm.yml", "name: my-package\nversion: 1.0.0\n")
        zf.writestr(f"{root}/.apm/instructions/style.instructions.md", "Be brief.\n")
        zf.writestr(
            f"{root}/skills/review/SKILL.md",
            "---\nname: review\ndescription: Review a change.\n---\nReview it.\n",
        )
        if extra:
            zf.writestr(f"{root}/extra.md", "Only the lowercase archive has this.\n")
    return buf.getvalue()


class _Proxy:
    """A case-sensitive proxy that publishes ``myorg/my-package`` and logs requests."""

    def __init__(
        self, refuse: dict[str, int | None] | None = None, literal: bytes | None = None
    ) -> None:
        self.requests: list[tuple[str, str, dict]] = []
        self._refuse = refuse or {}
        # When set, the literal path also exists and serves this archive.
        self._literal = literal

    def get(self, url: str, *, headers: dict, **_kwargs) -> MagicMock:
        parsed = urlparse(url)
        self.requests.append((parsed.hostname, parsed.path, dict(headers)))
        resp = MagicMock()
        for marker, status in self._refuse.items():
            if marker in parsed.path:
                if status is None:
                    raise requests.ConnectionError("proxy unreachable")
                resp.status_code = status
                return resp
        archive, _, member = parsed.path.partition("!/")
        literal = self._literal is not None and archive.startswith(LITERAL)
        if archive.startswith(PUBLISHED) or literal:
            ref = archive.rsplit("/", 1)[-1]
            body = self._literal if literal else _zip(f"my-package-{ref}")
            if member:
                with zipfile.ZipFile(io.BytesIO(body)) as zf:
                    if member not in zf.namelist():
                        resp.status_code = 404
                        return resp
                    resp.content = zf.read(member)
                resp.status_code = 200
                return resp
            resp.status_code = 200
            resp.content = body
            resp.headers = {"Content-Length": str(len(body))}
            resp.iter_content.return_value = iter([body])
            return resp
        resp.status_code = 404
        return resp

    @property
    def paths(self) -> list[str]:
        return [path for _host, path, _headers in self.requests]


def _install(proxy: _Proxy, tmp_path: Path, repo_url: str, ref: str, **dep) -> Path:
    host = MagicMock()
    host._resilient_get.side_effect = proxy.get
    host.registry_config = SimpleNamespace(headers_for=lambda _scheme, _host: dict(HEADERS))
    orchestrator = ArtifactoryOrchestrator(DownloadDelegate(host))
    target = tmp_path / "pkg"
    orchestrator.download_package(
        DependencyReference(repo_url=repo_url, reference=ref, **dep), target, proxy_info=PROXY
    )
    return target


@pytest.fixture(autouse=True)
def _no_github_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GITHUB_HOST", raising=False)


@pytest.mark.parametrize("host", [None, "github.com", "acme.ghe.com"])
def test_a_differently_cased_github_dependency_installs_from_the_lowercase_path(
    tmp_path: Path, host: str | None
) -> None:
    proxy = _Proxy()
    ref = f"1.38.{len(host or '')}"
    target = _install(proxy, tmp_path, "MyOrg/My-Package", ref, host=host)

    assert (target / "apm.yml").read_text(encoding="utf-8").startswith("name: my-package")
    literal = [path for path in proxy.paths if "/MyOrg/My-Package/" in path]
    assert len(literal) == 5, "every literal layout is tried before the lowercase path"
    assert proxy.paths[: len(literal)] == literal
    assert proxy.paths[-1] == f"{PUBLISHED}{ref}"
    # Same proxy host and the same credential on every attempt; only owner/repo change.
    assert {(h, tuple(sorted(hd.items()))) for h, _p, hd in proxy.requests} == {
        ("art.example.com", tuple(sorted(HEADERS.items())))
    }


@pytest.mark.parametrize("host", ["ghes.example.com", "gitlab.com"])
def test_a_host_where_casing_matters_requests_only_the_path_as_written(
    tmp_path: Path, host: str
) -> None:
    proxy = _Proxy()
    with pytest.raises(RuntimeError) as failure:
        _install(proxy, tmp_path, "MyOrg/My-Package", f"2.0.{len(host)}", host=host)

    assert "case-sensitive" in str(failure.value)
    assert "'MyOrg/My-Package'" in str(failure.value)
    assert all("/MyOrg/My-Package/" in path for path in proxy.paths), proxy.paths


def test_github_host_does_not_fold_its_own_dependencies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_HOST", "ghes.example.com")
    proxy = _Proxy()
    with pytest.raises(RuntimeError, match="case-sensitive"):
        _install(proxy, tmp_path, "MyOrg/My-Package", "3.0.0")

    assert all("/MyOrg/My-Package/" in path for path in proxy.paths), proxy.paths


def test_an_explicit_registry_path_is_never_refolded(tmp_path: Path) -> None:
    proxy = _Proxy()
    host = MagicMock()
    host._resilient_get.side_effect = proxy.get
    host.registry_config = SimpleNamespace(headers_for=lambda _scheme, _host: dict(HEADERS))
    dep = DependencyReference(
        repo_url="MyOrg/My-Package",
        reference="4.0.0",
        host="art.example.com",
        artifactory_prefix="artifactory/github",
    )
    with pytest.raises(RuntimeError, match="case-sensitive"):
        ArtifactoryOrchestrator(DownloadDelegate(host)).download_package(dep, tmp_path / "pkg")

    assert all("/MyOrg/My-Package/" in path for path in proxy.paths), proxy.paths


@pytest.mark.parametrize("status", [401, 403, 500, None], ids=["401", "403", "500", "network"])
def test_a_literal_refusal_is_never_answered_from_the_lowercase_path(
    tmp_path: Path, status: int | None
) -> None:
    proxy = _Proxy(refuse={"/MyOrg/My-Package/zip/refs/heads/": status})
    with pytest.raises(RuntimeError) as failure:
        _install(proxy, tmp_path, "MyOrg/My-Package", f"5.0.{status or 0}")

    assert "case-sensitive" not in str(failure.value)
    assert not (tmp_path / "pkg" / "apm.yml").exists()
    assert all("/MyOrg/My-Package/" in path for path in proxy.paths), proxy.paths


def test_a_lowercase_hit_is_tried_first_for_the_rest_of_the_run(tmp_path: Path) -> None:
    first = _Proxy()
    _install(first, tmp_path / "a", "MyOrg/My-Package", "6.0.0")
    second = _Proxy()
    target = _install(second, tmp_path / "b", "MyOrg/My-Package", "6.0.0")

    assert (target / "apm.yml").exists()
    assert len(first.paths) == 10
    assert not any("/MyOrg/My-Package/" in path for path in second.paths), second.paths
    assert second.paths[-1] == f"{PUBLISHED}6.0.0"


def test_a_lowercase_declaration_costs_no_extra_request(tmp_path: Path) -> None:
    proxy = _Proxy()
    target = _install(proxy, tmp_path, "myorg/my-package", "7.0.0")

    assert (target / "apm.yml").exists()
    assert len(proxy.paths) == len(set(proxy.paths)) == 5


def test_a_differently_cased_subdirectory_dependency_installs_from_the_lowercase_path(
    tmp_path: Path,
) -> None:
    proxy = _Proxy()
    host = MagicMock()
    host._resilient_get.side_effect = proxy.get
    host.registry_config = SimpleNamespace(headers_for=lambda _scheme, _host: dict(HEADERS))
    dep = DependencyReference(
        repo_url="MyOrg/My-Package", reference="8.0.0", virtual_path="skills/review"
    )
    target = tmp_path / "review"
    ArtifactoryOrchestrator(DownloadDelegate(host)).download_subdirectory(dep, target, PROXY)

    assert (target / "SKILL.md").read_text(encoding="utf-8").startswith("---")
    assert proxy.paths[-1] == f"{PUBLISHED}8.0.0"


def test_a_differently_cased_file_is_read_from_the_lowercase_path(tmp_path: Path) -> None:
    proxy = _Proxy()
    host = MagicMock()
    host._resilient_get.side_effect = proxy.get
    host.registry_config = None
    body = DownloadDelegate(host).download_file_from_artifactory(
        *PROXY[:2], "MyOrg", "My-Package", "apm.yml", "9.0.0", fold_case=True
    )
    (tmp_path / "apm.yml").write_bytes(body)

    assert (tmp_path / "apm.yml").read_text(encoding="utf-8").startswith("name: my-package")
    assert proxy.paths[-1] == f"{PUBLISHED}9.0.0"


def _file_delegate(proxy: _Proxy) -> DownloadDelegate:
    host = MagicMock()
    host._resilient_get.side_effect = proxy.get
    host.registry_config = None
    return DownloadDelegate(host)


def test_a_literal_entry_refusal_blocks_the_lowercase_archive(tmp_path: Path) -> None:
    """One refusal state per dependency: the entry 403 still binds the archive phase."""
    proxy = _Proxy(refuse={"!/My-Package-": 403})
    with pytest.raises(RuntimeError) as failure:
        _file_delegate(proxy).download_file_from_artifactory(
            *PROXY[:2], "MyOrg", "My-Package", "apm.yml", "10.0.0", fold_case=True
        )

    assert "case-sensitive" not in str(failure.value)
    assert not (tmp_path / "apm.yml").exists()
    assert all("/MyOrg/My-Package/" in path for path in proxy.paths), proxy.paths


def test_a_file_missing_from_the_literal_archive_never_comes_from_the_lowercase_one(
    tmp_path: Path,
) -> None:
    """A member miss is not an archive miss: no lowercase request, nothing cached (#5984)."""
    proxy = _Proxy(literal=_zip("My-Package-11.0.0", extra=False))
    delegate = _file_delegate(proxy)
    with pytest.raises(RuntimeError, match=r"extra\.md"):
        delegate.download_file_from_artifactory(
            *PROXY[:2], "MyOrg", "My-Package", "extra.md", "11.0.0", fold_case=True
        )
    target = _install(proxy, tmp_path, "MyOrg/My-Package", "11.0.0")

    assert (target / "apm.yml").exists()
    assert not (target / "extra.md").exists(), "the literal archive was installed"
    assert all("/MyOrg/My-Package/" in path for path in proxy.paths), proxy.paths


@pytest.mark.parametrize("host", [None, "ghes.example.com"])
def test_the_lock_keeps_the_declared_spelling_whichever_path_answered(
    tmp_path: Path, host: str | None
) -> None:
    """The materialization spelling, and so the apm_modules path, is the declared one."""
    from apm_cli.deps.lockfile import LockedDependency

    proxy = _Proxy(literal=_zip("My-Package-12.0.0") if host else None)
    dep = DependencyReference(repo_url="MyOrg/My-Package", reference="12.0.0", host=host)
    host_mock = MagicMock()
    host_mock._resilient_get.side_effect = proxy.get
    host_mock.registry_config = SimpleNamespace(headers_for=lambda _s, _h: dict(HEADERS))
    ArtifactoryOrchestrator(DownloadDelegate(host_mock)).download_package(
        dep, tmp_path / "pkg", proxy_info=PROXY
    )
    locked = LockedDependency.from_dependency_ref(
        dep, resolved_commit=None, depth=1, resolved_by=None
    )
    replay = locked.to_dependency_ref()

    assert (tmp_path / "pkg" / "apm.yml").exists()
    assert replay.repo_url == "MyOrg/My-Package"


def test_a_file_read_after_a_lowercase_win_uses_the_lowercase_root(tmp_path: Path) -> None:
    """A lowercase archive is matched with its own lowercase member root."""
    proxy = _Proxy()
    _install(proxy, tmp_path, "MyOrg/My-Package", "20.0.0")
    proxy.requests.clear()
    body = _file_delegate(proxy).download_file_from_artifactory(
        *PROXY[:2], "MyOrg", "My-Package", "extra.md", "20.0.0", fold_case=True
    )
    (tmp_path / "extra.md").write_bytes(body)

    assert (tmp_path / "extra.md").read_text(encoding="utf-8").startswith("Only the lowercase")
    assert all("!/my-package-20.0.0/" in path for path in proxy.paths), proxy.paths


def test_a_literal_hit_on_a_folding_host_keeps_the_declared_spelling(tmp_path: Path) -> None:
    """Only a lowercase answer is recorded; a literal one leaves the lock as declared."""
    from apm_cli.deps.lockfile import LockedDependency

    proxy = _Proxy(literal=_zip("My-Package-21.0.0"))
    dep = DependencyReference(repo_url="MyOrg/My-Package", reference="21.0.0", host="github.com")
    host = MagicMock()
    host._resilient_get.side_effect = proxy.get
    host.registry_config = SimpleNamespace(headers_for=lambda _s, _h: dict(HEADERS))
    ArtifactoryOrchestrator(DownloadDelegate(host)).download_package(
        dep, tmp_path / "pkg", proxy_info=PROXY
    )
    locked = LockedDependency.from_dependency_ref(
        dep, resolved_commit=None, depth=1, resolved_by=None
    )

    assert (tmp_path / "pkg" / "apm.yml").exists()
    assert locked.to_dependency_ref().repo_url == "MyOrg/My-Package"


class _UnusableLowercase(_Proxy):
    """Serves a corrupt or unsafe archive under the lowercase path."""

    def __init__(self, body: bytes) -> None:
        super().__init__()
        self._body = body

    def get(self, url: str, *, headers: dict, **kwargs) -> MagicMock:
        resp = super().get(url, headers=headers, **kwargs)
        if PUBLISHED in url and "!/" not in url and resp.status_code == 200:
            resp.content = self._body
            resp.iter_content.return_value = iter([self._body])
            resp.headers = {"Content-Length": str(len(self._body))}
        return resp


def _unsafe_zip(ref: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(f"my-package-{ref}/apm.yml", "name: x\n")
        zf.writestr(f"my-package-{ref}/../../evil.txt", "x")
    return buf.getvalue()


@pytest.mark.parametrize(
    "body,ref,read_file",
    [
        (b"not a zip", "22.0.0", False),
        (b"not a zip", "23.0.0", True),
        (None, "24.0.0", False),
    ],
    ids=["corrupt-archive", "corrupt-file-read", "unsafe-archive"],
)
def test_an_unusable_lowercase_archive_is_never_the_recorded_winner(
    tmp_path: Path, body: bytes | None, ref: str, read_file: bool
) -> None:
    from apm_cli.utils.github_host import ArchiveAttempts, build_artifactory_archive_url

    proxy = _UnusableLowercase(body if body is not None else _unsafe_zip(ref))
    with pytest.raises(RuntimeError):
        if read_file:
            _file_delegate(proxy).download_file_from_artifactory(
                *PROXY[:2], "MyOrg", "My-Package", "apm.yml", ref, fold_case=True
            )
        else:
            _install(proxy, tmp_path, "MyOrg/My-Package", ref)

    assert not (tmp_path / "pkg" / "apm.yml").exists()
    urls = build_artifactory_archive_url(*PROXY[:2], "MyOrg", "My-Package", ref, fold_case=True)
    # Not recorded as the winner: the next lookup still tries the literal path first.
    assert next(iter(ArchiveAttempts(urls, owner="MyOrg", repo="My-Package"))) == urls[0]


@pytest.mark.parametrize("host", [None, "ghes.example.com"], ids=["github", "ghes"])
def test_a_single_file_through_the_transparent_proxy_folds_only_for_github(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host: str | None
) -> None:
    """download_raw_file takes the same fold rule as package downloads (#5984)."""
    from apm_cli.deps.github_downloader import GitHubPackageDownloader

    monkeypatch.setenv("PROXY_REGISTRY_URL", "https://art.example.com/artifactory/github")
    monkeypatch.setenv("PROXY_REGISTRY_ONLY", "1")
    proxy = _Proxy()
    downloader = GitHubPackageDownloader()
    downloader._resilient_get = proxy.get
    ref = "30.0.1" if host else "30.0.0"
    dep = DependencyReference(repo_url="MyOrg/My-Package", reference=ref, host=host)

    if host:
        with pytest.raises(RuntimeError, match="case-sensitive"):
            downloader.download_raw_file(dep, "apm.yml", ref)
        assert not (tmp_path / "apm.yml").exists()
        assert all("/MyOrg/My-Package/" in path for path in proxy.paths), proxy.paths
        return
    (tmp_path / "apm.yml").write_bytes(downloader.download_raw_file(dep, "apm.yml", ref))

    assert (tmp_path / "apm.yml").read_text(encoding="utf-8").startswith("name: my-package")
    assert "/MyOrg/My-Package/" in proxy.paths[0]
    assert proxy.paths[-1] == f"{PUBLISHED}{ref}"
