"""Forge web URLs parse to repository + ref + subpath, or refuse (#5990).

``npx skills add`` accepts the URL a browser shows for a skill directory: a
GitHub ``/tree/<ref>/<path>`` page, a GitLab ``/-/tree/<ref>/<path>`` page and
an Azure Repos ``?path=&version=`` page. Before this change APM silently
misread the GitLab page as repository ``g/r/-/tree/main/p``, dropped the Azure
query (installing the whole repository at its default branch), read
``/tree/<ref>`` as part of the repository name, and answered ``github:o/r``
with "Invalid shorthand port". Each case below fails on that code.
"""

from __future__ import annotations

import pytest

from apm_cli.install import package_resolution
from apm_cli.models.dependency.reference import DependencyReference
from apm_cli.models.dependency.reference_support import (
    AmbiguousTreeRefError,
    WebSourceUrl,
    parse_web_source_url,
    split_tree_tail,
)
from apm_cli.models.dependency.types import GitReferenceType, RemoteRef

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-host-reference-coordinates")]

SHA = "a" * 40


def _coords(dep: DependencyReference) -> tuple:
    return (dep.host, dep.repo_url, dep.reference, dep.virtual_path, dep.is_virtual)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "https://github.com/o/r/tree/main",
            ("github.com", "o/r", "main", None, False),
        ),
        (
            "https://github.com/o/r/tree/feature%2Fx/skills/y",
            ("github.com", "o/r", "feature/x", "skills/y", True),
        ),
        (
            "https://gitlab.com/g/sub/r/-/tree/v1",
            ("gitlab.com", "g/sub/r", "v1", None, False),
        ),
        (
            "https://gitlab.com/g/r/-/tree/release%2F2/skills/x?ref_type=heads",
            ("gitlab.com", "g/r", "release/2", "skills/x", True),
        ),
        (
            "https://dev.azure.com/org/proj/_git/repo?path=/skills/x&version=GBmain",
            ("dev.azure.com", "org/proj/repo", "main", "skills/x", True),
        ),
        (
            "https://dev.azure.com/org/proj/_git/repo?version=GTv1.0",
            ("dev.azure.com", "org/proj/repo", "v1.0", None, False),
        ),
        (
            f"https://dev.azure.com/org/proj/_git/repo?path=/skills/x&version=GC{SHA}",
            ("dev.azure.com", "org/proj/repo", SHA, "skills/x", True),
        ),
        (
            "https://dev.azure.com/org/proj/_git/repo?path=/skills/x",
            ("dev.azure.com", "org/proj/repo", None, "skills/x", True),
        ),
    ],
)
def test_web_url_parses_to_repo_ref_and_subpath(url: str, expected: tuple) -> None:
    assert _coords(DependencyReference.parse(url)) == expected


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/o/r/tree/main/skills/x",
        "github.com/o/r/tree/feature/x/skills/y",
        "https://gitlab.com/g/r/-/tree/main/p",
        "https://gitlab.example.com/g/sub/r/-/tree/main/skills/x",
    ],
)
def test_tree_url_with_unresolved_ref_boundary_is_refused_by_parse(url: str) -> None:
    with pytest.raises(AmbiguousTreeRefError, match="branch or tag name may contain '/'"):
        DependencyReference.parse(url)


@pytest.mark.parametrize(
    ("url", "match"),
    [
        ("https://github.com/o/r/blob/main/skills/x/SKILL.md", "points at one file"),
        ("https://github.com/o/r/tree", "no ref after it"),
        ("https://github.com/o/r/tree/main/skills/x#v2", "ref is given twice"),
        ("https://gitlab.com/g/r/-/blob/main/SKILL.md", "only GitLab '/-/tree/"),
        ("https://dev.azure.com/o/p/_git/r?version=main", "GB<branch>, GT<tag> or GC"),
        ("https://dev.azure.com/o/p/_git/r?version=GCabc123", "full commit SHA"),
        ("https://dev.azure.com/o/p/_git/r?path=/x&foo=1", "foo are not read"),
        ("https://dev.azure.com/o/p/_git/r?path=/a&path=/b", "more than once"),
        ("https://dev.azure.com/o/p/_git/r/skills/x?path=/skills/y", "path is given twice"),
        ("https://dev.azure.com/o/p/_git/r?path=/../etc", "traversal"),
        ("https://github.com/o/r/tree/main/%2E%2E/etc", "traversal"),
        ("https://dev.azure.com/o/p/_git/r?version=GBmain#v2", "ref is given twice"),
        ("github:owner/repo", "'github:' source prefix is not supported. Use 'owner/repo'"),
        ("gitlab:group/repo", "'gitlab:' source prefix is not supported. Use 'gitlab.com/"),
    ],
)
def test_unreadable_web_source_is_refused_loudly(url: str, match: str) -> None:
    with pytest.raises(ValueError, match=match):
        DependencyReference.parse(url)


def test_url_credentials_never_reach_an_error_message() -> None:
    for url in (
        "https://u:SECRET@github.com/o/r/tree/main/skills/x",
        "https://u:SECRET@github.com/o/r/blob/main/SKILL.md",
        "https://u:SECRET@ghe.example.com/o/r/tree/main/skills/x",
    ):
        with pytest.raises(ValueError) as caught:
            DependencyReference.parse(url)
        assert "SECRET" not in str(caught.value)


def test_split_takes_the_longest_advertised_ref() -> None:
    source = parse_web_source_url("https://github.com/o/r/tree/feature/x/skills/y")
    assert source is not None
    assert source.tree_tail == ("feature", "x", "skills", "y")

    split = split_tree_tail(source, {"feature", "feature/x", "main"})
    assert (split.ref, split.subpath) == ("feature/x", "skills/y")

    whole = split_tree_tail(source, {"feature/x/skills/y"})
    assert (whole.ref, whole.subpath) == ("feature/x/skills/y", None)


def test_split_accepts_a_full_sha_and_refuses_an_unknown_ref() -> None:
    by_sha = parse_web_source_url(f"https://github.com/o/r/tree/{SHA}/skills/y")
    assert by_sha is not None
    split = split_tree_tail(by_sha, {"main"})
    assert (split.ref, split.subpath) == (SHA, "skills/y")

    unknown = parse_web_source_url("https://github.com/o/r/tree/nope/skills/y")
    assert unknown is not None
    with pytest.raises(ValueError, match="No branch or tag on the remote matches"):
        split_tree_tail(unknown, {"main", "nope/other"})


def _ref(name: str) -> RemoteRef:
    return RemoteRef(name=name, ref_type=GitReferenceType.BRANCH, commit_sha=SHA)


def test_install_resolves_the_split_with_one_listing_on_the_url_host(monkeypatch) -> None:
    monkeypatch.setattr(
        "apm_cli.policy.install_preflight.identity_policy_refuses", lambda _dep: False
    )
    listed: list[DependencyReference] = []

    def list_remote_refs(repo_ref: DependencyReference) -> list[RemoteRef]:
        listed.append(repo_ref)
        return [_ref("main"), _ref("release/2")]

    source = parse_web_source_url("https://gitlab.example.com/g/sub/r/-/tree/release/2/skills/x")
    assert source is not None
    split = package_resolution.resolve_tree_url_split(
        source,
        dependency_reference_cls=DependencyReference,
        auth_resolver=None,
        list_remote_refs=list_remote_refs,
    )

    assert [(dep.host, dep.repo_url, dep.reference) for dep in listed] == [
        ("gitlab.example.com", "g/sub/r", None)
    ]
    assert _coords(DependencyReference.from_web_source(split)) == (
        "gitlab.example.com",
        "g/sub/r",
        "release/2",
        "skills/x",
        True,
    )


def test_policy_denied_tree_url_is_never_listed(monkeypatch) -> None:
    monkeypatch.setattr(
        "apm_cli.policy.install_preflight.identity_policy_refuses", lambda _dep: True
    )

    def list_remote_refs(_repo_ref):
        raise AssertionError("a denied source must not be contacted")

    source = parse_web_source_url("https://github.com/o/r/tree/main/skills/x")
    assert source is not None
    split = package_resolution.resolve_tree_url_split(
        source,
        dependency_reference_cls=DependencyReference,
        auth_resolver=None,
        list_remote_refs=list_remote_refs,
    )
    assert (split.ref, split.subpath) == ("main", "skills/x")


def test_cli_tree_url_is_persisted_as_a_structured_entry(monkeypatch) -> None:
    def fake_split(source: WebSourceUrl, **_kwargs) -> WebSourceUrl:
        return split_tree_tail(source, {"main"})

    monkeypatch.setattr(package_resolution, "resolve_tree_url_split", fake_split)
    dep, structured = package_resolution.resolve_parsed_dependency_reference(
        "https://gitlab.com/g/sub/r/-/tree/main/skills/x",
        None,
        dependency_reference_cls=DependencyReference,
        try_resolve_gitlab_direct_shorthand=lambda *_a, **_k: None,
        auth_resolver=None,
        verbose=False,
    )
    assert structured is True
    assert _coords(dep) == ("gitlab.com", "g/sub/r", "main", "skills/x", True)
    entry = package_resolution.dependency_reference_to_yaml_entry(dep)
    assert (entry["path"], entry["ref"]) == ("skills/x", "main")
    reparsed = DependencyReference.parse_from_dict(entry)
    assert _coords(reparsed) == _coords(dep)
