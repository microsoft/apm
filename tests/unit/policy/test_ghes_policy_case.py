"""Policy case rule by direction (#5965, req-pl-018).

Inside the fold set (github.com, ``*.ghe.com``) allow, deny and require all
fold, as identity does. On every other host identity keeps its case; a deny
matches repository coordinates in any case (it can only block more), while
allow and require match exactly (narrower fails closed). GITHUB_HOST never
changes any of it.
"""

from __future__ import annotations

import pytest

from apm_cli.models.dependency.reference import DependencyReference
from apm_cli.policy.policy_checks import (
    _check_dependency_allowlist,
    _check_dependency_denylist,
    _check_required_packages,
)
from apm_cli.policy.schema import DependencyPolicy

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-credential-origin-scope")]

GHES = "ghes.corp.test"


@pytest.fixture(params=[None, GHES, "other.corp.test"], ids=["unset", "ghes", "other"])
def github_host(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    if request.param is None:
        monkeypatch.delenv("GITHUB_HOST", raising=False)
    else:
        monkeypatch.setenv("GITHUB_HOST", request.param)


def _dep(host: str, path: str) -> DependencyReference:
    return DependencyReference.parse(f"https://{host}/{path}.git")


@pytest.mark.usefixtures("github_host")
@pytest.mark.parametrize("host", ["github.com", "corp.ghe.com"])
def test_the_fold_set_folds_every_direction(host: str) -> None:
    pattern = "Acme/Evil" if host == "github.com" else f"{host}/Acme/Evil"
    assert not _check_dependency_denylist(
        [_dep(host, "acme/evil")], DependencyPolicy(deny=(pattern,))
    ).passed
    allow = "Acme/*" if host == "github.com" else f"{host}/Acme/*"
    assert _check_dependency_allowlist(
        [_dep(host, "acme/x")], DependencyPolicy(allow=(allow,))
    ).passed
    # Host-qualified: a hostless require names the configured default host (#3993).
    require = f"{host}/Acme/Base"
    assert _check_required_packages(
        [_dep(host, "acme/base")], DependencyPolicy(require=(require,))
    ).passed


@pytest.mark.usefixtures("github_host")
@pytest.mark.parametrize("host", [GHES, "gitlab.corp.test"])
def test_other_hosts_deny_any_case_but_allow_and_require_exactly(host: str) -> None:
    assert not _check_dependency_denylist(
        [_dep(host, "Org/Repo")], DependencyPolicy(deny=(f"{host}/org/*",))
    ).passed, "a respelled declaration must not pass a deny"
    assert not _check_dependency_denylist(
        [_dep(host, "Org/Repo")], DependencyPolicy(deny=("org/repo",))
    ).passed, "a hostless deny blocks too"
    assert not _check_dependency_allowlist(
        [_dep(host, "Org/Repo")], DependencyPolicy(allow=(f"{host}/org/*",))
    ).passed, "allow fails closed when the case differs"
    assert _check_dependency_allowlist(
        [_dep(host, "Org/Repo")], DependencyPolicy(allow=(f"{host}/Org/*",))
    ).passed
    assert not _check_required_packages(
        [_dep(host, "Org/Base")], DependencyPolicy(require=(f"{host}/org/base",))
    ).passed, "require fails closed when the case differs"
