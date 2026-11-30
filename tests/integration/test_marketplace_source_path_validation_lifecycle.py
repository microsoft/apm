"""Malformed marketplace source paths are refused by name on every route (#5635).

PROMISE: P-OWN-marketplace-source-admission -- one validator decides every
remote source path, packed and legacy (github, git-subdir, gitlab, url). A
path that is not a non-empty string (``0``, ``false``, ``[]``, ``{}``) or that
has an empty, dot or traversal segment (``packages//tool``) is refused: exit 1,
a message naming the plugin, and nothing installed. It never installs the
repository root and never surfaces an unnamed ``AttributeError``.
PROMISE: P-LAW-transaction.failed_command_preserves_state -- the refused
install leaves apm.yml, the lockfile and the deployed tree as they were.

CELL: OP=install SRC=marketplace(packed qualified | legacy in-marketplace)
PATH=falsy non-string | empty segment, plus a valid legacy subdirectory control.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.integration._marketplace_pack_kit import (
    HOST,
    MarketplacePackWorld,
    output,
    remote_url,
    skill_md,
    tree_bytes,
    write,
)
from tests.utils.lifecycle_state import LifecycleStateSnapshot

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise(
        "P-OWN-marketplace-source-admission",
        "P-LAW-transaction.failed_command_preserves_state",
    ),
]

_CATALOG = ".claude-plugin/marketplace.json"
_SUBDIR = "packages/tool"
_IN_MARKET = "acme/market"
_PACKED_REPO = f"{HOST}/acme/market"

REFUSED = {
    "packed-github-zero": {"source": "github", "repo": _PACKED_REPO, "path": 0},
    "packed-url-empty-list": {"source": "url", "url": remote_url("market"), "path": []},
    "packed-gitlab-false": {"source": "gitlab", "repo": _PACKED_REPO, "subdir": False},
    "legacy-github-false": {"source": "github", "repo": _IN_MARKET, "path": False},
    "legacy-git-subdir-empty-dict": {"source": "git-subdir", "repo": _IN_MARKET, "subdir": {}},
    "legacy-github-empty-segment": {
        "source": "github",
        "repo": _IN_MARKET,
        "path": "packages//tool",
    },
    "legacy-git-subdir-empty-segment": {
        "source": "git-subdir",
        "repo": _IN_MARKET,
        "subdir": "packages//tool",
    },
    "legacy-gitlab-empty-segment": {
        "source": "gitlab",
        "repo": _IN_MARKET,
        "path": "packages//tool",
    },
}


def _market(world: MarketplacePackWorld, source: dict) -> None:
    """Publish a marketplace repository holding a root package, ``packages/tool``
    and a catalog whose single plugin ``tool`` has *source*."""
    tree = world.isolated.package_root / "market"
    write(tree / "apm.yml", "name: market\nversion: 1.0.0\ndescription: root\n")
    write(tree / ".apm" / "skills" / "root-skill" / "SKILL.md", skill_md("root-skill"))
    tool = tree / _SUBDIR
    write(tool / "apm.yml", "name: tool\nversion: 1.0.0\ndescription: tool\n")
    write(tool / ".apm" / "skills" / "tool-skill" / "SKILL.md", skill_md("tool-skill"))
    catalog = {
        "name": "market",
        "owner": {"name": "acme"},
        "plugins": [{"name": "tool", "description": "d", "source": source}],
    }
    write(tree / _CATALOG, json.dumps(catalog, indent=2) + "\n")
    world.publish("market", tree)


def _consumer(world: MarketplacePackWorld, name: str) -> Path:
    project = world.consumer(name, targets=("copilot",))
    world.apm(
        project, "marketplace", "add", remote_url("market"), "--name", "mk", "--path", _CATALOG
    )
    return project


def _skills(project: Path) -> list[str]:
    return sorted(
        rel
        for rel in tree_bytes(project, exclude=(".git", "apm_modules"))
        if rel.endswith("/SKILL.md")
    )


@pytest.mark.parametrize("source", REFUSED.values(), ids=REFUSED.keys())
def test_malformed_source_path_is_refused_by_name(
    tmp_path: Path, apm_binary_path: Path, source: dict
) -> None:
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    _market(world, source)
    project = _consumer(world, "refused")
    before = LifecycleStateSnapshot.capture(project, targets=("copilot",))
    modules_before = (
        tree_bytes(project / "apm_modules") if (project / "apm_modules").exists() else None
    )

    result = world.apm(project, "install", "tool@mk", expect=None)

    text = output(result)
    assert result.returncode == 1, text
    assert "Plugin 'tool' has an invalid" in text, text
    assert "Traceback" not in text and "AttributeError" not in text, text
    assert _skills(project) == [], _skills(project)
    assert LifecycleStateSnapshot.capture(project, targets=("copilot",)) == before
    # Nothing cloned or materialized: apm_modules is absent, or byte-identical.
    modules = project / "apm_modules"
    modules_after = tree_bytes(modules) if modules.exists() else None
    assert modules_after == modules_before, sorted(modules_after or {})


def test_valid_legacy_subdirectory_still_installs(tmp_path: Path, apm_binary_path: Path) -> None:
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    _market(world, {"source": "github", "repo": _IN_MARKET, "path": _SUBDIR})
    project = _consumer(world, "valid")

    result = world.apm(project, "install", "tool@mk", expect=None)

    assert result.returncode == 0, output(result)
    skills = _skills(project)
    assert any(rel.endswith("/tool-skill/SKILL.md") for rel in skills), skills
    assert not any(rel.endswith("/root-skill/SKILL.md") for rel in skills), skills
