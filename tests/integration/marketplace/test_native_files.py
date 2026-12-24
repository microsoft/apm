"""Exercise local marketplace publication through the actual pack command."""

import json

import pytest
from click.testing import CliRunner

from apm_cli.commands.pack import pack_cmd
from apm_cli.utils.yaml_io import dump_yaml

pytestmark = [pytest.mark.component, pytest.mark.promise("P-OWN-pack-plugin-manifests")]


@pytest.fixture
def plugin(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    local = tmp_path / "plugins" / "demo"
    (local / ".apm" / "hooks").mkdir(parents=True)
    (local / ".apm/hooks/demo.json").write_text(
        json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo done"}]}]}})
    )
    (local / "apm.yml").write_text("""name: demo
version: 1.0.0
description: Demo
license: MIT
dependencies:
  mcp:
    - name: example
      registry: false
      transport: http
      url: https://example.org/mcp
""")
    dump_yaml(
        {
            "name": "catalog",
            "version": "1.0.0",
            "description": "Catalog",
            "marketplace": {
                "owner": {"name": "Acme"},
                "outputs": {"claude": {}},
                "packages": [{"name": "demo", "source": "./plugins/demo", "description": "Demo"}],
            },
        },
        tmp_path / "apm.yml",
    )
    return local


def pack(*args, code=0):
    result = CliRunner().invoke(pack_cmd, list(args))
    assert result.exit_code == code, (result.output, result.exception)
    return result.output


def snapshot(root):
    return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_publish(plugin, monkeypatch, tmp_path):
    authored = snapshot(plugin)
    with monkeypatch.context() as m:
        m.chdir(plugin)
        pack("--format", "plugin", "-o", str(tmp_path / "out"))
    pack()
    assert snapshot(plugin) == authored
    pack("--marketplace", "all")
    for name in ["plugin.json", "hooks.json", ".mcp.json"]:
        assert (plugin / name).read_bytes() == (tmp_path / "out/demo-1.0.0" / name).read_bytes()
    first = snapshot(plugin)
    assert authored.items() <= first.items()
    pack("--marketplace", "claude")
    assert snapshot(plugin) == first
    (plugin / "hooks.json").unlink()
    assert "hooks.json" in pack("--marketplace", "all", "--check-clean")
    assert not (plugin / "hooks.json").exists()
    (plugin / "plugin.json").write_text("{}")
    assert "plugin.json" in pack("--marketplace", "all", "--check-clean", code=4)
    assert (plugin / "plugin.json").read_text() == "{}"


@pytest.mark.parametrize("name", ["plugin.json", "hooks.json", ".mcp.json"])
def test_collision(plugin, tmp_path, name):
    (plugin / name).write_text("{}")
    before = snapshot(tmp_path)
    assert name in pack("--marketplace", "all", code=1)
    assert snapshot(tmp_path) == before


def test_preflight_all_entries(plugin, tmp_path):
    from shutil import copytree

    from apm_cli.utils.yaml_io import load_yaml_str

    other = copytree(plugin, plugin.parent / "other")
    manifest = tmp_path / "apm.yml"
    config = load_yaml_str(manifest.read_text())
    config["marketplace"]["packages"].append(
        {"name": "other", "source": "./plugins/other", "description": "Other"}
    )
    dump_yaml(config, manifest)
    (other / "plugin.json").write_text("{}")
    before = snapshot(tmp_path)
    assert "plugin.json" in pack("--marketplace", "all", code=1)
    assert snapshot(tmp_path) == before


def test_rebuild_and_preserve(plugin):
    pack("--marketplace", "none")
    pack("--marketplace", "all", "--dry-run")
    assert not (plugin / "plugin.json").exists()
    pack("--marketplace", "all")
    mcp = plugin / ".mcp.json"
    hooks = plugin / "hooks.json"
    old = hooks.read_bytes()
    (plugin / ".apm/hooks/demo.json").unlink()
    manifest = plugin / "apm.yml"
    manifest.write_text(manifest.read_text().replace("example.org", "example.net"))
    pack("--marketplace", "all")
    assert b"example.net" in mcp.read_bytes()
    assert hooks.read_bytes() == old
    mcp.write_text("{}")
    assert ".mcp.json" in pack("--marketplace", "all", code=1)
    assert mcp.read_text() == "{}"


def test_remote_entry_skipped_even_with_matching_local_directory(plugin, tmp_path):
    from shutil import copytree

    from apm_cli.utils.yaml_io import load_yaml_str

    manifest = tmp_path / "apm.yml"
    config = load_yaml_str(manifest.read_text())
    config["marketplace"]["packages"].append(
        {"name": "remote", "source": "owner/repo", "ref": "a" * 40, "description": "Remote"}
    )
    dump_yaml(config, manifest)
    # A real plugin at the same path makes an accidental local export observable.
    shadow = copytree(plugin, tmp_path / "owner/repo")
    before = snapshot(shadow)

    pack("--marketplace", "all", "--offline")

    assert (plugin / "plugin.json").is_file()
    assert snapshot(shadow) == before
    catalog = json.loads((tmp_path / ".claude-plugin/marketplace.json").read_text())
    remote = next(entry for entry in catalog["plugins"] if entry["name"] == "remote")
    assert remote["source"]["repo"] == "owner/repo"
    assert remote["source"]["sha"] == "a" * 40
