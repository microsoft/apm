"""APMLifecycle: install prints no "up to date" line for a server it did not write (#7433).

PROMISE: the MCP panel's status line speaks only for servers APM writes; a
parked plugin's server and a server Claude loads from its plugin get none
(source: issue #7433, install/mcp/status_line.py).
CELL: OP=install(x2) SRC=local(packed bundle|source) PRIM=skill+hook+mcp
SCOPE=user|project TGT=claude ROUTE=native-parked | native-admitted | loose control
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.artifact_snapshot import ArtifactSnapshotSet, assert_snapshot_set_unchanged
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-outcome.status_matches_state"),
]

_SERVER = "echo-srv"
_PRODUCER_MANIFEST = (
    "name: producer\nversion: 1.0.0\ndescription: Producer\n"
    "dependencies:\n  mcp:\n    - name: echo-srv\n      registry: false\n"
    "      transport: stdio\n      command: echo\n      args: [hi]\n"
)
_HOOKS = {
    "hooks": {
        "PreToolUse": [
            {"matcher": "Bash", "hooks": [{"type": "command", "command": "./scripts/check.sh"}]}
        ]
    }
}


def _evidence(result: CommandResult) -> str:
    return (
        f"command={result.command!r}\nexit={result.returncode}\n"
        f"stdout={result.stdout!r}\nstderr={result.stderr!r}"
    )


def _assert_output_oracles(result: CommandResult) -> None:
    """I6 ASCII and I9 no duplicate status lines per stream."""
    for stream in (result.stdout, result.stderr):
        assert stream.isascii(), _evidence(result)
        lines = [line.strip() for line in stream.splitlines() if line.lstrip().startswith("[")]
        assert len(lines) == len(set(lines)), _evidence(result)


def _write_producer(root: Path) -> None:
    root.mkdir(parents=True)
    (root / "apm.yml").write_text(_PRODUCER_MANIFEST, encoding="utf-8")
    for name in ("s0", "s1"):
        skill = root / ".apm" / "skills" / name / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text(f"---\nname: {name}\ndescription: d\n---\nBody\n", encoding="utf-8")
    hooks = root / ".apm" / "hooks" / "pre.json"
    hooks.parent.mkdir(parents=True)
    hooks.write_text(json.dumps(_HOOKS), encoding="utf-8")
    script = root / "scripts" / "check.sh"
    script.parent.mkdir(parents=True)
    script.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    script.chmod(0o755)


_UP_TO_DATE = "[*] All servers up to date"
# The .mcp.json main writes for the loose control, byte for byte.
_MAIN_LOOSE_CONFIG = (
    b'{\n  "mcpServers": {\n    "echo-srv": {\n      "type": "stdio",\n'
    b'      "command": "echo",\n      "args": [\n        "hi"\n      ]\n    }\n  }\n}\n'
)


def _mcp_lines(result: CommandResult) -> list[str]:
    """The MCP panel's lines, from its header to the next line outside it."""
    lines = result.stdout.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("+- MCP Servers ("))
    panel = [lines[start]]
    for line in lines[start + 1 :]:
        if not line.startswith(("|", "[*] All servers", "[*] Configured")):
            break
        panel.append(line)
    return panel


@pytest.mark.parametrize(
    ("case", "scope", "source", "skills", "config", "expected"),
    [
        pytest.param(
            "parked",
            "user",
            "bundle",
            True,
            ".claude.json",
            (["+- MCP Servers (1)"], None),
            id="parked-plugin-user",
        ),
        pytest.param(
            "native",
            "project",
            "bundle",
            False,
            ".mcp.json",
            (["+- MCP Servers (1)"], None),
            id="admitted-native-project",
        ),
        pytest.param(
            "loose",
            "project",
            "source",
            False,
            ".mcp.json",
            (
                [
                    "+- MCP Servers (1)",
                    "|  [>]  echo-srv (self-defined, stdio)",
                    "|     +- Configuring for Claude Code...",
                    "|  [+]  echo-srv -> Claude Code (configured)",
                    "|     +- wrote: .mcp.json (Claude Code)",
                    "[*] Configured 1 server",
                ],
                {_SERVER},
            ),
            id="loose-control-project",
        ),
    ],
)
def test_install_speaks_only_for_the_mcp_servers_it_writes(
    tmp_path: Path,
    apm_binary_path: Path,
    case: str,
    scope: str,
    source: str,
    skills: bool,
    config: str,
    expected: tuple[list[str], set[str] | None],
) -> None:
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)

    def apm(cwd: Path, *args: str) -> CommandResult:
        result = runner.run(args, cwd=cwd, env=env)
        _assert_output_oracles(result)
        return result

    producer = isolated.work_root / "producer"
    _write_producer(producer)
    assert apm(producer, "pack").returncode == 0
    path = producer / "build" / "producer-1.0.0" if source == "bundle" else producer
    user = scope == "user"
    cwd = isolated.home if user else isolated.work_root / "consumer"
    apm_dir = cwd / ".apm" if user else cwd
    apm_dir.mkdir(parents=True, exist_ok=True)
    (cwd / ".claude").mkdir(parents=True, exist_ok=True)
    selection = "\n      skills: ['*']" if skills else ""
    (apm_dir / "apm.yml").write_text(
        "name: cons\nversion: 1.0.0\ntargets: [claude]\n"
        f"dependencies:\n  apm:\n    - path: {path.as_posix()}{selection}\n",
        encoding="utf-8",
    )
    # Policy on: an enforcing org policy (--policy is project-only; user scope
    # reads the policy-source config key).
    policy = isolated.work_root / "org-policy.yml"
    policy.write_text(
        "name: org-policy\nversion: 1.0.0\nenforcement: block\n"
        "dependencies:\n  deny: ['blocked-org/**']\n",
        encoding="utf-8",
    )
    if user:
        configured = apm(cwd, "config", "set", "policy-source", str(policy))
        assert configured.returncode == 0, _evidence(configured)
    args = ("install", "-g") if user else ("install", "--policy", str(policy))
    first_panel, servers = expected

    first = apm(cwd, *args)
    assert first.returncode == 0, _evidence(first)
    assert ("Parked native plugin" in first.stdout) is (case == "parked"), _evidence(first)
    assert _mcp_lines(first) == first_panel, _evidence(first)
    target = cwd / config
    if servers is None:
        assert not target.exists(), _evidence(first)  # no config written for the server
    else:
        assert set(json.loads(target.read_text(encoding="utf-8"))["mcpServers"]) == servers
        assert target.read_bytes() == _MAIN_LOOSE_CONFIG, _evidence(first)

    # The converged rerun: only a server APM wrote is reported up to date.
    second = apm(cwd, *args)
    assert second.returncode == 0, _evidence(second)
    assert (_UP_TO_DATE in second.stdout) is (servers is not None), _evidence(second)
    assert (_UP_TO_DATE in first.stdout) is False, _evidence(first)
    if servers is None:
        assert not target.exists(), _evidence(second)


def test_a_rerun_speaks_once_for_the_written_server_and_once_for_the_parked_plugin(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Mixed shape: a loose server and a parked plugin's server in one user scope."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    home = isolated.home

    def apm(*args: str) -> CommandResult:
        result = runner.run(args, cwd=home, env=env)
        _assert_output_oracles(result)
        assert result.returncode == 0, _evidence(result)
        return result

    producer = isolated.work_root / "producer"
    _write_producer(producer)
    runner.run(("pack",), cwd=producer, env=env)
    loose = isolated.work_root / "loose"
    loose.mkdir()
    (loose / "apm.yml").write_text(
        _PRODUCER_MANIFEST.replace("producer", "loose").replace("echo-srv", "loose-srv"),
        encoding="utf-8",
    )
    for harness in (".claude", ".apm"):
        (home / harness).mkdir(parents=True, exist_ok=True)
    policy = isolated.work_root / "org-policy.yml"
    policy.write_text(
        "name: org-policy\nversion: 1.0.0\nenforcement: block\n"
        "dependencies:\n  deny: ['blocked-org/**']\n",
        encoding="utf-8",
    )
    apm("config", "set", "policy-source", str(policy))
    bundle = producer / "build" / "producer-1.0.0"
    (home / ".apm" / "apm.yml").write_text(
        "name: user\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n"
        f"    - path: {bundle.as_posix()}\n      skills: ['*']\n"
        f"    - path: {loose.as_posix()}\n",
        encoding="utf-8",
    )
    apm("install", "-g")
    before = ArtifactSnapshotSet.capture({"home": home})

    rerun = apm("install", "-g")

    output = rerun.stdout + rerun.stderr
    assert output.count(_UP_TO_DATE) == 1, _evidence(rerun)
    assert output.count("Parked native plugin") == 1, _evidence(rerun)
    servers = set(json.loads((home / ".claude.json").read_text("utf-8"))["mcpServers"])
    assert servers == {"loose-srv"}, _evidence(rerun)
    assert_snapshot_set_unchanged(before, ArtifactSnapshotSet.capture({"home": home}))
