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
