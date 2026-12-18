"""Unit tests for full native Devin CLI and Devin Desktop target support."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

from apm_cli.core.target_catalog import (
    AUTO_DETECT_ORDER,
    GOVERNANCE_SCAN_ORDER,
    TARGET_CAPABILITIES,
)
from apm_cli.core.target_detection import (
    ALL_CANONICAL_TARGETS,
    detect_target,
    should_compile_agents_md,
)
from apm_cli.factory import ClientFactory
from apm_cli.integration.hook_integrator import HookIntegrator
from apm_cli.integration.instruction_integrator import InstructionIntegrator
from apm_cli.integration.targets import KNOWN_TARGETS, resolve_user_root
from apm_cli.lens.readers.records import READERS
from apm_cli.models.apm_package import APMPackage, PackageInfo

pytestmark = [pytest.mark.unit]


class TestDevinTargetCatalogAndProfile:
    """Devin is a first-class native target in catalog, detection, and profile."""

    def test_catalog_registration(self) -> None:
        cap = TARGET_CAPABILITIES["devin"]
        assert cap.in_all is True
        assert cap.primitive_profile == "devin"
        assert cap.compile_family == "agents"
        assert "devin" in ALL_CANONICAL_TARGETS
        assert "devin" in AUTO_DETECT_ORDER
        assert "devin" in GOVERNANCE_SCAN_ORDER
        assert should_compile_agents_md("devin") is True

    def test_auto_detects_dot_devin_folder(self, tmp_path: Path) -> None:
        (tmp_path / ".devin").mkdir()
        target, reason = detect_target(tmp_path)
        assert target == "devin"
        assert ".devin" in reason

    def test_project_and_user_scope_profile(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        profile = KNOWN_TARGETS["devin"]
        assert profile.root_dir == ".devin"
        assert profile.primitives["instructions"].subdir == "rules"
        assert profile.primitives["instructions"].format_id == "devin_rules"
        assert profile.primitives["agents"].subdir == "agents"
        assert profile.primitives["skills"].deploy_root == ".agents"
        assert profile.primitives["hooks"].format_id == "devin_hooks"
        assert profile.hooks_config_display == ".devin/config.json"

        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
        monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)

        user_profile = profile.for_scope(user_scope=True)
        assert user_profile.root_dir == ".config/devin"
        assert "instructions" not in user_profile.primitives
        assert user_profile.primitives["skills"].deploy_root is None
        assert "agents" in user_profile.primitives
        assert "hooks" in user_profile.primitives
        assert resolve_user_root("devin") == home / ".config" / "devin"

        custom_xdg = tmp_path / "xdg"
        monkeypatch.setenv("XDG_CONFIG_HOME", str(custom_xdg))
        assert resolve_user_root("devin") == custom_xdg / "devin"

    def test_lens_reader_record_registered(self) -> None:
        record = READERS["devin"]
        assert record.target == "devin"
        paths = {source.path_template for source in record.sources}
        assert ".devin/rules" in paths
        assert ".devin/agents" in paths
        assert ".devin/skills" in paths
        assert ".agents/skills" in paths
        assert ".devin/hooks.v1.json" in paths
        assert ".devin/config.json" in paths
        assert ".devin/mcp_config.json" in paths
        assert "AGENTS.md" in paths


class TestDevinRulesConversion:
    """APM instructions convert to Devin trigger/description/globs rule files."""

    def test_single_glob_and_description(self) -> None:
        src = '---\ndescription: "Python style guide"\napplyTo: "**/*.py"\n---\n\nUse type hints.\n'
        out = InstructionIntegrator._convert_to_devin_rules(src)
        assert 'description: "Python style guide"' in out
        assert "trigger: glob" in out
        assert 'globs: "**/*.py"' in out
        assert out.endswith("Use type hints.\n")

    def test_multiple_globs(self) -> None:
        src = '---\napplyTo: "**/*.ts, **/*.tsx"\n---\n\nUse strict mode.\n'
        out = InstructionIntegrator._convert_to_devin_rules(src)
        assert "trigger: glob" in out
        assert '  - "**/*.ts"' in out
        assert '  - "**/*.tsx"' in out

    def test_always_on_when_no_apply_to(self) -> None:
        src = "---\n---\n\nAlways run tests.\n"
        out = InstructionIntegrator._convert_to_devin_rules(src)
        assert "trigger: always_on" in out
        assert "globs:" not in out
        assert out.endswith("Always run tests.\n")


class TestDevinMcpClientAdapter:
    """DevinClientAdapter writes .devin/mcp_config.json and ~/.config/devin/mcp_config.json."""

    def test_factory_creates_devin_adapter(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
        monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)

        project_client = ClientFactory.create_client("devin", project_root=tmp_path)
        assert Path(project_client.get_config_path()) == tmp_path / ".devin" / "mcp_config.json"

        user_client = ClientFactory.create_client("devin", user_scope=True)
        assert Path(user_client.get_config_path()) == home / ".config" / "devin" / "mcp_config.json"

    def test_stdio_and_remote_http_and_sse_formatting(self, tmp_path: Path) -> None:
        (tmp_path / ".devin").mkdir()
        client = ClientFactory.create_client("devin", project_root=tmp_path)

        stdio_info = {
            "name": "local-tool",
            "_raw_stdio": {
                "command": "npx",
                "args": ["-y", "@org/tool"],
                "env": {"API_TOKEN": "${API_TOKEN}"},
            },
        }
        stdio_cfg = client._format_server_config(stdio_info)
        assert stdio_cfg == {
            "command": "npx",
            "args": ["-y", "@org/tool"],
            "env": {"API_TOKEN": "${API_TOKEN}"},
        }

        http_info = {
            "name": "remote-http",
            "remotes": [
                {
                    "type": "streamable-http",
                    "url": "https://mcp.example.com/mcp",
                    "headers": {"Authorization": "Bearer ${API_TOKEN}"},
                }
            ],
        }
        http_cfg = client._format_server_config(http_info)
        assert http_cfg == {
            "url": "https://mcp.example.com/mcp",
            "headers": {"Authorization": "Bearer ${API_TOKEN}"},
        }

        sse_info = {
            "name": "remote-sse",
            "remotes": [
                {
                    "type": "sse",
                    "url": "https://mcp.example.com/sse",
                }
            ],
        }
        sse_cfg = client._format_server_config(sse_info)
        assert sse_cfg == {
            "url": "https://mcp.example.com/sse",
            "transport": "sse",
        }

        assert client.update_config({"local-tool": stdio_cfg, "remote-sse": sse_cfg}) is True
        written = json.loads((tmp_path / ".devin" / "mcp_config.json").read_text(encoding="utf-8"))
        assert "local-tool" in written["mcpServers"]
        assert written["mcpServers"]["remote-sse"]["transport"] == "sse"


class TestDevinHookIntegration:
    """HookIntegrator merges Devin hooks into .devin/config.json under 'hooks'."""

    def test_merges_hooks_into_devin_config_json(self, tmp_path: Path) -> None:
        (tmp_path / ".devin").mkdir()
        pkg_dir = tmp_path / "pkg"
        hooks_dir = pkg_dir / ".apm" / "hooks"
        hooks_dir.mkdir(parents=True)
        (hooks_dir / "policy.json").write_text(
            json.dumps(
                {
                    "hooks": {
                        "preToolUse": [
                            {
                                "type": "command",
                                "command": "echo check",
                                "timeout": 10,
                            }
                        ],
                        "UnknownNonDevinEvent": [
                            {
                                "type": "command",
                                "command": "echo skip",
                            }
                        ],
                    }
                }
            ),
            encoding="utf-8",
        )

        pkg_info = PackageInfo(
            package=APMPackage(name="devin-policy", version="1.0.0"),
            install_path=pkg_dir,
            resolved_reference=None,
            installed_at=datetime.now().isoformat(),
        )
        integrator = HookIntegrator()
        result = integrator.integrate_hooks_for_target(
            KNOWN_TARGETS["devin"],
            pkg_info,
            tmp_path,
        )
        assert result.files_integrated == 1

        config_path = tmp_path / ".devin" / "config.json"
        assert config_path.exists()
        data = json.loads(config_path.read_text(encoding="utf-8"))
        assert "PreToolUse" in data["hooks"]
        assert "UnknownNonDevinEvent" not in data["hooks"]
        entry = data["hooks"]["PreToolUse"][0]
        assert isinstance(entry["hooks"], list)
        assert entry["hooks"][0]["type"] == "command"
        assert entry["hooks"][0]["command"] == "echo check"
