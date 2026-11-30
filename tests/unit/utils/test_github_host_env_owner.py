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
    "ghes.example.com:8443",
    "https://user:secret@ghes.example.com",
    "https://ghes.example.com/path",
    "https://ghes.example.com/?token=secret",
    "ftp://ghes.example.com",
    "https://",
    "not a host",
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
    from apm_cli.core.auth import AuthResolver, _strict_configured_host
    from apm_cli.utils.github_host import is_github_hostname

    with patch.dict(os.environ, {"GITHUB_HOST": value}, clear=True):
        assert AuthResolver.classify_host("ghes.example.com").kind == "ghes"
        assert is_github_hostname("ghes.example.com")
        assert _strict_configured_host() == "ghes.example.com"
        assert AuthResolver.classify_host("github.com").kind == "github"


@pytest.mark.parametrize("value", _GARBAGE)
def test_unusable_github_host_fails_closed_without_echoing_it(value: str) -> None:
    """B1/B2/port: raise, never fall back to github.com, never repeat the raw value."""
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
        assert "bare host" in message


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
