"""Every documented semver range parses on both resolve paths (#6702).

A docs-examples oracle: each range the specification table or a guide shows as
valid must still appear on that page, route to semver for a git ``ref:``, be
accepted for a marketplace ``version:`` and pass the registry gate.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.deps.registry.semver import is_semver_range
from apm_cli.models.dependency.reference import DependencyReference

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-git-semver-preflight-resolution")]

_DOCS = Path(__file__).resolve().parents[3] / "docs" / "src" / "content" / "docs"

DOCUMENTED_RANGES = [
    ("reference/manifest-schema.md", "^1.2.0"),
    ("reference/manifest-schema.md", "~1.4"),
    ("reference/manifest-schema.md", ">=2.0 <3"),
    ("reference/manifest-schema.md", "1.5.x"),
    ("reference/manifest-schema.md", "~2.1.0"),
    ("reference/manifest-schema.md", "^2.0"),
    ("reference/manifest-schema.md", ">=1.4"),
    ("reference/manifest-schema.md", ">=3.0"),
    ("reference/cli/install.md", "~1.4"),
    ("reference/cli/install.md", ">=2.0 <3"),
    ("consumer/install-packages.md", "~1.4"),
    ("consumer/install-packages.md", ">=2.0 <3"),
    ("reference/registries.md", "^1.0"),
    ("reference/registries.md", "~2"),
    ("reference/registries.md", ">=1.0"),
    ("specs/openapm-v0.1.md", "^1 \\|\\| ^2"),
    ("specs/openapm-v0.1.md", ">=1.0.0, <2.0.0"),
    ("specs/openapm-v0.1.md", "~2.0"),
    ("specs/openapm-v0.1.md", ">=1.0,<2.0"),
    ("specs/openapm-v0.1.md", ">=1.2.0-alpha <1.3.0"),
    ("specs/openapm-v0.1.md", "contoso/security-baseline#^2.0"),
]


def _range_of(example: str) -> str:
    """The range an example spells: table cells escape ``|`` and shorthand prefixes a package."""
    return example.replace("\\|", "|").rsplit("#", 1)[-1]


@pytest.mark.parametrize(("page", "example"), DOCUMENTED_RANGES)
def test_documented_range_parses_on_every_path(page, example):
    text = (_DOCS / page).read_text(encoding="utf-8")
    # Inline code, or a YAML list item in a worked example.
    assert f"`{example}`" in text or f"- {example}\n" in text, (page, example)
    spec = _range_of(example)
    assert is_semver_range(spec), spec
    git_dep = DependencyReference.parse_from_dict(
        {"git": "https://github.com/acme/repo.git", "ref": spec}
    )
    assert git_dep.ref_kind == "semver", spec
    marketplace_dep = DependencyReference.parse_from_dict(
        {"name": "secrets-vault", "marketplace": "acme", "version": spec}
    )
    assert marketplace_dep.marketplace_version_spec == spec
