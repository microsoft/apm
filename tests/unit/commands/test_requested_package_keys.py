"""Owner tests: ``apm update <key>`` maps an exact key to its own dependency (#5879)."""

from __future__ import annotations

import pytest

from apm_cli.commands._helpers import resolve_requested_packages
from apm_cli.models.dependency.reference import DependencyReference

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-dependency-cli-selection")]

_FILE = "org/tool/prompts/review.prompt.md"


@pytest.mark.parametrize("repo_first", [False, True], ids=["file-first", "repo-first"])
def test_an_exact_key_selects_its_own_dependency(repo_first: bool) -> None:
    """A virtual package's repo_url alias never shadows the repository's own key."""
    file_dep = DependencyReference.parse(_FILE)
    repo_dep = DependencyReference.parse("org/tool")
    deps = [repo_dep, file_dep] if repo_first else [file_dep, repo_dep]
    assert resolve_requested_packages(("org/tool",), deps) == ["org/tool"]
    assert resolve_requested_packages((_FILE,), deps) == [_FILE]


def test_an_alias_still_resolves_when_no_exact_key_matches() -> None:
    """The repository name stays an alias of the first dependency that holds it."""
    deps = [DependencyReference.parse(_FILE), DependencyReference.parse("acme/other")]
    assert resolve_requested_packages(("org/tool",), deps) == [_FILE]
    assert resolve_requested_packages(("other",), deps) == ["acme/other"]
