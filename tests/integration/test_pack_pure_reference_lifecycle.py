"""A packed bundle keeps pure ``${VAR}`` MCP references, and install says when it cannot (#7314).

PROMISE: P-OWN-pack-plugin-manifests -- ``apm pack`` withholds MCP secrets from the
bundle but keeps a pure reference (``${MY_TOKEN}``), which names a secret held
elsewhere: ``apm install`` of the bundle deploys the reference, so the server reads
the user's own value. A bundle an older APM packed carries ``***REDACTED***`` in its
place; installing it deploys that text, so install says so once, naming the server
and field, with the remedy (source: the #7314 scope record).

CELL. OP {pack --format claude-plugin, install <bundle>} SRC=local bundle PRIM=mcp
(stdio, ``--token`` argument) SCOPE=project TGT=claude, policy enforcement on (a
block-mode policy file). Shapes as Cloud A ran them on v1.0.0 and main a2aabb9c.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
import yaml

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-OWN-pack-plugin-manifests", "P-INV-I6", "P-INV-I7", "P-INV-I9"),
]

_SENTINEL = "***REDACTED***"
_POLICY = (
    "name: org\nversion: '1.0'\nenforcement: block\n"
    "dependencies:\n  deny:\n    - contoso/forbidden\n"
)
_WARNING = "Bundle MCP config deploys ***REDACTED***"
_REMEDY = "Re-pack the bundle with APM 1.0.1 or later"


def _evidence(result: CommandResult) -> str:
    return (
        f"command={result.command!r}\nexit={result.returncode}\n"
        f"stdout={result.stdout!r}\nstderr={result.stderr!r}"
    )


def _bundle_and_consumer(
    tmp_path: Path, apm_binary_path: Path, args: list[str]
) -> tuple[ApmLifecycleRunner, dict[str, str], Path, Path, Path]:
    """Pack ``nb-pack`` whose stdio server ``srv`` takes *args*; return the pieces."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)
    policy = isolated.work_root / "org-policy.yml"
    policy.write_text(_POLICY, encoding="ascii")
    source = isolated.work_root / "nb-pack"
    skill = source / ".apm" / "skills" / "s" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: s\ndescription: s\n---\n# s\n", encoding="ascii")
    (skill.parent / "server.js").write_text("console.log('srv')\n", encoding="ascii")
    server = {"name": "srv", "registry": False, "transport": "stdio", "command": "node"}
    manifest = {
        "name": "nb-pack",
        "version": "1.0.0",
        "license": "MIT",
        "description": "d",
        "targets": ["claude"],
        "dependencies": {"apm": [], "mcp": [{**server, "args": args}]},
    }
    (source / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    installed = runner.run(("install", "--policy", str(policy)), cwd=source, env=env)
    assert installed.returncode == 0, _evidence(installed)
    packed = runner.run(("pack", "--format", "claude-plugin", "-o", "dist"), cwd=source, env=env)
    assert packed.returncode == 0, _evidence(packed)
    bundle = source / "dist" / "nb-pack-1.0.0"
    consumer = isolated.work_root / "consumer"
    consumer.mkdir()
    consumer_manifest = {"name": "consumer", "version": "1.0.0", "targets": ["claude"]}
    (consumer / "apm.yml").write_text(yaml.safe_dump(consumer_manifest), encoding="utf-8")
    return runner, env, policy, bundle, consumer


def _server(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))["mcpServers"]["srv"]


def test_a_packed_reference_reaches_the_deployed_mcp_config(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Shape 1: ``--token ${MY_TOKEN}`` is packed and deployed as written (main: the
    bundle and the deployed ``.mcp.json`` held ``***REDACTED***``), with no warning."""
    runner, env, policy, bundle, consumer = _bundle_and_consumer(
        tmp_path, apm_binary_path, ["--token", "${MY_TOKEN}"]
    )
    assert _server(bundle / ".mcp.json")["args"] == ["--token", "${MY_TOKEN}"]

    result = runner.run(("install", str(bundle), "--policy", str(policy)), cwd=consumer, env=env)

    assert result.returncode == 0, _evidence(result)
    output = result.stdout + result.stderr
    assert output.isascii(), _evidence(result)
    assert _server(consumer / ".mcp.json")["args"] == ["--token", "${MY_TOKEN}"]
    assert _SENTINEL not in (consumer / ".mcp.json").read_text(encoding="utf-8")
    assert _WARNING not in " ".join(output.split()), _evidence(result)


def test_installing_a_bundle_that_deploys_the_sentinel_warns_once(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A bundle carrying ``***REDACTED***`` (what APM 1.0.0 packed for shape 1) deploys
    it as written, so install prints one warning naming ``srv.args[1]`` with the
    remedy (main: silent)."""
    runner, env, policy, bundle, consumer = _bundle_and_consumer(
        tmp_path, apm_binary_path, ["--token", _SENTINEL]
    )
    assert _server(bundle / ".mcp.json")["args"] == ["--token", _SENTINEL]

    result = runner.run(("install", str(bundle), "--policy", str(policy)), cwd=consumer, env=env)

    assert result.returncode == 0, _evidence(result)
    output = " ".join((result.stdout + result.stderr).split())
    assert output.count(_WARNING) == 1, _evidence(result)
    warning = output.split(_WARNING, 1)[1]
    assert warning.split(" Re-pack", 1)[0].endswith("that text: srv.args[1]."), output
    assert _REMEDY in warning, output
    assert _server(consumer / ".mcp.json")["args"] == ["--token", _SENTINEL]
