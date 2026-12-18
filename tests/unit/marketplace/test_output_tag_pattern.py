"""Every marketplace output lets a consumer recover the producer's tag pattern (#5963).

A semver range on a marketplace dependency resolves through the plugin's tag
pattern. Claude and Codex record it as ``source.tag_pattern``. The Copilot CLI
catalog schema has no such key, so the Copilot output records the resolved
``version`` next to the rendered ``ref`` and the consumer derives the pattern.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from apm_cli.marketplace.builder import ResolvedPackage
from apm_cli.marketplace.models import parse_marketplace_json
from apm_cli.marketplace.output_mappers import MARKETPLACE_OUTPUT_MAPPERS
from apm_cli.marketplace.tag_pattern import render_tag
from apm_cli.marketplace.yml_schema import MarketplaceConfig, MarketplaceOwner, PackageEntry

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-marketplace-tag-pattern")]
SHA = "0123456789abcdef0123456789abcdef01234567"
# Copilot CLI marketplace.json source object (docs.github.com, cli-plugin-reference).
_COPILOT_SOURCE_KEYS = {"source", "repo", "url", "ref", "sha", "path"}


def _consumer_plugin(mapper: str, *, pattern: str, ref: str, subdir: str | None):
    entry = PackageEntry(
        name="review", source="acme/skills", version="^1.0.0", subdir=subdir, category="Tools"
    )
    pkg = replace(
        ResolvedPackage("review", "acme/skills", subdir, ref, SHA, "^1.0.0", (), False),
        effective_tag_pattern=pattern,
    )
    config = MarketplaceConfig(
        name="acme",
        description="",
        version="1.0.0",
        owner=MarketplaceOwner(name="Acme"),
        outputs=(mapper,),
        packages=(entry,),
    )
    doc = MARKETPLACE_OUTPUT_MAPPERS[mapper].compose(config=config, resolved=(pkg,)).document
    plugin = parse_marketplace_json(doc, "acme").find_plugin("review")
    assert plugin is not None, doc
    return doc["plugins"][0], plugin


@pytest.mark.parametrize("subdir", [None, "packages/review"], ids=["root", "subdir"])
@pytest.mark.parametrize(
    ("pattern", "ref"),
    [
        ("review-v{version}", "review-v1.0.0"),
        ("v{version}", "v1.0.0"),
        ("release.{version}", "release.1.0.0"),
        ("review.v{version}", "review.v1.0.0"),
    ],
    ids=["package-pattern", "default-pattern", "dot-before", "dot-prefix"],
)
@pytest.mark.parametrize("mapper", sorted(MARKETPLACE_OUTPUT_MAPPERS))
def test_every_output_carries_the_effective_tag_pattern_to_the_consumer(
    mapper: str, pattern: str, ref: str, subdir: str | None
) -> None:
    emitted, plugin = _consumer_plugin(mapper, pattern=pattern, ref=ref, subdir=subdir)
    assert plugin.tag_pattern is not None, emitted
    for version in ("1.0.0", "2.3.4"):
        assert render_tag(plugin.tag_pattern, name="review", version=version) == render_tag(
            pattern, name="review", version=version
        )
    if mapper == "copilot":
        assert set(emitted["source"]) <= _COPILOT_SOURCE_KEYS, emitted
        assert emitted["version"] == "1.0.0", emitted


def _catalog_plugin(source: dict, version: str | None = None):
    entry: dict = {"name": "review", "source": source}
    if version is not None:
        entry["version"] = version
    doc = {"name": "acme", "owner": {"name": "Acme"}, "plugins": [entry]}
    plugin = parse_marketplace_json(doc, "acme").find_plugin("review")
    assert plugin is not None
    return plugin


_REPO = {"source": "github", "repo": "acme/skills"}


@pytest.mark.parametrize(
    ("ref", "version", "expected"),
    [
        ("review-v1.0.0", "1.0.0", "review-v{version}"),
        ("v2.3.4", "2.3.4", "v{version}"),
        ("main", "1.0.0", None),
        (SHA, "1.0.0", None),
        ("review-v1.0.1", "1.0.0", None),
        ("1.0.0-rc-1.0.0", "1.0.0", None),
        ("v11.0.0", "1.0.0", None),
        ("review-v1.0.0", "^1.0.0", None),
        ("review-v1.0.0", None, None),
        ("review--v1.0.0-rc.1", "1.0.0", None),
        ("v1.0.0+build.5", "1.0.0", None),
        ("release/1.0.0", "1.0.0", None),
        ("v1.0.0.1", "1.0.0", None),
        ("v1.1.0.0", "1.0.0", None),
        ("release.1.0.0", "1.0.0", "release.{version}"),
        ("review-v1.0.0.release", "1.0.0", None),
        ("v1.0.0rc1", "1.0.0", None),
        ("v1.0.0.rc1", "1.0.0", None),
        ("review-v1.0.0-rc.1", "1.0.0-rc.1", "review-v{version}"),
    ],
    ids=[
        "rendered-tag",
        "plain-tag",
        "main-branch",
        "sha",
        "version-absent",
        "version-twice",
        "version-inside-a-number",
        "range-version",
        "no-version",
        "prerelease-suffix",
        "build-suffix",
        "branch",
        "longer-version-after",
        "longer-version-before",
        "dot-before",
        "literal-suffix",
        "bare-rc-suffix",
        "dot-rc-suffix",
        "prerelease-version",
    ],
)
def test_a_source_without_tag_pattern_derives_it_from_ref_and_version(
    ref: str, version: str | None, expected: str | None
) -> None:
    plugin = _catalog_plugin({**_REPO, "ref": ref}, version)
    assert plugin.tag_pattern == expected


def test_an_explicit_source_tag_pattern_wins_over_the_derivation() -> None:
    source = {**_REPO, "ref": "review-v1.0.0", "tag_pattern": "{name}-v{version}"}
    assert _catalog_plugin(source, "1.0.0").tag_pattern == "{name}-v{version}"
