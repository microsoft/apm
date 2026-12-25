"""Copilot's third review round on PR #7045: each point is reproduced here or refuted."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from apm_cli.models.dependency.replacement import ReplacementBinding, ReplacementRequest
from apm_cli.models.dependency.reference import DependencyReference

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I1")]


def _request(parent: str | None) -> ReplacementRequest:
    return ReplacementRequest(
        parent=parent, ref=None, skills=None, targets=None, dev=False, exclude=("lint",)
    )


def test_two_replacement_requests_with_the_same_exclusion_keep_it() -> None:
    original = DependencyReference(repo_url="acme/base", skill_exclude=["lint"])
    binding = SimpleNamespace(
        requests=(_request("a"), _request("b")),
        original=original,
    )
    ReplacementBinding._select_from_requests(binding)
    assert binding.original.skill_exclude == ["lint"]
    assert binding.original.skill_subset is None
