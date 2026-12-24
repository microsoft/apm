"""Local marketplace staging preserves standalone plugin export inputs."""

import json

import pytest

from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.utils.content_hash import compute_file_hash
from apm_cli.utils.yaml_io import dump_yaml, load_yaml_str

from .test_native_files import pack
from .test_native_files import plugin as plugin
from .test_native_files import skill as skill

pytestmark = [pytest.mark.component, pytest.mark.promise("P-OWN-pack-plugin-manifests")]


def _standalone(plugin, tmp_path, monkeypatch):
    with monkeypatch.context() as m:
        m.chdir(plugin)
        pack("--format", "plugin", "-o", str(tmp_path / "out"))
    return tmp_path / "out/demo-1.0.0"


def test_explicit_includes_keep_deployed_skill(plugin, skill, tmp_path, monkeypatch):
    manifest = plugin / "apm.yml"
    config = load_yaml_str(manifest.read_text())
    config["dependencies"]["apm"] = ["acme/coding"]
    dump_yaml(config, manifest)
    rel = ".github/skills/coding/SKILL.md"
    deployed = plugin / rel
    deployed.parent.mkdir(parents=True)
    deployed.write_text("---\nname: coding\ndescription: Coding skill\n---\nCoding\n")
    lock = LockFile()
    lock.add_dependency(
        LockedDependency(
            repo_url="acme/coding",
            resolved_commit="a" * 40,
            deployed_files=[rel],
            deployed_file_hashes={rel: compute_file_hash(deployed)},
        )
    )
    lock.write(plugin / "apm.lock.yaml")

    bundle = _standalone(plugin, tmp_path, monkeypatch)
    assert (bundle / "skills/demo/SKILL.md").read_bytes() == skill.read_bytes()
    assert (bundle / "skills/coding/SKILL.md").read_bytes() == deployed.read_bytes()
    pack("--marketplace", "all")
    assert (plugin / "plugin.json").read_bytes() == (bundle / "plugin.json").read_bytes()


def test_hook_keeps_root_module_type(plugin, tmp_path, monkeypatch):
    manifest = plugin / "apm.yml"
    config = load_yaml_str(manifest.read_text())
    config["includes"] = [".apm/hooks/"]
    dump_yaml(config, manifest)
    script = plugin / ".apm/hooks/scripts/run.js"
    script.parent.mkdir()
    script.write_text("export default 1;\n")
    (plugin / "package.json").write_text('{"type":"module"}')
    command = 'node "${CLAUDE_PLUGIN_ROOT}/scripts/run.js"'
    (plugin / ".apm/hooks/demo.json").write_text(
        json.dumps({"hooks": {"Stop": [{"type": "command", "command": command}]}})
    )

    bundle = _standalone(plugin, tmp_path, monkeypatch)
    metadata = "hooks/package.json"
    assert json.loads((bundle / metadata).read_text())["type"] == "module"
    pack("--marketplace", "all")
    for name in ("hooks.json", "hooks/scripts/run.js", metadata):
        assert (plugin / name).read_bytes() == (bundle / name).read_bytes()
