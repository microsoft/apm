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
    WebSourceInManifestError,
    WebSourceUrl,
    parse_web_source_url,
    split_tree_tail,
)
from apm_cli.models.dependency.types import GitReferenceType, RemoteRef

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-host-reference-coordinates")]

SHA = "a" * 40


def _read_cli_source(url: str) -> DependencyReference:
    """Read *url* the way ``apm install <url>`` does, before any ref listing."""
    source = parse_web_source_url(url)
    if source is None:
        return DependencyReference.parse(url)
    return DependencyReference.from_web_source(source)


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
            ("gitlab.com", "g/r", "refs/heads/release/2", "skills/x", True),
        ),
        (
            "https://gitlab.com/g/sub/r/-/tree/stable?ref_type=tags",
            ("gitlab.com", "g/sub/r", "refs/tags/stable", None, False),
        ),
        (
            "https://dev.azure.com/org/proj/_git/repo?path=/skills/x&version=GBmain",
            ("dev.azure.com", "org/proj/repo", "refs/heads/main", "skills/x", True),
        ),
        (
            "https://dev.azure.com/org/proj/_git/repo?version=GTv1.0",
            ("dev.azure.com", "org/proj/repo", "refs/tags/v1.0", None, False),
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
def test_web_url_reads_as_repo_ref_and_subpath(url: str, expected: tuple) -> None:
    source = parse_web_source_url(url)
    assert source is not None
    assert _coords(DependencyReference.from_web_source(source)) == expected


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/o/r/tree/main",
        "https://github.com/o/r/tree/main/skills/x",
        "github.com/o/r/tree/feature/x/skills/y",
        "https://github.com/o/r/blob/main/skills/x/SKILL.md",
        "https://gitlab.com/g/r/-/tree/main/p",
        "https://gitlab.example.com/g/sub/r/-/tree/main/skills/x",
        "https://dev.azure.com/org/proj/_git/repo?path=/skills/x&version=GBmain",
        "https://dev.azure.com/org/proj/_git/repo?version=main",
    ],
)
def test_web_url_as_a_dependency_string_is_refused_with_the_object_form(url: str) -> None:
    for parse in (
        lambda: DependencyReference.parse(url),
        lambda: DependencyReference.parse_from_dict({"git": url}),
    ):
        with pytest.raises(WebSourceInManifestError, match=r"'git: <repo-url>' \+ 'path: <path>'"):
            parse()


@pytest.mark.parametrize(
    ("url", "match"),
    [
        ("https://github.com/o/r/blob/main/skills/x/SKILL.md", "points at one file"),
        ("https://github.com/o/r/tree", "no ref after it"),
        ("https://github.com/o/r/tree/main/skills/x#v2", "ref is given twice"),
        ("https://gitlab.com/g/r/-/blob/main/SKILL.md", "only GitLab '/-/tree/"),
        ("https://gitlab.com/g/r/-/tree/stable?ref_type=commits", "must be 'heads' or 'tags'"),
        ("https://dev.azure.com/o/p/_git/r?version=main", "GB<branch>, GT<tag> or GC"),
        ("https://dev.azure.com/o/p/_git/r?version=GCabc123", "full commit SHA"),
        ("https://dev.azure.com/o/p/_git/r?path=/x&foo=1", "foo are not read"),
        ("https://dev.azure.com/o/p/_git/r?path=/a&path=/b", "more than once"),
        ("https://dev.azure.com/o/p/_git/r/skills/x?path=/skills/y", "path is given twice"),
        ("https://dev.azure.com/o/p/_git/r?path=/../etc", "traversal"),
        ("https://github.com/o/r/tree/main/%2E%2E/etc", "traversal"),
        ("https://github.com/o/r/tree/main/skills/x?tab=readme", "takes no query parameters"),
        ("https://github.com/o/r/tree/main?x=1", "takes no query parameters"),
        ("https://dev.azure.com/o/p/_git/r?version=GBmain#v2", "ref is given twice"),
        ("github:owner/repo", "'github:' source prefix is not supported. Use 'owner/repo'"),
        ("gitlab:group/repo", "'gitlab:' source prefix is not supported. Use 'gitlab.com/"),
    ],
)
def test_unreadable_web_source_is_refused_loudly(url: str, match: str) -> None:
    with pytest.raises(ValueError, match=match):
        _read_cli_source(url)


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

    for short_sha in ("aaaaaaa", "a" * 12, "a" * 39):
        short = parse_web_source_url(f"https://github.com/o/r/tree/{short_sha}/skills/y")
        assert short is not None
        with pytest.raises(ValueError, match="No branch or tag on the remote matches"):
            split_tree_tail(short, {"main"})

    tagged = parse_web_source_url(f"https://gitlab.com/g/r/-/tree/{SHA}/skills/y?ref_type=tags")
    assert tagged is not None
    with pytest.raises(ValueError, match="No branch or tag on the remote matches"):
        split_tree_tail(tagged, {"main"})
    assert split_tree_tail(tagged, {SHA}).ref == f"refs/tags/{SHA}"

    unknown = parse_web_source_url("https://github.com/o/r/tree/nope/skills/y")
    assert unknown is not None
    with pytest.raises(ValueError, match="No branch or tag on the remote matches"):
        split_tree_tail(unknown, {"main", "nope/other"})


LISTING = "apm_cli.deps.github_downloader.GitHubPackageDownloader.memoized_remote_refs"
POLICY = "apm_cli.policy.install_preflight.identity_policy_refuses"


def _ref(name: str) -> RemoteRef:
    return RemoteRef(name=name, ref_type=GitReferenceType.BRANCH, commit_sha=SHA)


def _recording_listing(monkeypatch, names: tuple[str, ...] = ("main",)) -> list:
    listed: list = []

    def listing(_self, repo_ref):
        listed.append((repo_ref.host, repo_ref.repo_url, repo_ref.reference))
        return [_ref(name) for name in names]

    monkeypatch.setattr(LISTING, listing)
    return listed


def _split(url: str, **kwargs) -> WebSourceUrl:
    source = parse_web_source_url(url)
    assert source is not None
    return package_resolution.resolve_tree_url_split(
        source, dependency_reference_cls=DependencyReference, auth_resolver=None, **kwargs
    )


def test_install_resolves_the_split_with_one_listing_on_the_url_host(monkeypatch) -> None:
    monkeypatch.setattr(POLICY, lambda _dep: False)
    listed = _recording_listing(monkeypatch, ("main", "release/2"))

    split = _split("https://gitlab.example.com/g/sub/r/-/tree/release/2/skills/x")

    assert listed == [("gitlab.example.com", "g/sub/r", None)]
    assert _coords(DependencyReference.from_web_source(split)) == (
        "gitlab.example.com",
        "g/sub/r",
        "release/2",
        "skills/x",
        True,
    )


def test_policy_denied_tree_url_is_never_listed(monkeypatch) -> None:
    monkeypatch.setattr(POLICY, lambda _dep: True)
    listed = _recording_listing(monkeypatch)

    split = _split("https://github.com/o/r/tree/main/skills/x")

    assert listed == []
    assert (split.ref, split.subpath) == ("main", "skills/x")


def test_insecure_tree_url_is_refused_before_any_listing(monkeypatch) -> None:
    monkeypatch.setattr(POLICY, lambda _dep: False)
    listed = _recording_listing(monkeypatch)

    with pytest.raises(ValueError, match="HTTP dependency"):
        _split("http://gitlab.example.com/g/r/-/tree/main/skills/x")
    assert listed == []

    split = _split("http://gitlab.example.com/g/r/-/tree/main/skills/x", allow_insecure=True)
    assert listed == [("gitlab.example.com", "g/r", None)]
    assert (split.ref, split.subpath) == ("main", "skills/x")


def test_registry_only_mode_refuses_the_split_without_listing(monkeypatch) -> None:
    monkeypatch.setattr(POLICY, lambda _dep: False)
    monkeypatch.setenv("PROXY_REGISTRY_ONLY", "1")
    listed = _recording_listing(monkeypatch)

    with pytest.raises(ValueError, match="registry-only mode"):
        _split("https://github.com/o/r/tree/main/skills/x")
    assert listed == []


def _resolve_cli(url: str):
    return package_resolution.resolve_parsed_dependency_reference(
        url,
        None,
        dependency_reference_cls=DependencyReference,
        try_resolve_gitlab_direct_shorthand=lambda *_a, **_k: None,
        auth_resolver=None,
        verbose=False,
    )


def test_cli_tree_url_is_persisted_as_a_structured_entry(monkeypatch) -> None:
    monkeypatch.setattr(POLICY, lambda _dep: False)
    _recording_listing(monkeypatch)

    dep, structured = _resolve_cli("https://gitlab.com/g/sub/r/-/tree/main/skills/x")
    assert structured is True
    assert _coords(dep) == ("gitlab.com", "g/sub/r", "main", "skills/x", True)
    dep.skill_subset = ["beta", "alpha"]
    entry = package_resolution.dependency_reference_to_yaml_entry(dep)
    assert (entry["path"], entry["ref"], entry["skills"]) == ("skills/x", "main", ["alpha", "beta"])
    reparsed = DependencyReference.parse_from_dict(entry)
    assert _coords(reparsed) == _coords(dep)
    assert reparsed.skill_subset == ["alpha", "beta"]


def test_cli_root_tree_url_keeps_the_repository_boundary() -> None:
    dep, structured = _resolve_cli("https://gitlab.com/g/sub/collections/r/-/tree/main")
    assert structured is True
    entry = package_resolution.dependency_reference_to_yaml_entry(dep)
    assert _coords(DependencyReference.parse_from_dict(entry)) == (
        "gitlab.com",
        "g/sub/collections/r",
        "main",
        None,
        False,
    )


def test_ref_type_splits_on_that_kind_of_ref_only(monkeypatch) -> None:
    """``ref_type=tags`` never takes a longer branch name as the ref boundary."""
    monkeypatch.setattr(POLICY, lambda _dep: False)
    refs = [
        RemoteRef(name="feature/x", ref_type=GitReferenceType.BRANCH, commit_sha=SHA),
        RemoteRef(name="feature", ref_type=GitReferenceType.TAG, commit_sha="b" * 40),
    ]
    monkeypatch.setattr(LISTING, lambda _self, _repo_ref: refs)
    url = "https://gitlab.com/g/r/-/tree/feature/x/skills/y"

    tags = _split(f"{url}?ref_type=tags")
    heads = _split(f"{url}?ref_type=heads")

    assert (tags.ref, tags.subpath) == ("refs/tags/feature", "x/skills/y")
    assert (heads.ref, heads.subpath) == ("refs/heads/feature/x", "skills/y")
