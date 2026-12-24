"""Exercise local marketplace publication through the actual pack command."""

import hashlib
import json
import os
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from apm_cli.commands.pack import pack_cmd
from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.policy.discovery import PolicyFetchResult
from apm_cli.policy.schema import ApmPolicy, DependencyPolicy
from apm_cli.utils.yaml_io import dump_yaml, load_yaml_str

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


@pytest.mark.parametrize("enforcement", ["block", "warn"])
@pytest.mark.parametrize("json_output", [False, True])
def test_local_plugin_dependency_policy(plugin, tmp_path, enforcement, json_output):
    manifest = plugin / "apm.yml"
    config = load_yaml_str(manifest.read_text())
    config["dependencies"]["apm"] = ["acme/tool"]
    dump_yaml(config, manifest)
    lock = LockFile()
    lock.add_dependency(LockedDependency(repo_url="acme/tool", resolved_commit="a" * 40))
    (plugin / "apm.lock.yaml").write_text(lock.to_yaml(), encoding="utf-8")
    policy = ApmPolicy(enforcement=enforcement, dependencies=DependencyPolicy(deny=("acme/tool",)))
    result = PolicyFetchResult(policy=policy, source="org:acme/.github", outcome="found")
    before = snapshot(tmp_path)
    with patch("apm_cli.policy.install_preflight.discover_policy_with_chain", return_value=result):
        args = ["--marketplace", "all"] + (["--json"] if json_output else [])
        run = CliRunner().invoke(pack_cmd, args)
        assert run.exit_code == (1 if enforcement == "block" else 0), run.output
        output = run.stdout if json_output else run.output

    if json_output:
        envelope = json.loads(output)
        assert envelope["ok"] == (enforcement == "warn")
        output = str(envelope["warnings" if enforcement == "warn" else "errors"])
    assert "acme/tool" in output
    if enforcement == "block":
        assert "Pack blocked by org policy" in output
        assert snapshot(tmp_path) == before
    else:
        assert "Policy warning" in output
        assert (plugin / "plugin.json").is_file()


@pytest.fixture
def catalog(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    return {
        "name": "demo",
        "version": "1.0.0",
        "description": "Demo",
        "marketplace": {
            "owner": {"name": "Acme"},
            "outputs": {"claude": {}},
            "packages": [{"name": "demo", "source": "./", "description": "Demo"}],
        },
    }


def test_root_plugin_collision_refused_before_any_write(catalog, tmp_path):
    hooks = tmp_path / ".apm/hooks"
    hooks.mkdir(parents=True)
    (hooks / "demo.json").write_text(
        json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo done"}]}]}})
    )
    catalog["targets"] = ["claude"]
    dump_yaml(catalog, tmp_path / "apm.yml")
    before = snapshot(tmp_path)
    for _ in range(2):
        result = CliRunner().invoke(pack_cmd, ["--marketplace", "all"])
        assert result.exit_code == 1, result.output
        assert "plugin.json" in result.output, result.output
        assert snapshot(tmp_path) == before


def test_unconfigured_marketplace_does_not_publish_native_files(catalog, tmp_path):
    local = tmp_path / "plugins/demo"
    local.mkdir(parents=True)
    dump_yaml({"name": "demo", "version": "1.0.0", "description": "Demo"}, local / "apm.yml")
    catalog["marketplace"]["packages"][0]["source"] = "./plugins/demo"
    dump_yaml(catalog, tmp_path / "apm.yml")
    before = snapshot(local)
    result = CliRunner().invoke(pack_cmd, ["--marketplace", "codex"])
    assert result.exit_code == 0, result.output
    assert snapshot(local) == before


def test_invalid_marketplace_returns_json_build_error(catalog, tmp_path):
    catalog["marketplace"]["owner"] = {"name": ""}
    dump_yaml(catalog, tmp_path / "apm.yml")
    result = CliRunner().invoke(pack_cmd, ["--marketplace", "all", "--json"])
    assert result.exit_code == 1
    assert result.stdout, result.exception
    error = json.loads(result.stdout)["errors"][0]
    assert error["code"] == "build_error"
    assert "owner" in error["message"]


@pytest.fixture
def script_hook(plugin):
    source = plugin / ".apm/hooks/scripts/probe.py"
    source.parent.mkdir()
    source.write_text("print('done')\n")
    source.chmod(0o755)
    asset = source.parent / "data/settings.txt"
    asset.parent.mkdir()
    asset.write_text("helper")
    command = 'python "${CLAUDE_PLUGIN_ROOT}/scripts/probe.py"'
    (plugin / ".apm/hooks/demo.json").write_text(
        json.dumps({"hooks": {"Stop": [{"type": "command", "command": command}]}})
    )
    return source


def test_publish_script_hook(plugin, tmp_path, script_hook):
    source = script_hook
    pack("--marketplace", "all")
    hook = json.loads((plugin / "hooks.json").read_text())["hooks"]["Stop"][0]
    assert hook["command"] == 'python "${CLAUDE_PLUGIN_ROOT}/hooks/scripts/probe.py"'
    published = plugin / "hooks/scripts/probe.py"
    assert published.read_bytes() == source.read_bytes()
    if os.name != "nt":
        assert published.stat().st_mode & 0o111
    assert (plugin / "hooks/scripts/data/settings.txt").read_text() == "helper"
    assert not (plugin / ".apm-native-files.json").exists()
    state = json.loads((tmp_path / ".apm/marketplace-native.json").read_text())
    owned = state["apm-native-v1"]["./plugins/demo"]
    assert owned["hooks/scripts/probe.py"] == hashlib.sha256(source.read_bytes()).hexdigest()
    first = snapshot(plugin)
    pack("--marketplace", "all")
    assert snapshot(plugin) == first
    published.unlink()
    assert "probe.py" in pack("--marketplace", "all", "--check-clean")
    assert not published.exists()
    pack("--marketplace", "all")
    assert published.read_bytes() == source.read_bytes()
    if os.name != "nt":
        source.chmod(0o644)
        pack("--marketplace", "all")
        assert not published.stat().st_mode & 0o111
    source.write_text("print('updated')\n")
    pack("--marketplace", "all")
    assert published.read_bytes() == source.read_bytes()
    published.write_text("edited")
    assert "probe.py" in pack("--marketplace", "all", code=1)
    assert published.read_text() == "edited"


@pytest.fixture
def skill(plugin):
    manifest = plugin / "apm.yml"
    config = load_yaml_str(manifest.read_text())
    config["includes"] = ["skills/"]
    dump_yaml(config, manifest)
    path = plugin / "skills/demo/SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text("---\nname: demo\ndescription: Demo skill\n---\nDemo\n")
    return path


def make_link(link, target):
    try:
        link.symlink_to(target, target_is_directory=target.is_dir())
    except OSError as exc:
        pytest.skip(f"Cannot create symlinks on this platform: {exc}")


def test_excluded_docs_link_does_not_block_native_pack(plugin, skill, tmp_path, monkeypatch):
    docs = plugin / "docs"
    version = docs / "v1"
    version.mkdir(parents=True)
    latest = docs / "latest"
    make_link(latest, version)
    with monkeypatch.context() as m:
        m.chdir(plugin)
        pack("--format", "plugin", "-o", str(tmp_path / "out"))
    bundle = tmp_path / "out/demo-1.0.0"
    assert (bundle / "skills/demo/SKILL.md").read_bytes() == skill.read_bytes()
    pack("--marketplace", "all")
    assert (plugin / "plugin.json").read_bytes() == (bundle / "plugin.json").read_bytes()
    assert latest.is_symlink() and latest.resolve() == version


def test_selected_linked_skill_refused_before_publication(plugin, skill, tmp_path):
    source = skill.rename(plugin / "source.md")
    make_link(skill, source)
    before = snapshot(tmp_path)
    assert "SKILL.md" in pack("--marketplace", "all", code=1)
    assert skill.is_symlink()
    assert snapshot(tmp_path) == before


def test_native_preview_matches_publication(plugin, tmp_path):
    before = snapshot(tmp_path)
    args = ["--marketplace", "all", "--dry-run"]
    text = pack(*args)
    result = CliRunner().invoke(pack_cmd, [*args, "--json"])
    assert result.exit_code == 0, result.output
    preview = json.loads(result.stdout)["plugin_manifests"]
    assert preview["written"] == []
    assert snapshot(tmp_path) == before

    authored = snapshot(plugin)
    pack("--marketplace", "all")
    created = snapshot(plugin).keys() - authored.keys()
    assert "hooks.json" in {p.name for p in created}
    assert set(preview["dry_run"]) == {str(plugin / p) for p in created}
    for path in created:
        assert str(plugin / path) in text


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="requires named pipes")
def test_unselected_files_are_not_staged(plugin, skill):
    os.mkfifo(plugin / "unrelated.pipe")
    pack("--marketplace", "all")
    assert (plugin / "plugin.json").is_file()


def test_ownership_is_keyed_by_relative_source(plugin, tmp_path):
    from shutil import copytree

    other = copytree(plugin, plugin.parent / "other")
    config = load_yaml_str((tmp_path / "apm.yml").read_text())
    config["marketplace"]["packages"].append(
        {"name": "other", "source": "./plugins/other", "description": "Other"}
    )
    dump_yaml(config, tmp_path / "apm.yml")
    pack("--marketplace", "all")
    record = tmp_path / ".apm/marketplace-native.json"
    entries = json.loads(record.read_text())["apm-native-v1"]
    assert set(entries) == {"./plugins/demo", "./plugins/other"}
    assert all("plugin.json" in entry for entry in entries.values())
    assert not (other / ".apm-native-files.json").exists()
    (other / "plugin.json").write_text("{}")
    before = snapshot(tmp_path)
    assert "plugin.json" in pack("--marketplace", "all", code=1)
    assert snapshot(tmp_path) == before


@pytest.mark.parametrize("link_at", ["preflight", "publish", None])
def test_hook_destination_checked_before_and_after_planning(plugin, tmp_path, link_at, script_hook):
    from apm_cli.marketplace.native_files import NativePlan

    outside = tmp_path / "outside"
    outside.mkdir()
    project = tmp_path / "catalog"
    project.mkdir()
    expected = script_hook.read_bytes()
    local = plugin.rename(project / "demo")
    target = local / "hooks"
    target.mkdir()
    plan = NativePlan(project)

    def replace_folder():
        target.rmdir()
        make_link(target, outside)

    if link_at == "preflight":
        replace_folder()
        with pytest.raises(ValueError):
            plan.add(local, False, set(), {})
    else:
        plan.add(local, False, set(), {})
        if link_at == "publish":
            replace_folder()
            with pytest.raises(ValueError):
                plan.publish()
        else:
            plan.publish()
            assert (target / "scripts/probe.py").read_bytes() == expected
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("target", ["hooks", "plugin.json/catalog.json", "plugin.json"])
def test_reject_overlapping_catalog_before_writes(tmp_path, script_hook, target):
    before = snapshot(tmp_path)
    output = pack(
        "--marketplace", "all", "--marketplace-path", f"claude=plugins/demo/{target}", code=1
    )
    assert "Multiple writers" in output
    assert snapshot(tmp_path) == before


def test_catalog_can_share_a_directory_with_native_files(tmp_path, script_hook):
    pack("--marketplace", "all", "--marketplace-path", "claude=plugins/demo/hooks/catalog.json")
    assert (tmp_path / "plugins/demo/hooks/catalog.json").is_file()
    assert (tmp_path / "plugins/demo/hooks/scripts/probe.py").is_file()


def test_catalog_alias_for_native_output_is_rejected_before_writes(plugin, tmp_path):
    make_link(tmp_path / "catalog-link", plugin)
    before = snapshot(tmp_path)
    output = pack(
        "--marketplace", "all", "--marketplace-path", "claude=catalog-link/plugin.json", code=1
    )
    assert "Multiple writers" in output
    assert snapshot(tmp_path) == before


@pytest.mark.parametrize("collision", [False, True])
def test_relocated_skill_hook(plugin, tmp_path, collision):
    root = plugin / ".apm/skills/demo"
    scripts = root / "scripts"
    scripts.mkdir(parents=True)
    (root / "SKILL.md").write_text("---\nname: demo\ndescription: Example\n---\nDemo\n")
    source = scripts / "run.js"
    source.write_text("throw new Error('not executed');\n")
    source.chmod(0o755)
    (scripts / "data.txt").write_text("fixture")
    (plugin / ".apm/hooks/demo.json").write_text(
        '{"hooks":{"Stop":[{"command":"node ${CLAUDE_PLUGIN_ROOT}/.apm/skills/demo/scripts/run.js"}]}}'
    )
    target = plugin / "skills/demo/scripts"
    if collision:
        target.mkdir(parents=True)
        (target / "run.js").write_text("authored")
        assert "run.js" in pack("--marketplace", "all", code=1)
        assert (target / "run.js").read_text() == "authored"
        assert not (plugin / "hooks.json").exists()
        return
    pack("--marketplace", "all")
    assert (target / "run.js").read_bytes() == source.read_bytes()
    assert (target / "data.txt").read_text() == "fixture"
    assert json.loads((target / "package.json").read_text())["type"] in {"module", "commonjs"}
    assert not (target.parent / "SKILL.md").exists()
    state = json.loads((tmp_path / ".apm/marketplace-native.json").read_text())
    owned = state["apm-native-v1"]["./plugins/demo"]
    for name in ("run.js", "data.txt", "package.json"):
        assert (
            owned["skills/demo/scripts/" + name]
            == hashlib.sha256((target / name).read_bytes()).hexdigest()
        )
    first = snapshot(plugin)
    pack("--marketplace", "all")
    assert snapshot(plugin) == first


def test_keep_root_hook_in_place(plugin):
    script = plugin / "run.js"
    script.write_text("throw new Error('not executed');\n")
    (plugin / ".apm/hooks/demo.json").write_text(
        '{"hooks":{"Stop":[{"command":"node ${CLAUDE_PLUGIN_ROOT}/run.js"}]}}'
    )
    pack("--marketplace", "all")
    assert script.read_text() == "throw new Error('not executed');\n"
    assert not (plugin / "package.json").exists()
