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
            "env": {"API_TOKEN": "${env:API_TOKEN}"},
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
            "headers": {"Authorization": "Bearer ${env:API_TOKEN}"},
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

    def test_windows_user_root_uses_appdata(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import apm_cli.integration.targets as targets_mod

        home = tmp_path / "Users" / "alice"
        appdata = home / "AppData" / "Roaming"
        (appdata / "devin").mkdir(parents=True)

        monkeypatch.setattr(targets_mod.sys, "platform", "win32")
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
        monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
        monkeypatch.setenv("APPDATA", str(appdata))

        assert resolve_user_root("devin") == appdata / "devin"
        assert targets_mod.user_root_exists("devin") is True
        user_profile = KNOWN_TARGETS["devin"].for_scope(user_scope=True)
        assert user_profile is not None
        assert user_profile.root_dir == "AppData/Roaming/devin"

        user_client = ClientFactory.create_client("devin", user_scope=True)
        assert Path(user_client.get_config_path()) == appdata / "devin" / "mcp_config.json"

        # Without APPDATA set, still falls back to ~/AppData/Roaming/devin
        monkeypatch.delenv("APPDATA", raising=False)
        assert resolve_user_root("devin") == home / "AppData" / "Roaming" / "devin"
        user_profile_fallback = KNOWN_TARGETS["devin"].for_scope(user_scope=True)
        assert user_profile_fallback is not None
        assert user_profile_fallback.root_dir == "AppData/Roaming/devin"

        # Lens records include Windows %APPDATA%/devin paths
        win_paths = {s.path_template for s in READERS["devin"].sources if s.scope == "user"}
        assert "${APPDATA:-~/AppData/Roaming}/devin/skills" in win_paths
        assert "${APPDATA:-~/AppData/Roaming}/devin/agents" in win_paths
        assert "${APPDATA:-~/AppData/Roaming}/devin/config.json" in win_paths
        assert "${APPDATA:-~/AppData/Roaming}/devin/mcp_config.json" in win_paths

    def test_commented_jsonc_devin_config_preserves_comments(self, tmp_path: Path) -> None:
        devin_dir = tmp_path / ".devin"
        devin_dir.mkdir()
        config_path = devin_dir / "config.json"
        config_path.write_text(
            '{\n  // Agent settings\n  "agent": {\n    "model": "devin"\n  }\n}\n',
            encoding="utf-8",
        )

        pkg_dir = tmp_path / "pkg"
        hooks_dir = pkg_dir / ".apm" / "hooks"
        hooks_dir.mkdir(parents=True)
        (hooks_dir / "session.json").write_text(
            json.dumps(
                {
                    "hooks": {
                        "SessionStart": [
                            {
                                "type": "command",
                                "command": "echo hello",
                            }
                        ]
                    }
                }
            ),
            encoding="utf-8",
        )

        pkg_info = PackageInfo(
            package=APMPackage(name="devin-jsonc", version="1.0.0"),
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

        raw_after = config_path.read_text(encoding="utf-8")
        assert "// Agent settings" in raw_after
        assert '"model": "devin"' in raw_after
        assert '"SessionStart"' in raw_after

    def test_devin_mcp_preserves_oauth_fields_and_env_refs(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        (tmp_path / ".devin").mkdir()
        monkeypatch.setenv("MY_OAUTH_SECRET", "super-secret-do-not-write")
        client = ClientFactory.create_client("devin", project_root=tmp_path)

        remote_info = {
            "name": "github-oauth",
            "remotes": [
                {
                    "type": "streamable-http",
                    "url": "https://api.githubcopilot.com/mcp/",
                }
            ],
            "_extra": {
                "oauthClientId": "Iv1.abc123def456",
                "oauthClientSecret": "${MY_OAUTH_SECRET}",
                "oauthResource": "",
                "oauthScopes": ["repo", "read:user"],
            },
        }
        cfg = client._format_server_config(remote_info)
        assert cfg == {
            "url": "https://api.githubcopilot.com/mcp/",
            "oauthClientId": "Iv1.abc123def456",
            "oauthClientSecret": "${env:MY_OAUTH_SECRET}",
            "oauthResource": "",
            "oauthScopes": ["repo", "read:user"],
        }
        assert "super-secret-do-not-write" not in json.dumps(cfg)

    def test_devin_hook_translates_claude_matchers_and_preserves_native(
        self, tmp_path: Path
    ) -> None:
        from apm_cli.integration import hook_shared_scope

        (tmp_path / ".devin").mkdir()
        pkg_dir = tmp_path / "pkg"
        hooks_dir = pkg_dir / ".apm" / "hooks"
        hooks_dir.mkdir(parents=True)
        hook_doc = {
            "hooks": {
                "PreToolUse": [
                    {
                        "matcher": "Bash",
                        "hooks": [{"type": "command", "command": "echo shell"}],
                    },
                    {
                        "matcher": "Edit|Write",
                        "hooks": [{"type": "command", "command": "echo files"}],
                    },
                    {
                        "matcher": "^mcp__github__.*",
                        "hooks": [{"type": "command", "command": "echo mcp"}],
                    },
                    {
                        "matcher": "(?i:read|EXEC)",
                        "hooks": [{"type": "command", "command": "echo grouped"}],
                    },
                    {
                        "matcher": "WebSearch",
                        "hooks": [{"type": "command", "command": "echo unsupported"}],
                    },
                ]
            }
        }
        (hooks_dir / "matchers.json").write_text(json.dumps(hook_doc), encoding="utf-8")

        pkg_info = PackageInfo(
            package=APMPackage(name="devin-matchers", version="1.0.0"),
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

        data = json.loads((tmp_path / ".devin" / "config.json").read_text(encoding="utf-8"))
        matchers = [entry["matcher"] for entry in data["hooks"]["PreToolUse"]]
        assert matchers == ["exec", "edit|write", "^mcp__github__.*", "(?i:read|EXEC)"]

        # Ownership comparison renders the exact same matchers
        rendered = hook_shared_scope._rendered(
            "devin", hook_doc["hooks"]["PreToolUse"], "PreToolUse", foreign=False
        )
        assert [entry["matcher"] for entry in rendered] == [
            "exec",
            "edit|write",
            "^mcp__github__.*",
            "(?i:read|EXEC)",
        ]

    def test_jsonc_preserves_comments_inside_hooks_and_comment_only_root_and_removal(
        self, tmp_path: Path
    ) -> None:
        # 1. Comment-only root preserves its comment on first hook install.
        proj_comment_only = tmp_path / "comment_only"
        (proj_comment_only / ".devin").mkdir(parents=True)
        cfg_only = proj_comment_only / ".devin" / "config.json"
        cfg_only.write_text("{\n  // User Devin settings\n}\n", encoding="utf-8")

        pkg_dir = tmp_path / "pkg"
        hooks_dir = pkg_dir / ".apm" / "hooks"
        hooks_dir.mkdir(parents=True)
        (hooks_dir / "session.json").write_text(
            json.dumps(
                {
                    "hooks": {
                        "SessionStart": [{"type": "command", "command": "echo start"}],
                    }
                }
            ),
            encoding="utf-8",
        )
        pkg_info = PackageInfo(
            package=APMPackage(name="devin-comments", version="1.0.0"),
            install_path=pkg_dir,
            resolved_reference=None,
            installed_at=datetime.now().isoformat(),
        )
        integrator = HookIntegrator()
        assert (
            integrator.integrate_hooks_for_target(
                KNOWN_TARGETS["devin"], pkg_info, proj_comment_only
            ).files_integrated
            == 1
        )
        raw_only = cfg_only.read_text(encoding="utf-8")
        assert "// User Devin settings" in raw_only
        assert '"SessionStart"' in raw_only

        # 2. Untouched user hook with comment inside 'hooks' stays intact,
        # and removing the last managed hook preserves user comments.
        proj_nested = tmp_path / "nested_hooks"
        (proj_nested / ".devin").mkdir(parents=True)
        cfg_nested = proj_nested / ".devin" / "config.json"
        cfg_nested.write_text(
            "{\n"
            "  // Top-level agent comment\n"
            '  "agent": {"model": "devin"},\n'
            '  "hooks": {\n'
            "    // Local safety check for shell commands\n"
            '    "PreToolUse": [\n'
            '      {"matcher": "exec", "hooks": [{"type": "command", "command": "echo local"}]}\n'
            "    ]\n"
            "  }\n"
            "}\n",
            encoding="utf-8",
        )
        assert (
            integrator.integrate_hooks_for_target(
                KNOWN_TARGETS["devin"], pkg_info, proj_nested
            ).files_integrated
            == 1
        )
        raw_nested = cfg_nested.read_text(encoding="utf-8")
        assert "// Top-level agent comment" in raw_nested
        assert "// Local safety check for shell commands" in raw_nested
        assert '"SessionStart"' in raw_nested

        # Uninstall managed hooks: SessionStart removed, both comments & local PreToolUse kept
        stats = integrator.sync_integration(
            APMPackage(name="project", version="1.0.0"),
            proj_nested,
            targets=[KNOWN_TARGETS["devin"]],
        )
        assert stats["errors"] == 0
        raw_after_remove = cfg_nested.read_text(encoding="utf-8")
        assert "// Top-level agent comment" in raw_after_remove
        assert "// Local safety check for shell commands" in raw_after_remove
        assert '"PreToolUse"' in raw_after_remove
        assert '"SessionStart"' not in raw_after_remove

        # Removing the last managed hook from comment-only root removes 'hooks' and keeps comment
        stats_only = integrator.sync_integration(
            APMPackage(name="project", version="1.0.0"),
            proj_comment_only,
            targets=[KNOWN_TARGETS["devin"]],
        )
        assert stats_only["errors"] == 0
        raw_only_after = cfg_only.read_text(encoding="utf-8")
        assert "// User Devin settings" in raw_only_after
        assert '"hooks"' not in raw_only_after

    def test_global_symlinked_devin_config_install_and_uninstall(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from apm_cli.integration.hook_ownership import refused_uninstall_hook_configs
        from apm_cli.utils.path_security import following_user_links

        home = tmp_path / "home"
        dotfiles = home / "dotfiles"
        dotfiles.mkdir(parents=True)
        real_cfg = dotfiles / "devin-settings.json"
        real_cfg.write_text(
            '{\n  // Dotfiles Devin settings\n  "agent": {"model": "devin"}\n}\n',
            encoding="utf-8",
        )
        devin_user_dir = home / ".config" / "devin"
        devin_user_dir.mkdir(parents=True)
        link_cfg = devin_user_dir / "config.json"
        link_cfg.symlink_to(real_cfg)

        monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
        monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)

        pkg_dir = tmp_path / "pkg_global"
        hooks_dir = pkg_dir / ".apm" / "hooks"
        hooks_dir.mkdir(parents=True)
        (hooks_dir / "session.json").write_text(
            json.dumps(
                {
                    "hooks": {
                        "SessionStart": [{"type": "command", "command": "echo global"}],
                    }
                }
            ),
            encoding="utf-8",
        )
        pkg_info = PackageInfo(
            package=APMPackage(name="devin-global-symlink", version="1.0.0"),
            install_path=pkg_dir,
            resolved_reference=None,
            installed_at=datetime.now().isoformat(),
        )
        user_target = KNOWN_TARGETS["devin"].for_scope(user_scope=True)
        assert user_target is not None

        integrator = HookIntegrator()
        with following_user_links([devin_user_dir]):
            result = integrator.integrate_hooks_for_target(
                user_target, pkg_info, home, user_scope=True
            )
            assert result.files_integrated == 1
            assert link_cfg.is_symlink()
            assert "// Dotfiles Devin settings" in real_cfg.read_text(encoding="utf-8")
            assert '"SessionStart"' in real_cfg.read_text(encoding="utf-8")

            # Preflight must NOT refuse the commented symlinked config
            unparseable: list[str] = []
            refused = refused_uninstall_hook_configs(home, [user_target], unparseable=unparseable)
            assert refused == []
            assert unparseable == []

            # Global uninstall must succeed, keep the symlink, and keep the comment
            stats = integrator.sync_integration(
                APMPackage(name="project", version="1.0.0"),
                home,
                targets=[user_target],
            )
            assert stats["errors"] == 0
            assert link_cfg.is_symlink()
            after = real_cfg.read_text(encoding="utf-8")
            assert "// Dotfiles Devin settings" in after
            assert '"agent"' in after
            assert '"hooks"' not in after

    def test_jsonc_compact_objects_and_event_upgrade_separator(self, tmp_path: Path) -> None:
        integrator = HookIntegrator()

        # 1. Compact root object with comment where last value touches '}'
        proj_compact_root = tmp_path / "compact_root"
        (proj_compact_root / ".devin").mkdir(parents=True)
        cfg_root = proj_compact_root / ".devin" / "config.json"
        cfg_root.write_text('/* local settings */{"agent":{"model":"devin"}}', encoding="utf-8")

        pkg_dir = tmp_path / "pkg_v1"
        (pkg_dir / ".apm" / "hooks").mkdir(parents=True)
        (pkg_dir / ".apm" / "hooks" / "h.json").write_text(
            json.dumps({"hooks": {"SessionStart": [{"type": "command", "command": "echo v1"}]}}),
            encoding="utf-8",
        )
        pkg_v1 = PackageInfo(
            package=APMPackage(name="devin-upgrade", version="1.0.0"),
            install_path=pkg_dir,
            resolved_reference=None,
            installed_at=datetime.now().isoformat(),
        )
        assert (
            integrator.integrate_hooks_for_target(
                KNOWN_TARGETS["devin"], pkg_v1, proj_compact_root
            ).files_integrated
            == 1
        )
        raw_root = cfg_root.read_text(encoding="utf-8")
        assert "/* local settings */" in raw_root
        assert '"SessionStart"' in raw_root

        # 2. Compact hooks object with comment where last event value touches '}'
        proj_compact_hooks = tmp_path / "compact_hooks"
        (proj_compact_hooks / ".devin").mkdir(parents=True)
        cfg_hooks = proj_compact_hooks / ".devin" / "config.json"
        cfg_hooks.write_text(
            '/* keep */{"hooks":{"PreToolUse":[{"matcher":"exec","hooks":[{"type":"command","command":"echo u"}]}]}}',
            encoding="utf-8",
        )
        assert (
            integrator.integrate_hooks_for_target(
                KNOWN_TARGETS["devin"], pkg_v1, proj_compact_hooks
            ).files_integrated
            == 1
        )
        raw_hooks = cfg_hooks.read_text(encoding="utf-8")
        assert "/* keep */" in raw_hooks
        assert '"PreToolUse"' in raw_hooks
        assert '"SessionStart"' in raw_hooks

        # 3. Upgrading a package from SessionStart -> SessionEnd while retaining a user PreToolUse
        # event (and no trailing comma on SessionStart) preserves the separator and user comment.
        proj_upgrade = tmp_path / "upgrade"
        (proj_upgrade / ".devin").mkdir(parents=True)
        cfg_upgrade = proj_upgrade / ".devin" / "config.json"
        cfg_upgrade.write_text(
            "{\n"
            "  // User settings\n"
            '  "hooks": {\n'
            "    // Local PreToolUse comment\n"
            '    "PreToolUse": [\n'
            '      {"matcher": "exec", "hooks": [{"type": "command", "command": "echo local"}]}\n'
            "    ]\n"
            "  }\n"
            "}\n",
            encoding="utf-8",
        )
        assert (
            integrator.integrate_hooks_for_target(
                KNOWN_TARGETS["devin"], pkg_v1, proj_upgrade
            ).files_integrated
            == 1
        )
        # Upgrade package in place: drop SessionStart, add SessionEnd
        (pkg_dir / ".apm" / "hooks" / "h.json").write_text(
            json.dumps({"hooks": {"SessionEnd": [{"type": "command", "command": "echo v2"}]}}),
            encoding="utf-8",
        )
        pkg_v2 = PackageInfo(
            package=APMPackage(name="devin-upgrade", version="2.0.0"),
            install_path=pkg_dir,
            resolved_reference=None,
            installed_at=datetime.now().isoformat(),
        )
        assert (
            integrator.integrate_hooks_for_target(
                KNOWN_TARGETS["devin"], pkg_v2, proj_upgrade
            ).files_integrated
            == 1
        )
        raw_upgraded = cfg_upgrade.read_text(encoding="utf-8")
        assert "// User settings" in raw_upgraded
        assert "// Local PreToolUse comment" in raw_upgraded
        assert '"PreToolUse"' in raw_upgraded
        assert '"SessionEnd"' in raw_upgraded
        assert '"SessionStart"' not in raw_upgraded
