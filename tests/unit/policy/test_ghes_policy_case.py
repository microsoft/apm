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


# -- a deny never narrows (#5965, AUD) -----------------------------------------
# A ``**`` pattern stops folding at the glob while the subject folds every
# repository segment, so the deny is tried under the identity rule too.

_GLOB_DEPS = {
    "ghes": f"https://{GHES}/Org/Repo.git",
    "gitlab": "gitlab.com/Grp/Sub/Repo",
    "ado": "https://dev.azure.com/Org/Proj/_git/Repo",
}


@pytest.mark.usefixtures("github_host")
@pytest.mark.parametrize(
    ("dep", "pattern"),
    [
        ("ghes", "**/Repo"),
        ("ghes", "**/repo"),
        ("ghes", f"{GHES}/**/Repo"),
        ("ghes", "org/**"),
        ("gitlab", "**/Repo"),
        ("gitlab", "Grp/**/Repo"),
        ("gitlab", "**/Sub/Repo"),
        ("gitlab", "grp/**/repo"),
        ("ado", "**/Repo"),
        ("ado", "**/repo"),
    ],
)
def test_glob_deny_blocks_in_any_case_on_other_hosts(dep: str, pattern: str) -> None:
    ref = DependencyReference.parse(_GLOB_DEPS[dep])

    assert not _check_dependency_denylist([ref], DependencyPolicy(deny=(pattern,))).passed


class _ExactSubject:
    """The same dependency judged by the identity rule alone, as before #5965."""

    def __init__(self, ref: DependencyReference) -> None:
        self._ref = ref
        self.case_insensitive_identity_prefix_segments = (
            ref.case_insensitive_identity_prefix_segments
        )
        self.deny_case_insensitive_identity_prefix_segments = (
            ref.case_insensitive_identity_prefix_segments
        )
        self.policy_host = ref.policy_host
        self.is_virtual = ref.is_virtual
        self.virtual_path = ref.virtual_path

    def get_canonical_dependency_string(self) -> str:
        return self._ref.get_canonical_dependency_string()

    def get_unique_key(self) -> str:
        return self._ref.get_unique_key()


_CORPUS = (
    "**/Repo",
    "**/repo",
    "**/REPO",
    "Org/*",
    "org/*",
    "Org/Repo",
    "org/repo",
    "**",
    "Grp/**",
    "grp/**",
    "Grp/**/Repo",
    "**/Sub/Repo",
    "Org/Proj/**",
    "*/Repo",
    "x/**",
)


@pytest.mark.parametrize(
    "dependency",
    [
        *_GLOB_DEPS.values(),
        "Org/Repo",
        "corp.ghe.com/Org/Repo",
        "gitlab.corp.test/Org/Repo",
        "ghes.corp.test/Org/Repo/skills/Tool",
    ],
)
def test_deny_is_a_superset_of_the_exact_identity_rule(dependency: str) -> None:
    ref = DependencyReference.parse(dependency)
    host = ref.policy_host
    patterns = _CORPUS + tuple(f"{host}/{pattern}" for pattern in _CORPUS)

    def denied(subject: object) -> set[str]:
        return {
            pattern
            for pattern in patterns
            if not _check_dependency_denylist([subject], DependencyPolicy(deny=(pattern,))).passed
        }

    exact = denied(_ExactSubject(ref))
    widened = denied(ref)
    assert exact <= widened, sorted(exact - widened)
