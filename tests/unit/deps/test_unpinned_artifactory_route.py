"""An unpinned Artifactory route names the branch it assumes (#5560, regent R103c).

Artifactory reports no default branch. On every route (single file, whole
package, subdirectory, and the resolver's own answer) an unpinned dependency
asks the one owner, ``GitReferenceResolver.unpinned_artifactory_ref``. A route
that cannot answer fetches ``ASSUMED_ARTIFACTORY_BRANCH`` under the named
Artifactory lockfile exclusion (no ``resolved_commit``), with one ``[!]``
warning per dependency that names the assumption and the remedy. A
non-Artifactory unpinned dependency that resolves to no commit is still
refused: see ``test_github_downloader_single_file_sha.py::
TestShaResolutionFallback::test_no_commit_refuses_the_file_and_names_it``.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from apm_cli.deps.github_downloader import GitHubPackageDownloader
from apm_cli.deps.lockfile import LockedDependency
from apm_cli.models.apm_package import DependencyReference

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-LAW-reference.unpinned_uses_remote_default"),
]

ART_HOST = "artifactory.example.com"


def _downloader() -> GitHubPackageDownloader:
    auth = MagicMock()
    ctx = MagicMock()
    ctx.token = None
    auth.resolve.return_value = ctx
    return GitHubPackageDownloader(auth_resolver=auth)


def _dep(virtual_path: str | None = None) -> DependencyReference:
    return DependencyReference(
        repo_url="owner/repo",
        host=ART_HOST,
        artifactory_prefix="api/vcs/git",
        reference=None,
        virtual_path=virtual_path,
        is_virtual=virtual_path is not None,
    )


def _write_package(target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    (target / "apm.yml").write_text("name: repo\nversion: 1.0.0\n", encoding="utf-8")
    instructions = target / ".apm" / "instructions"
    instructions.mkdir(parents=True)
    (instructions / "a.instructions.md").write_text("---\napplyTo: '**'\n---\nA\n")
    skill = target / "skills" / "review"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: review\ndescription: r\n---\nReview.\n")


def _assert_named_assumption(warn: MagicMock, dep: DependencyReference) -> None:
    """One [!] warning for the dependency, naming the assumed branch and the remedy."""
    messages = [c.args[0] for c in warn.call_args_list if str(dep) in c.args[0]]
    assert len(messages) == 1, warn.call_args_list
    assert "'main'" in messages[0] and "Pin #<ref>" in messages[0]
    assert warn.call_args.kwargs["symbol"] == "warning"


def _assert_exclusion_row(dep: DependencyReference, resolved_commit) -> None:
    """The lock row sits under the named Artifactory exclusion: its host, no commit."""
    row = LockedDependency.from_dependency_ref(dep, resolved_commit, depth=1, resolved_by=None)
    assert row.host == ART_HOST
    assert row.resolved_commit is None
    assert row.to_dict().get("resolved_commit") is None


def test_unpinned_package_route_fetches_the_named_assumed_branch(tmp_path: Path) -> None:
    downloader = _downloader()
    dep = _dep()
    archive = downloader._strategies

    with (
        patch.object(
            archive,
            "download_artifactory_archive",
            side_effect=lambda *args, **_kw: _write_package(args[5]),
        ) as fetch,
        patch("apm_cli.utils.console._rich_warning") as warn,
    ):
        info = downloader.download_package(dep, tmp_path / "pkg")
        downloader.download_package(dep, tmp_path / "again")

    assert fetch.call_args_list[0].args[4] == "main"
    assert (tmp_path / "pkg" / "apm.yml").exists()
    _assert_named_assumption(warn, dep)
    _assert_exclusion_row(dep, info.resolved_reference.resolved_commit)


def test_unpinned_subdirectory_route_fetches_the_named_assumed_branch(tmp_path: Path) -> None:
    downloader = _downloader()
    dep = _dep("skills/review")

    with (
        patch.object(
            downloader._strategies,
            "download_artifactory_archive",
            side_effect=lambda *args, **_kw: _write_package(args[5]),
        ) as fetch,
        patch("apm_cli.utils.console._rich_warning") as warn,
    ):
        info = downloader.download_package(dep, tmp_path / "sub")

    assert fetch.call_args.args[4] == "main"
    assert (tmp_path / "sub" / "SKILL.md").exists()
    _assert_named_assumption(warn, dep)
    _assert_exclusion_row(dep, info.resolved_reference.resolved_commit)


def test_unpinned_file_route_fetches_the_named_assumed_branch(tmp_path: Path) -> None:
    downloader = _downloader()
    dep = _dep("prompts/p.prompt.md")

    with (
        patch.object(
            downloader,
            "_download_file_from_artifactory",
            return_value=b"---\ndescription: p\n---\n\nP\n",
        ) as fetch,
        patch.object(downloader._refs, "resolve_commit_sha_for_ref") as origin,
        patch("apm_cli.utils.console._rich_warning") as warn,
    ):
        info = downloader.download_virtual_file_package(dep, tmp_path / "file")

    assert fetch.call_args.args[5] == "main"
    origin.assert_not_called()  # Artifactory exposes no HEAD: no request is added
    assert list((tmp_path / "file").rglob("*.prompt.md"))
    _assert_named_assumption(warn, dep)
    _assert_exclusion_row(dep, info.resolved_reference.resolved_commit)


def test_resolver_answer_for_an_unpinned_route_names_the_assumed_branch() -> None:
    downloader = _downloader()
    dep = _dep()

    with patch("apm_cli.utils.console._rich_warning") as warn:
        resolved = downloader._refs.resolve(dep)
        again = downloader._refs.resolve(dep)

    assert (resolved.ref_name, resolved.resolved_commit) == ("main", None)
    assert (again.ref_name, again.resolved_commit) == ("main", None)
    _assert_named_assumption(warn, dep)
    _assert_exclusion_row(dep, resolved.resolved_commit)
