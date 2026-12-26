"""A packed plugin-root MCP server is refused, never reported installed (#6823).

PROMISE: P-OWN-pack-plugin-manifests -- ``apm install <bundle>`` does not report
success while a packed Claude plugin's MCP server would start from an unresolved
``${CLAUDE_PLUGIN_ROOT}``; it exits 1, names the server, writes nothing, and
prints steps that install the plugin whole through the declared-path route.
CELL: OP=install SRC=local packed bundle PRIM=skill+mcp SCOPE=project|user
FORM=folder|archive TGT=claude POLICY=enforcing(block)
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-OWN-pack-plugin-manifests"),
    pytest.mark.promise("P-OWN-remediation-advice"),
]

_POLICY = (
    "name: org\nversion: '1.0'\nenforcement: block\n"
    "dependencies:\n  deny:\n    - contoso/forbidden\n"
)


def _world(tmp_path: Path, binary: Path):
    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env=dict(os.environ))
    producer = isolated.work_root / "producer"
    consumer = isolated.work_root / "consumer"
    producer.mkdir()
    consumer.mkdir()
    policy = isolated.work_root / "org-policy.yml"
    policy.write_text(_POLICY, encoding="ascii")
    env = isolated.subprocess_env()
    env["APM_POLICY_SOURCE"] = str(policy)
    env.pop("CLAUDE_PLUGIN_ROOT", None)
    return ApmLifecycleRunner((str(binary),)), env, producer, consumer


def _pack(
    runner: ApmLifecycleRunner,
    producer: Path,
    env: dict[str, str],
    *,
    archive: bool,
    plugin_root_server: bool = True,
) -> Path:
    server = (
        "    - name: repro\n      registry: false\n      transport: stdio\n"
        "      command: ${CLAUDE_PLUGIN_ROOT}/skills/hello/server\n"
        if plugin_root_server
        else "    - name: repro\n      registry: false\n      transport: http\n"
        "      url: https://example.test/mcp\n"
    )
    producer.joinpath("apm.yml").write_text(
        "name: my-plugin\nversion: 1.0.0\ndescription: p\nauthor: a\nlicense: MIT\n"
        "targets: [claude]\ndependencies:\n  apm: []\n  mcp:\n" + server,
        encoding="utf-8",
    )
    skill = producer / "skills" / "hello" / "SKILL.md"
    skill.parent.mkdir(parents=True, exist_ok=True)
    skill.write_text("---\nname: hello\ndescription: hi\n---\n# hi\n", encoding="utf-8")
    script = producer / "skills" / "hello" / "server"
    script.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    script.chmod(0o755)
    args = ("pack", "--format", "claude-plugin", *(("--archive",) if archive else ()))
    result = runner.run(args, cwd=producer, env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    (bundle,) = sorted((producer / "build").iterdir())
    return bundle


def _snapshot(paths: tuple[Path, ...]) -> dict[str, bytes | None]:
    return {str(path): path.read_bytes() if path.is_file() else None for path in paths}


@pytest.mark.parametrize("scope", ["project", "user"])
@pytest.mark.parametrize("archive", [False, True], ids=["folder", "archive"])
def test_plugin_root_mcp_bundle_is_refused_with_working_steps(
    tmp_path: Path, apm_binary_path: Path, scope: str, archive: bool
) -> None:
    runner, env, producer, consumer = _world(tmp_path, apm_binary_path)
    bundle = _pack(runner, producer, env, archive=archive)
    received = consumer / bundle.name
    if bundle.is_dir():
        shutil.copytree(bundle, received)
    else:
        shutil.copy2(bundle, received)

    home = Path(env["HOME"])
    (home / ".claude").mkdir(exist_ok=True)
    if scope == "project":
        manifest = consumer / "apm.yml"
        lock = consumer / "apm.lock.yaml"
        config = consumer / ".mcp.json"
        skill = consumer / ".claude" / "skills" / "hello" / "SKILL.md"
        install_args = ("install", "--target", "claude", f"./{received.name}")
    else:
        manifest = home / ".apm" / "apm.yml"
        manifest.parent.mkdir(parents=True, exist_ok=True)
        lock = home / ".apm" / "apm.lock.yaml"
        config = home / ".claude.json"
        skill = home / ".claude" / "skills" / "hello" / "SKILL.md"
        configured = runner.run(
            ("config", "set", "policy-source", env["APM_POLICY_SOURCE"]),
            cwd=consumer,
            env=env,
        )
        assert configured.returncode == 0, configured.stdout + configured.stderr
        install_args = ("install", "-g", "--target", "claude", f"./{received.name}")
    manifest.write_text(
        "name: consumer\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm: []\n",
        encoding="utf-8",
    )
    watched = (manifest, lock, config, skill)
    before = _snapshot(watched)

    # A dry run previews the same refusal, never a successful install.
    preview = runner.run((*install_args, "--dry-run"), cwd=consumer, env=env)
    assert preview.returncode == 1, preview.stdout + preview.stderr
    assert _snapshot(watched) == before

    refused = runner.run(install_args, cwd=consumer, env=env)
    output = refused.stdout + refused.stderr
    assert refused.returncode == 1, output
    assert output.isascii(), output
    assert "repro" in output and "${CLAUDE_PLUGIN_ROOT}" in output, output
    assert "Nothing was installed" in output, output
    assert _snapshot(watched) == before

    # Run the printed steps exactly: extract an archive, declare the folder,
    # then the printed apm install command.
    if archive:
        match = re.search(r"'(python3 -m zipfile -e [^']+)'", output)
        assert match, output
        extracted = subprocess.run(
            shlex.split(match.group(1)),
            cwd=consumer,
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )
        assert extracted.returncode == 0, extracted.stdout + extracted.stderr
    declared = re.search(r"- path: ([^'\s]+)'", output)
    assert declared, output
    document = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    document["dependencies"]["apm"] = [{"path": declared.group(1)}]
    manifest.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    remedy = re.search(r"'(apm install [^']+)' to install the plugin whole", output)
    assert remedy, output
    installed = runner.run(tuple(shlex.split(remedy.group(1))[1:]), cwd=consumer, env=env)
    assert installed.returncode == 0, installed.stdout + installed.stderr
    assert skill.is_file()
    servers = json.loads(config.read_text(encoding="utf-8"))["mcpServers"]
    command = servers["repro"]["command"]
    assert "${CLAUDE_PLUGIN_ROOT}" not in command
    server_path = Path(command.replace("${CLAUDE_PROJECT_DIR:-.}", str(consumer)))
    assert server_path.is_file(), command


def test_bundle_without_plugin_root_mcp_installs_as_today(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    runner, env, producer, consumer = _world(tmp_path, apm_binary_path)
    bundle = _pack(runner, producer, env, archive=False, plugin_root_server=False)
    consumer.joinpath("apm.yml").write_text(
        "name: consumer\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm: []\n",
        encoding="utf-8",
    )
    result = runner.run(("install", "--target", "claude", str(bundle)), cwd=consumer, env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    servers = json.loads((consumer / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]
    assert servers["repro"]["url"] == "https://example.test/mcp"
