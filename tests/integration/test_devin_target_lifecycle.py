"""Installed-CLI lifecycle tests for the data-only ``devin`` target (#1799, #7009).

Covers the approved initial scope:
- skills at project scope (``.agents/skills/<name>/SKILL.md``) and user scope
  (``~/.config/devin/skills/<name>/SKILL.md`` / ``$XDG_CONFIG_HOME/devin/skills``),
- ``AGENTS.md`` compilation (explicit ``--target devin`` and ``.devin/`` auto-detection),
- MCP servers at project scope (``.devin/mcp_config.json``) and user scope
  (``~/.config/devin/mcp_config.json`` / ``$XDG_CONFIG_HOME/devin/mcp_config.json``).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
import yaml

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.promise("P-OWN-accepted-target-vocabulary"),
]


def _make_local_skill_package(root: Path) -> Path:
    pkg = root / "devin-skill-pkg"
    skill_dir = pkg / ".apm" / "skills" / "deploy-check"
    skill_dir.mkdir(parents=True)
    (pkg / "apm.yml").write_text(
        yaml.safe_dump({"name": "devin-skill-pkg", "version": "1.0.0"}),
        encoding="utf-8",
    )
    (skill_dir / "SKILL.md").write_text(
        "---\nname: deploy-check\ndescription: Verify deploys\n---\n\nRun checks before deploy.\n",
        encoding="utf-8",
    )
    return pkg


def test_devin_skills_project_and_user_scope(tmp_path: Path, apm_binary_path: Path) -> None:
    isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    pkg = _make_local_skill_package(isolated.work_root)

    # Project scope: deploys to .agents/skills/deploy-check/SKILL.md
    project = isolated.work_root / "consumer"
    project.mkdir()
    (project / "apm.yml").write_text(
        yaml.safe_dump(
            {
                "name": "consumer",
                "version": "1.0.0",
                "targets": ["devin"],
                "dependencies": {"apm": [str(pkg)]},
            }
        ),
        encoding="utf-8",
    )
    env = isolated.subprocess_env()
    res = runner.run(
        ("install", "--target", "devin", "--no-policy"),
        cwd=project,
        env=env,
        scenario_id="devin-skills-project",
    )
    assert res.returncode == 0, res.stdout + res.stderr
    assert res.stdout.isascii() and res.stderr.isascii()
    skill_file = project / ".agents" / "skills" / "deploy-check" / "SKILL.md"
    assert skill_file.is_file()
    assert "Run checks before deploy." in skill_file.read_text(encoding="utf-8")

    # User scope: deploys to ~/.config/devin/skills/deploy-check/SKILL.md (XDG_CONFIG_HOME)
    isolated.config_root.mkdir(parents=True, exist_ok=True)
    (isolated.config_root / "apm.yml").write_text(
        yaml.safe_dump(
            {
                "name": "user-consumer",
                "version": "1.0.0",
                "targets": ["devin"],
                "dependencies": {"apm": [str(pkg)]},
            }
        ),
        encoding="utf-8",
    )
    res_user = runner.run(
        ("install", "-g", "--target", "devin", "--no-policy"),
        cwd=project,
        env=env,
        scenario_id="devin-skills-user",
    )
    assert res_user.returncode == 0, res_user.stdout + res_user.stderr
    assert res_user.stdout.isascii() and res_user.stderr.isascii()
    user_skill = isolated.home / ".config" / "devin" / "skills" / "deploy-check" / "SKILL.md"
    assert user_skill.is_file()
    assert "Run checks before deploy." in user_skill.read_text(encoding="utf-8")


def test_devin_agents_md_compile_and_autodetect(tmp_path: Path, apm_binary_path: Path) -> None:
    isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    project = isolated.work_root / "consumer"
    (project / ".devin").mkdir(parents=True)
    (project / ".apm" / "instructions").mkdir(parents=True)
    (project / "apm.yml").write_text(
        yaml.safe_dump({"name": "consumer", "version": "1.0.0"}),
        encoding="utf-8",
    )
    (project / ".apm" / "instructions" / "style.instructions.md").write_text(
        "---\napplyTo: '**/*.py'\n---\n\nAlways run pytest before pushing.\n",
        encoding="utf-8",
    )

    env = isolated.subprocess_env()
    # Explicit --target devin compiles AGENTS.md
    res = runner.run(
        ("compile", "--target", "devin"),
        cwd=project,
        env=env,
        scenario_id="devin-compile-explicit",
    )
    assert res.returncode == 0, res.stdout + res.stderr
    assert res.stdout.isascii() and res.stderr.isascii()
    agents_md = project / "AGENTS.md"
    assert agents_md.is_file()
    assert "Always run pytest before pushing." in agents_md.read_text(encoding="utf-8")

    # Auto-detection via .devin/ compiles AGENTS.md without --target
    agents_md.unlink()
    res_auto = runner.run(
        ("compile",),
        cwd=project,
        env=env,
        scenario_id="devin-compile-autodetect",
    )
    assert res_auto.returncode == 0, res_auto.stdout + res_auto.stderr
    assert res_auto.stdout.isascii() and res_auto.stderr.isascii()
    assert agents_md.is_file()


def test_devin_mcp_project_and_user_scope(tmp_path: Path, apm_binary_path: Path) -> None:
    isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    servers = [
        {
            "name": "docs-http",
            "registry": False,
            "transport": "http",
            "url": "https://example.invalid/mcp",
            "headers": {"X-Test": "ok"},
        },
        {
            "name": "local-stdio",
            "registry": False,
            "transport": "stdio",
            "command": "/bin/true",
            "args": ["--flag"],
        },
    ]

    # Project scope: even when .devin/ does not exist yet, --target devin creates
    # .devin/mcp_config.json with mcpServers.
    project = isolated.work_root / "consumer"
    project.mkdir()
    (project / "apm.yml").write_text(
        yaml.safe_dump(
            {
                "name": "consumer",
                "version": "1.0.0",
                "targets": ["devin"],
                "dependencies": {"mcp": servers},
            }
        ),
        encoding="utf-8",
    )
    env = isolated.subprocess_env()
    res = runner.run(
        ("install", "--target", "devin", "--no-policy"),
        cwd=project,
        env=env,
        scenario_id="devin-mcp-project",
    )
    assert res.returncode == 0, res.stdout + res.stderr
    assert res.stdout.isascii() and res.stderr.isascii()
    proj_cfg = project / ".devin" / "mcp_config.json"
    assert proj_cfg.is_file()
    proj_data = json.loads(proj_cfg.read_text(encoding="utf-8"))
    assert set(proj_data["mcpServers"]) == {"docs-http", "local-stdio"}
    assert proj_data["mcpServers"]["docs-http"]["url"] == "https://example.invalid/mcp"
    assert proj_data["mcpServers"]["local-stdio"]["command"] == "/bin/true"

    # User scope: writes ~/.config/devin/mcp_config.json (respecting XDG_CONFIG_HOME)
    isolated.config_root.mkdir(parents=True, exist_ok=True)
    (isolated.config_root / "apm.yml").write_text(
        yaml.safe_dump(
            {
                "name": "user-consumer",
                "version": "1.0.0",
                "targets": ["devin"],
                "dependencies": {"mcp": servers},
            }
        ),
        encoding="utf-8",
    )
    res_user = runner.run(
        ("install", "-g", "--target", "devin", "--no-policy"),
        cwd=project,
        env=env,
        scenario_id="devin-mcp-user",
    )
    assert res_user.returncode == 0, res_user.stdout + res_user.stderr
    assert res_user.stdout.isascii() and res_user.stderr.isascii()
    user_cfg = isolated.home / ".config" / "devin" / "mcp_config.json"
    assert user_cfg.is_file()
    user_data = json.loads(user_cfg.read_text(encoding="utf-8"))
    assert set(user_data["mcpServers"]) == {"docs-http", "local-stdio"}


def test_devin_mcp_sse_remote_supported_and_pi_still_refuses(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    servers = [
        {
            "name": "legacy-sse",
            "registry": False,
            "transport": "sse",
            "url": "https://example.invalid/sse",
            "headers": {"X-SSE": "1"},
        }
    ]
    project = isolated.work_root / "consumer"
    project.mkdir()
    (project / "apm.yml").write_text(
        yaml.safe_dump(
            {
                "name": "consumer",
                "version": "1.0.0",
                "targets": ["devin", "pi"],
                "dependencies": {"mcp": servers},
            }
        ),
        encoding="utf-8",
    )
    env = isolated.subprocess_env()
    res = runner.run(
        ("install", "--target", "devin,pi", "--no-policy"),
        cwd=project,
        env=env,
        scenario_id="devin-mcp-sse",
    )
    assert res.returncode == 0, res.stdout + res.stderr
    assert res.stdout.isascii() and res.stderr.isascii()

    devin_cfg = project / ".devin" / "mcp_config.json"
    assert devin_cfg.is_file()
    devin_entry = json.loads(devin_cfg.read_text(encoding="utf-8"))["mcpServers"]["legacy-sse"]
    assert devin_entry["url"] == "https://example.invalid/sse"
    assert devin_entry["transport"] == "sse"
    assert devin_entry["headers"] == {"X-SSE": "1"}

    # Pi still refuses SSE remotes.
    pi_cfg = project / ".pi" / "mcp.json"
    if pi_cfg.is_file():
        assert "legacy-sse" not in json.loads(pi_cfg.read_text(encoding="utf-8")).get(
            "mcpServers", {}
        )


def test_devin_mcp_preserves_env_references_even_when_set(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    servers = [
        {
            "name": "token-stdio",
            "registry": False,
            "transport": "stdio",
            "command": "/bin/true",
            "env": {"API_TOKEN": "${API_TOKEN}"},
        },
        {
            "name": "token-http",
            "registry": False,
            "transport": "http",
            "url": "https://example.invalid/mcp",
            "headers": {"Authorization": "Bearer ${API_TOKEN}"},
        },
    ]
    env = isolated.subprocess_env(overrides={"API_TOKEN": "old-secret-token"})

    # Project scope
    project = isolated.work_root / "consumer"
    project.mkdir()
    (project / "apm.yml").write_text(
        yaml.safe_dump(
            {
                "name": "consumer",
                "version": "1.0.0",
                "targets": ["devin"],
                "dependencies": {"mcp": servers},
            }
        ),
        encoding="utf-8",
    )
    res_proj = runner.run(
        ("install", "--target", "devin", "--no-policy"),
        cwd=project,
        env=env,
        scenario_id="devin-mcp-env-project",
    )
    assert res_proj.returncode == 0, res_proj.stdout + res_proj.stderr
    proj_text = (project / ".devin" / "mcp_config.json").read_text(encoding="utf-8")
    assert "old-secret-token" not in proj_text
    proj_data = json.loads(proj_text)["mcpServers"]
    assert proj_data["token-stdio"]["env"]["API_TOKEN"] == "${env:API_TOKEN}"
    assert proj_data["token-http"]["headers"]["Authorization"] == "Bearer ${env:API_TOKEN}"

    # User scope
    isolated.config_root.mkdir(parents=True, exist_ok=True)
    (isolated.config_root / "apm.yml").write_text(
        yaml.safe_dump(
            {
                "name": "user-consumer",
                "version": "1.0.0",
                "targets": ["devin"],
                "dependencies": {"mcp": servers},
            }
        ),
        encoding="utf-8",
    )
    res_user = runner.run(
        ("install", "-g", "--target", "devin", "--no-policy"),
        cwd=project,
        env=env,
        scenario_id="devin-mcp-env-user",
    )
    assert res_user.returncode == 0, res_user.stdout + res_user.stderr
    user_text = (isolated.home / ".config" / "devin" / "mcp_config.json").read_text(
        encoding="utf-8"
    )
    assert "old-secret-token" not in user_text
    user_data = json.loads(user_text)["mcpServers"]
    assert user_data["token-stdio"]["env"]["API_TOKEN"] == "${env:API_TOKEN}"
    assert user_data["token-http"]["headers"]["Authorization"] == "Bearer ${env:API_TOKEN}"


def test_devin_user_scope_agents_md_compile(tmp_path: Path, apm_binary_path: Path) -> None:
    isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)

    pkg = isolated.work_root / "devin-inst-pkg"
    (pkg / ".apm" / "instructions").mkdir(parents=True)
    (pkg / "apm.yml").write_text(
        yaml.safe_dump({"name": "devin-inst-pkg", "version": "1.0.0"}),
        encoding="utf-8",
    )
    (pkg / ".apm" / "instructions" / "global.instructions.md").write_text(
        "---\ndescription: Global Devin rule\n---\n\nAlways verify before shipping.\n",
        encoding="utf-8",
    )

    isolated.config_root.mkdir(parents=True, exist_ok=True)
    (isolated.config_root / "apm.yml").write_text(
        yaml.safe_dump(
            {
                "name": "user-consumer",
                "version": "1.0.0",
                "targets": ["devin"],
                "dependencies": {"apm": [str(pkg)]},
            }
        ),
        encoding="utf-8",
    )
    project = isolated.work_root / "consumer"
    project.mkdir()
    env = isolated.subprocess_env()

    res_install = runner.run(
        ("install", "-g", "--target", "devin", "--no-policy"),
        cwd=project,
        env=env,
        scenario_id="devin-user-agents-install",
    )
    assert res_install.returncode == 0, res_install.stdout + res_install.stderr

    res_compile = runner.run(
        ("compile", "-g"),
        cwd=project,
        env=env,
        scenario_id="devin-user-agents-compile",
    )
    assert res_compile.returncode == 0, res_compile.stdout + res_compile.stderr
    assert res_compile.stdout.isascii() and res_compile.stderr.isascii()

    user_agents = isolated.home / ".config" / "devin" / "AGENTS.md"
    assert user_agents.is_file()
    assert "Always verify before shipping." in user_agents.read_text(encoding="utf-8")


def test_windsurf_with_devin_hooks_v1_json_only_stays_byte_equal_to_windsurf_only(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A Windsurf project with only ``.devin/hooks.v1.json`` must not auto-detect ``devin``."""
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)

    def _snapshot(root: Path) -> dict[str, bytes]:
        return {
            p.relative_to(root).as_posix(): p.read_bytes()
            for p in sorted(root.rglob("*"))
            if p.is_file()
            and p.relative_to(root).parts[0] not in {"apm_modules", ".apm-local", ".devin"}
        }

    shared_pkg = _make_local_skill_package(tmp_path)

    def _setup_windsurf_project(
        env_dir: Path, *, with_hooks_v1: bool
    ) -> tuple[IsolatedApmEnvironment, Path]:
        iso = IsolatedApmEnvironment.create(env_dir, base_env=dict(os.environ))
        proj = iso.work_root / "ws-consumer"
        (proj / ".windsurf").mkdir(parents=True)
        if with_hooks_v1:
            (proj / ".devin").mkdir()
            (proj / ".devin" / "hooks.v1.json").write_text('{"hooks": {}}\n', encoding="utf-8")
            (proj / ".devin" / ".DS_Store").write_bytes(b"\x00\x00\x00\x01Bud1")
        (proj / "apm.yml").write_text(
            yaml.safe_dump(
                {
                    "name": "ws-consumer",
                    "version": "1.0.0",
                    "dependencies": {
                        "apm": [str(shared_pkg)],
                        "mcp": [
                            {
                                "name": "local-stdio",
                                "registry": False,
                                "transport": "stdio",
                                "command": "/bin/true",
                            }
                        ],
                    },
                }
            ),
            encoding="utf-8",
        )
        return iso, proj

    iso_base, baseline = _setup_windsurf_project(tmp_path / "base", with_hooks_v1=False)
    iso_hooks, with_hooks = _setup_windsurf_project(tmp_path / "hooks", with_hooks_v1=True)

    res_base = runner.run(
        ("install", "--no-policy"),
        cwd=baseline,
        env=iso_base.subprocess_env(),
        scenario_id="ws-baseline",
    )
    res_hooks = runner.run(
        ("install", "--no-policy"),
        cwd=with_hooks,
        env=iso_hooks.subprocess_env(),
        scenario_id="ws-with-hooks-v1",
    )
    assert res_base.returncode == 0, res_base.stdout + res_base.stderr
    assert res_hooks.returncode == 0, res_hooks.stdout + res_hooks.stderr
    assert _snapshot(with_hooks) == _snapshot(baseline)
    assert not (with_hooks / ".devin" / "mcp_config.json").exists()

    # Adding another Devin-documented file (e.g. .devin/config.json) auto-detects devin.
    (with_hooks / ".devin" / "config.json").write_text("{}\n", encoding="utf-8")
    res_devin = runner.run(
        ("install", "--no-policy"),
        cwd=with_hooks,
        env=iso_hooks.subprocess_env(),
        scenario_id="ws-plus-devin-config",
    )
    assert res_devin.returncode == 0, res_devin.stdout + res_devin.stderr
    assert (with_hooks / ".devin" / "mcp_config.json").is_file()


def test_devin_windows_user_root_resolution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apm_cli.integration import user_root_paths
    from apm_cli.integration.targets import KNOWN_TARGETS
    from apm_cli.integration.user_root_paths import configured_user_root, resolve_user_root
    from apm_cli.lens.readers.records import READERS

    fake_home = tmp_path / "home"
    fake_appdata = fake_home / "AppData" / "Roaming"
    fake_appdata.mkdir(parents=True)
    custom_appdata = tmp_path / "custom_appdata"
    custom_appdata.mkdir(parents=True)

    monkeypatch.setattr(user_root_paths, "_is_windows", lambda: True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)

    # With custom APPDATA set -> resolves under APPDATA/devin
    monkeypatch.setenv("APPDATA", str(custom_appdata))
    assert configured_user_root("devin") == custom_appdata / "devin"
    assert resolve_user_root("devin") == custom_appdata / "devin"
    profile_custom = KNOWN_TARGETS["devin"].for_scope(user_scope=True)
    assert profile_custom is not None
    assert profile_custom.root_dir == str((custom_appdata / "devin").resolve(strict=False))

    # With APPDATA pointing to the default roaming dir -> treated as default root
    monkeypatch.setenv("APPDATA", str(fake_appdata))
    assert configured_user_root("devin") is None
    assert resolve_user_root("devin") == fake_home / "AppData" / "Roaming" / "devin"
    profile_win = KNOWN_TARGETS["devin"].for_scope(user_scope=True)
    assert profile_win is not None
    assert profile_win.root_dir == "AppData/Roaming/devin"

    # With APPDATA unset -> falls back to ~/AppData/Roaming/devin
    monkeypatch.delenv("APPDATA", raising=False)
    assert configured_user_root("devin") is None
    assert resolve_user_root("devin") == fake_home / "AppData" / "Roaming" / "devin"
    profile_fallback = KNOWN_TARGETS["devin"].for_scope(user_scope=True)
    assert profile_fallback is not None
    assert profile_fallback.root_dir == "AppData/Roaming/devin"

    # Lens declares Windows user-scope sources under ${APPDATA:-~/AppData/Roaming}/devin
    devin_record = READERS["devin"]
    win_templates = {
        s.path_template for s in devin_record.sources if s.scope == "user" and "windows" in s.os
    }
    assert win_templates == {
        "${APPDATA:-~/AppData/Roaming}/devin/skills",
        "${APPDATA:-~/AppData/Roaming}/devin/mcp_config.json",
        "${APPDATA:-~/AppData/Roaming}/devin/AGENTS.md",
    }
