"""``skill_pin_identity``: which declared spelling a ``--skill`` request takes (#7688).

Only ``owner/repo`` folds, and only where the casing owner says the request and the
entry are one package (``same_declared_package`` on a GitHub host with ``fold_git``,
the registry identity for a registry entry). Everything else stays as requested.
"""

from __future__ import annotations

import pytest

from apm_cli.install.skill_pin_identity import skill_pin_identity
from apm_cli.models.dependency.reference import DependencyReference
from tests.utils.config_cache import config_cache_for

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-consumer-manifest-rewrite")]

_GHES = "ghes.corp.test"


@pytest.fixture(autouse=True)
def _enterprise_host_and_registries(monkeypatch: pytest.MonkeyPatch) -> None:
    import apm_cli.config as _conf

    monkeypatch.setattr(
        _conf, "_config_cache", config_cache_for({"experimental": {"registries": True}})
    )
    monkeypatch.setenv("GITHUB_HOST", _GHES)


def _adopt(request: str, declared: list, registry: str | None = None, *, fold_git: bool = True):
    dep_ref = DependencyReference.parse(request)
    identity = skill_pin_identity(
        dep_ref,
        declared,
        registry,
        dependency_reference_cls=DependencyReference,
        fold_git=fold_git,
    )
    assert identity == dep_ref.get_identity()
    return dep_ref


@pytest.mark.parametrize(
    ("declared", "request_", "repo_url", "reference"),
    [
        ([{"git": "acme/skills", "ref": "1.0.0"}], "Acme/Skills#1.0.0", "acme/skills", "1.0.0"),
        ([{"git": "acme/skills", "ref": "1.0.0"}], "Acme/skills#2.0.0", "acme/skills", "2.0.0"),
        (
            [{"git": f"https://{_GHES}/acme/skills"}],
            f"https://{_GHES}/acme/Skills#1.0.0",
            "acme/skills",
            "1.0.0",
        ),
        (["acme/skills#1.0.0"], "Acme/skills#1.0.0", "acme/skills", "1.0.0"),
    ],
    ids=["git-short", "request-ref-kept", "git-url", "string"],
)
def test_a_github_host_request_takes_the_declared_owner_repo_spelling(
    declared: list, request_: str, repo_url: str, reference: str
) -> None:
    adopted = _adopt(request_, declared)
    assert (adopted.repo_url, adopted.reference) == (repo_url, reference)
    assert adopted.get_identity() == "acme/skills"


def test_a_registry_id_entry_lends_its_spelling() -> None:
    declared = [{"id": "acme/skills", "version": "1.0.0"}]
    adopted = _adopt("Acme/skills#1.0.0", declared, registry="fixture")
    assert adopted.repo_url == "acme/skills"
    assert adopted.reference == "1.0.0"


@pytest.mark.parametrize(
    ("declared", "request_"),
    [
        ([{"git": "https://gitlab.corp.test/acme/skills"}], "gitlab.corp.test/Acme/skills#1.0.0"),
        ([{"git": "Acme/Repo", "path": "skills/Foo"}], "acme/repo/skills/foo#1.0.0"),
        ([{"git": f"https://{_GHES}:8443/acme/skills"}], f"https://{_GHES}/Acme/skills#1.0.0"),
        ([{"git": "https://github.com/acme/skills"}], f"https://{_GHES}/Acme/skills#1.0.0"),
        ([{"git": "acme/other"}], "Acme/skills#1.0.0"),
    ],
    ids=["non-github-host", "virtual-path-case", "port", "other-host", "other-package"],
)
def test_no_spelling_is_taken_unless_an_owner_says_one_package(
    declared: list, request_: str
) -> None:
    requested = DependencyReference.parse(request_)
    adopted = _adopt(request_, declared)
    assert (adopted.repo_url, adopted.virtual_path, adopted.host, adopted.port) == (
        requested.repo_url,
        requested.virtual_path,
        requested.host,
        requested.port,
    )


def test_the_exact_spelling_is_kept_as_requested() -> None:
    adopted = _adopt("Acme/skills#1.0.0", [{"git": "Acme/skills"}, {"git": "acme/skills"}])
    assert adopted.repo_url == "Acme/skills"


def test_without_fold_git_a_git_entry_keeps_the_request_spelling() -> None:
    """#7690 is a separate step: a named request does not fold a git: entry."""
    adopted = _adopt("Acme/Skills#1.0.0", [{"git": "acme/skills"}], fold_git=False)
    assert adopted.repo_url == "Acme/Skills"


def test_a_package_declared_in_two_spellings_is_refused_not_picked() -> None:
    declared = [{"git": "acme/skills"}, {"git": "Acme/Skills", "alias": "upper"}]
    with pytest.raises(ValueError, match="more than one letter case"):
        _adopt("ACME/skills#1.0.0", declared)


def test_the_other_section_lends_every_spelling_it_declares() -> None:
    """Both spellings in the other section are lent, so validation sees them all and
    refuses the request with the same message (#7688)."""
    from apm_cli.install.skill_pin_identity import declared_skill_pin_requests

    other = [{"git": "acme/skills"}, {"git": "Acme/Skills", "alias": "upper"}]
    requests = declared_skill_pin_requests(
        ["Acme/skills#1.0.0"],
        other,
        None,
        selecting=True,
        dependency_reference_cls=DependencyReference,
        fold_git=True,
    )
    assert requests == other
