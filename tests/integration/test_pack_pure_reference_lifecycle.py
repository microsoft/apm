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
_FAILED_WARNING = "Bundle MCP config holds ***REDACTED***"
_REMEDY = "Re-pack the bundle with APM 1.0.1 or later"


def _evidence(result: CommandResult) -> str:
    return (
        f"command={result.command!r}\nexit={result.returncode}\n"
        f"stdout={result.stdout!r}\nstderr={result.stderr!r}"
    )


class _World:
    """A source package ``nb-pack`` with one stdio server ``srv``, and a consumer."""

    def __init__(self, tmp_path: Path, apm_binary_path: Path) -> None:
        isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
        self.env = isolated.subprocess_env()
        self.runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)
        self.policy = isolated.work_root / "org-policy.yml"
        self.policy.write_text(_POLICY, encoding="ascii")
        self.source = isolated.work_root / "nb-pack"
        skill = self.source / ".apm" / "skills" / "s" / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text("---\nname: s\ndescription: s\n---\n# s\n", encoding="ascii")
        (skill.parent / "server.js").write_text("console.log('srv')\n", encoding="ascii")
        self.consumer = isolated.work_root / "consumer"
        self.consumer.mkdir()
        consumer_manifest = {"name": "consumer", "version": "1.0.0", "targets": ["claude"]}
        (self.consumer / "apm.yml").write_text(yaml.safe_dump(consumer_manifest), "utf-8")

    def pack(self, args: list[str], output: str) -> tuple[CommandResult, Path]:
        """Declare ``srv`` with *args*, install and pack; return the pack and the bundle."""
        server = {"name": "srv", "registry": False, "transport": "stdio", "command": "node"}
        manifest = {
            "name": "nb-pack",
            "version": "1.0.0",
            "license": "MIT",
            "description": "d",
            "targets": ["claude"],
            "dependencies": {"apm": [], "mcp": [{**server, "args": args}]},
        }
        (self.source / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
        installed = self.run(self.source, "install", "--policy", str(self.policy))
        assert installed.returncode == 0, _evidence(installed)
        packed = self.run(self.source, "pack", "--format", "claude-plugin", "-o", output)
        assert packed.returncode == 0, _evidence(packed)
        return packed, self.source / output / "nb-pack-1.0.0"

    def install(self, bundle: Path) -> CommandResult:
        return self.run(self.consumer, "install", str(bundle), "--policy", str(self.policy))

    def run(self, cwd: Path, *argv: str) -> CommandResult:
        return self.runner.run(argv, cwd=cwd, env=self.env)


def _words(result: CommandResult) -> str:
    return " ".join((result.stdout + result.stderr).split())


def _server(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))["mcpServers"]["srv"]


def test_a_packed_reference_reaches_the_deployed_mcp_config(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Shape 1: ``--token ${MY_TOKEN}`` is packed and deployed as written (main: the
    bundle and the deployed ``.mcp.json`` held ``***REDACTED***``), with no warning."""
    world = _World(tmp_path, apm_binary_path)
    packed, bundle = world.pack(["--token", "${MY_TOKEN}"], "dist")
    assert "Secrets withheld" not in _words(packed), _evidence(packed)
    assert _server(bundle / ".mcp.json")["args"] == ["--token", "${MY_TOKEN}"]

    result = world.install(bundle)

    assert result.returncode == 0, _evidence(result)
    assert (result.stdout + result.stderr).isascii(), _evidence(result)
    deployed = world.consumer / ".mcp.json"
    assert _server(deployed)["args"] == ["--token", "${MY_TOKEN}"]
    assert _SENTINEL not in deployed.read_text(encoding="utf-8")
    assert _WARNING not in _words(result), _evidence(result)


def test_installing_a_bundle_that_deploys_the_sentinel_warns_once(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A bundle carrying ``***REDACTED***`` (what APM 1.0.0 packed for shape 1) deploys
    it as written, so install prints one warning naming ``srv.args[1]`` with the
    remedy (main: silent). The remedy is then run: the reference re-packed with this
    CLI and reinstalled deploys ``${MY_TOKEN}`` with no warning."""
    world = _World(tmp_path, apm_binary_path)
    packed, bundle = world.pack(["--token", _SENTINEL], "dist")
    # Pack withholds the value after --token and names that path.
    listed = _words(packed).split("before writing: ", 1)[1].split(". Use ", 1)[0]
    assert listed == "srv.args[1]", _evidence(packed)
    assert _server(bundle / ".mcp.json")["args"] == ["--token", _SENTINEL]

    result = world.install(bundle)

    assert result.returncode == 0, _evidence(result)
    output = _words(result)
    assert output.count(_WARNING) == 1, _evidence(result)
    warning = output.split(_WARNING, 1)[1]
    assert warning.split(" Re-pack", 1)[0].endswith("that text: srv.args[1]."), output
    assert _REMEDY in warning, output
    assert _server(world.consumer / ".mcp.json")["args"] == ["--token", _SENTINEL]

    # Installing the same bundle again writes nothing, so it says nothing.
    unchanged = world.install(bundle)
    assert unchanged.returncode == 0, _evidence(unchanged)
    assert _WARNING not in _words(unchanged), _evidence(unchanged)

    # A target with no MCP client: the MCP stage is skipped and writes nothing, so no
    # sentinel warning either, whatever the install's outcome.
    skipped_root = world.consumer.parent / "consumer-grok"
    skipped_root.mkdir()
    skipped_manifest = {"name": "consumer-grok", "version": "1.0.0", "targets": ["grok-build"]}
    (skipped_root / "apm.yml").write_text(yaml.safe_dump(skipped_manifest), "utf-8")
    skipped = world.run(skipped_root, "install", str(bundle), "--policy", str(world.policy))
    assert _WARNING not in _words(skipped), _evidence(skipped)
    # No MCP config this install could write holds the sentinel.
    configs = [p for p in skipped_root.rglob("*.json") if "apm_modules" not in p.parts]
    assert not any(_SENTINEL in p.read_text("utf-8", errors="replace") for p in configs)

    # The remedy: re-pack the reference with this CLI and reinstall.
    repacked, rebuilt = world.pack(["--token", "${MY_TOKEN}"], "dist-repacked")
    assert "Secrets withheld" not in _words(repacked), _evidence(repacked)
    again = world.install(rebuilt)

    assert again.returncode == 0, _evidence(again)
    assert _WARNING not in _words(again), _evidence(again)
    assert _server(world.consumer / ".mcp.json")["args"] == ["--token", "${MY_TOKEN}"]


def _hand_bundle(root: Path, servers: dict[str, dict]) -> Path:
    """A plugin folder (no APM lock) whose ``.mcp.json`` declares *servers* as written."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "plugin.json").write_text(json.dumps({"name": "hb", "version": "1.0.0"}), "utf-8")
    (root / ".mcp.json").write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")
    return root


def _http(host: str, **extra: object) -> dict:
    return {"type": "http", "url": f"https://{host}.example.test/mcp", **extra}


_RED_HEADER = {"X-Api-Key": _SENTINEL}


def test_the_sentinel_warning_skips_a_server_the_install_does_not_write(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7335: ``srv-skip`` carries the sentinel but is limited to copilot, so a Claude
    install never writes it: no warning (candidate: named as deployed). Only
    ``srv-ok`` is written."""
    world = _World(tmp_path, apm_binary_path)
    (world.consumer / ".claude").mkdir()
    bundle = _hand_bundle(
        world.consumer.parent / "hb",
        {
            "srv-ok": _http("ok"),
            "srv-skip": _http("skip", headers=_RED_HEADER, targets=["copilot"]),
        },
    )

    result = world.install(bundle)

    assert result.returncode == 0, _evidence(result)
    assert (result.stdout + result.stderr).isascii(), _evidence(result)
    assert _WARNING not in _words(result), _evidence(result)
    deployed = json.loads((world.consumer / ".mcp.json").read_text(encoding="utf-8"))
    assert set(deployed["mcpServers"]) == {"srv-ok"}
    assert _SENTINEL not in json.dumps(deployed)


def test_the_sentinel_warning_skips_an_unchanged_server_on_reinstall(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7335: the first install writes both servers and warns once, naming only
    ``srv-red.headers.X-Api-Key``. A reinstall that changes only ``srv-ok`` leaves
    ``srv-red`` unchanged, so it says nothing about it (candidate: warned again)."""
    world = _World(tmp_path, apm_binary_path)
    (world.consumer / ".claude").mkdir()
    root = world.consumer.parent / "hb"
    red = _http("red", headers=_RED_HEADER)
    first = world.install(_hand_bundle(root, {"srv-ok": _http("ok"), "srv-red": red}))
    assert first.returncode == 0, _evidence(first)
    output = _words(first)
    assert output.count(_WARNING) == 1, _evidence(first)
    named = output.split(_WARNING, 1)[1].split(" Re-pack", 1)[0]
    assert named.endswith("that text: srv-red.headers.X-Api-Key."), output

    second = world.install(_hand_bundle(root, {"srv-ok": _http("ok2"), "srv-red": red}))

    assert second.returncode == 0, _evidence(second)
    assert _WARNING not in _words(second), _evidence(second)
    servers = json.loads((world.consumer / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]
    assert servers["srv-ok"]["url"] == "https://ok2.example.test/mcp"
    assert servers["srv-red"]["headers"] == _RED_HEADER


def test_the_sentinel_warning_names_a_written_server_when_a_later_write_fails(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7356: the bundle's servers are written to Claude, then the Cursor write fails
    (its config path is a folder). The install fails and puts Claude's config back
    (#7290). The servers it wrote with the sentinel are still named, in exactly one
    warning that says what the rerun deploys, not that anything stays written."""
    world = _World(tmp_path, apm_binary_path)
    manifest = {"name": "consumer", "version": "1.0.0", "targets": ["claude", "cursor"]}
    (world.consumer / "apm.yml").write_text(yaml.safe_dump(manifest), "utf-8")
    (world.consumer / ".claude").mkdir()
    (world.consumer / ".cursor" / "mcp.json").mkdir(parents=True)  # the write fails here
    red = _http("red", headers=_RED_HEADER)
    bundle = _hand_bundle(world.consumer.parent / "hb", {"srv-ok": _http("ok"), "srv-red": red})

    result = world.install(bundle)

    assert result.returncode != 0, _evidence(result)
    assert (result.stdout + result.stderr).isascii(), _evidence(result)
    assert not (world.consumer / ".mcp.json").exists(), _evidence(result)
    output = _words(result)
    assert "Deployed files restored to their previous state." in output, output
    # Nothing stays written, so the warning names the placeholder, not a deploy (#7290).
    assert _WARNING not in output, output
    assert output.count(_FAILED_WARNING) == 1, _evidence(result)
    assert (
        _FAILED_WARNING + ", the placeholder its packer wrote in place of a value: "
        "srv-red.headers.X-Api-Key. When a rerun of this failed install succeeds, the "
        "server receives that text unless you re-pack the bundle with APM 1.0.1 or later, "
        "which keeps ${VAR} references, or set the real value in your MCP configuration."
    ) in output, output
    # The printed remedy: fix the failed runtime's config and rerun the same install.
    assert "rerun the original install command" in output, output
    (world.consumer / ".cursor" / "mcp.json").rmdir()
    rerun = world.install(bundle)
    assert rerun.returncode == 0, _evidence(rerun)
    cursor = json.loads((world.consumer / ".cursor" / "mcp.json").read_text(encoding="utf-8"))
    assert cursor["mcpServers"]["srv-red"]["headers"] == _RED_HEADER, _evidence(rerun)
    claude = json.loads((world.consumer / ".mcp.json").read_text(encoding="utf-8"))
    assert claude["mcpServers"]["srv-red"]["headers"] == _RED_HEADER, _evidence(rerun)
    # The rerun writes srv-red to Cursor, so it names it once more.
    assert _words(rerun).count(_WARNING) == 1, _evidence(rerun)
