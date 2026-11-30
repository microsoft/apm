"""A Copilot marketplace url source keeps its repository subdirectory (#5582).

PROMISE: P-OWN-marketplace-source-admission -- ``apm pack`` emits a package in a
subdirectory of a non-GitHub repository as ``{"source": "url", "url", "path",
"sha"}`` in the Copilot marketplace and as ``git-subdir`` in the Claude one. Both
resolve to the same package: that subdirectory at the recorded commit.
PROMISE: P-LAW-transaction.failed_command_preserves_state -- a url source whose
path escapes the repository is refused with apm.yml, the lockfile and the
deployed tree unchanged.

Before #5582 the Copilot form dropped ``path`` and installed the repository root.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml
from tests.integration._marketplace_pack_kit import (
    MarketplacePackWorld,
    lock_dep,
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

_COPILOT = ".github/plugin/marketplace.json"
_CLAUDE = ".claude-plugin/marketplace.json"
_SUBDIR = "packages/tool"
# Primitive files a deployed repository root would add; the subdirectory deploys none.
_ROOT_ONLY = ("root-skill/SKILL.md", "root.agent.md")
_TOOL = ("tool-skill/SKILL.md", "tool.agent.md")


def _world(tmp_path: Path, binary: Path) -> tuple[MarketplacePackWorld, Path, str]:
    """A repository whose root and ``packages/tool`` are both packages, and its marketplace."""
    world = MarketplacePackWorld.create(tmp_path, binary)
    src = world.isolated.package_root
    mono = src / "mono"
    write(mono / "apm.yml", "name: mono\nversion: 1.0.0\ndescription: root\n")
    write(mono / ".apm" / "skills" / "root-skill" / "SKILL.md", skill_md("root-skill"))
    write(mono / ".apm" / "agents" / "root.agent.md", "---\ndescription: r\n---\n# root\n")
    tool = mono / _SUBDIR
    write(tool / "apm.yml", "name: tool\nversion: 1.0.0\ndescription: tool\n")
    write(tool / ".apm" / "skills" / "tool-skill" / "SKILL.md", skill_md("tool-skill"))
    write(tool / ".apm" / "agents" / "tool.agent.md", "---\ndescription: t\n---\n# tool\n")
    _, commit = world.publish("mono", mono)

    producer = src / "market"
    producer.mkdir(parents=True)
    source = remote_url("mono").removeprefix("https://")
    package = {"source": source, "ref": commit.sha, "version": "1.0.0", "description": "d"}
    manifest = {
        "name": "Url Market",
        "version": "1.0.0",
        "description": "url sources",
        "marketplace": {
            "owner": {"name": "acme", "url": "https://example.invalid/acme"},
            "outputs": {"claude": {}, "copilot": {}},
            "packages": [
                {"name": "tool", "subdir": _SUBDIR, **package},
                {"name": "whole", **package},
            ],
        },
    }
    dump_yaml(manifest, producer / "apm.yml")
    world.apm(producer, "pack")
    return world, producer, commit.sha


def _sources(producer: Path, rel: str) -> dict[str, dict]:
    plugins = json.loads((producer / rel).read_text(encoding="utf-8"))["plugins"]
    return {plugin["name"]: plugin["source"] for plugin in plugins}


def _install(world: MarketplacePackWorld, name: str, catalog: str, plugin: str, **kw) -> Path:
    project = world.consumer(name, targets=("copilot",))
    world.apm(
        project, "marketplace", "add", remote_url("market"), "--name", "mk", "--path", catalog
    )
    # Default policy discovery: admission runs under the policy a user gets.
    world.apm(project, "install", f"{plugin}@mk", **kw)
    return project


def _deployed(project: Path) -> dict[str, bytes]:
    return {
        rel: data
        for rel, data in tree_bytes(project, exclude=(".git", "apm_modules")).items()
        if rel.endswith(_TOOL + _ROOT_ONLY)
    }


def _has(project: Path, suffix: str) -> bool:
    return any(rel.endswith(f"/{suffix}") for rel in _deployed(project))


def test_copilot_url_source_installs_only_its_subdirectory(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world, producer, sha = _world(tmp_path, apm_binary_path)
    url = _sources(producer, _COPILOT)
    assert url["tool"]["source"] == "url" and url["tool"]["path"] == _SUBDIR, url
    assert url["tool"]["sha"] == sha, url
    assert "path" not in url["whole"], url
    assert _sources(producer, _CLAUDE)["tool"]["source"] == "git-subdir"
    world.publish("market", producer)

    copilot = _install(world, "from-copilot", _COPILOT, "tool")
    claude = _install(world, "from-claude", _CLAUDE, "tool")

    for project in (copilot, claude):
        for suffix in _TOOL:
            assert _has(project, suffix), (project.name, suffix, sorted(_deployed(project)))
        for suffix in _ROOT_ONLY:
            assert not _has(project, suffix), (project.name, suffix, sorted(_deployed(project)))
        row = lock_dep(world.lock(project), "acme/mono", _SUBDIR)
        assert row["resolved_commit"] == sha, row
    # I3: a frozen reinstall is byte-stable and audit --ci is clean.
    settled = LifecycleStateSnapshot.capture(copilot, targets=("copilot",))
    frozen = world.apm(copilot, "install", "--frozen", expect=None)
    assert frozen.returncode == 0, output(frozen)
    assert LifecycleStateSnapshot.capture(copilot, targets=("copilot",)) == settled
    audit = world.apm(copilot, "audit", "--ci")
    assert audit.returncode == 0, output(audit)
    assert _deployed(copilot) == _deployed(claude)
    assert len(_deployed(copilot)) == len(_TOOL), sorted(_deployed(copilot))

    # A url source without path still resolves the repository root.
    whole = _install(world, "whole", _COPILOT, "whole")
    for suffix in _ROOT_ONLY:
        assert _has(whole, suffix), (suffix, sorted(_deployed(whole)))
    assert lock_dep(world.lock(whole), "acme/mono")["resolved_commit"] == sha


def test_copilot_url_source_with_an_escaping_path_is_refused(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world, producer, _sha = _world(tmp_path, apm_binary_path)
    catalog = producer / _COPILOT
    document = json.loads(catalog.read_text(encoding="utf-8"))
    for plugin in document["plugins"]:
        if plugin["name"] == "tool":
            plugin["source"]["path"] = "../escape"
    catalog.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    world.publish("market", producer)
    project = world.consumer("escape", targets=("copilot",))
    world.apm(
        project, "marketplace", "add", remote_url("market"), "--name", "mk", "--path", _COPILOT
    )
    before = LifecycleStateSnapshot.capture(project, targets=("copilot",))

    result = world.apm(project, "install", "tool@mk", expect=None)

    assert result.returncode == 1, output(result)
    assert "url source path" in output(result), output(result)
    assert LifecycleStateSnapshot.capture(project, targets=("copilot",)) == before
