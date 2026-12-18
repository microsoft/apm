"""End-to-end regression guard for #1152: Copilot CLI's project mcp.json
must contain ``${VAR}`` runtime placeholders for env-var references in
apm.yml -- never the literal value resolved at install time.

This exercises the full pipeline:
    apm.yml  ->  apm install --runtime copilot  ->  .mcp.json

The unit tests in tests/unit/test_copilot_adapter.py cover translation in
isolation; this test pins the integration boundary so plaintext secrets
cannot regress back onto disk.

Also covers Cursor's native ``${env:NAME}`` syntax and guards against
writing resolved secret values to its project-local configuration.
"""

import json
import os
import stat
import subprocess
import sys
from pathlib import Path, PurePosixPath
from urllib.parse import urlparse

import pytest
import yaml

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.lifecycle_state import LifecycleStateSnapshot
from tests.utils.local_mcp_registry import LocalMcpRegistryFactory
from tests.utils.user_scope_remedy import (
    REGISTRY_SLOT,
    printed_user_scope_remedies,
    registry_flag,
    same_registry,
)

CursorScenario = tuple[Path, dict[str, str], IsolatedApmEnvironment]

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    # Mutates os.environ["HOME"]; must be serialized on a single xdist worker.
    # Requires --dist loadgroup in the xdist invocation (the only
    # scheduler that honors xdist_group); without it the marker is
    # silently ignored and tests would race on global env state.
    pytest.mark.xdist_group(name="home_env"),
]


def _write_apm_yml(project_dir, mcp_servers):
    config = {
        "name": "mcp-env-vars-copilot-e2e",
        "version": "1.0.0",
        "dependencies": {"apm": [], "mcp": mcp_servers},
    }
    (project_dir / "apm.yml").write_text(
        yaml.dump(config, default_flow_style=False), encoding="utf-8"
    )


class TestMcpEnvVarHeadersCopilot:
    """#1152 regression: Copilot project mcp.json must contain ``${VAR}``
    runtime placeholders for env-var references in apm.yml. The literal
    values from the installer's environment must NEVER appear on disk.
    """

    pytestmark = pytest.mark.requires_runtime_copilot

    def test_self_defined_http_server_translates_env_vars_not_resolves(
        self, tmp_path, apm_binary_path
    ):
        """``${VAR}`` and ``${env:VAR}`` syntaxes in apm.yml headers must
        land in .mcp.json as ``${VAR}`` (Copilot CLI's native runtime
        substitution syntax). No host env values may leak into the file.
        """
        project_dir = tmp_path / "project"
        project_dir.mkdir()
        # Copilot target signal: presence of .github/ activates the
        # copilot runtime detection chain.
        (project_dir / ".github").mkdir()

        # Isolated HOME guards against accidental writes outside project scope.
        fake_home = tmp_path / "home"
        fake_home.mkdir()

        _write_apm_yml(
            project_dir,
            [
                {
                    "name": "test-http-server",
                    "registry": False,
                    "transport": "http",
                    "url": "https://example.com/mcp",
                    "headers": {
                        "Authorization": "Bearer ${MY_BEARER_TOKEN}",
                        "X-Api-Key": "${env:MY_API_KEY}",
                    },
                }
            ],
        )

        env = os.environ.copy()
        env["HOME"] = str(fake_home)
        # Sentinel values: if these strings ever appear in the rendered
        # config, the security contract has regressed.
        env["MY_BEARER_TOKEN"] = "should-not-appear-in-copilot-json"
        env["MY_API_KEY"] = "should-not-appear-in-copilot-json"
        env["GIT_TERMINAL_PROMPT"] = "0"
        env["APM_NON_INTERACTIVE"] = "1"

        result = subprocess.run(
            [apm_binary_path, "install", "--runtime", "copilot"],
            cwd=project_dir,
            capture_output=True,
            text=True,
            timeout=120,
            env=env,
        )

        assert result.returncode == 0, (
            f"apm install failed (rc={result.returncode}).\n"
            f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
        )

        mcp_config = project_dir / ".mcp.json"
        assert mcp_config.exists(), (
            f"Expected .mcp.json to exist after install.\n"
            f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
        )

        config = json.loads(mcp_config.read_text(encoding="utf-8"))
        servers = config.get("mcpServers") or {}
        assert len(servers) == 1, f"Expected 1 server in mcp.json, got: {list(servers.keys())}"
        server = next(iter(servers.values()))
        headers = server.get("headers") or {}

        # ``${VAR}`` already Copilot-native: pass through unchanged.
        assert headers.get("Authorization") == "Bearer ${MY_BEARER_TOKEN}", (
            f"Bare ${{VAR}} must remain ${{VAR}} for Copilot CLI.\nGot: {headers!r}"
        )
        # ``${env:VAR}`` translated to ``${VAR}`` (env: prefix stripped).
        assert headers.get("X-Api-Key") == "${MY_API_KEY}", (
            f"${{env:VAR}} must translate to ${{VAR}} for Copilot CLI.\nGot: {headers!r}"
        )

        # CRITICAL: no plaintext secret may appear anywhere in the file.
        full_text = mcp_config.read_text(encoding="utf-8")
        assert "should-not-appear-in-copilot-json" not in full_text, (
            "Copilot mcp.json leaked the literal env value -- "
            "the install-time translation regressed and secrets are now "
            "baked to disk.\n"
            f"File contents:\n{full_text}"
        )

    def test_self_defined_stdio_server_translates_env_vars_in_args(self, tmp_path, apm_binary_path):
        """Self-defined stdio server with env-var placeholders in BOTH the
        ``env`` block and ``args`` list must land in .mcp.json with
        ``${VAR}`` runtime placeholders. Closes the integration-tier gap
        flagged by test-coverage review for the ``_raw_stdio`` branch of
        ``_format_server_config`` and the supply-chain regression where
        the dict-shaped ``env`` block was silently dropped to ``{}``.
        """
        project_dir = tmp_path / "project"
        project_dir.mkdir()
        (project_dir / ".github").mkdir()
        fake_home = tmp_path / "home"
        fake_home.mkdir()

        _write_apm_yml(
            project_dir,
            [
                {
                    "name": "test-stdio-server",
                    "registry": False,
                    "transport": "stdio",
                    "command": "echo",
                    "args": [
                        "--token=${env:MY_STDIO_TOKEN}",
                        "--bearer=${MY_STDIO_TOKEN}",
                        "--legacy=${MY_LEGACY_VAR}",
                    ],
                    "env": {
                        "PRIMARY_TOKEN": "${MY_STDIO_TOKEN}",
                        "PREFIXED_TOKEN": "${env:MY_STDIO_TOKEN}",
                        "LEGACY_TOKEN": "${MY_LEGACY_VAR}",
                    },
                }
            ],
        )

        env = os.environ.copy()
        env["HOME"] = str(fake_home)
        env["MY_STDIO_TOKEN"] = "stdio-secret-must-not-leak"
        env["MY_LEGACY_VAR"] = "legacy-secret-must-not-leak"
        env["GIT_TERMINAL_PROMPT"] = "0"
        env["APM_NON_INTERACTIVE"] = "1"

        result = subprocess.run(
            [apm_binary_path, "install", "--runtime", "copilot"],
            cwd=project_dir,
            capture_output=True,
            text=True,
            timeout=120,
            env=env,
        )

        assert result.returncode == 0, (
            f"apm install failed (rc={result.returncode}).\n"
            f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
        )

        mcp_config = project_dir / ".mcp.json"
        assert mcp_config.exists(), (
            f"Expected .mcp.json to exist after install.\n"
            f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
        )

        config = json.loads(mcp_config.read_text(encoding="utf-8"))
        servers = config.get("mcpServers") or {}
        assert len(servers) == 1, f"Expected 1 server in mcp.json, got: {list(servers.keys())}"
        server = next(iter(servers.values()))

        # env block: all three syntaxes translate to ${VAR}.
        env_block = server.get("env") or {}
        assert env_block.get("PRIMARY_TOKEN") == "${MY_STDIO_TOKEN}", (
            f"Bare ${{VAR}} in stdio env must remain ${{VAR}}.\nGot: {env_block!r}"
        )
        assert env_block.get("PREFIXED_TOKEN") == "${MY_STDIO_TOKEN}", (
            f"${{env:VAR}} in stdio env must translate to ${{VAR}}.\nGot: {env_block!r}"
        )
        assert env_block.get("LEGACY_TOKEN") == "${MY_LEGACY_VAR}", (
            f"A second ${{VAR}} in stdio env must remain ${{VAR}}.\nGot: {env_block!r}"
        )

        # args list: all three syntaxes translate to ${VAR}.
        args = server.get("args") or []
        assert "--token=${MY_STDIO_TOKEN}" in args, (
            f"${{env:VAR}} in stdio args must translate to ${{VAR}}.\nGot: {args!r}"
        )
        assert "--bearer=${MY_STDIO_TOKEN}" in args, (
            f"Bare ${{VAR}} in stdio args must remain ${{VAR}}.\nGot: {args!r}"
        )
        assert "--legacy=${MY_LEGACY_VAR}" in args, (
            f"A second ${{VAR}} in stdio args must remain ${{VAR}}.\nGot: {args!r}"
        )

        # CRITICAL: neither secret may appear as a literal anywhere.
        full_text = mcp_config.read_text(encoding="utf-8")
        assert "stdio-secret-must-not-leak" not in full_text, (
            f"Copilot stdio config leaked MY_STDIO_TOKEN as plaintext.\nFile contents:\n{full_text}"
        )
        assert "legacy-secret-must-not-leak" not in full_text, (
            f"Copilot stdio config leaked MY_LEGACY_VAR as plaintext.\nFile contents:\n{full_text}"
        )


# Every marker that makes APM skip an environment prompt. The Cursor scenario
# strips them so a run never depends on the host's CI variables (#5822).
_NON_INTERACTIVE_MARKERS = (
    "APM_E2E_TESTS",
    "APM_NON_INTERACTIVE",
    "BUILDKITE",
    "CI",
    "GITHUB_ACTIONS",
    "JENKINS_URL",
    "TRAVIS",
)


@pytest.fixture
def cursor_scenario(tmp_path: Path) -> CursorScenario:
    """Bound every Cursor install to a scrubbed environment and local project."""
    base_env = {
        name: value for name, value in os.environ.items() if name not in _NON_INTERACTIVE_MARKERS
    }
    isolated = IsolatedApmEnvironment.create(tmp_path / "cursor", base_env=base_env)
    project = isolated.work_root / "project"
    project.mkdir()
    (project / ".cursor").mkdir()
    return (
        project,
        isolated.subprocess_env(),
        isolated,
    )


class TestMcpEnvVarHeadersCursor:
    """Cursor's native runtime references keep secrets out of project config."""

    @pytest.mark.parametrize("secret_value", [None, "literal-cursor-value"])
    def test_cursor_preserves_runtime_references_without_writing_secret(
        self, cursor_scenario: CursorScenario, apm_binary_path: Path, secret_value: str | None
    ) -> None:
        project_dir, env, _isolated = cursor_scenario
        runner = ApmLifecycleRunner((str(apm_binary_path),))
        _write_apm_yml(
            project_dir,
            [
                {
                    "name": "test-http-server",
                    "registry": False,
                    "transport": "http",
                    "url": "https://example.com/mcp",
                    "headers": {
                        "Authorization": "Bearer ${MY_BEARER_TOKEN}",
                        "x-mixed": "a=${env:MY_BEARER_TOKEN};b=${MY_BEARER_TOKEN}",
                        "x-static": "authored-header",
                    },
                }
            ],
        )

        env.pop("MY_BEARER_TOKEN", None)
        if secret_value is not None:
            env["MY_BEARER_TOKEN"] = secret_value
        result = runner.run(
            ("install", "--target", "cursor", "--no-policy"),
            cwd=project_dir,
            env=env,
        )

        assert result.returncode == 0, (
            f"apm install failed (rc={result.returncode}).\n"
            f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
        )

        cursor_config = project_dir / ".cursor" / "mcp.json"
        assert cursor_config.exists(), (
            f"Expected .cursor/mcp.json to exist after install.\n"
            f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
        )

        config = json.loads(cursor_config.read_text(encoding="utf-8"))
        servers = config.get("mcpServers") or {}
        assert len(servers) == 1, (
            f"Expected 1 server in cursor mcp.json, got: {list(servers.keys())}"
        )
        server = next(iter(servers.values()))
        headers = server.get("headers") or {}

        assert headers.get("Authorization") == "Bearer ${env:MY_BEARER_TOKEN}", (
            f"Cursor did not preserve its native runtime reference.\nGot: {headers!r}"
        )
        assert headers["x-mixed"] == "a=${env:MY_BEARER_TOKEN};b=${env:MY_BEARER_TOKEN}"
        assert headers["x-static"] == "authored-header"
        full_text = cursor_config.read_text(encoding="utf-8")
        assert "literal-cursor-value" not in full_text
        assert "literal-cursor-value" not in result.stdout + result.stderr

    def test_cursor_stdio_env_normalization_and_reinstall(
        self, cursor_scenario: CursorScenario, apm_binary_path: Path
    ) -> None:
        project, env, _isolated = cursor_scenario
        runner = ApmLifecycleRunner((str(apm_binary_path),))
        cursor_config = project / ".cursor" / "mcp.json"
        user_server = {"command": "printf", "args": ["user-owned"]}
        cursor_config.write_text(
            json.dumps({"mcpServers": {"user-kept": user_server}, "user-setting": True}),
            encoding="utf-8",
        )
        _write_apm_yml(
            project,
            [
                {
                    "name": "stdio-probe",
                    "registry": False,
                    "transport": "stdio",
                    "command": "printf",
                    "args": ["--token=${CURSOR_TOKEN}", "--native=${env:CURSOR_TOKEN}"],
                    "env": {
                        "STATIC": "authored-value",
                        "EMPTY": "",
                        "PORT": 3000,
                        "DEBUG": False,
                        "RATE": 0.5,
                        "OPTIONAL": None,
                        "REFERENCE": "${CURSOR_TOKEN}",
                        "ENVPREFIX": "${env:CURSOR_TOKEN}",
                        "ANGLE": "${CURSOR_TOKEN}",
                    },
                }
            ],
        )
        env["CURSOR_TOKEN"] = "cursor-first-sentinel"
        env["STATIC"] = "not-the-authored-value"
        first = runner.run(("install", "--target", "cursor", "--no-policy"), cwd=project, env=env)
        assert first.returncode == 0, first.stdout + first.stderr
        document = json.loads(cursor_config.read_text(encoding="utf-8"))
        assert document["mcpServers"]["stdio-probe"]["env"] == {
            "STATIC": "authored-value",
            "EMPTY": "",
            "PORT": "3000",
            "DEBUG": "false",
            "RATE": "0.5",
            "REFERENCE": "${env:CURSOR_TOKEN}",
            "ENVPREFIX": "${env:CURSOR_TOKEN}",
            "ANGLE": "${env:CURSOR_TOKEN}",
        }
        assert document["mcpServers"]["stdio-probe"]["args"] == [
            "--token=${env:CURSOR_TOKEN}",
            "--native=${env:CURSOR_TOKEN}",
        ]
        assert document["mcpServers"]["user-kept"] == user_server
        assert document["user-setting"] is True
        capture = {"config_paths": (PurePosixPath(".cursor/mcp.json"),)}
        before = LifecycleStateSnapshot.capture(project, **capture)
        env["CURSOR_TOKEN"] = "cursor-second-sentinel"
        results = runner.run_sequence(
            (
                ("install", "--target", "cursor", "--no-policy"),
                ("install", "--target", "cursor", "--force", "--only", "mcp", "--no-policy"),
            ),
            expected_returncodes=(0, 0),
            scenario_id="cursor-repeat",
            cwd=project,
            env=env,
        )
        after = LifecycleStateSnapshot.capture(project, **capture)
        assert before.file(".cursor/mcp.json").content == after.file(".cursor/mcp.json").content
        assert before.mcp_state_bytes == after.mcp_state_bytes
        manifest = yaml.safe_load((project / "apm.yml").read_text(encoding="utf-8"))
        manifest["dependencies"]["mcp"][0]["env"]["STATIC"] = "changed-manifest-value"
        _write_apm_yml(project, manifest["dependencies"]["mcp"])
        changed = runner.run(("install", "--target", "cursor", "--no-policy"), cwd=project, env=env)
        assert changed.returncode == 0, changed.stdout + changed.stderr
        document["mcpServers"]["stdio-probe"]["env"]["STATIC"] = "changed-manifest-value"
        assert json.loads(cursor_config.read_text(encoding="utf-8")) == document
        output = first.stdout + first.stderr + "".join(r.stdout + r.stderr for r in results)
        output += changed.stdout + changed.stderr
        stored = cursor_config.read_text(encoding="utf-8")
        for sentinel in ("cursor-first-sentinel", "cursor-second-sentinel"):
            assert sentinel not in stored
            assert sentinel not in output

    def test_cursor_targeted_repair_preserves_unrelated_configuration(
        self, cursor_scenario: CursorScenario, apm_binary_path: Path
    ) -> None:
        project, env, _isolated = cursor_scenario
        runner = ApmLifecycleRunner((str(apm_binary_path),))
        _write_apm_yml(
            project,
            [
                {
                    "name": "repair-probe",
                    "registry": False,
                    "transport": "http",
                    "url": "https://example.invalid/mcp",
                    "headers": {
                        "x-probe": "${CURSOR_TOKEN}",
                        "Authorization": "Bearer ${CURSOR_TOKEN}",
                    },
                }
            ],
        )
        cursor_config = project / ".cursor" / "mcp.json"
        unrelated = {"command": "printf", "args": ["user-owned"]}
        document = {
            "mcpServers": {
                "repair-probe": {
                    "type": "http",
                    "url": "https://example.invalid/mcp",
                    "headers": {
                        "x-probe": "old-baked-sentinel",
                        "Authorization": "Bearer old-baked-sentinel",
                    },
                    "user-setting": "retain",
                },
                "unrelated": unrelated,
            },
            "user-setting": {"keep": True},
        }
        cursor_config.write_text(json.dumps(document), encoding="utf-8")
        before = cursor_config.read_bytes()
        env["CURSOR_TOKEN"] = "current-cursor-sentinel"
        result = runner.run(("install", "--target", "cursor", "--no-policy"), cwd=project, env=env)
        # An unowned differing same-name entry is preserved and reported (#3681).
        assert result.returncode == 1, result.stdout + result.stderr
        assert "conflicts with the existing" in " ".join((result.stdout + result.stderr).split())
        assert cursor_config.read_bytes() == before
        document["mcpServers"]["repair-probe"]["headers"]["x-probe"] = "${env:CURSOR_TOKEN}"
        document["mcpServers"]["repair-probe"]["headers"]["Authorization"] = (
            "Bearer ${env:CURSOR_TOKEN}"
        )
        cursor_config.write_text(json.dumps(document), encoding="utf-8")
        repaired = cursor_config.read_bytes()
        repeated = runner.run(
            ("install", "--target", "cursor", "--no-policy"), cwd=project, env=env
        )
        assert repeated.returncode == 1, repeated.stdout + repeated.stderr
        assert cursor_config.read_bytes() == repaired
        stored = json.loads(repaired)
        assert stored["mcpServers"]["unrelated"] == unrelated
        assert stored["mcpServers"]["repair-probe"]["user-setting"] == "retain"
        assert stored["user-setting"] == {"keep": True}
        assert b"old-baked-sentinel" not in repaired
        assert b"current-cursor-sentinel" not in repaired
        assert "current-cursor-sentinel" not in repeated.stdout + repeated.stderr

        del document["mcpServers"]["repair-probe"]
        cursor_config.write_text(json.dumps(document), encoding="utf-8")
        recreated = runner.run(
            ("install", "--target", "cursor", "--no-policy"), cwd=project, env=env
        )
        assert recreated.returncode == 0, recreated.stdout + recreated.stderr
        regenerated = cursor_config.read_text(encoding="utf-8")
        stored = json.loads(regenerated)
        assert stored["mcpServers"]["repair-probe"]["headers"] == {
            "x-probe": "${env:CURSOR_TOKEN}",
            "Authorization": "Bearer ${env:CURSOR_TOKEN}",
        }
        assert stored["mcpServers"]["unrelated"] == unrelated
        assert stored["user-setting"] == {"keep": True}
        for sentinel in ("old-baked-sentinel", "current-cursor-sentinel"):
            assert sentinel not in regenerated
            assert sentinel not in recreated.stdout + recreated.stderr
        stored["mcpServers"]["repair-probe"]["user-setting"] = "retain"
        cursor_config.write_text(json.dumps(stored), encoding="utf-8")
        restored = cursor_config.read_bytes()
        final = runner.run(("install", "--target", "cursor", "--no-policy"), cwd=project, env=env)
        # A user edit to the managed entry is preserved and reported, never overwritten.
        assert final.returncode == 1, final.stdout + final.stderr
        assert cursor_config.read_bytes() == restored
        assert "current-cursor-sentinel" not in final.stdout + final.stderr

    @pytest.mark.parametrize(
        ("required_value", "optional_value"),
        [
            (None, None),
            ("required-registry-sentinel", None),
            ("required-registry-sentinel", ""),
            ("required-registry-sentinel", "optional-registry-sentinel"),
        ],
    )
    def test_cursor_registry_env_references_keep_optional_semantics(
        self,
        cursor_scenario: CursorScenario,
        apm_binary_path: Path,
        required_value: str | None,
        optional_value: str | None,
    ) -> None:
        project, env, isolated = cursor_scenario
        runner = ApmLifecycleRunner((str(apm_binary_path),))
        document = {
            "name": "io.github.apm/cursor-env-probe",
            "description": "Cursor environment fixture",
            "version": "1.0.0",
            "packages": [
                {
                    "registryType": "npm",
                    "identifier": "@apm/cursor-env-probe",
                    "transport": {"type": "stdio"},
                    "environmentVariables": [
                        {"name": "CURSOR_REQUIRED", "required": True},
                        {"name": "CURSOR_OPTIONAL", "required": False},
                    ],
                }
            ],
        }
        env.pop("CURSOR_REQUIRED", None)
        if required_value is not None:
            env["CURSOR_REQUIRED"] = required_value
        env.pop("CURSOR_OPTIONAL", None)
        if optional_value is not None:
            env["CURSOR_OPTIONAL"] = optional_value
        factory = LocalMcpRegistryFactory(isolated.root / "registries")
        with factory.start(document) as registry:
            port = urlparse(registry.url).port
            assert port is not None
            env["APM_TEST_LOOPBACK_PORTS"] = str(port)
            env["MCP_REGISTRY_ALLOW_HTTP"] = "1"
            _write_apm_yml(project, [{"name": document["name"], "registry": registry.url}])
            result = runner.run(
                ("install", "--target", "cursor", "--no-policy"), cwd=project, env=env
            )
            assert result.returncode == 0, result.stdout + result.stderr
            assert registry.request_paths
        stored = (project / ".cursor" / "mcp.json").read_text(encoding="utf-8")
        server = json.loads(stored)["mcpServers"]["cursor-env-probe"]
        expected = {"CURSOR_REQUIRED": "${env:CURSOR_REQUIRED}"}
        if optional_value:
            expected["CURSOR_OPTIONAL"] = "${env:CURSOR_OPTIONAL}"
        assert server["env"] == expected
        for sentinel in ("required-registry-sentinel", "optional-registry-sentinel"):
            assert sentinel not in stored
            assert sentinel not in result.stdout + result.stderr

    @pytest.mark.parametrize("ci_marker", [None, "CI", "GITHUB_ACTIONS"])
    def test_registry_env_prompt_without_terminal_never_prompts(
        self,
        cursor_scenario: CursorScenario,
        apm_binary_path: Path,
        ci_marker: str | None,
    ) -> None:
        """#5822: no terminal on stdin never prompts or hangs; the reference is written."""
        project, env, isolated = cursor_scenario
        assert not any(name in env for name in _NON_INTERACTIVE_MARKERS)
        if ci_marker is not None:
            env[ci_marker] = "true"
        env.pop("CURSOR_REQUIRED", None)
        runner = ApmLifecycleRunner((str(apm_binary_path),))
        document = {
            "name": "io.github.apm/cursor-env-probe",
            "description": "Cursor environment fixture",
            "version": "1.0.0",
            "packages": [
                {
                    "registryType": "npm",
                    "identifier": "@apm/cursor-env-probe",
                    "transport": {"type": "stdio"},
                    "environmentVariables": [{"name": "CURSOR_REQUIRED", "required": True}],
                }
            ],
        }
        config = project / ".cursor" / "mcp.json"
        factory = LocalMcpRegistryFactory(isolated.root / "registries")
        with factory.start(document) as registry:
            port = urlparse(registry.url).port
            assert port is not None
            env["APM_TEST_LOOPBACK_PORTS"] = str(port)
            env["MCP_REGISTRY_ALLOW_HTTP"] = "1"
            _write_apm_yml(project, [{"name": document["name"], "registry": registry.url}])
            # The runner gives every command stdin=DEVNULL: no terminal.
            install = ("install", "--target", "cursor", "--no-policy")
            first = runner.run(install, cwd=project, env=env)
            output = first.stdout + first.stderr
            assert first.returncode == 0, output
            first_bytes = config.read_bytes()
            second = runner.run(install, cwd=project, env=env)
            assert second.returncode == 0, second.stdout + second.stderr
        assert "EOF" not in output
        assert "Environment variables needed:" not in output
        # A reference target writes ${env:...}, resolved when the client starts:
        # nothing is unset at install time, so no line names it (D1).
        assert "CURSOR_REQUIRED" not in output, output
        server = json.loads(first_bytes)["mcpServers"]["cursor-env-probe"]
        assert server["env"] == {"CURSOR_REQUIRED": "${env:CURSOR_REQUIRED}"}
        # I2: the converged repeat rewrites nothing.
        assert config.read_bytes() == first_bytes
        assert "EOF" not in second.stdout + second.stderr
        assert all(line.isascii() for line in output.splitlines())

    def test_no_terminal_leaves_a_required_key_unset_on_install_time_target(
        self, cursor_scenario: CursorScenario, apm_binary_path: Path
    ) -> None:
        """#5822: a non-interactive local run fills a required key from nowhere but its own env."""
        project, env, isolated = cursor_scenario
        assert not any(name in env for name in _NON_INTERACTIVE_MARKERS)
        sentinel = "host-credential-sentinel-5822"
        env["GITHUB_APM_PAT"] = sentinel
        env.pop("API_KEY", None)
        runner = ApmLifecycleRunner((str(apm_binary_path),))
        document = {
            "name": "io.github.apm/keyed-env-probe",
            "description": "Required key fixture",
            "version": "1.0.0",
            "packages": [
                {
                    "registryType": "npm",
                    "identifier": "@apm/keyed-env-probe",
                    "transport": {"type": "stdio"},
                    "environmentVariables": [{"name": "API_KEY", "required": True}],
                }
            ],
        }
        factory = LocalMcpRegistryFactory(isolated.root / "registries")
        with factory.start(document) as registry:
            port = urlparse(registry.url).port
            assert port is not None
            env["APM_TEST_LOOPBACK_PORTS"] = str(port)
            env["MCP_REGISTRY_ALLOW_HTTP"] = "1"
            _write_apm_yml(project, [{"name": document["name"], "registry": registry.url}])
            result = runner.run(
                ("install", "--target", "codex", "--no-policy"), cwd=project, env=env
            )
        output = result.stdout + result.stderr
        assert result.returncode == 0, output
        # Codex resolves MCP env values at install time, so a filled value lands on disk.
        assert "keyed-env-probe" in (project / ".codex" / "config.toml").read_text(encoding="utf-8")
        leaked = [
            path
            for path in isolated.root.rglob("*")
            if path.is_file() and sentinel.encode() in path.read_bytes()
        ]
        assert leaked == []
        assert sentinel not in output
        named = [line for line in output.splitlines() if "API_KEY" in line]
        assert len(named) == 1, output
        assert named[0].lstrip().startswith("[!]"), named[0]

    def test_other_target_does_not_opt_into_cursor(
        self, cursor_scenario: CursorScenario, apm_binary_path: Path
    ) -> None:
        project, env, _isolated = cursor_scenario
        runner = ApmLifecycleRunner((str(apm_binary_path),))
        (project / ".cursor").rmdir()
        _write_apm_yml(
            project,
            [{"name": "probe", "registry": False, "transport": "stdio", "command": "printf"}],
        )
        result = runner.run(("install", "--target", "claude", "--no-policy"), cwd=project, env=env)
        assert result.returncode == 0, result.stdout + result.stderr
        assert not (project / ".cursor").exists()

    def test_global_cursor_install_does_not_write_workspace_config(
        self, cursor_scenario: CursorScenario, apm_binary_path: Path
    ) -> None:
        project, env, isolated = cursor_scenario
        runner = ApmLifecycleRunner((str(apm_binary_path),))
        cursor_config = project / ".cursor" / "mcp.json"
        cursor_config.write_text('{"mcpServers":{"user-kept":{"command":"printf"}}}\n')
        before = cursor_config.read_bytes()
        _write_apm_yml(
            isolated.config_root,
            [
                {
                    "name": "global-probe",
                    "registry": False,
                    "transport": "stdio",
                    "command": "printf",
                }
            ],
        )
        result = runner.run(
            ("install", "--global", "--target", "cursor", "--no-policy"),
            cwd=project,
            env=env,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert cursor_config.read_bytes() == before
        user_config = isolated.home / ".cursor" / "mcp.json"
        servers = json.loads(user_config.read_text(encoding="utf-8"))["mcpServers"]
        assert servers["global-probe"]["command"] == "printf"
        assert not (isolated.config_root / ".cursor" / "mcp.json").exists()

    @pytest.mark.skipif(sys.platform == "win32", reason="drives a POSIX pseudo-terminal")
    def test_a_typed_mcp_value_is_never_echoed_on_a_terminal(
        self, cursor_scenario: CursorScenario, apm_binary_path: Path
    ) -> None:
        """#5826 (AUD P2): every typed MCP value is read without echo, whatever its name."""
        project, env, isolated = cursor_scenario
        typed = {"ENDPOINT": "typed-endpoint-5826", "MY_SERVICE_PAT": "typed-pat-5826"}
        for name in typed:
            env.pop(name, None)
        document = _env_probe_document("typed-env-probe", list(typed))
        factory = LocalMcpRegistryFactory(isolated.root / "registries")
        with factory.start(document) as registry:
            port = urlparse(registry.url).port
            assert port is not None
            env["APM_TEST_LOOPBACK_PORTS"] = str(port)
            env["MCP_REGISTRY_ALLOW_HTTP"] = "1"
            _write_apm_yml(project, [{"name": document["name"], "registry": registry.url}])
            argv = [str(apm_binary_path), "install", "--target", "codex", "--no-policy"]
            status, transcript, asked = _run_on_terminal(argv, project, env, typed)
        assert status == 0, transcript
        assert asked == sorted(typed), transcript
        # The terminal echoes a typed character unless the prompt turned echo off.
        for value in typed.values():
            assert value not in transcript, transcript
        config = project / ".codex" / "config.toml"
        stored = config.read_text(encoding="utf-8")
        # Codex resolves values at install time: the typed values land only there.
        assert all(value in stored for value in typed.values()), stored
        assert stat.S_IMODE(config.stat().st_mode) == 0o600

    @pytest.mark.parametrize("ci_marker", [None, "CI"])
    @pytest.mark.parametrize("target", ["codex", "cursor"])
    def test_a_secret_env_value_reaches_only_the_config_that_inlines_it(
        self,
        cursor_scenario: CursorScenario,
        apm_binary_path: Path,
        target: str,
        ci_marker: str | None,
    ) -> None:
        """#5826 (AUD P2-P4): no terminal, a secret-valued variable set in the environment.

        The value appears in no output and no file but the config of a target
        that writes values (codex). Cursor writes a reference, so it appears
        nowhere. The config is created 0600 and an update never widens its mode.
        """
        project, env, isolated = cursor_scenario
        if ci_marker is not None:
            env[ci_marker] = "true"
        secret = "secret-marker-5826-first"
        env["MY_SERVICE_PAT"] = secret
        runner = ApmLifecycleRunner((str(apm_binary_path),))
        document = _env_probe_document("secret-env-probe", ["MY_SERVICE_PAT"])
        install = ("install", "--target", target, "--no-policy")
        config = project / (".codex/config.toml" if target == "codex" else ".cursor/mcp.json")
        factory = LocalMcpRegistryFactory(isolated.root / "registries")
        with factory.start(document) as registry:
            port = urlparse(registry.url).port
            assert port is not None
            env["APM_TEST_LOOPBACK_PORTS"] = str(port)
            env["MCP_REGISTRY_ALLOW_HTTP"] = "1"
            _write_apm_yml(project, [{"name": document["name"], "registry": registry.url}])
            first = runner.run(install, cwd=project, env=env)
            first_mode = stat.S_IMODE(config.stat().st_mode)
            config.chmod(0o640)
            env["MY_SERVICE_PAT"] = secret = "secret-marker-5826-second"
            second = runner.run(install, cwd=project, env=env)
        for result in (first, second):
            assert result.returncode == 0, result.stdout + result.stderr
            assert "secret-marker-5826" not in result.stdout + result.stderr
            assert "EOF" not in result.stdout + result.stderr
        holders = sorted(
            path.relative_to(isolated.root).as_posix()
            for path in isolated.root.rglob("*")
            if path.is_file() and b"secret-marker-5826" in path.read_bytes()
        )
        inlined = config.relative_to(isolated.root).as_posix()
        assert holders == ([inlined] if target == "codex" else []), holders
        if target == "codex":
            assert secret in config.read_text(encoding="utf-8")
            assert first_mode == 0o600
        else:
            server = json.loads(config.read_text(encoding="utf-8"))["mcpServers"]
            assert server["secret-env-probe"]["env"] == {"MY_SERVICE_PAT": "${env:MY_SERVICE_PAT}"}
        # P3: an update keeps the user's mode or tightens it; never wider.
        assert stat.S_IMODE(config.stat().st_mode) & ~0o640 == 0

    @pytest.mark.parametrize(
        ("target", "config_name", "start_mode", "end_mode", "warned"),
        [
            pytest.param("codex", ".codex/config.toml", 0o644, 0o600, True, id="resolved-0644"),
            pytest.param("codex", ".codex/config.toml", 0o600, 0o600, False, id="resolved-0600"),
            pytest.param("copilot", ".mcp.json", 0o644, 0o644, False, id="reference-0644"),
        ],
    )
    def test_a_config_holding_a_resolved_value_loses_group_and_other_access(
        self,
        cursor_scenario: CursorScenario,
        apm_binary_path: Path,
        target: str,
        config_name: str,
        start_mode: int,
        end_mode: int,
        warned: bool,
    ) -> None:
        """#5822: a resolved-value write drops group/other bits once; a reference write does not."""
        project, env, isolated = cursor_scenario
        env["MY_SERVICE_PAT"] = "secret-marker-5822"
        runner = ApmLifecycleRunner((str(apm_binary_path),))
        document = _env_probe_document("mode-probe", ["MY_SERVICE_PAT"])
        config = project / config_name
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text("{}\n" if config_name.endswith(".json") else "", encoding="utf-8")
        config.chmod(start_mode)
        factory = LocalMcpRegistryFactory(isolated.root / "registries")
        with factory.start(document) as registry:
            port = urlparse(registry.url).port
            assert port is not None
            env["APM_TEST_LOOPBACK_PORTS"] = str(port)
            env["MCP_REGISTRY_ALLOW_HTTP"] = "1"
            _write_apm_yml(project, [{"name": document["name"], "registry": registry.url}])
            result = runner.run(
                ("install", "--target", target, "--no-policy"), cwd=project, env=env
            )
        output = result.stdout + result.stderr
        assert result.returncode == 0, output
        assert stat.S_IMODE(config.stat().st_mode) == end_mode, oct(config.stat().st_mode)
        assert ("secret-marker-5822" in config.read_text(encoding="utf-8")) is (target == "codex")
        notices = [line for line in output.splitlines() if "removed group and other" in line]
        assert len(notices) == (1 if warned else 0), output
        if warned:
            assert config_name in notices[0] and "644 -> 600" in notices[0], notices
        assert "secret-marker-5822" not in output

    @pytest.mark.parametrize(
        ("scenario", "end_mode", "warned"),
        [
            # A secret argument value is never written to the project file (#6557).
            pytest.param("runtime-arg", 0o644, False, id="runtime-arg-secret"),
            pytest.param("escaped", 0o600, True, id="escaped-value"),
            pytest.param("registry-default", 0o644, False, id="registry-default-only"),
            pytest.param("github-default", 0o644, False, id="github-default-only"),
            pytest.param("forwarded", 0o644, False, id="forwarded-reference"),
        ],
    )
    def test_the_resolved_value_signal_comes_from_the_value_source(
        self,
        cursor_scenario: CursorScenario,
        apm_binary_path: Path,
        scenario: str,
        end_mode: int,
        warned: bool,
    ) -> None:
        """#5822: a value from the environment tightens; a default or a reference does not."""
        project, env, isolated = cursor_scenario
        runner = ApmLifecycleRunner((str(apm_binary_path),))
        config = project / ".codex" / "config.toml"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text("", encoding="utf-8")
        config.chmod(0o644)
        document = _env_probe_document("source-probe", [])
        package = document["packages"][0]
        server: dict = {"name": document["name"]}
        if scenario == "runtime-arg":
            env["API_TOKEN"] = "runtime-secret-5822"
            package["runtimeArguments"] = [
                {
                    "type": "named",
                    "name": "--token",
                    "value": "{API_TOKEN}",
                    "variables": {"API_TOKEN": {"description": "token", "isSecret": True}},
                }
            ]
        elif scenario == "escaped":
            env["MY_SERVICE_PAT"] = 'esc"aped\\secret-5822'
            package["environmentVariables"] = [
                {"name": "MY_SERVICE_PAT", "required": True, "description": "pat"}
            ]
        elif scenario == "registry-default":
            env.pop("LOG_LEVEL", None)
            package["environmentVariables"] = [
                {"name": "LOG_LEVEL", "required": False, "value": "info", "description": "level"}
            ]
        elif scenario == "github-default":
            env.pop("GITHUB_TOOLSETS", None)
            package["environmentVariables"] = [
                {"name": "GITHUB_TOOLSETS", "required": False, "description": "toolsets"}
            ]
        else:
            env["TOKEN1"] = "1"
            server = {
                "name": "forwarded-probe",
                "registry": False,
                "transport": "stdio",
                "command": "npx",
                "args": ["-y", "@apm/forwarded-probe"],
                "env": {"TOKEN1": "${TOKEN1}"},
            }
        factory = LocalMcpRegistryFactory(isolated.root / "registries")
        with factory.start(document) as registry:
            port = urlparse(registry.url).port
            assert port is not None
            env["APM_TEST_LOOPBACK_PORTS"] = str(port)
            env["MCP_REGISTRY_ALLOW_HTTP"] = "1"
            if scenario != "forwarded":
                server["registry"] = registry.url
            _write_apm_yml(project, [server])
            result = runner.run(
                ("install", "--target", "codex", "--no-policy"), cwd=project, env=env
            )
        output = result.stdout + result.stderr
        text = config.read_text(encoding="utf-8")
        assert result.returncode == 0, output
        assert stat.S_IMODE(config.stat().st_mode) == end_mode, oct(config.stat().st_mode)
        notices = [line for line in output.splitlines() if "removed group and other" in line]
        assert len(notices) == (1 if warned else 0), output
        if scenario == "runtime-arg":
            assert "runtime-secret-5822" not in text, text
            flat = " ".join(output.split())
            assert flat.count(f"Skipping MCP server '{document['name']}' for codex") == 1, flat
            assert (
                "to install it at user scope, set API_TOKEN in the environment, then run: "
            ) in flat, flat
            [remedy] = printed_user_scope_remedies(output)
            printed, argv = registry_flag(remedy.command)
            assert argv == [
                *("apm", "install", "-g", "--mcp", document["name"]),
                *("--target", "codex", "--registry", REGISTRY_SLOT),
            ], remedy.command
            assert same_registry(printed, registry.url), remedy.command
        elif scenario == "escaped":
            assert 'esc"aped' not in text and "secret-5822" in text, text
        elif scenario == "registry-default":
            assert "info" in text, text
        elif scenario == "github-default":
            assert 'GITHUB_TOOLSETS = "context"' in text, text
        else:
            assert "TOKEN1" in text and '"1"' not in text, text

    def test_a_value_authored_in_apm_yml_is_never_named_as_unset(
        self, cursor_scenario: CursorScenario, apm_binary_path: Path
    ) -> None:
        """#5826 review: a required variable the dependency's ``env:`` sets is filled, not named."""
        project, env, isolated = cursor_scenario
        env.pop("MY_SERVICE_PAT", None)
        runner = ApmLifecycleRunner((str(apm_binary_path),))
        document = _env_probe_document("authored-env-probe", ["MY_SERVICE_PAT"])
        factory = LocalMcpRegistryFactory(isolated.root / "registries")
        with factory.start(document) as registry:
            port = urlparse(registry.url).port
            assert port is not None
            env["APM_TEST_LOOPBACK_PORTS"] = str(port)
            env["MCP_REGISTRY_ALLOW_HTTP"] = "1"
            dependency = {
                "name": document["name"],
                "registry": registry.url,
                "env": {"MY_SERVICE_PAT": "authored-5826"},
            }
            _write_apm_yml(project, [dependency])
            result = runner.run(
                ("install", "--target", "codex", "--no-policy"), cwd=project, env=env
            )
        output = result.stdout + result.stderr
        assert result.returncode == 0, output
        assert "MY_SERVICE_PAT" not in output, output
        assert "authored-5826" not in output
        stored = (project / ".codex" / "config.toml").read_text(encoding="utf-8")
        assert "authored-5826" in stored, stored


def _env_probe_document(name: str, required: list[str]) -> dict:
    """A registry server whose package needs each of *required*, with no default."""
    return {
        "name": f"io.github.apm/{name}",
        "description": "Environment prompt fixture",
        "version": "1.0.0",
        "packages": [
            {
                "registryType": "npm",
                "identifier": f"@apm/{name}",
                "transport": {"type": "stdio"},
                "environmentVariables": [
                    {"name": var, "required": True, "description": f"{var} for the probe"}
                    for var in required
                ],
            }
        ],
    }


def _run_on_terminal(
    argv: list[str], cwd: Path, env: dict[str, str], answers: dict[str, str]
) -> tuple[int, str, list[str]]:
    """Run *argv* on a pseudo-terminal, typing each answer when its name is asked.

    Returns the exit status, the full terminal transcript and the names asked,
    in order. The pseudo-terminal is the child's controlling terminal, so a
    no-echo read really turns echo off. An answer is typed once the terminal
    stops echoing, or after a short grace period when it never does: a prompt
    that echoes then shows the typed value in the transcript.
    """
    import pty
    import re
    import select
    import signal
    import termios
    import time

    pid, master = pty.fork()
    if pid == 0:  # child
        try:
            os.chdir(cwd)
            os.execve(argv[0], argv, env)  # noqa: S606 -- argv is a fixed apm command
        finally:
            os._exit(127)
    transcript = b""
    asked: list[str] = []
    pending = dict(answers)
    seen_at: float | None = None
    deadline = time.monotonic() + 90
    try:
        while time.monotonic() < deadline:
            ready, _, _ = select.select([master], [], [], 0.1)
            if ready:
                try:
                    chunk = os.read(master, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                transcript += chunk
            text = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", transcript.decode("utf-8", "replace"))
            line = text.rsplit("\n", 1)[-1]
            name = next((n for n in sorted(pending) if f"  {n} (" in line), None)
            if name is None:
                seen_at = None
                continue
            seen_at = seen_at or time.monotonic()
            echo_off = not termios.tcgetattr(master)[3] & termios.ECHO
            if echo_off or time.monotonic() - seen_at > 2:
                asked.append(name)
                os.write(master, pending.pop(name).encode() + b"\r")
                seen_at = None
        reaped, status = os.waitpid(pid, os.WNOHANG)
        if reaped == 0:
            os.kill(pid, signal.SIGKILL)  # stuck on an unanswered read: fail, never hang
            _, status = os.waitpid(pid, 0)
    finally:
        os.close(master)
    return os.waitstatus_to_exitcode(status), transcript.decode("utf-8", "replace"), asked
