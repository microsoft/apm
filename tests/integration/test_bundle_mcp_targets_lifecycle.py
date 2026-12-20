"""A server its author limits with ``targets:`` keeps the limit through a bundle (#7332).

``apm pack --format claude-plugin`` ships the author's ``apm.yml`` MCP servers in
the bundle's ``.mcp.json``, which has no place for ``targets:``. The bundle lock's
``mcp_configs`` carries each limit, and ``apm install <bundle>`` reads it back, so
a consumer with more targets configures a Claude-only server for Claude only, as
the ``apm.yml`` route does. The consumer never adopts the bundle's row as its own
baseline: its lock records what install wrote, and ``apm audit --ci`` stays clean.

Every cell runs with a block-mode org policy: ``APM_POLICY_SOURCE`` at project
scope, ``apm config set policy-source`` for ``-g``.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
from pathlib import Path

import pytest
import yaml

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-OWN-mcp-target-selection-precedence"),
    pytest.mark.promise("P-OWN-pack-plugin-manifests"),
]

_URLS = {
    "srv-claude": "https://claude.example.test/mcp",
    "srv-any": "https://any.example.test/mcp",
}
_CONSUMER_TARGETS = "targets: [claude, cursor, copilot]\n"
_POLICY = (
    "name: org\nversion: '1.0'\nenforcement: block\n"
    "dependencies:\n  deny:\n    - contoso/forbidden\n"
)
_POLICY_APPLIED = "enforcement=block"
# What the consumer's lock records for srv-claude on both routes: install's own baseline.
_LOCKED_SRV_CLAUDE = {
    "name": "srv-claude",
    "transport": "http",
    "registry": False,
    "url": _URLS["srv-claude"],
    "targets": ["claude"],
}


def _mcp_yaml(*, limited: bool) -> str:
    entries = ""
    for name, url in _URLS.items():
        entries += f"    - name: {name}\n      registry: false\n      transport: http\n"
        entries += f"      url: {url}\n"
        if limited and name == "srv-claude":
            entries += "      targets: [claude]\n"
    return "dependencies:\n  apm: []\n  mcp:\n" + entries


def _world(
    tmp_path: Path, binary: Path, policy_text: str = _POLICY
) -> tuple[ApmLifecycleRunner, dict[str, str], Path, Path]:
    """Runner, env with a block-mode org policy for project scope, producer and consumer."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env=dict(os.environ))
    producer = isolated.work_root / "producer"
    consumer = isolated.work_root / "consumer"
    producer.mkdir()
    consumer.mkdir()
    policy = isolated.work_root / "org-policy.yml"
    policy.write_text(policy_text, encoding="ascii")
    env = isolated.subprocess_env()
    env["APM_POLICY_SOURCE"] = str(policy)
    return ApmLifecycleRunner((str(binary),)), env, producer, consumer


def _pack(
    runner: ApmLifecycleRunner, producer: Path, env: dict[str, str], *, limited: bool
) -> tuple[Path, tuple[str, ...]]:
    """Pack the producer; return the bundle and the argv of the install hint pack prints."""
    producer.joinpath("apm.yml").write_text(
        "name: prod7332\nversion: 1.0.0\ndescription: p\nauthor: a\nlicense: MIT\n"
        "targets: [claude]\n" + _mcp_yaml(limited=limited),
        encoding="utf-8",
    )
    skill = producer / "skills" / "hi" / "SKILL.md"
    skill.parent.mkdir(parents=True, exist_ok=True)
    skill.write_text("---\nname: hi\ndescription: hi\n---\n# hi\n", encoding="utf-8")
    result = runner.run(("pack", "--format", "claude-plugin"), cwd=producer, env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    hints = [line for line in result.stdout.splitlines() if "apm " in line]
    assert len(hints) == 1 and "Share with: apm " in hints[0], result.stdout
    return producer / "build" / "prod7332-1.0.0", tuple(shlex.split(hints[0].split("apm ", 1)[1]))


def _servers(path: Path) -> set[str]:
    if not path.is_file():
        return set()
    return set(json.loads(path.read_text(encoding="utf-8")).get("mcpServers", {}))


def _tree(root: Path) -> dict[str, bytes]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file() and not p.is_symlink()
    }


def _assert_clean_output(text: str) -> None:
    assert text.isascii(), text
    assert _POLICY_APPLIED in text, text
    assert "apm " not in text, text  # no hint to execute
    # Status lines once each (I9); per-server tree receipts may legitimately repeat.
    lines = [line.strip() for line in text.splitlines() if line.startswith("[")]
    assert len(lines) == len(set(lines)), text


def _planned_mcp(dry_stdout: str) -> dict[str, set[str]]:
    marker = "Would configure MCP server "
    planned: dict[str, set[str]] = {}
    for line in dry_stdout.splitlines():
        if marker in line:
            name, runtimes = line.split(marker, 1)[1].split(" for: ", 1)
            planned[name] = set(runtimes.split(", "))
    return planned


def _written_mcp(lock: dict) -> dict[str, set[str]]:
    written: dict[str, set[str]] = {}
    for runtime, names in lock["mcp_target_servers"].items():
        for name in names:
            written.setdefault(name, set()).add(runtime)
    return written


@pytest.mark.parametrize("scope", ["project", "user"])
def test_a_packed_claude_only_server_stays_out_of_other_targets(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    runner, env, producer, consumer = _world(tmp_path, apm_binary_path)
    bundle, hint = _pack(runner, producer, env, limited=True)

    # The plugin's .mcp.json stays Claude's format; the limit rides in the bundle lock.
    assert _servers(bundle / ".mcp.json") == {"srv-claude", "srv-any"}
    assert "targets" not in bundle.joinpath(".mcp.json").read_text(encoding="utf-8")

    home = Path(env["HOME"])
    if scope == "project":
        root = consumer
        consumer.joinpath("apm.yml").write_text(
            "name: consumer\nversion: 1.0.0\n" + _CONSUMER_TARGETS + "dependencies:\n  apm: []\n",
            encoding="utf-8",
        )
        (consumer / ".cursor").mkdir()
        # The consumer received the bundle where pack's hint names it; run the hint verbatim.
        shutil.copytree(bundle, consumer / "build" / bundle.name)
        args = hint
        claude, cursor = consumer / ".mcp.json", consumer / ".cursor" / "mcp.json"
        copilot = consumer / ".mcp.json"
    else:
        root = home
        for harness in (".claude", ".cursor", ".copilot"):
            (home / harness).mkdir(exist_ok=True)
        policy = env["APM_POLICY_SOURCE"]
        configured = runner.run(("config", "set", "policy-source", policy), cwd=consumer, env=env)
        assert configured.returncode == 0, configured.stdout + configured.stderr
        args = ("install", "-g", str(bundle))
        claude, cursor = home / ".claude.json", home / ".cursor" / "mcp.json"
        copilot = home / ".copilot" / "mcp-config.json"

    before = _tree(root)
    dry = runner.run((*args, "--dry-run"), cwd=consumer, env=env)
    assert dry.returncode == 0, dry.stdout + dry.stderr
    assert _tree(root) == before
    _assert_clean_output(dry.stdout + dry.stderr)
    planned_files = {line.strip() for line in dry.stdout.splitlines() if line.startswith(".")}

    real = runner.run(args, cwd=consumer, env=env)
    output = real.stdout + real.stderr
    assert real.returncode == 0, output
    _assert_clean_output(output)
    assert "srv-claude -> Claude Code (configured)" in output
    assert _servers(claude) >= {"srv-claude", "srv-any"}
    assert _servers(cursor) == {"srv-any"}
    if scope == "user":
        assert _servers(copilot) == {"srv-any"}

    lock_path = (home / ".apm" if scope == "user" else consumer) / "apm.lock.yaml"
    lock = yaml.safe_load(lock_path.read_text(encoding="utf-8"))
    assert lock["mcp_configs"]["srv-claude"] == _LOCKED_SRV_CLAUDE
    # The dry run planned exactly what the real run wrote: files and MCP targets.
    assert planned_files and planned_files == set(lock["local_deployed_files"]), dry.stdout
    assert _planned_mcp(dry.stdout) == _written_mcp(lock), dry.stdout
    assert _written_mcp(lock)["srv-claude"] == {"claude"}
    assert "cursor" in _written_mcp(lock)["srv-any"]

    # The carrier: the bundle lock's mcp_configs holds only the author's limit.
    bundle_lock = yaml.safe_load(bundle.joinpath("apm.lock.yaml").read_text(encoding="utf-8"))
    assert bundle_lock["mcp_configs"] == {"srv-claude": {"targets": ["claude"]}}

    # Converged: the same command again changes no MCP config byte.
    configs = {path: path.read_bytes() for path in {claude, cursor, copilot} if path.is_file()}
    again = runner.run(args, cwd=consumer, env=env)
    assert again.returncode == 0, again.stdout + again.stderr
    assert {path: path.read_bytes() for path in configs} == configs

    if scope == "project":
        audit = runner.run(("audit", "--ci"), cwd=consumer, env=env)
        assert audit.returncode == 0, audit.stdout + audit.stderr
        # Uninstalling the bundle never treats its lock rows as servers to remove.
        runner.run(("uninstall", str(bundle)), cwd=consumer, env=env)
        assert {path: path.read_bytes() for path in configs} == configs
        audit = runner.run(("audit", "--ci"), cwd=consumer, env=env)
        assert audit.returncode == 0, audit.stdout + audit.stderr


def test_a_bundle_of_unlimited_servers_carries_no_mcp_configs(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    runner, env, producer, consumer = _world(tmp_path, apm_binary_path)
    bundle, _hint = _pack(runner, producer, env, limited=False)

    assert "mcp_configs" not in yaml.safe_load(
        bundle.joinpath("apm.lock.yaml").read_text(encoding="utf-8")
    )
    consumer.joinpath("apm.yml").write_text(
        "name: consumer\nversion: 1.0.0\n" + _CONSUMER_TARGETS + "dependencies:\n  apm: []\n",
        encoding="utf-8",
    )
    (consumer / ".cursor").mkdir()
    result = runner.run(("install", str(bundle)), cwd=consumer, env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    _assert_clean_output(result.stdout + result.stderr)
    assert _servers(consumer / ".mcp.json") == {"srv-claude", "srv-any"}
    assert _servers(consumer / ".cursor" / "mcp.json") == {"srv-claude", "srv-any"}


def test_the_apm_yml_route_limits_the_same_server_the_same_way(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    runner, env, _producer, consumer = _world(tmp_path, apm_binary_path)
    consumer.joinpath("apm.yml").write_text(
        "name: consumer\nversion: 1.0.0\n" + _CONSUMER_TARGETS + _mcp_yaml(limited=True),
        encoding="utf-8",
    )
    (consumer / ".cursor").mkdir()
    result = runner.run(("install",), cwd=consumer, env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _POLICY_APPLIED in result.stdout + result.stderr
    assert _servers(consumer / ".mcp.json") == {"srv-claude", "srv-any"}
    assert _servers(consumer / ".cursor" / "mcp.json") == {"srv-any"}
    lock = yaml.safe_load(consumer.joinpath("apm.lock.yaml").read_text(encoding="utf-8"))
    assert lock["mcp_configs"]["srv-claude"] == _LOCKED_SRV_CLAUDE


@pytest.mark.parametrize("scope", ["project", "user"])
def test_a_dry_run_names_no_mcp_write_a_block_policy_refuses(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    """Under ``mcp.deny: [srv-claude]`` the real install is refused and writes nothing,
    so its dry run names the block and plans no MCP configuration at all."""
    runner, env, producer, consumer = _world(
        tmp_path, apm_binary_path, _POLICY + "mcp:\n  deny:\n    - srv-claude\n"
    )
    bundle, _hint = _pack(runner, producer, env, limited=True)
    home = Path(env["HOME"])
    if scope == "project":
        root, args = consumer, ("install", str(bundle))
        consumer.joinpath("apm.yml").write_text(
            "name: consumer\nversion: 1.0.0\n" + _CONSUMER_TARGETS + "dependencies:\n  apm: []\n",
            encoding="utf-8",
        )
        (consumer / ".cursor").mkdir()
    else:
        root, args = home, ("install", "-g", str(bundle))
        for harness in (".claude", ".cursor", ".copilot"):
            (home / harness).mkdir(exist_ok=True)
        policy = env["APM_POLICY_SOURCE"]
        configured = runner.run(("config", "set", "policy-source", policy), cwd=consumer, env=env)
        assert configured.returncode == 0, configured.stdout + configured.stderr

    before = _tree(root)
    dry = runner.run((*args, "--dry-run"), cwd=consumer, env=env)
    dry_output = dry.stdout + dry.stderr
    assert dry.returncode == 0, dry_output
    assert dry_output.isascii(), dry_output
    assert "Would be blocked by policy: srv-claude" in dry_output, dry_output
    assert "Would configure MCP server" not in dry_output, dry_output
    assert _tree(root) == before

    real = runner.run(args, cwd=consumer, env=env)
    output = real.stdout + real.stderr
    assert real.returncode == 1, output
    assert "srv-claude" in output and "denied by pattern" in output, output
    assert _tree(root) == before
