"""`apm pack` bundles carry coherent versions and install as bundles (#3408, #3604, #3649).

Chain: stale authored plugin.json (root + .claude-plugin) -> pack every bundle
format -> every bundled plugin.json carries the apm.yml version, sources are
byte-identical, the warning names the authored file -> pack again is
deterministic -> install the bundle directory and the archive into consumers.
"""

from __future__ import annotations

import json
import re
import zipfile
from pathlib import Path

import pytest
import yaml

from tests.integration._marketplace_pack_kit import (
    MarketplacePackWorld,
    output,
    remote_url,
    skill_md,
    tree_bytes,
    write,
)

pytestmark = [pytest.mark.integration, pytest.mark.requires_apm_binary, pytest.mark.e2e]


def _producer(world: MarketplacePackWorld) -> Path:
    root = world.isolated.work_root / "bundler"
    write(
        root / "apm.yml",
        "name: bundler\nversion: 1.0.3\ndescription: b\nlicense: MIT\ntargets: [claude]\n"
        "dependencies:\n  apm: []\n",
    )
    write(root / ".apm" / "skills" / "bs" / "SKILL.md", skill_md("bs"))
    write(root / ".apm" / "agents" / "ba.agent.md", "---\ndescription: a\n---\n# ba\n")
    write(root / ".claude-plugin" / "plugin.json", '{"name": "bundler", "version": "1.0.2"}\n')
    write(root / "plugin.json", '{"name": "bundler", "version": "1.0.2", "author": "x"}\n')
    return root


def _stable(tree: dict[str, bytes]) -> dict[str, bytes]:
    """Drop the pack timestamp, which is metadata rather than bundle content."""
    return {
        rel: re.sub(rb"packed_at: '[^']*'", b"", data) if rel.endswith("apm.lock.yaml") else data
        for rel, data in tree.items()
    }


@pytest.mark.parametrize("fmt", [(), ("--format", "claude-plugin"), ("--format", "plugin")])
def test_pack_bundle_versions_sources_and_determinism(
    tmp_path: Path, apm_binary_path: Path, fmt: tuple[str, ...]
) -> None:
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    producer = _producer(world)
    world.apm(producer, "install", "--no-policy")
    sources_before = tree_bytes(producer)

    first = world.apm(producer, "pack", *fmt, "-o", str(tmp_path / "out1"))
    bundle = tmp_path / "out1" / "bundler-1.0.3"
    manifests = sorted(bundle.rglob("plugin.json"))
    assert manifests, sorted(p.name for p in bundle.rglob("*"))
    for manifest in manifests:
        assert json.loads(manifest.read_text())["version"] == "1.0.3", manifest
    assert "plugin.json declares version 1.0.2" in output(first)
    assert tree_bytes(producer) == sources_before
    assert (bundle / "skills" / "bs" / "SKILL.md").is_file()

    world.apm(producer, "pack", *fmt, "-o", str(tmp_path / "out2"))
    assert _stable(tree_bytes(tmp_path / "out2" / "bundler-1.0.3")) == _stable(tree_bytes(bundle))
    assert tree_bytes(producer) == sources_before


@pytest.mark.parametrize("archive", [False, True])
def test_packed_bundle_installs_as_bundle_not_source(
    tmp_path: Path, apm_binary_path: Path, archive: bool
) -> None:
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    producer = _producer(world)
    world.apm(producer, "install", "--no-policy")
    args = ("pack", "-o", str(tmp_path / "out"))
    world.apm(producer, *((*args, "--archive") if archive else args))
    artifact = tmp_path / "out" / ("bundler-1.0.3.zip" if archive else "bundler-1.0.3")
    assert artifact.exists()

    consumer = world.consumer("bundle-consumer", targets=("claude",))
    manifest_before = (consumer / "apm.yml").read_bytes()
    world.apm(consumer, "install", str(artifact), "--no-policy")
    # #3604 with #7186: real pack output installs as the bundle, never as its source.
    # With a Claude target it loads as a native plugin, which apm.yml declares by path.
    assert (consumer / ".agents" / "plugins" / "bundler" / "skills" / "bs" / "SKILL.md").is_file()
    assert not (consumer / ".claude" / "skills").exists()
    settings = json.loads((consumer / ".claude" / "settings.json").read_text(encoding="utf-8"))
    enabled = [k for k, on in (settings.get("enabledPlugins") or {}).items() if on is True]
    assert [k.split("@")[0] for k in enabled] == ["bundler"], settings
    declared = (consumer / "apm.yml").read_bytes()
    expected = yaml.safe_load(manifest_before)
    expected.setdefault("dependencies", {})["apm"] = [str(artifact)]
    assert yaml.safe_load(declared) == expected, declared
    lock_text = (consumer / "apm.lock.yaml").read_text()
    assert re.findall(r"local_path: (.*)", lock_text) == [str(artifact)], lock_text
    assert "native_plugin:" in lock_text, lock_text
    world.apm(consumer, "audit", "--ci", "--no-policy")

    second = world.apm(consumer, "install", str(artifact), "--no-policy")
    assert (consumer / "apm.yml").read_bytes() == declared
    assert "error" not in output(second).lower()


_CLAUDE_LSP = Path(".claude") / "skills" / "apm-lsp" / ".claude-plugin" / "plugin.json"


def test_packed_lsp_servers_deploy_from_the_bundle_like_the_source(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """RA-034: Claude plugin bundles carry LSP servers in .lsp.json (no silent loss, I8)."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    producer = world.isolated.work_root / "lsp-bundler"
    write(
        producer / "apm.yml",
        "name: lsp-bundler\nversion: 1.0.0\ndescription: b\nlicense: MIT\ntargets: [claude]\n"
        "dependencies:\n  apm: []\n  lsp:\n    - name: pyright\n"
        "      command: pyright-langserver\n      args: [--stdio]\n"
        "      extensionToLanguage: {'.py': python}\n",
    )
    write(producer / ".apm" / "skills" / "ls" / "SKILL.md", skill_md("ls"))
    authored = {"command": "rust-analyzer", "extensionToLanguage": {".rs": "rust"}}
    write(producer / ".lsp.json", json.dumps({"lspServers": {"rust-analyzer": authored}}))
    world.apm(producer, "install", "--no-policy")
    source = json.loads((producer / _CLAUDE_LSP).read_text())["lspServers"]
    assert set(source) == {"pyright"}

    world.apm(producer, "pack", "-o", str(tmp_path / "out"))
    bundle = tmp_path / "out" / "lsp-bundler-1.0.0"
    assert set(json.loads((bundle / ".lsp.json").read_text())) == {"pyright", "rust-analyzer"}

    # The bundle installs as a native plugin for Claude: its own .lsp.json is what loads.
    consumer = world.consumer("lsp-consumer", targets=("claude",))
    installed = world.apm(consumer, "install", str(bundle), "--no-policy")
    plugin = consumer / ".agents" / "plugins" / "lsp-bundler" / ".lsp.json"
    assert plugin.is_file(), output(installed)
    deployed = json.loads(plugin.read_text())
    assert deployed == json.loads((bundle / ".lsp.json").read_text()), output(installed)
    assert deployed["pyright"]["command"] == source["pyright"]["command"]
    assert deployed["rust-analyzer"] == authored


def test_source_package_with_plugin_json_installs_as_local_dependency(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#3604: `apm install DIR` of an APM source package with a root plugin.json."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    producer = _producer(world)
    consumer = world.consumer("source-consumer", targets=("claude",))
    world.apm(consumer, "install", str(producer), "--no-policy")
    manifest = (consumer / "apm.yml").read_text()
    assert "bundler" in manifest
    assert (consumer / ".claude" / "skills" / "bs" / "SKILL.md").is_file()
    lock_before = (consumer / "apm.lock.yaml").read_bytes()
    world.apm(consumer, "install", "--no-policy")
    assert (consumer / "apm.lock.yaml").read_bytes() == lock_before
    world.apm(consumer, "uninstall", str(producer))
    assert not (consumer / ".claude" / "skills" / "bs").exists()
    assert tree_bytes(producer).keys() >= {"apm.yml", "plugin.json"}


def test_apm_format_pack_carries_skills_deployed_under_agents(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """``--format apm`` bundles copilot skills deployed to ``.agents/skills/`` (#4202)."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    package = world.isolated.package_root / "skillpkg"
    write(
        package / "apm.yml", "name: skillpkg\nversion: 1.0.0\ndescription: s\ntargets: [copilot]\n"
    )
    write(package / ".apm" / "skills" / "ks" / "SKILL.md", skill_md("ks", "body\n"))
    _, commit = world.publish("skillpkg", package)
    producer = world.consumer(
        "producer", targets=("copilot",), deps=({"git": remote_url("skillpkg"), "ref": commit.sha},)
    )
    world.apm(producer, "install")
    deployed = ".agents/skills/ks/SKILL.md"
    assert (producer / deployed).is_file()
    recorded = {p for dep in world.lock(producer)["dependencies"] for p in dep["deployed_files"]}
    assert ".agents/skills/ks" in recorded, recorded
    sources_before = tree_bytes(producer)

    out = tmp_path / "out"
    packed = world.apm(producer, "pack", "--format", "apm", "--archive", "-o", str(out))
    assert "No deployed files found" not in output(packed), output(packed)
    # Pack only adds the generated Copilot plugin manifest to the project.
    after = tree_bytes(producer)
    assert {k: v for k, v in after.items() if k != ".github/plugin/plugin.json"} == sources_before
    archive = out / "producer-0.1.0.zip"
    with zipfile.ZipFile(archive) as bundle:
        names = bundle.namelist()
        assert f"producer-0.1.0/{deployed}" in names, names
        assert bundle.read(f"producer-0.1.0/{deployed}") == (producer / deployed).read_bytes()

    target = world.consumer("bundle-target", targets=("copilot",))
    unpacked = world.apm(target, "unpack", str(archive))
    assert "No files were unpacked" not in output(unpacked), output(unpacked)
    assert (target / deployed).read_bytes() == (producer / deployed).read_bytes()


_SCOPED_RULE = "---\napplyTo: '**/*.py'\n---\n# Python review rule\n"


def _primitive_stems(bundle: Path, kind: str) -> list[str]:
    """Return the primitive stem of every packed file under *kind*/."""
    return sorted(p.name.split(".", 1)[0] for p in (bundle / kind).iterdir())


def test_multi_target_pack_ships_one_rendering_per_primitive(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#3686: a [claude, copilot] producer packs one rendering per primitive.

    A Claude consumer of the bundle keeps the rule's path scoping and sees no
    collision warning; a Copilot consumer keeps its applyTo scoping.
    """
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    package = world.isolated.package_root / "reviewpkg"
    write(
        package / "apm.yml",
        "name: reviewpkg\nversion: 1.0.0\ndescription: r\ntargets: [claude, copilot]\n",
    )
    write(package / ".apm" / "agents" / "rv.agent.md", "---\ndescription: rv\n---\n# rv\n")
    write(package / ".apm" / "instructions" / "py.instructions.md", _SCOPED_RULE)
    _, commit = world.publish("reviewpkg", package)
    producer = world.consumer(
        "multi",
        targets=("claude", "copilot"),
        deps=({"git": remote_url("reviewpkg"), "ref": commit.sha},),
    )
    world.apm(producer, "install")
    sources_before = tree_bytes(producer)

    packed = output(world.apm(producer, "pack", "--format", "plugin", "-o", str(tmp_path / "out")))
    bundle = tmp_path / "out" / "multi-0.1.0"
    assert _primitive_stems(bundle, "agents") == ["rv"], sorted((bundle / "agents").iterdir())
    assert _primitive_stems(bundle, "instructions") == ["py"], sorted(
        (bundle / "instructions").iterdir()
    )
    dropped = [line for line in packed.splitlines() if "[i]" in line and "rendering" in line]
    assert len(dropped) == 1, packed
    # Dropped renderings are named by the path their target deployed.
    assert ".github/agents/rv.agent.md" in dropped[0], dropped
    assert ".claude/rules/py.md" in dropped[0], dropped
    assert (bundle / "instructions" / "py.instructions.md").read_text() == _SCOPED_RULE
    assert "collision" not in packed, packed
    # Pack only adds the generated ecosystem manifests to the project.
    generated = {".claude-plugin/plugin.json", ".github/plugin/plugin.json"}
    after = {rel: data for rel, data in tree_bytes(producer).items() if rel not in generated}
    assert after == sources_before

    claude = world.consumer("claude-consumer", targets=("claude",))
    installed = output(world.apm(claude, "install", str(bundle), "--no-policy"))
    assert "different content" not in installed, installed
    rule = (claude / ".claude" / "rules" / "py.md").read_text()
    assert "paths:" in rule and "**/*.py" in rule and "applyTo" not in rule, rule
    # A Claude consumer loads the bundle as a native plugin; its rule stays loose (#7186).
    (agent,) = (claude / ".agents" / "plugins").glob("*/agents/rv.md")
    settings = json.loads((claude / ".claude" / "settings.json").read_text(encoding="utf-8"))
    enabled = [k for k, on in (settings.get("enabledPlugins") or {}).items() if on is True]
    assert [k.split("@")[0] for k in enabled] == [agent.parent.parent.name], settings
    world.apm(claude, "audit", "--ci", "--no-policy")
    settled = tree_bytes(claude)
    world.apm(claude, "install", str(bundle), "--no-policy")
    assert tree_bytes(claude) == settled

    copilot = world.consumer("copilot-consumer", targets=("copilot",))
    installed = output(world.apm(copilot, "install", str(bundle), "--no-policy"))
    assert "different content" not in installed, installed
    instruction = (copilot / ".github" / "instructions" / "py.instructions.md").read_text()
    assert "applyTo" in instruction and "**/*.py" in instruction, instruction
    assert (copilot / ".github" / "agents" / "rv.agent.md").is_file()


@pytest.mark.parametrize("targets", [("grok-build",), ("grok-build", "copilot")])
def test_grok_instructions_round_trip_under_their_source_name(
    tmp_path: Path, apm_binary_path: Path, targets: tuple[str, ...]
) -> None:
    """#3686: Grok Build copies instructions verbatim, so they pack and install as such."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    package = world.isolated.package_root / "rulepkg"
    write(package / "apm.yml", "name: rulepkg\nversion: 1.0.0\ndescription: r\n")
    write(package / ".apm" / "instructions" / "py.instructions.md", _SCOPED_RULE)
    _, commit = world.publish("rulepkg", package)
    producer = world.consumer(
        "grok-producer",
        targets=targets,
        deps=({"git": remote_url("rulepkg"), "ref": commit.sha},),
    )
    (producer / ".grok").mkdir(exist_ok=True)
    world.apm(producer, "install", "--no-policy")
    assert (producer / ".grok" / "rules" / "py.instructions.md").read_text() == _SCOPED_RULE

    packed = output(world.apm(producer, "pack", "--format", "plugin", "-o", str(tmp_path / "out")))
    assert "collision" not in packed, packed
    bundle = tmp_path / "out" / "grok-producer-0.1.0"
    assert [p.name for p in (bundle / "instructions").iterdir()] == ["py.instructions.md"]

    for consumer_targets, deployed in (
        (("copilot",), (".github", "instructions", "py.instructions.md")),
        (("grok-build",), (".grok", "rules", "py.instructions.md")),
    ):
        consumer = world.consumer(f"{consumer_targets[0]}-consumer", targets=consumer_targets)
        (consumer / ".grok").mkdir(exist_ok=True)
        world.apm(consumer, "install", str(bundle), "--no-policy")
        assert consumer.joinpath(*deployed).read_text() == _SCOPED_RULE
        assert not list(consumer.rglob("*.instructions.instructions.md"))
        world.apm(consumer, "audit", "--ci", "--no-policy")


def test_share_hint_in_a_bare_directory_leaves_an_auditable_project(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """RA-017: the printed share line, run with no apm.yml, converges to a clean audit. The
    bundle ships no .claude-plugin/plugin.json, so the line is the imperative install (#6823 FfeAw)."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    producer = _producer(world)
    world.apm(producer, "install", "--no-policy")
    packed = output(world.apm(producer, "pack", "--format", "claude-plugin"))
    share = re.search(r"Share with: apm install (\S+)$", packed, re.MULTILINE)
    assert share, packed

    consumer = world.isolated.work_root / "bare-consumer"
    (consumer / ".github").mkdir(parents=True)  # Copilot: a loose-route target for the bundle
    bundle = str(producer / share.group(1))
    installed = world.apm(consumer, "install", bundle, "--no-policy")
    assert "Created apm.yml" in output(installed), output(installed)
    assert (consumer / ".agents" / "skills" / "bs" / "SKILL.md").is_file(), output(installed)
    assert (consumer / "apm.lock.yaml").is_file()
    world.apm(consumer, "audit", "--ci", "--no-policy")

    # A converged repeat changes no bytes and never edits the manifest.
    settled = tree_bytes(consumer)
    again = world.apm(consumer, "install", bundle, "--no-policy")
    assert "Created apm.yml" not in output(again), output(again)
    assert tree_bytes(consumer) == settled

    # A manifest deleted later: audit names the remedy, and running it converges.
    (consumer / "apm.yml").unlink()
    missing = world.apm(consumer, "audit", "--ci", "--no-policy", "-f", "json", expect=1)
    (check,) = [c for c in json.loads(missing.stdout)["checks"] if c["name"] == "manifest-missing"]
    remedy = re.search(r"Run '(apm init --yes)' to create apm\.yml\.", check["message"])
    assert remedy, check
    world.apm(consumer, *remedy.group(1).split()[1:])
    world.apm(consumer, "audit", "--ci", "--no-policy")
