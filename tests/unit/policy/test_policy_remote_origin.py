"""The origin a GitHub-family org policy is fetched from, port included (#7236)."""

from __future__ import annotations

import pytest

from apm_cli.policy._remote import (
    ado_parent_override,
    extends_origin_crossed,
    github_policy_host,
    github_policy_origin,
    github_policy_refs,
    github_policy_repo,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-policy-outcome-routing")]


@pytest.mark.parametrize(
    ("remote", "host", "port", "origin"),
    [
        ("https://ghes.example:8443/acme/p.git", "ghes.example", 8443, "ghes.example:8443"),
        ("HTTPS://ghes.example:8443/acme/p.git", "ghes.example", 8443, "ghes.example:8443"),
        ("https://ghes.example:443/acme/p.git", "ghes.example", 443, "ghes.example"),
        ("https://ghes.example/acme/p.git", "ghes.example", None, "ghes.example"),
        ("http://ghes.example:8080/acme/p.git", "ghes.example", 8080, "ghes.example"),
        ("ssh://git@ghes.example:2222/acme/p.git", "ghes.example", 2222, "ghes.example"),
        ("git@ghes.example:acme/p.git", "ghes.example", None, "ghes.example"),
        ("https://github.com:8443/acme/p.git", "github.com", 8443, "github.com"),
        ("https://acme.ghe.com:8443/acme/p.git", "acme.ghe.com", 8443, "acme.ghe.com"),
        ("https://[::1]:8443/acme/p.git", "::1", 8443, "[::1]:8443"),
    ],
)
def test_the_policy_origin_follows_an_https_remote_port(
    remote: str, host: str, port: int | None, origin: str
) -> None:
    assert github_policy_host(remote, host, port) == origin
    # The ref built on that origin splits back into the same host and port.
    ref = github_policy_refs("acme", origin, (".github",))[0]
    parsed = github_policy_repo(ref)
    assert parsed is not None, ref
    assert (parsed[2], parsed[3]) == ("acme", ".github")
    if origin not in ("github.com",):
        assert github_policy_host(f"https://{origin}/", parsed[0], parsed[1]) == origin


@pytest.mark.parametrize("ref", ["ghes.example:0/acme/.github", "ghes.example:99999/acme/x", "x"])
def test_a_malformed_policy_ref_is_refused(ref: str) -> None:
    assert github_policy_repo(ref) is None


@pytest.mark.parametrize(
    ("leaf_port", "ref", "refused"),
    [
        (8443, "ghes.example:9999/acme/base", True),
        (8443, "ghes.example/acme/base", True),
        (8443, "ghes.example:8443/acme/base", False),
        (None, "ghes.example:443/acme/base", False),
        (None, "ghes.example:8443/acme/base", True),
        (8443, "acme/base", False),
        (8443, "https://ghes.example/raw/apm-policy.yml", False),
        (8443, "other.example:9999/acme/base", False),
    ],
)
def test_an_extends_ref_stays_on_the_leaf_origin(
    leaf_port: int | None, ref: str, refused: bool
) -> None:
    message = extends_origin_crossed("ghes.example", leaf_port, ref)
    assert (message is not None) is refused, message
    if refused:
        assert "cross-origin reference rejected" in message


@pytest.mark.parametrize(
    ("leaf_port", "ref", "override"),
    [
        (
            8443,
            "dev.azure.com:9443/Coll/Pol/parent",
            "https://dev.azure.com:9443/Coll/Pol/_git/parent",
        ),
        (8443, "dev.azure.com/Coll/Pol/parent", "https://dev.azure.com/Coll/Pol/_git/parent"),
        (8443, "dev.azure.com:8443/Coll/Pol/parent", None),
        (None, "dev.azure.com:443/Coll/Pol/parent", None),
        (8443, "Pol/parent", None),
    ],
)
def test_an_ado_extends_parent_on_another_port_reads_as_its_url_form(
    leaf_port: int | None, ref: str, override: str | None
) -> None:
    """An Azure DevOps ``extends:`` parent naming another port of the leaf's host is
    read exactly as its ``https://`` URL form is, so both forms send the same requests;
    one on the leaf's origin, or a shorthand one, is read through the leaf's backend
    (#7236). It is never refused for the port alone."""
    from apm_cli.policy.discovery import _resolve_ado_parent_ref

    leaf = "dev.azure.com"
    resolved = _resolve_ado_parent_ref(ref, f"org:{leaf}/Coll", leaf)
    assert resolved is not None
    assert ado_parent_override(ref, resolved, leaf, leaf_port) == override
    assert extends_origin_crossed(leaf, leaf_port, ref) is None


@pytest.mark.parametrize(
    ("ref", "api_base"),
    [
        ("[::1]:8443/acme/.github", "https://[::1]:8443/api/v3"),
        ("[::1]/acme/.github", "https://[::1]/api/v3"),
        ("ghes.example:8443/acme/.github", "https://ghes.example:8443/api/v3"),
    ],
)
def test_an_ipv6_policy_ref_reads_a_bracketed_api_url(ref: str, api_base: str) -> None:
    """The policy reference of an IPv6 GitHub Enterprise Server host keeps its brackets
    and its port in the API URL the fetch uses (#7236)."""
    from apm_cli.core.host_providers import github_api_base

    host, port, owner, repo = github_policy_repo(ref)
    assert github_api_base(host, port) == api_base
    origin = github_policy_origin(host, port)
    assert github_policy_repo(f"{origin}/{owner}/{repo}")[:2] == (host, port)


_MAIN_REF = "ghes.example.com/acme/.github"  # the ref main c398a101 builds for this remote
_MAIN_KEY = "024904b292fe6814"  # its cache file key on main c398a101


def _discovered_ref(remote_url: str, port: int | None) -> str:
    origin = github_policy_host(remote_url, "ghes.example.com", port)
    return github_policy_refs("acme", origin, (".github",))[0]


@pytest.mark.parametrize(
    ("remote_url", "port"),
    [
        ("https://ghes.example.com/acme/app.git", None),
        ("https://ghes.example.com:443/acme/app.git", 443),
        ("ssh://git@ghes.example.com:2222/acme/app.git", 2222),
    ],
    ids=["no-port", "default-port", "ssh-port"],
)
def test_a_default_port_policy_ref_keeps_mains_cache_key(remote_url: str, port: int | None) -> None:
    """Upgrading never moves a cached policy: a ref with no HTTPS port, or the default
    one, is keyed byte for byte as on main (#7236)."""
    from apm_cli.policy.discovery_support import _cache_key

    ref = _discovered_ref(remote_url, port)
    assert ref == _MAIN_REF
    assert _cache_key(ref) == _MAIN_KEY


def test_a_non_default_port_keys_its_policy_apart() -> None:
    """A policy read on :8443 is never served from the :443 entry, or the reverse."""
    from apm_cli.policy.discovery_support import _cache_key

    ported = _discovered_ref("https://ghes.example.com:8443/acme/app.git", 8443)
    assert ported == "ghes.example.com:8443/acme/.github"
    assert _cache_key(ported) != _MAIN_KEY


def test_a_policy_cached_by_main_is_reused_offline_after_upgrade(tmp_path, monkeypatch) -> None:
    """An entry main wrote is read by this build with no fetch (cache only)."""
    from apm_cli.policy.discovery import _fetch_from_repo, _write_cache
    from apm_cli.policy.schema import ApmPolicy, DependencyPolicy

    monkeypatch.setenv("APM_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("APM_NO_CACHE", raising=False)
    project = tmp_path / "project"
    project.mkdir()
    policy = ApmPolicy(
        name="org", enforcement="block", dependencies=DependencyPolicy(deny=("x/y",))
    )
    _write_cache(_MAIN_REF, policy, project)
    assert (tmp_path / "cache" / "policy_v1").is_dir()

    ref = _discovered_ref("https://ghes.example.com/acme/app.git", None)
    result = _fetch_from_repo(ref, project, cache_only=True)

    assert result.cached is True
    assert result.policy is not None
    assert result.policy.dependencies.deny == ("x/y",)
