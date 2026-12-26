"""Tests for Package URL (purl) identity + credential scrubbing (U5).

purl is the stable component identity in the SBOM. It is derived ONLY from
lockfile-recorded fields -- never by re-resolving or hashing at export time.
Credentials embedded in a recorded URL must never leak into SBOM output.
"""

from __future__ import annotations

from urllib.parse import urlsplit

import pytest

from apm_cli.deps.lockfile import LockedDependency
from apm_cli.export.purl import build_purl, scrub_url

pytestmark = pytest.mark.unit


def test_git_dep_uses_github_purl_with_commit():
    dep = LockedDependency(
        repo_url="github.com/acme/git-utils",
        host_type="github",
        resolved_commit="def789ghi012",
    )
    assert build_purl(dep) == "pkg:github/acme/git-utils@def789ghi012"


def test_git_dep_infers_github_from_repo_url_when_host_type_absent():
    # Real loaded lockfiles drop host_type for github (only gitlab is stored),
    # so the forge must be inferred from the repo_url host segment.
    dep = LockedDependency(
        repo_url="github.com/acme/git-utils",
        resolved_commit="def789ghi012",
    )
    assert build_purl(dep) == "pkg:github/acme/git-utils@def789ghi012"


def test_default_host_github_dep_uses_recorded_host():
    # Lockfiles record default-host deps as host-less `owner/repo` plus
    # `host: github.com`; they must not fall back to pkg:generic (#3994).
    dep = LockedDependency(
        repo_url="microsoft/apm-sample-package",
        host="github.com",
        resolved_commit="fb2851683be0",
    )
    assert build_purl(dep) == "pkg:github/microsoft/apm-sample-package@fb2851683be0"


def test_subdirectory_dep_carries_purl_subpath():
    dep = LockedDependency(
        repo_url="github/awesome-copilot",
        host="github.com",
        resolved_commit="1683f50e",
        virtual_path="skills/review-and-refactor",
    )
    assert (
        build_purl(dep) == "pkg:github/github/awesome-copilot@1683f50e#skills/review-and-refactor"
    )


def test_git_dep_infers_bitbucket_from_repo_url():
    dep = LockedDependency(
        repo_url="bitbucket.org/team/widget",
        resolved_commit="bbb222",
    )
    assert build_purl(dep) == "pkg:bitbucket/team/widget@bbb222"


def test_git_dep_unknown_forge_falls_back_to_generic():
    dep = LockedDependency(
        repo_url="git.example.com/acme/thing",
        resolved_commit="ccc333",
    )
    assert build_purl(dep) == (
        "pkg:generic/thing@ccc333?vcs_url=git%2Bhttps:%2F%2Fgit.example.com%2Facme%2Fthing"
    )


def test_self_hosted_known_forge_uses_repository_url_qualifier():
    cases = [
        (
            LockedDependency(
                repo_url="gitlab.corp.example/group/tool",
                host="gitlab.corp.example",
                host_type="gitlab",
                resolved_commit="aaa111",
            ),
            "pkg:gitlab/group/tool@aaa111?repository_url=https:%2F%2Fgitlab.corp.example",
        ),
        (
            LockedDependency(
                repo_url="gitlab.corp.example/group/tool",
                host_type="gitlab",
                resolved_commit="aaa111",
            ),
            "pkg:gitlab/group/tool@aaa111?repository_url=https:%2F%2Fgitlab.corp.example",
        ),
        (
            LockedDependency(
                repo_url="group/tool",
                host="gitlab.corp.example",
                host_type="gitlab",
                resolved_commit="aaa111",
            ),
            "pkg:gitlab/group/tool@aaa111?repository_url=https:%2F%2Fgitlab.corp.example",
        ),
        (
            LockedDependency(
                repo_url="ghe.corp.example/org/tool",
                host="ghe.corp.example",
                host_type="github",
                resolved_commit="bbb222",
                virtual_path="skills/review",
            ),
            "pkg:github/org/tool@bbb222?repository_url=https:%2F%2Fghe.corp.example#skills/review",
        ),
    ]
    for dep, expected in cases:
        assert build_purl(dep) == expected

    conflicting = LockedDependency(
        repo_url="gitlab.com/group/tool",
        host="gitlab.corp.example",
        host_type="gitlab",
        resolved_commit="aaa111",
    )
    assert build_purl(conflicting) == (
        "pkg:generic/tool@aaa111?vcs_url=git%2Bhttps:%2F%2Fgitlab.com%2Fgroup%2Ftool"
    )


def test_public_host_with_port_does_not_collide_with_default_endpoint():
    with_type = LockedDependency(
        repo_url="group/tool",
        host="gitlab.com",
        port=8443,
        host_type="gitlab",
        resolved_commit="aaa111",
    )
    without_type = LockedDependency(
        repo_url="group/tool",
        host="gitlab.com",
        port=8443,
        resolved_commit="aaa111",
    )
    assert build_purl(with_type) == (
        "pkg:gitlab/group/tool@aaa111?repository_url=https:%2F%2Fgitlab.com:8443"
    )
    assert build_purl(without_type) == (
        "pkg:generic/tool@aaa111?vcs_url=git%2Bhttps:%2F%2Fgitlab.com:8443%2Fgroup%2Ftool"
    )


def test_hostless_dep_with_host_type_fails_closed_to_generic():
    dep_a = LockedDependency(
        repo_url="group-a/tool",
        host_type="gitlab",
        resolved_commit="aaa111",
    )
    dep_b = LockedDependency(
        repo_url="group-b/tool",
        host_type="gitlab",
        resolved_commit="aaa111",
    )
    assert build_purl(dep_a) == "pkg:generic/group-a/tool@aaa111"
    assert build_purl(dep_b) == "pkg:generic/group-b/tool@aaa111"
    assert build_purl(dep_a) != build_purl(dep_b)


def test_self_hosted_forges_with_same_basename_stay_distinct():
    commit = "deadbeef" * 5
    deps = [
        LockedDependency(
            repo_url="gitlab.corp.example/group/tool",
            host="gitlab.corp.example",
            host_type="gitlab",
            resolved_commit=commit,
        ),
        LockedDependency(
            repo_url="gitlab.com/group/tool",
            host="gitlab.com",
            resolved_commit=commit,
        ),
        LockedDependency(
            repo_url="github.com/group/tool",
            host="github.com",
            resolved_commit=commit,
        ),
        LockedDependency(
            repo_url="ghe.corp.example/group/tool",
            host="ghe.corp.example",
            resolved_commit=commit,
        ),
        LockedDependency(
            repo_url="forge1.example/team-a/tool",
            host="forge1.example",
            resolved_commit=commit,
        ),
        LockedDependency(
            repo_url="forge2.example/team-b/tool",
            host="forge2.example",
            resolved_commit=commit,
        ),
    ]
    purls = [build_purl(dep) for dep in deps]
    assert len(set(purls)) == len(deps)
    assert purls[0] == (
        f"pkg:gitlab/group/tool@{commit}?repository_url=https:%2F%2Fgitlab.corp.example"
    )
    assert purls[1] == f"pkg:gitlab/group/tool@{commit}"
    assert purls[2] == f"pkg:github/group/tool@{commit}"
    assert purls[3] == (
        f"pkg:generic/tool@{commit}?vcs_url=git%2Bhttps:%2F%2Fghe.corp.example%2Fgroup%2Ftool"
    )


def test_hostless_generic_dep_with_port_preserves_host_and_port():
    dep = LockedDependency(
        repo_url="group/tool",
        host="gitlab.corp.example",
        port=8443,
        host_type="gitlab",
        resolved_commit="aaa111",
    )
    assert build_purl(dep) == (
        "pkg:gitlab/group/tool@aaa111?repository_url=https:%2F%2Fgitlab.corp.example:8443"
    )


def test_local_dep_uses_generic_purl_with_content_hash():
    dep = LockedDependency(
        repo_url="github.com/acme/local-helper",
        source="local",
        local_path="./packages/local-helper",
        content_hash="sha256:abc123",
    )
    purl = build_purl(dep)
    assert purl.startswith("pkg:generic/local-helper@")
    assert "abc123" in purl


def test_local_dep_without_hash_omits_version():
    dep = LockedDependency(
        repo_url="github.com/acme/local-helper",
        source="local",
        local_path="./packages/local-helper",
    )
    assert build_purl(dep) == "pkg:generic/local-helper"


def test_oci_dep_uses_oci_purl():
    dep = LockedDependency(
        repo_url="github.com/acme/oci-tools",
        source="registry",
        resolved_url="oci://registry.example.com/acme/oci-tools@sha256:abc123",
        resolved_hash="sha256:abc123",
    )
    purl = build_purl(dep)
    assert purl.startswith("pkg:oci/")
    assert "oci-tools" in purl


def test_gitlab_host_type_maps_to_gitlab_purl():
    dep = LockedDependency(
        repo_url="gitlab.com/group/proj",
        host_type="gitlab",
        resolved_commit="aaa111",
    )
    assert build_purl(dep) == "pkg:gitlab/group/proj@aaa111"


def test_purl_is_deterministic():
    dep = LockedDependency(
        repo_url="github.com/acme/git-utils", host_type="github", resolved_commit="c0ffee"
    )
    assert build_purl(dep) == build_purl(dep)


def test_purl_percent_encodes_crafted_name_segments():
    # A crafted dependency name must not be able to inject purl-structural
    # characters (separators, '@', '#', '?', spaces) into the component
    # identity. Namespace/name segments are percent-encoded per the purl spec
    # so identity cannot be spoofed. Supply-chain hard line.
    dep = LockedDependency(
        repo_url="github.com/acme/git utils@evil",
        host_type="github",
        resolved_commit="def789ghi012",
    )
    purl = build_purl(dep)
    assert purl == "pkg:github/acme/git%20utils%40evil@def789ghi012"
    # The commit (after the LAST '@') stays the real version, not the injected one.
    assert purl.rsplit("@", 1)[1] == "def789ghi012"


def test_scrub_url_removes_userinfo():
    scrubbed = scrub_url("https://user:secret@registry.example.com/path/x.tgz")
    parts = urlsplit(scrubbed)
    assert "secret" not in scrubbed
    assert "user" not in parts.netloc
    assert parts.hostname == "registry.example.com"
    assert parts.path == "/path/x.tgz"


def test_scrub_url_passes_through_clean_url():
    url = "https://registry.example.com/path/x.tgz"
    assert scrub_url(url) == url


def test_scrub_url_handles_oci_scheme():
    scrubbed = scrub_url("oci://user:tok@registry.example.com/acme/oci-tools@sha256:abc")
    parts = urlsplit(scrubbed)
    assert "tok" not in scrubbed
    assert "user" not in parts.netloc
    assert parts.hostname == "registry.example.com"


def test_scrub_url_strips_query_string_token():
    # Query-string credentials (deploy tokens, SAS signatures) must never reach
    # SBOM output, even when no userinfo is present. Supply-chain hard line.
    scrubbed = scrub_url("https://gitlab.example.com/acme/git-utils.git?access_token=DEADBEEF")
    parts = urlsplit(scrubbed)
    assert "DEADBEEF" not in scrubbed
    assert "access_token" not in scrubbed
    assert parts.query == ""
    assert parts.hostname == "gitlab.example.com"
    assert parts.path == "/acme/git-utils.git"


def test_scrub_url_strips_sas_signature_params():
    scrubbed = scrub_url("https://acct.blob.core.windows.net/c/x.tgz?se=2025&sp=r&sig=SECRETSIG")
    assert "SECRETSIG" not in scrubbed
    assert "sig=" not in scrubbed
    assert urlsplit(scrubbed).query == ""
