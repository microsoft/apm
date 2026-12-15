"""#5585 / #5592: GITHUB_HOST and GITHUB_URL are normalised once, and garbage fails closed.

One owner, ``utils.github_host.configured_github_host``, turns GITHUB_HOST into a
bare lowercase host (scheme, trailing slash and dot stripped). Every reader agrees
with it, an unusable value raises without echoing it and is never replaced by
github.com, and a port is rejected. The release check derives its API base through
``core.host_providers`` (#5592).
"""

from __future__ import annotations

import os
from unittest.mock import patch

import pytest

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise(
        "P-LAW-config.host_env_normalised_once",
        "P-LAW-auth.credentials_isolated",
    ),
]

_SCOPE_FORMS = ["https://acme.ghe.com", "HTTPS://ACME.GHE.COM/", "acme.ghe.com.", "acme.ghe.com"]
_GARBAGE = [
    "https://user:secret@ghes.example.com",
    "https://ghes.example.com/path",
    "https://ghes.example.com/?token=secret",
    "ftp://ghes.example.com",
    "https://",
    "not a host",
    "ghes.example.com:",
    "ghes.example.com:0",
    "ghes.example.com:99999",
]


@pytest.mark.parametrize("value", _SCOPE_FORMS)
def test_unqualified_dependency_parses_to_the_bare_host(value: str) -> None:
    from apm_cli.models.apm_package import DependencyReference
    from apm_cli.utils.github_host import configured_github_host, default_host

    with patch.dict(os.environ, {"GITHUB_HOST": value}, clear=True):
        assert configured_github_host() == "acme.ghe.com"
        assert default_host() == "acme.ghe.com"
        assert DependencyReference.parse("owner/repo").host == "acme.ghe.com"


@pytest.mark.parametrize(
    "value", ["https://ghes.example.com", "GHES.example.com.", "ghes.example.com"]
)
def test_every_reader_agrees_on_a_ghes_host(value: str) -> None:
    """N1: parsing, credential class and strict-mode host all see the same bare host."""
    from apm_cli.core.auth import AuthResolver
    from apm_cli.utils.github_host import is_github_hostname, strict_credential_host

    with patch.dict(os.environ, {"GITHUB_HOST": value}, clear=True):
        assert AuthResolver.classify_host("ghes.example.com").kind == "ghes"
        assert is_github_hostname("ghes.example.com")
        assert strict_credential_host() == "ghes.example.com"
        assert AuthResolver.classify_host("github.com").kind == "github"


@pytest.mark.parametrize("value", _GARBAGE)
def test_unusable_github_host_fails_closed_without_echoing_it(value: str) -> None:
    """B1/B2: already-broken input raises, never falls back to github.com or echoes the value."""
    from apm_cli.models.apm_package import DependencyReference
    from apm_cli.utils.github_host import InvalidGitHubHostError, default_host

    with patch.dict(os.environ, {"GITHUB_HOST": value}, clear=True):
        with pytest.raises(InvalidGitHubHostError) as error:
            default_host()
        with pytest.raises(ValueError) as parsed:
            DependencyReference.parse("owner/repo")
    for message in (str(error.value), str(parsed.value)):
        assert "secret" not in message
        assert "export GITHUB_HOST=https" not in message
        assert "GITHUB_HOST takes a host name" in message


@pytest.mark.parametrize(
    ("value", "host"),
    [
        ("ghes.example.com:8443", "ghes.example.com:8443"),
        ("GHES.example.com:8443/", "ghes.example.com:8443"),
        ("https://ghes.example.com:8443", "ghes.example.com:8443"),
        ("localhost", "localhost"),
        ("ghes_x.corp", "ghes_x.corp"),
        ("10.0.0.5:8443", "10.0.0.5:8443"),
    ],
)
def test_host_shapes_that_resolved_in_v0_39_2_still_resolve(value: str, host: str) -> None:
    """Regent port ruling: a host:port keeps its port and its v0.39.2 credential class."""
    from apm_cli.core.auth import AuthResolver
    from apm_cli.models.apm_package import DependencyReference

    env = {"GITHUB_HOST": value, "GITHUB_APM_PAT": "tok-port-5585"}
    with patch.dict(os.environ, env, clear=True):
        dependency = DependencyReference.parse("owner/repo")
        assert dependency.host == host
        assert dependency.to_github_url() == f"https://{host}/owner/repo"
        assert AuthResolver.classify_host(host).kind == "generic"
        assert AuthResolver().resolve(host).token is None


def test_invalid_host_error_hint_never_suggests_a_scheme() -> None:
    from apm_cli.utils.github_host import unsupported_host_error

    with patch.dict(os.environ, {"GITHUB_HOST": "https://user:secret@x"}, clear=True):
        message = unsupported_host_error("https")
    assert "secret" not in message


def test_host_free_reads_do_not_need_a_valid_github_host() -> None:
    """B3: importing the CLI and reading the version never resolves GITHUB_HOST."""
    with patch.dict(os.environ, {"GITHUB_HOST": "https://user:secret@x:1"}, clear=True):
        import apm_cli.cli  # noqa: F401
        from apm_cli.version import get_version

        assert get_version()


@pytest.mark.parametrize(
    ("github_url", "expected"),
    [
        ("https://acme.ghe.com.", "https://api.acme.ghe.com/repos/acme/apm/releases/latest"),
        ("https://acme.ghe.com/", "https://api.acme.ghe.com/repos/acme/apm/releases/latest"),
        ("HTTPS://ACME.GHE.COM", "https://api.acme.ghe.com/repos/acme/apm/releases/latest"),
        ("https://github.com", "https://api.github.com/repos/acme/apm/releases/latest"),
        ("https://github.com/", "https://api.github.com/repos/acme/apm/releases/latest"),
        (
            "https://ghes.example.com/",
            "https://ghes.example.com/api/v3/repos/acme/apm/releases/latest",
        ),
        (
            "https://ghes.example.com:8443",
            "https://ghes.example.com:8443/api/v3/repos/acme/apm/releases/latest",
        ),
    ],
)
def test_release_check_url_derives_from_the_host_owner(github_url: str, expected: str) -> None:
    """#5592: no path builds <host>./api/v3; GHE.com goes to api.<sub>."""
    from apm_cli.utils.version_checker import _build_releases_api_url

    assert _build_releases_api_url(github_url, "acme/apm") == expected


@pytest.mark.parametrize("github_url", ["https://acme.ghe.com.", "HTTPS://ACME.GHE.COM./"])
def test_release_check_token_follows_the_normalised_host(github_url: str) -> None:
    """#5592: a dotted GITHUB_URL keeps its token, presented only to the tenant API host."""
    import requests

    from apm_cli.utils import version_checker

    token = "tok-release-5592"
    calls: list[tuple[str, str | None]] = []

    def get(url, **kwargs):
        calls.append((url, dict(kwargs.get("headers") or {}).get("Authorization")))
        resp = requests.Response()
        resp.status_code = 200
        resp.url = url
        resp._content = b'{"tag_name": "v9.9.9"}'
        resp.headers["Content-Type"] = "application/json"
        return resp

    env = {"GITHUB_URL": github_url, "APM_REPO": "acme/apm", "GITHUB_APM_PAT": token}
    with patch.dict(os.environ, env, clear=True), patch("requests.get", side_effect=get):
        version_checker._reset_version_check_auth_resolver_for_tests()
        latest = version_checker.get_latest_version_from_github()
        version_checker._reset_version_check_auth_resolver_for_tests()

    assert latest == "9.9.9"
    assert calls == [("https://api.acme.ghe.com/repos/acme/apm/releases/latest", f"token {token}")]


@pytest.mark.parametrize(
    ("written", "canonical"),
    [
        ("GitHub.com/owner/repo", "github.com/owner/repo"),
        ("acme.ghe.com./owner/repo", "acme.ghe.com/owner/repo"),
        ("ACME.GHE.COM/owner/repo/skills/x#v1", "acme.ghe.com/owner/repo/skills/x#v1"),
    ],
)
def test_dependency_host_case_and_dot_parse_to_one_identity(written: str, canonical: str) -> None:
    """#5608: one lock key, one auth host and one dedupe entry per host."""
    from apm_cli.core.auth import AuthResolver
    from apm_cli.models.apm_package import DependencyReference

    with patch.dict(os.environ, {}, clear=True):
        first = DependencyReference.parse(written)
        second = DependencyReference.parse(canonical)
        assert first.host == second.host == canonical.split("/", 1)[0]
        assert first.get_unique_key() == second.get_unique_key()
        assert len({first.get_unique_key(), second.get_unique_key()}) == 1
        assert AuthResolver.classify_host(first.host) == AuthResolver.classify_host(second.host)


@pytest.mark.parametrize(
    ("github_url", "normalised"),
    [
        ("https://github.com.", "https://github.com"),
        ("HTTPS://GitHub.com/", "https://github.com"),
        ("https://acme.ghe.com./", "https://acme.ghe.com"),
        ("https://GHES.example.com:8443/prefix/", "https://ghes.example.com:8443/prefix"),
        ("https://user:secret@ghes.example.com", "https://ghes.example.com"),
    ],
)
def test_every_github_url_reader_sees_the_normalised_url(github_url: str, normalised: str) -> None:
    """#5592: version check, self-update and the no-direct gate read one GITHUB_URL."""
    from apm_cli.bootstrap_mirror import is_public_github_url
    from apm_cli.commands.self_update import _get_update_installer_url
    from apm_cli.core.host_providers import configured_github_url
    from apm_cli.utils.version_checker import _get_air_gap_github_url

    with patch.dict(os.environ, {"GITHUB_URL": github_url, "APM_REPO": "acme/apm"}, clear=True):
        assert configured_github_url() == normalised
        assert _get_air_gap_github_url() == normalised
        assert is_public_github_url(github_url) is (normalised == "https://github.com")
        installer = _get_update_installer_url(None)
    if normalised == "https://github.com":
        assert installer.startswith("https://aka.ms/")
    else:
        assert installer.startswith(f"{normalised}/acme/apm/raw/")
        assert "secret" not in installer


@pytest.mark.parametrize(
    "written",
    [
        "Art.Example.com/artifactory/github/owner/repo",
        "art.example.com./artifactory/github/owner/repo",
        "https://ART.example.com/artifactory/github/owner/repo",
    ],
)
def test_artifactory_prefix_survives_host_case_and_trailing_dot(written: str) -> None:
    """Copilot review: host normalisation must not drop the Artifactory VCS prefix."""
    from apm_cli.models.apm_package import DependencyReference

    dependency = DependencyReference.parse(written)
    assert dependency.host == "art.example.com"
    assert dependency.artifactory_prefix == "artifactory/github"
    assert dependency.repo_url == "owner/repo"
    assert dependency.is_artifactory()


@pytest.mark.parametrize(
    ("github_url", "normalised"),
    [
        ("https://[2001:DB8::1]/", "https://[2001:db8::1]"),
        ("https://[2001:db8::1]:8443/prefix/", "https://[2001:db8::1]:8443/prefix"),
    ],
)
def test_ipv6_github_url_keeps_its_brackets(github_url: str, normalised: str) -> None:
    """Copilot review: a bracketed IPv6 GITHUB_URL stays a usable authority everywhere."""
    from apm_cli.core.host_providers import normalize_github_url
    from apm_cli.utils.version_checker import _build_releases_api_url

    assert normalize_github_url(github_url) == normalised
    assert _build_releases_api_url(github_url, "acme/apm") == (
        f"{normalised}/api/v3/repos/acme/apm/releases/latest"
    )


@pytest.mark.parametrize(
    ("github_host", "strict", "github_com", "ghe_com"),
    [
        ("ghes.example.com:8443", "", True, True),
        ("ghes.example.com:8443", "1", False, False),
        ("github.com:443", "", True, True),
        ("github.com:443", "1", True, False),
        ("acme.ghe.com:8443", "", True, True),
        ("acme.ghe.com:8443", "1", False, True),
    ],
)
def test_host_port_credential_routing_matches_v0_39_2(
    github_host: str, strict: str, github_com: bool, ghe_com: bool
) -> None:
    """Port parity: with GITHUB_HOST=host:port the env token reaches the same hosts as v0.39.2.

    The table is v0.39.2's: a port makes a GHES server generic (no env token on
    any port); strict mode compares the configured hostname only, so
    ``github.com:443`` keeps github.com and ``acme.ghe.com:8443`` keeps that
    tenant, while other GitHub-family hosts are withheld.
    """
    from apm_cli.core.auth import AuthResolver
    from apm_cli.models.apm_package import DependencyReference

    env = {
        "GITHUB_HOST": github_host,
        "GITHUB_APM_PAT": "tok-port-parity",
        "APM_STRICT_HOST_CREDENTIALS": strict,
    }
    with patch.dict(os.environ, env, clear=True):
        dependency = DependencyReference.parse("acme/repo")
        resolver = AuthResolver(allow_external_fallback=False)
        reached = {
            "dependency": resolver.resolve(dependency.host, port=dependency.port).token is not None,
            "ghes.example.com:8443": resolver.resolve("ghes.example.com", port=8443).token
            is not None,
            "github.com": resolver.resolve("github.com").token is not None,
            "acme.ghe.com": resolver.resolve("acme.ghe.com").token is not None,
        }
    assert reached == {
        "dependency": False,
        "ghes.example.com:8443": False,
        "github.com": github_com,
        "acme.ghe.com": ghe_com,
    }


@pytest.mark.parametrize("spelling", ["Lifecycle.GHE.com", "lifecycle.ghe.com."])
def test_lock_written_with_an_older_host_spelling_loads_canonical(spelling: str) -> None:
    """#5608 upgrade: lock rows and deployment owners load under the parse-time host."""
    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
    from apm_cli.deps.lockfile import LockedDependency, LockFile

    deployed = ".agents/skills/dot-alpha/SKILL.md"
    lock = LockFile()
    lock.add_dependency(
        LockedDependency(
            repo_url="acme/dotted-host-skills",
            host="lifecycle.ghe.com",
            resolved_commit="a" * 40,
            resolved_ref="v1.0.0",
            is_virtual=True,
            virtual_path="skills/dot-alpha",
            deployed_files=[deployed],
            deployed_file_hashes={deployed: "sha256:" + "b" * 64},
        )
    )
    canonical = "lifecycle.ghe.com/acme/dotted-host-skills/skills/dot-alpha"

    old = LockFile.from_yaml(lock.to_yaml().replace("lifecycle.ghe.com", spelling))

    rows = old.get_package_dependencies()
    assert [(row.host, row.get_unique_key()) for row in rows] == [("lifecycle.ghe.com", canonical)]
    owners = {owner for record in old.deployment_ledger.records.values() for owner in record.owners}
    assert owners == {canonical}
    assert DeploymentLedgerCodec.owner_reference_violations(old) == ()


@pytest.mark.parametrize(
    ("key", "canonical"),
    [
        ("Corp.GHE.com/org/repo", "corp.ghe.com/org/repo"),
        ("Corp.GHE.com/Org/Repo/skills/X", "corp.ghe.com/org/repo/skills/X"),
        (
            "github.com./Team/Rules/prompts/Example.prompt.md",
            "team/rules/prompts/Example.prompt.md",
        ),
        ("ghes.example.com.:8443/org/repo/skills/x", "ghes.example.com:8443/org/repo/skills/x"),
        ("org/repo", "org/repo"),
        ("org/repo/skills/x", "org/repo/skills/x"),
        ("./packages/My.Pkg", "./packages/My.Pkg"),
        ("local:Packages/x", "local:Packages/x"),
        (".", "."),
    ],
)
def test_canonical_dependency_key_rewrites_only_the_host_segment(key: str, canonical: str) -> None:
    from apm_cli.models.dependency.identity import canonical_dependency_key

    assert canonical_dependency_key(key) == canonical


_ROUTE_SHAPES = [
    "https://github.com",
    "https://github.com:443",
    "https://github.com/prefix",
    "HTTPS://GitHub.com./",
    "https://www.github.com",
    "https://api.github.com",
    "http://github.com",
    "https://raw.githubusercontent.com",
    "https://github.com.evil.test",
    "https://notgithub.com",
    "https://ghes.example.com",
    "https://ghes.example.com:8443/prefix",
    "https://[2001:db8::1]:8443",
    "https://acme.ghe.com",
]
_NO_AUTHORITY = [
    "github.com",
    "//github.com",
    "///github.com",
    "\\\\github.com",
    "ftp://github.com",
    "user:secret@ghes.example.com",
    "https://user:secret@ghes.example.com:badport",
    "user:p@ss@ghes.example.com",
]


@pytest.mark.parametrize(
    ("github_url", "public"),
    [
        ("https://github.com:443", True),
        ("https://github.com/prefix", True),
        ("HTTPS://GitHub.com./", True),
        ("https://www.github.com", True),
        ("https://api.github.com", True),
        ("https://github.com.evil.test", False),
        ("https://notgithub.com", False),
        ("https://ghes.example.com", False),
    ],
)
def test_no_direct_mode_blocks_every_public_github_alias(github_url: str, public: bool) -> None:
    """Every alias that reaches public GitHub is blocked in no-direct mode; lookalikes are not."""
    from apm_cli.bootstrap_mirror import (
        installer_public_download_blocked,
        release_metadata_public_lookup_blocked,
    )

    with patch.dict(os.environ, {"APM_NO_DIRECT_FALLBACK": "1"}, clear=True):
        assert release_metadata_public_lookup_blocked(github_url) is public
        assert installer_public_download_blocked(github_url) is public


@pytest.mark.parametrize("github_url", _NO_AUTHORITY)
def test_github_url_without_an_http_authority_is_refused_before_any_route(github_url: str) -> None:
    """R119: schemeless, protocol-relative and backslash forms are refused with a named message.

    The message is the hint alone: the rejected value is never repeated, so
    credentials in any position stay out of the output.
    """
    from apm_cli.bootstrap_mirror import release_metadata_public_lookup_blocked
    from apm_cli.core.host_providers import (
        GITHUB_URL_HINT,
        InvalidGitHubUrlError,
        configured_github_url,
    )
    from apm_cli.utils.version_checker import ReleaseMetadataError, _get_air_gap_github_url

    env = {"GITHUB_URL": github_url, "APM_NO_DIRECT_FALLBACK": "1"}
    with patch.dict(os.environ, env, clear=True):
        with pytest.raises(InvalidGitHubUrlError) as refused:
            configured_github_url()
        with pytest.raises(ReleaseMetadataError) as release:
            _get_air_gap_github_url()
        with pytest.raises(InvalidGitHubUrlError):
            release_metadata_public_lookup_blocked(github_url)
    for message in (str(refused.value), str(release.value)):
        assert GITHUB_URL_HINT in message
        assert "secret" not in message
        assert "p@ss" not in message


@pytest.mark.parametrize("github_url", _ROUTE_SHAPES)
def test_no_direct_gate_classifies_the_hosts_the_routes_contact(github_url: str) -> None:
    """Gate == route: the verdict is whether a host the release or installer route uses is public."""
    from urllib.parse import urlsplit

    from apm_cli.bootstrap_mirror import (
        installer_public_download_blocked,
        release_metadata_public_lookup_blocked,
    )
    from apm_cli.commands.self_update import _get_update_installer_url, _ResolvedSelfUpdateRelease
    from apm_cli.core.host_providers import is_public_github_host
    from apm_cli.utils.version_checker import _build_releases_api_url

    release = _ResolvedSelfUpdateRelease(version="9.9.9", tag="v9.9.9")
    env = {"GITHUB_URL": github_url, "APM_REPO": "acme/apm"}
    with patch.dict(os.environ, env, clear=True):
        routes = (
            _build_releases_api_url(github_url, "acme/apm"),
            _get_update_installer_url(release),
        )
    public = any(is_public_github_host(urlsplit(route).hostname or "") for route in routes)
    with patch.dict(os.environ, {"APM_NO_DIRECT_FALLBACK": "1"}, clear=True):
        assert release_metadata_public_lookup_blocked(github_url) is public
        assert installer_public_download_blocked(github_url) is public


def test_self_update_installer_receives_the_normalised_github_url() -> None:
    """Copilot review: the installer subprocess sees the GITHUB_URL APM itself resolved."""
    from apm_cli.commands.self_update import (
        _build_self_update_installer_env,
        _ResolvedSelfUpdateRelease,
    )

    release = _ResolvedSelfUpdateRelease(version="9.9.9", tag="v9.9.9")
    env = {"GITHUB_URL": " HTTPS://GH.Corp.com./ ", "PATH": os.environ.get("PATH", "")}
    with patch.dict(os.environ, env, clear=True):
        handed = _build_self_update_installer_env(release)
    assert handed["GITHUB_URL"] == "https://gh.corp.com"


def test_legacy_trailing_dot_lock_keeps_its_graph_edges_and_owners() -> None:
    """Copilot review: edges and owners written under a dotted host follow the loaded keys."""
    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
    from apm_cli.deps.lockfile import LockedDependency, LockFile

    deployed = {
        "github.com.": ".agents/skills/rules/SKILL.md",
        "ghes.": ".agents/skills/g/SKILL.md",
    }
    lock = LockFile()
    lock.replacements = []
    for host in ("corp.ghe.com.", "github.com.", "ghes."):
        parent = LockedDependency(repo_url="org/parent", host=host, resolved_commit="a" * 40)
        lock.add_dependency(parent)
        lock.add_dependency(
            LockedDependency(
                repo_url="org/rules",
                host=host,
                resolved_commit="b" * 40,
                resolved_by=parent.get_unique_key(),
                depth=2,
                deployed_files=[deployed[host]] if host in deployed else [],
                deployed_file_hashes={deployed[host]: "sha256:" + "c" * 64}
                if host in deployed
                else {},
            )
        )

    old = LockFile.from_yaml(lock.to_yaml())

    keys = sorted(old.dependencies)
    assert keys == [
        "corp.ghe.com/org/parent",
        "corp.ghe.com/org/rules",
        "ghes/org/parent",
        "ghes/org/rules",
        "org/parent",
        "org/rules",
    ]
    parents = {dep.get_unique_key(): dep.resolved_by for dep in old.get_package_dependencies()}
    assert parents["corp.ghe.com/org/rules"] == "corp.ghe.com/org/parent"
    assert parents["org/rules"] == "org/parent"
    assert parents["ghes/org/rules"] == "ghes/org/parent"
    assert DeploymentLedgerCodec.owner_reference_violations(old) == ()


@pytest.mark.parametrize(
    ("spelling", "legacy", "loaded"),
    [
        ("Corp.GHE.com", "Corp.GHE.com/", "corp.ghe.com/"),
        ("github.com.", "github.com./", ""),
        ("ghes.", "ghes./", "ghes/"),
    ],
)
def test_legacy_receipt_binding_matches_the_loaded_lock_claim(
    spelling: str, legacy: str, loaded: str
) -> None:
    """Copilot review: a legacy receipt binding stays trusted after owners load canonical.

    ``_trusted_hash`` trusts a receipt only when its binding equals
    ``[active_owner, signature of the lockfile claim]``. The receipt here was
    written with the older owner spelling; after the load migration it must
    equal the binding derived from the same lock loaded canonical.
    """
    import json

    from apm_cli.core.receipt_history import canonical_bindings
    from apm_cli.deps.lockfile import LockedDependency, LockFile

    deployed = ".agents/skills/rules/SKILL.md"
    lock = LockFile()
    lock.add_dependency(
        LockedDependency(
            repo_url="org/rules",
            host=spelling,
            resolved_commit="a" * 40,
            deployed_files=[deployed],
            deployed_file_hashes={deployed: "sha256:" + "b" * 64},
        )
    )
    current = next(iter(LockFile.from_yaml(lock.to_yaml()).deployment_ledger.records.values()))

    def binding(key: str, owner: str) -> list[str]:
        claim = sorted([(key, (owner,), owner)])
        return [owner, json.dumps(claim, separators=(",", ":"))]

    receipt = binding(current.locator.key, f"{legacy}org/rules")
    expected = binding(current.locator.key, f"{loaded}org/rules")

    assert current.owners == (f"{loaded}org/rules",)
    assert current.active_owner == f"{loaded}org/rules"
    assert receipt != expected
    assert canonical_bindings({"k": receipt}) == {"k": expected}


@pytest.mark.parametrize(
    "lock_row",
    [
        {"repo_url": "Team/Rules", "host": "corp.ghe.com.", "port": 8443},
        {"repo_url": "Team/Rules", "host": "GitHub.com", "port": 8443},
        {"repo_url": "Team/Rules", "host": "gitlab.example.com.", "port": 8443},
    ],
    ids=["ghe-port", "github-port", "gitlab-port"],
)
def test_a_migrated_owner_key_matches_the_loaded_dependency_key(lock_row: dict) -> None:
    """#5709 review: a ported key migrates to exactly the key its lock row loads as, so
    owners, receipts and parents still find their dependency after the upgrade."""
    from apm_cli.deps.lockfile import LockedDependency
    from apm_cli.models.dependency.identity import canonical_dependency_key

    written = f"{lock_row['host']}:{lock_row['port']}/{lock_row['repo_url']}"
    loaded = LockedDependency.from_dict(dict(lock_row)).get_unique_key()

    assert canonical_dependency_key(written) == loaded


_DISTINCT_ROWS = [
    {"repo_url": "Acme/Repo", "host": "github.com"},
    {"repo_url": "Acme/Repo", "host": "github.com", "port": 8443},
    {"repo_url": "Acme/Repo", "host": "github.com", "port": 443},
    {"repo_url": "Acme/Repo", "host": "acme.ghe.com"},
    {"repo_url": "Acme/Repo", "host": "acme.ghe.com", "port": 8443},
    {"repo_url": "Acme/Repo", "host": "ghes.example.com", "port": 8443},
    {"repo_url": "Acme/Repo", "host": "gitlab.com", "port": 8443},
    {"repo_url": "Acme/Repo", "host": "git.example.com", "port": 8443},
]


@pytest.mark.parametrize("spelling", ["as-written", "upper-host-trailing-dot"])
def test_host_casing_never_merges_two_hosts_lock_rows(spelling: str) -> None:
    """S22 (AUD): the any-port GitHub casing rule in canonical_dependency_key folds
    only the owner/repository case of ONE host and port; two hosts, or one host on
    two ports, never share a key, so their lock rows and owners never merge. Same
    repository, any host spelling: the key its lock row loads as."""
    from apm_cli.deps.lockfile import LockedDependency
    from apm_cli.models.dependency.identity import canonical_dependency_key

    def written(row: dict) -> str:
        host = row["host"].upper() + "." if spelling != "as-written" else row["host"]
        port = f":{row['port']}" if row.get("port") else ""
        return f"{host}{port}/{row['repo_url']}"

    with patch.dict(os.environ, {"GITHUB_HOST": "ghes.example.com"}):
        loaded = [LockedDependency.from_dict(dict(row)).get_unique_key() for row in _DISTINCT_ROWS]
        migrated = [canonical_dependency_key(written(row)) for row in _DISTINCT_ROWS]

    assert len(set(loaded)) == len(_DISTINCT_ROWS), loaded
    assert len(set(migrated)) == len(_DISTINCT_ROWS), migrated
    assert migrated == loaded
