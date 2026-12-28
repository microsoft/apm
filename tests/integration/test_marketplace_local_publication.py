"""``apm pack --marketplace`` writes native plugin files into local entry folders (#2432).

Installed-CLI cells for the maintainer's "Done when": the generated files appear in
each local entry folder and equal what ``--format plugin`` generates; a re-run is
byte-identical; a file that differs is refused by name with nothing written;
bare ``apm pack`` and remote entries are not touched; ``--check-clean`` fails on a
drifted file and only notes a missing one.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._marketplace_pack_kit import (
    MarketplacePackWorld,
    evidence,
    output,
    skill_md,
    tree_bytes,
    write,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.e2e,
    pytest.mark.promise("P-OWN-pack-plugin-manifests"),
]

NATIVE = ("plugin.json", ".mcp.json", "hooks.json")
PUBLISHED = tuple(f"plugins/plugin-a/{name}" for name in NATIVE)
PUBLISH = ("pack", "--marketplace=claude")
REMOTE_DIR = "acme/rawplug-{name}"
EMPTY_LOCK = 'lockfile_version: "1"\ndependencies: []\n'
HOOK = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"command": "echo guard"}]}]}}


def _snapshot(root: Path, *, build: bool = True) -> dict[str, bytes]:
    return tree_bytes(root, exclude=(".git",) if build else (".git", "build"))


def _market(world: MarketplacePackWorld, name: str) -> Path:
    """A producer project: one full local plugin, a folder without apm.yml, a missing folder, a remote entry."""
    remote = world.isolated.package_root / "rawplug"
    write(remote / "plugin.json", '{"name": "rawplug", "version": "0.4.0"}\n')
    write(remote / "skills" / "rx" / "SKILL.md", skill_md("rx"))
    _, commit = world.publish(f"rawplug-{name}", remote)

    root = world.isolated.work_root / name
    plugin = root / "plugins" / "plugin-a"
    plugin.mkdir(parents=True)
    dump_yaml(
        {
            "name": "plugin-a",
            "version": "1.0.0",
            "description": "Plugin a",
            "license": "MIT",
            "dependencies": {
                "mcp": [{"name": "srv", "registry": False, "transport": "stdio", "command": "echo"}]
            },
        },
        plugin / "apm.yml",
    )
    write(plugin / ".apm" / "skills" / "hello" / "SKILL.md", skill_md("hello"))
    write(plugin / ".apm" / "hooks" / "guard.json", json.dumps(HOOK, indent=2) + "\n")
    write(plugin / "README.md", "# plugin-a\n\nAuthored by hand.\n")
    write(root / "plugins" / "bare" / "plugin.json", '{"name": "bare"}\n')
    write(
        root / REMOTE_DIR.format(name=name) / "apm.yml",
        "name: rawplug\nversion: 0.4.0\ndescription: Raw plugin\n",
    )
    dump_yaml(
        {
            "name": "acme-market",
            "version": "1.0.0",
            "description": "Acme marketplace",
            "license": "MIT",
            "dependencies": {},
            "marketplace": {
                "owner": {"name": "Acme"},
                "outputs": {"claude": {}},
                "packages": [
                    {"name": "plugin-a", "source": "./plugins/plugin-a", "version": "1.0.0"},
                    {"name": "bare", "source": "./plugins/bare", "version": "1.0.0"},
                    {"name": "ghost", "source": "./plugins/ghost", "version": "1.0.0"},
                    {
                        "name": "rawplug",
                        "source": f"git.example.invalid/{REMOTE_DIR.format(name=name)}",
                        "ref": commit.sha,
                        "version": "0.4.0",
                        "description": "Raw plugin",
                    },
                ],
            },
        },
        root / "apm.yml",
    )
    return root


def _world(tmp_path: Path, binary: Path) -> MarketplacePackWorld:
    return MarketplacePackWorld.create(tmp_path, binary)


def _reference_bundle(world: MarketplacePackWorld, tmp_path: Path, plugin: Path) -> Path:
    """The bundle ``apm pack --format plugin`` builds for a copy of *plugin*: what pack must publish."""
    reference = tmp_path / "reference"
    shutil.copytree(plugin, reference / "plugin-a")
    world.apm(reference / "plugin-a", "pack", "--format", "plugin", "-o", str(reference / "out"))
    (bundle,) = (reference / "out").iterdir()
    return bundle


def test_published_files_equal_what_format_plugin_generates_and_nothing_else_changes(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _world(tmp_path, apm_binary_path)
    root = _market(world, "publish")
    control = tmp_path / "control"
    shutil.copytree(root, control)
    bundle = _reference_bundle(world, tmp_path, root / "plugins" / "plugin-a")

    world.apm(control, "pack")
    result = world.apm(root, *PUBLISH)

    for name in NATIVE:
        published = root / "plugins" / "plugin-a" / name
        assert published.read_bytes() == (bundle / name).read_bytes(), evidence(result)
    plain, explicit = _snapshot(control, build=False), _snapshot(root, build=False)
    assert set(explicit) - set(plain) == set(PUBLISHED), evidence(result)
    assert {path: explicit[path] for path in plain} == plain, evidence(result)
    assert set(tree_bytes(root / "build")) == set(tree_bytes(control / "build")), evidence(result)
    assert "Created 3 local plugin file(s)" in output(result), evidence(result)
    remote_folder = root / REMOTE_DIR.format(name="publish")
    assert [path.name for path in remote_folder.iterdir()] == ["apm.yml"], evidence(result)


@pytest.mark.parametrize("args", [("pack",), ("pack", "--marketplace=none")])
def test_without_an_explicit_marketplace_no_plugin_file_is_written(
    tmp_path: Path, apm_binary_path: Path, args: tuple[str, ...]
) -> None:
    world = _world(tmp_path, apm_binary_path)
    root = _market(world, "plain")

    world.apm(root, *args)

    assert not [name for name in NATIVE if (root / "plugins" / "plugin-a" / name).exists()]


def test_a_rerun_is_byte_identical(tmp_path: Path, apm_binary_path: Path) -> None:
    world = _world(tmp_path, apm_binary_path)
    root = _market(world, "rerun")
    world.apm(root, *PUBLISH)
    first = _snapshot(root, build=False)

    result = world.apm(root, *PUBLISH)

    assert result.returncode == 0, evidence(result)
    assert _snapshot(root, build=False) == first, evidence(result)
    assert "Created" not in output(result), evidence(result)


@pytest.mark.parametrize("name", NATIVE)
def test_an_authored_file_at_a_generated_path_is_refused_by_name_with_nothing_written(
    tmp_path: Path, apm_binary_path: Path, name: str
) -> None:
    world = _world(tmp_path, apm_binary_path)
    root = _market(world, "refuse")
    authored = write(root / "plugins" / "plugin-a" / name, '{"authored": true}\n')
    before = _snapshot(root)

    result = world.apm(root, *PUBLISH, expect=1)

    assert f"plugins/plugin-a/{name} [differs from what pack would generate]" in output(result)
    assert _snapshot(root) == before, evidence(result)
    assert authored.read_bytes() == b'{"authored": true}\n'


def test_check_clean_fails_on_a_drifted_file_and_only_notes_a_missing_one(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _world(tmp_path, apm_binary_path)
    root = _market(world, "check")
    plugin = root / "plugins" / "plugin-a"
    world.apm(root, *PUBLISH)
    clean = world.apm(root, *PUBLISH, "--check-clean")
    assert "Local plugin files match regenerated output" in output(clean), evidence(clean)

    (plugin / ".mcp.json").unlink()
    missing = world.apm(root, *PUBLISH, "--check-clean")
    assert "plugins/plugin-a/.mcp.json [missing on disk; would be created]" in output(missing)
    assert not (plugin / ".mcp.json").exists()

    write(plugin / "plugin.json", '{"name": "edited"}\n')
    before = _snapshot(root)
    drifted = world.apm(root, *PUBLISH, "--check-clean", expect=4)
    assert "plugins/plugin-a/plugin.json" in output(drifted), evidence(drifted)
    assert _snapshot(root) == before, evidence(drifted)


def test_check_clean_gates_only_on_an_explicit_marketplace_and_wins_over_dry_run(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _world(tmp_path, apm_binary_path)
    root = _market(world, "adopt")
    world.apm(root, *PUBLISH)
    write(root / "plugins" / "plugin-a" / "plugin.json", '{"name": "hand-written"}\n')
    before = _snapshot(root)

    for args in (("pack", "--check-clean"), ("pack", "--marketplace=none", "--check-clean")):
        result = world.apm(root, *args)
        assert result.returncode == 0, evidence(result)
        assert "Local plugin files" not in output(result), evidence(result)
        assert _snapshot(root) == before, evidence(result)

    result = world.apm(root, "pack", "--marketplace=all", "--check-clean", "--dry-run", expect=4)
    assert result.returncode == 4, evidence(result)
    assert "plugins/plugin-a/plugin.json" in output(result), evidence(result)
    assert _snapshot(root) == before, evidence(result)


def test_a_stale_file_is_refused_then_the_printed_remedy_regenerates_it_and_nothing_is_deleted(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _world(tmp_path, apm_binary_path)
    root = _market(world, "stale")
    plugin = root / "plugins" / "plugin-a"
    world.apm(root, *PUBLISH)
    manifest = plugin / "apm.yml"
    manifest.write_text(manifest.read_text().replace("version: 1.0.0", "version: 1.1.0"))
    before = _snapshot(root)

    refused = world.apm(root, *PUBLISH, expect=1)

    assert "plugins/plugin-a/plugin.json [differs from what pack would generate]" in output(refused)
    assert "move it aside or delete it, then run pack again" in output(refused)
    assert _snapshot(root) == before, evidence(refused)

    (plugin / "plugin.json").unlink()
    bundle = _reference_bundle(world, tmp_path, plugin)

    regenerated = world.apm(root, *PUBLISH)

    assert "Created 1 local plugin file(s)" in output(regenerated), evidence(regenerated)
    assert (plugin / "plugin.json").read_bytes() == (bundle / "plugin.json").read_bytes()
    assert json.loads((plugin / "plugin.json").read_text())["version"] == "1.1.0"
    published = {name: (plugin / name).read_bytes() for name in NATIVE}
    (plugin / ".apm" / "hooks" / "guard.json").unlink()
    (plugin / "plugin.json").unlink()
    dropped = world.apm(root, *PUBLISH)
    assert (plugin / "hooks.json").read_bytes() == published["hooks.json"], evidence(dropped)
    assert "hooks" not in json.loads((plugin / "plugin.json").read_text()), evidence(dropped)
    world.apm(root, *PUBLISH, "--check-clean")
    settled = {name: (plugin / name).read_bytes() for name in NATIVE}
    manifest.unlink()
    again = world.apm(root, *PUBLISH)
    assert {name: (plugin / name).read_bytes() for name in NATIVE} == settled, evidence(again)
    assert "Created" not in output(again), evidence(again)


def test_a_description_edited_after_publish_does_not_reach_the_published_plugin_json(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _world(tmp_path, apm_binary_path)
    root = _market(world, "describe")
    plugin = root / "plugins" / "plugin-a"
    world.apm(root, *PUBLISH)
    published = (plugin / "plugin.json").read_bytes()
    manifest = plugin / "apm.yml"
    manifest.write_text(manifest.read_text().replace("Plugin a", "Totally different"))
    bundle = _reference_bundle(world, tmp_path, plugin)

    republished = world.apm(root, *PUBLISH)

    assert republished.returncode == 0, evidence(republished)
    assert (plugin / "plugin.json").read_bytes() == published, evidence(republished)
    assert (plugin / "plugin.json").read_bytes() == (bundle / "plugin.json").read_bytes()
    assert json.loads(published)["description"] == "Plugin a"


def test_staging_never_renames_an_entry_legacy_lockfile(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _world(tmp_path, apm_binary_path)
    root = _market(world, "legacy")
    plugin = root / "plugins" / "plugin-a"
    write(plugin / "apm.lock", EMPTY_LOCK)

    published = world.apm(root, *PUBLISH)

    assert (plugin / "apm.lock").read_text() == EMPTY_LOCK, evidence(published)
    assert not (plugin / "apm.lock.yaml").exists(), evidence(published)
    settled = _snapshot(root)
    for extra in ("--check-clean", "--dry-run"):
        result = world.apm(root, *PUBLISH, extra)
        assert _snapshot(root) == settled, evidence(result)


def test_an_entry_warning_is_reported_with_its_path_in_text_and_in_json(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _world(tmp_path, apm_binary_path)
    root = _market(world, "warn")
    plugin = root / "plugins" / "plugin-a"
    manifest = load_yaml(plugin / "apm.yml")
    manifest["dependencies"]["apm"] = ["acme/ghost-dep"]
    dump_yaml(manifest, plugin / "apm.yml")
    write(plugin / "apm.lock.yaml", EMPTY_LOCK)
    expected = "plugins/plugin-a: Not packed: github.com/acme/ghost-dep"

    published = world.apm(root, *PUBLISH)
    reported = json.loads(world.apm(root, *PUBLISH, "--json").stdout)

    assert output(published).count(expected) == 1, evidence(published)
    assert len([w for w in reported["warnings"] if w.startswith(expected)]) == 1, reported
    assert (plugin / "plugin.json").is_file(), evidence(published)
    for extra in ("--dry-run", "--check-clean"):
        result = world.apm(root, *PUBLISH, extra)
        assert output(result).count(expected) == 1, evidence(result)


def test_a_dry_run_writes_no_plugin_file(tmp_path: Path, apm_binary_path: Path) -> None:
    world = _world(tmp_path, apm_binary_path)
    root = _market(world, "dry")
    before = _snapshot(root)

    result = world.apm(root, *PUBLISH, "--dry-run")

    assert result.returncode == 0, evidence(result)
    assert "Would create plugins/plugin-a/plugin.json" in output(result), evidence(result)
    assert not (root / "plugins" / "plugin-a" / "plugin.json").exists(), evidence(result)
    assert _snapshot(root) == before, evidence(result)


def test_json_reports_a_refusal_and_a_drift_as_errors_without_a_new_key(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _world(tmp_path, apm_binary_path)
    root = _market(world, "json")

    published = json.loads(world.apm(root, *PUBLISH, "--json").stdout)
    write(root / "plugins" / "plugin-a" / "hooks.json", "{}\n")
    refused = json.loads(world.apm(root, *PUBLISH, "--json", expect=1).stdout)
    drifted = json.loads(world.apm(root, *PUBLISH, "--check-clean", "--json", expect=4).stdout)

    assert "local_publication" not in published and published["ok"] is True
    assert (root / "plugins" / "plugin-a" / "plugin.json").is_file()
    assert "plugins/plugin-a/hooks.json" in refused["errors"][0]["message"]
    assert [error["code"] for error in drifted["errors"]] == ["local_plugin_drift"]
    assert "plugins/plugin-a/hooks.json" in drifted["errors"][0]["message"]


def test_an_entry_folder_that_links_outside_the_project_is_refused_and_the_target_is_untouched(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _world(tmp_path, apm_binary_path)
    root = _market(world, "linked")
    plugin, outside = root / "plugins" / "plugin-a", tmp_path / "outside"
    shutil.move(plugin, outside)
    try:
        os.symlink(outside, plugin, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symbolic links are not available")
    before = tree_bytes(outside)

    result = world.apm(root, *PUBLISH, expect=1)

    assert "plugins/plugin-a [path is a link or junction]" in output(result), evidence(result)
    assert tree_bytes(outside) == before, evidence(result)


def test_every_entry_reports_the_credentials_withheld_from_its_mcp_servers_in_json(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _world(tmp_path, apm_binary_path)
    root = _market(world, "secrets")
    plugins = root / "plugins"
    manifest = load_yaml(plugins / "plugin-a" / "apm.yml")
    manifest["dependencies"]["mcp"][0]["env"] = {"API_KEY": "sk-live-abcdef0123456789"}
    dump_yaml(manifest, plugins / "plugin-a" / "apm.yml")
    shutil.copytree(plugins / "plugin-a", plugins / "plugin-b")
    dump_yaml({**manifest, "name": "plugin-b"}, plugins / "plugin-b" / "apm.yml")
    market = load_yaml(root / "apm.yml")
    market["marketplace"]["packages"].append(
        {"name": "plugin-b", "source": "./plugins/plugin-b", "version": "1.0.0"}
    )
    dump_yaml(market, root / "apm.yml")

    reported = json.loads(world.apm(root, *PUBLISH, "--json").stdout)

    withheld = [warning for warning in reported["warnings"] if "srv.env" in warning]
    assert [warning.split(":")[0] for warning in withheld] == [
        "plugins/plugin-a",
        "plugins/plugin-b",
    ]
