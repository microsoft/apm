"""Path-fidelity acceptance tests for the Antigravity (agy) target (#1650).

These tests lock the resolved deploy path / file / native shape for every
Antigravity primitive against the official agy config surface
(https://antigravity.google/docs). They are the regression trap that the
original PR lacked: a wrong path or a fabricated primitive must fail here.

Authoritative surface (antigravity.google/docs):
  - instructions -> AGENTS.md (compile) + .agents/rules/ (installed rules)
  - skills       -> .agents/skills/ (workspace) / ~/.gemini/config/skills/ (user)
  - MCP          -> .agents/mcp_config.json (workspace) / ~/.gemini/config/mcp_config.json (user)
  - hooks        -> .agents/hooks.json in Antigravity's OWN native schema
  - commands     -> NONE (legacy Gemini commands convert to skills upstream)
Activation is EXPLICIT-ONLY: .agents/ is the shared cross-tool root, so there is
no Antigravity-unique signal -> never auto-detected, never part of `--target all`.
"""

from __future__ import annotations

import json
import os
import stat
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import pytest

from apm_cli.adapters.client.antigravity import AntigravityClientAdapter
from apm_cli.integration.hook_integrator import HookIntegrator
from apm_cli.integration.instruction_integrator import InstructionIntegrator
from apm_cli.integration.skill_integrator import SkillIntegrator
from apm_cli.integration.targets import KNOWN_TARGETS, active_targets
from apm_cli.models.apm_package import (
    APMPackage,
    GitReferenceType,
    PackageInfo,
    PackageType,
    ResolvedReference,
)

pytestmark = pytest.mark.component


def _make_package_info(
    package_dir: Path,
    name: str = "test-pkg",
    package_type: PackageType | None = None,
) -> PackageInfo:
    package = APMPackage(
        name=name,
        version="1.0.0",
        package_path=package_dir,
        source=f"github.com/test/{name}",
    )
    resolved_ref = ResolvedReference(
        original_ref="main",
        ref_type=GitReferenceType.BRANCH,
        resolved_commit="abc123",
        ref_name="main",
    )
    return PackageInfo(
        package=package,
        install_path=package_dir,
        resolved_reference=resolved_ref,
        installed_at=datetime.now().isoformat(),
        package_type=package_type,
    )


# ---------------------------------------------------------------------------
# Target profile: shape, root, and the explicit-only activation model
# ---------------------------------------------------------------------------


def test_antigravity_excluded_from_target_all(tmp_path: Path) -> None:
    names = {p.name for p in active_targets(tmp_path, "all")}

    assert "antigravity" not in names
    # Sanity: canonical single-tool targets are still present in "all".
    assert {"claude", "gemini", "kiro"} <= names


def test_antigravity_resolves_only_when_named_explicitly(tmp_path: Path) -> None:
    profiles = active_targets(tmp_path, "antigravity")

    assert [p.name for p in profiles] == ["antigravity"]


def test_antigravity_never_auto_detected_from_shared_agents_dir(tmp_path: Path) -> None:
    # The shared .agents/ root exists, but antigravity must NOT be auto-detected
    # off it -- only agent-skills-style explicit selection activates the target.
    (tmp_path / ".agents").mkdir()

    detected = {p.name for p in active_targets(tmp_path, None)}

    assert "antigravity" not in detected


# ---------------------------------------------------------------------------
# Instructions -> .agents/rules/<name>.md (trigger/globs frontmatter)
# ---------------------------------------------------------------------------


def test_antigravity_instructions_deploy_to_agents_rules(tmp_path: Path) -> None:
    (tmp_path / ".agents").mkdir()
    package_dir = tmp_path / "pkg"
    instructions_dir = package_dir / ".apm" / "instructions"
    instructions_dir.mkdir(parents=True)
    (instructions_dir / "style.instructions.md").write_text(
        "---\n"
        "description: Style rules\n"
        'applyTo: "src/**/*.py"\n'
        "---\n\n"
        "# Style\n\nUse type hints.\n",
        encoding="utf-8",
    )

    result = InstructionIntegrator().integrate_instructions_for_target(
        KNOWN_TARGETS["antigravity"],
        _make_package_info(package_dir),
        tmp_path,
    )

    assert result.files_integrated == 1
    target = tmp_path / ".agents" / "rules" / "style.md"
    assert target.exists()
    # Antigravity rules now carry trigger: glob frontmatter.
    assert target.read_text(encoding="utf-8") == (
        '---\ntrigger: glob\nglobs: "src/**/*.py"\n---\n\n# Style\n\nUse type hints.\n'
    )


def test_antigravity_instructions_deploy_multi_glob_to_agents_rules(tmp_path: Path) -> None:
    (tmp_path / ".agents").mkdir()
    package_dir = tmp_path / "pkg"
    instructions_dir = package_dir / ".apm" / "instructions"
    instructions_dir.mkdir(parents=True)
    (instructions_dir / "style.instructions.md").write_text(
        "---\n"
        "description: Style rules\n"
        'applyTo: "src/**/*.py, tests/**/*.py"\n'
        "---\n\n"
        "# Style\n\nUse type hints.\n",
        encoding="utf-8",
    )

    result = InstructionIntegrator().integrate_instructions_for_target(
        KNOWN_TARGETS["antigravity"],
        _make_package_info(package_dir),
        tmp_path,
    )

    assert result.files_integrated == 1
    target = tmp_path / ".agents" / "rules" / "style.md"
    assert target.exists()
    assert target.read_text(encoding="utf-8") == (
        "---\n"
        "trigger: glob\n"
        'globs: "src/**/*.py, tests/**/*.py"\n'
        "---\n\n"
        "# Style\n\nUse type hints.\n"
    )


def test_antigravity_unscoped_instructions_deploy_always_on_rule(tmp_path: Path) -> None:
    (tmp_path / ".agents").mkdir()
    package_dir = tmp_path / "pkg"
    instructions_dir = package_dir / ".apm" / "instructions"
    instructions_dir.mkdir(parents=True)
    (instructions_dir / "principles.instructions.md").write_text(
        "---\ndescription: General development principles\n---\n\nFail fast.\n",
        encoding="utf-8",
    )

    result = InstructionIntegrator().integrate_instructions_for_target(
        KNOWN_TARGETS["antigravity"],
        _make_package_info(package_dir),
        tmp_path,
    )

    assert result.files_integrated == 1
    target = tmp_path / ".agents" / "rules" / "principles.md"
    assert target.read_text(encoding="utf-8") == "---\ntrigger: always_on\n---\n\nFail fast.\n"


@pytest.mark.parametrize("apply_to", ["**", "**/*"])
def test_antigravity_universal_apply_to_deploys_always_on_rule(
    tmp_path: Path, apply_to: str
) -> None:
    (tmp_path / ".agents").mkdir()
    package_dir = tmp_path / "pkg"
    instructions_dir = package_dir / ".apm" / "instructions"
    instructions_dir.mkdir(parents=True)
    (instructions_dir / "always.instructions.md").write_text(
        f'---\napplyTo: "{apply_to}"\n---\n\nFail fast.\n', encoding="utf-8"
    )

    InstructionIntegrator().integrate_instructions_for_target(
        KNOWN_TARGETS["antigravity"], _make_package_info(package_dir), tmp_path
    )

    target = tmp_path / ".agents" / "rules" / "always.md"
    assert target.read_text(encoding="utf-8") == "---\ntrigger: always_on\n---\n\nFail fast.\n"


# -----------------------------------------------------------------------------------------------------------
# Skills -> .agents/skills/<pkg>/SKILL.md
# ---------------------------------------------------------------------------


def test_antigravity_skills_deploy_to_agents_skills(tmp_path: Path) -> None:
    (tmp_path / ".agents").mkdir()
    package_dir = tmp_path / "skill-pkg"
    package_dir.mkdir()
    (package_dir / "SKILL.md").write_text(
        "---\nname: skill-pkg\ndescription: Demo skill\n---\n\n# Demo\n",
        encoding="utf-8",
    )

    result = SkillIntegrator().integrate_package_skill(
        _make_package_info(package_dir, "skill-pkg", PackageType.CLAUDE_SKILL),
        tmp_path,
        targets=[KNOWN_TARGETS["antigravity"]],
    )

    target = tmp_path / ".agents" / "skills" / "skill-pkg" / "SKILL.md"
    assert result.skill_created is True
    assert target.read_text(encoding="utf-8") == (
        "---\nname: skill-pkg\ndescription: Demo skill\n---\n\n# Demo\n"
    )


# ---------------------------------------------------------------------------
# MCP -> dedicated mcp_config.json (NOT settings.json)
# ---------------------------------------------------------------------------


def test_antigravity_mcp_project_path_is_agents_mcp_config(tmp_path: Path) -> None:
    adapter = AntigravityClientAdapter(project_root=tmp_path, user_scope=False)

    assert adapter.target_name == "antigravity"
    assert Path(adapter.get_config_path()) == tmp_path / ".agents" / "mcp_config.json"


def test_antigravity_mcp_user_path_is_gemini_config_mcp_config() -> None:
    adapter = AntigravityClientAdapter(user_scope=True)

    assert Path(adapter.get_config_path()) == (
        Path.home() / ".gemini" / "config" / "mcp_config.json"
    )


@pytest.mark.windows_compat
def test_antigravity_mcp_writes_mcp_servers_to_dedicated_file(tmp_path: Path) -> None:
    (tmp_path / ".agents").mkdir()
    adapter = AntigravityClientAdapter(project_root=tmp_path, user_scope=False)

    adapter.update_config({"demo": {"command": "npx", "args": ["-y", "demo"]}})

    config_file = tmp_path / ".agents" / "mcp_config.json"
    settings_file = tmp_path / ".agents" / "settings.json"
    assert config_file.exists()
    # settings.json must NEVER carry mcpServers for Antigravity.
    assert not settings_file.exists()
    data = json.loads(config_file.read_text(encoding="utf-8"))
    assert data["mcpServers"]["demo"]["command"] == "npx"
    if hasattr(os, "fchmod"):
        assert stat.S_IMODE(config_file.stat().st_mode) == 0o600


@pytest.mark.windows_compat
def test_antigravity_mcp_atomic_failure_preserves_original(tmp_path: Path) -> None:
    agents_dir = tmp_path / ".agents"
    agents_dir.mkdir()
    config_file = agents_dir / "mcp_config.json"
    original = b'{"theme":"dark","mcpServers":{"user":{"command":"keep"}}}\n'
    config_file.write_bytes(original)
    os.chmod(config_file, 0o600)
    adapter = AntigravityClientAdapter(project_root=tmp_path, user_scope=False)

    with (
        patch(
            "apm_cli.utils.atomic_io._replace_atomic_file",
            side_effect=OSError("simulated crash"),
        ),
        pytest.raises(OSError, match="simulated crash"),
    ):
        adapter.update_config({"demo": {"command": "npx"}})

    assert config_file.read_bytes() == original
    if hasattr(os, "fchmod"):
        assert stat.S_IMODE(config_file.stat().st_mode) == 0o600
    assert list(agents_dir.glob("apm-atomic-*")) == []


@pytest.mark.windows_compat
def test_antigravity_mcp_atomic_merge_preserves_user_entries(tmp_path: Path) -> None:
    agents_dir = tmp_path / ".agents"
    agents_dir.mkdir()
    config_file = agents_dir / "mcp_config.json"
    config_file.write_text(
        json.dumps(
            {
                "theme": "dark",
                "mcpServers": {"user": {"command": "keep"}},
            }
        ),
        encoding="utf-8",
    )
    os.chmod(config_file, 0o600)

    AntigravityClientAdapter(project_root=tmp_path, user_scope=False).update_config(
        {"managed": {"command": "npx"}}
    )

    config = json.loads(config_file.read_text(encoding="utf-8"))
    assert config["theme"] == "dark"
    assert config["mcpServers"]["user"]["command"] == "keep"
    assert config["mcpServers"]["managed"]["command"] == "npx"
    if hasattr(os, "fchmod"):
        assert stat.S_IMODE(config_file.stat().st_mode) == 0o600


# ---------------------------------------------------------------------------
# Hooks -> .agents/hooks.json in Antigravity's OWN native schema
# ---------------------------------------------------------------------------


def _seed_antigravity_hook_package(tmp_path: Path, name: str) -> Path:
    package_dir = tmp_path / name
    hooks_dir = package_dir / "hooks"
    hooks_dir.mkdir(parents=True)
    hook_data = {
        "hooks": {
            # Nested event: matcher + hooks[] handler list.
            "PreToolUse": [
                {
                    "hooks": [
                        {
                            "type": "command",
                            "command": "python ${PLUGIN_ROOT}/hooks/check.py",
                            "timeoutSec": 15,
                        }
                    ]
                }
            ],
            # Flat event: bare handler list (matcher ignored).
            "Stop": [
                {
                    "type": "command",
                    "command": "python ${PLUGIN_ROOT}/hooks/done.py",
                    "timeoutSec": 20,
                }
            ],
        }
    }
    (hooks_dir / "hooks.json").write_text(json.dumps(hook_data), encoding="utf-8")
    (hooks_dir / "check.py").write_text("# check\n", encoding="utf-8")
    (hooks_dir / "done.py").write_text("# done\n", encoding="utf-8")
    return package_dir


def test_antigravity_hooks_merge_into_native_hooks_json(tmp_path: Path) -> None:
    (tmp_path / ".agents").mkdir()
    package_dir = _seed_antigravity_hook_package(tmp_path, "agyhooks")

    result = HookIntegrator().integrate_hooks_for_target(
        KNOWN_TARGETS["antigravity"],
        _make_package_info(package_dir, "agyhooks"),
        tmp_path,
    )

    assert result.files_integrated >= 1

    hooks_file = tmp_path / ".agents" / "hooks.json"
    assert hooks_file.exists()
    # Single native file -- never settings.json.
    assert not (tmp_path / ".agents" / "settings.json").exists()

    data = json.loads(hooks_file.read_text(encoding="utf-8"))
    # APM owns the reserved "apm" hook-name container; events nest beneath it.
    assert "apm" in data
    container = data["apm"]

    # PreToolUse keeps the nested {matcher?, hooks:[handler...]} shape.
    pre = container["PreToolUse"]
    assert isinstance(pre, list) and len(pre) == 1
    assert "hooks" in pre[0]
    pre_handler = pre[0]["hooks"][0]
    # Commands are relative to the folder holding .agents/hooks.json (#5551).
    assert pre_handler["command"] == "python ./hooks/agyhooks/hooks/check.py"
    # timeout stays in SECONDS (no ms conversion, unlike Gemini).
    assert pre_handler["timeout"] == 15

    # Stop is a FLAT handler list -- no matcher / hooks[] wrapper.
    stop = container["Stop"]
    assert isinstance(stop, list) and len(stop) == 1
    stop_handler = stop[0]
    assert "hooks" not in stop_handler
    assert stop_handler["command"] == "python ./hooks/agyhooks/hooks/done.py"
    assert stop_handler["timeout"] == 20

    # Scripts land under the .agents hooks tree.
    assert (tmp_path / ".agents" / "hooks" / "agyhooks" / "hooks" / "check.py").exists()
    assert (tmp_path / ".agents" / "hooks" / "agyhooks" / "hooks" / "done.py").exists()


@pytest.mark.parametrize("collision", [False, True], ids=["no-warning", "no-redirect"])
def test_antigravity_plugin_root_path_is_not_rescanned_as_authored(
    tmp_path: Path, collision: bool
) -> None:
    """The ./hooks/<pkg>/... text APM writes is output, not a package reference (#5551)."""
    (tmp_path / ".agents").mkdir()
    package_dir = _seed_antigravity_hook_package(tmp_path, "agyhooks")
    decoy = package_dir / "hooks" / "agyhooks" / "hooks" / "check.py"
    if collision:
        decoy.parent.mkdir(parents=True)
        decoy.write_text("# decoy\n", encoding="utf-8")

    with patch("apm_cli.integration.hook_integrator._rich_warning") as warn:
        HookIntegrator().integrate_hooks_for_target(
            KNOWN_TARGETS["antigravity"], _make_package_info(package_dir, "agyhooks"), tmp_path
        )

    assert not [c for c in warn.call_args_list if "Hook script not found" in str(c)]
    data = json.loads((tmp_path / ".agents" / "hooks.json").read_text(encoding="utf-8"))
    command = data["apm"]["PreToolUse"][0]["hooks"][0]["command"]
    assert command == "python ./hooks/agyhooks/hooks/check.py"
    deployed = tmp_path / ".agents" / "hooks" / "agyhooks" / "hooks" / "check.py"
    assert deployed.read_text(encoding="utf-8") == "# check\n"


def _agy_local_bundle(base: Path, *matchers: str) -> Path:
    """A packed local plugin bundle with one PreToolUse entry per matcher (integrity-listed)."""
    bundle = base / "bundle"
    if not matchers:  # a version that stops shipping hooks
        files = {
            "plugin.json": json.dumps({"name": "Agy Bundle", "id": "agy-bundle"}),
            "skills/agy/SKILL.md": "---\nname: agy\ndescription: Agy.\n---\n\nAgy.\n",
        }
        return _write_bundle(bundle, files)
    files = {
        "plugin.json": json.dumps(
            {"name": "Agy Bundle", "id": "agy-bundle", "hooks": "./hooks.json"}
        ),
        "hooks.json": json.dumps(
            {
                "hooks": {
                    "PreToolUse": [
                        {
                            "matcher": matcher,
                            "hooks": [
                                {"type": "command", "command": "${CLAUDE_PLUGIN_ROOT}/hooks/x.sh"}
                            ],
                        }
                        for matcher in matchers
                    ]
                }
            }
        ),
        "hooks/x.sh": "#!/bin/sh\nexit 0\n",
    }
    return _write_bundle(bundle, files)


def _write_bundle(bundle: Path, files: dict[str, str]) -> Path:
    import hashlib

    import yaml

    for rel, content in files.items():
        (bundle / rel).parent.mkdir(parents=True, exist_ok=True)
        (bundle / rel).write_bytes(content.encode("utf-8"))
    hashes = {rel: hashlib.sha256(c.encode("utf-8")).hexdigest() for rel, c in files.items()}
    lock = {
        "pack": {"format": "plugin", "target": "antigravity", "bundle_files": hashes},
        "dependencies": [
            {
                "repo_url": "owner/agy-bundle",
                "resolved_commit": "abc123",
                "deployed_files": list(files),
                "deployed_file_hashes": hashes,
            }
        ],
    }
    (bundle / "apm.lock.yaml").write_text(yaml.safe_dump(lock), encoding="utf-8")
    return bundle


def _approve_local_bundle(project: Path, bundle: Path) -> None:
    import yaml

    from apm_cli.bundle.local_bundle import detect_local_bundle
    from apm_cli.security.executables import local_bundle_approval_key

    info = detect_local_bundle(bundle)
    key = local_bundle_approval_key(
        info.package_id, str(info.plugin_json.get("version") or ""), info.source_dir, info.lockfile
    )
    manifest = yaml.safe_load((project / "apm.yml").read_text(encoding="utf-8"))
    manifest.setdefault("executables", {}).setdefault("allow", {})[key] = {"hooks": True}
    (project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")


def test_antigravity_bundle_reinstall_skips_only_the_untranslatable_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An approved local bundle reinstall refuses only its unmappable entry (#5551, R63)."""
    from click.testing import CliRunner

    from apm_cli.cli import cli

    project = tmp_path / "project"
    (project / ".agents").mkdir(parents=True)
    (project / "apm.yml").write_text("name: consumer\nversion: 1.0.0\n", encoding="utf-8")
    monkeypatch.chdir(project)

    def install(bundle: Path):
        _approve_local_bundle(project, bundle)
        return CliRunner().invoke(cli, ["install", str(bundle), "--target", "antigravity"])

    first = install(_agy_local_bundle(tmp_path / "v1", "Bash"))
    assert first.exit_code == 0, first.output
    hooks_json = project / ".agents" / "hooks.json"
    assert hooks_json.is_file(), first.output
    before = hooks_json.read_bytes()
    assert json.loads(before)["apm"]["PreToolUse"][0]["matcher"] == "run_command"

    second = install(_agy_local_bundle(tmp_path / "v2", "run_.*", "Read"))

    # R63 (regent 14:42): an unmappable matcher skips only its entry, warned, exit 0
    # (was exit 1 with the whole bundle refused).
    assert second.exit_code == 0, second.output
    assert "Hook entry not supported by Antigravity" in second.output
    assert "'run_.*'" in second.output
    entries = json.loads(hooks_json.read_bytes())["apm"]["PreToolUse"]
    assert [entry["matcher"] for entry in entries] == ["read_file"]


def test_antigravity_hooks_preserve_sibling_user_hook_names(tmp_path: Path) -> None:
    (tmp_path / ".agents").mkdir()
    # A user-authored hook under its own top-level name must survive the merge.
    existing = {
        "my-user-hook": {
            "Stop": [{"type": "command", "command": "echo bye"}],
        }
    }
    hooks_file = tmp_path / ".agents" / "hooks.json"
    hooks_file.write_text(json.dumps(existing), encoding="utf-8")

    package_dir = _seed_antigravity_hook_package(tmp_path, "agyhooks")
    HookIntegrator().integrate_hooks_for_target(
        KNOWN_TARGETS["antigravity"],
        _make_package_info(package_dir, "agyhooks"),
        tmp_path,
    )

    data = json.loads(hooks_file.read_text(encoding="utf-8"))
    # Both the user's hook-name and APM's reserved container coexist.
    assert data["my-user-hook"]["Stop"][0]["command"] == "echo bye"
    assert "apm" in data


def test_antigravity_mcp_write_creates_agents_dir_when_absent(tmp_path: Path) -> None:
    # Selecting antigravity is the opt-in (its profile auto-creates .agents), so the
    # project MCP write creates the root; gemini, which does not, keeps its gate.
    from apm_cli.adapters.client.gemini import GeminiClientAdapter

    entry = {"srv": {"command": "echo", "args": ["x"]}}
    AntigravityClientAdapter(project_root=tmp_path).update_config(entry)
    config = json.loads((tmp_path / ".agents" / "mcp_config.json").read_text("utf-8"))
    assert config["mcpServers"] == entry

    GeminiClientAdapter(project_root=tmp_path).update_config(entry)
    assert not (tmp_path / ".gemini").exists()


def test_antigravity_hooks_create_agents_dir_when_absent(tmp_path: Path) -> None:
    # Antigravity is explicit-only and auto_create: selecting it is the opt-in, and
    # .agents/ is created by its first write, as for its skills and rules (#5771).
    package_dir = _seed_antigravity_hook_package(tmp_path, "agyhooks")

    result = HookIntegrator().integrate_hooks_for_target(
        KNOWN_TARGETS["antigravity"],
        _make_package_info(package_dir, "agyhooks"),
        tmp_path,
    )

    assert result.files_integrated == 1
    assert "apm" in json.loads((tmp_path / ".agents" / "hooks.json").read_text(encoding="utf-8"))


def _seed_matcher_hook_package(tmp_path: Path, matchers: dict[str, str | list[str]]) -> Path:
    """Issue #5551 repro: Claude-authored tool matchers running ./scripts/check.sh."""
    package_dir = tmp_path / "pkg"
    hooks_dir = package_dir / ".apm" / "hooks"
    hooks_dir.mkdir(parents=True)
    scripts_dir = package_dir / "scripts"
    scripts_dir.mkdir()
    (scripts_dir / "check.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    hook_data = {
        "hooks": {
            event: [
                {
                    "matcher": matcher,
                    "hooks": [{"type": "command", "command": "./scripts/check.sh"}],
                }
                for matcher in ([value] if isinstance(value, str) else value)
            ]
            for event, value in matchers.items()
        }
    }
    (hooks_dir / "guard.json").write_text(json.dumps(hook_data), encoding="utf-8")
    return package_dir


def test_antigravity_hooks_translate_claude_matchers_and_anchor_at_hooks_json(
    tmp_path: Path,
) -> None:
    (tmp_path / ".agents").mkdir()
    package_dir = _seed_matcher_hook_package(
        tmp_path, {"PreToolUse": "Bash", "PostToolUse": "Write|Edit"}
    )

    HookIntegrator().integrate_hooks_for_target(
        KNOWN_TARGETS["antigravity"], _make_package_info(package_dir, "pkg"), tmp_path
    )

    container = json.loads((tmp_path / ".agents" / "hooks.json").read_text(encoding="utf-8"))["apm"]
    pre, post = container["PreToolUse"][0], container["PostToolUse"][0]
    # Tool names from https://antigravity.google/docs/hooks ("Supported tools").
    assert pre["matcher"] == "run_command"
    assert post["matcher"] == "write_file|edit_file"
    assert pre["hooks"][0]["command"] == "./hooks/pkg/scripts/check.sh"
    assert post["hooks"][0]["command"] == "./hooks/pkg/scripts/check.sh"
    assert (tmp_path / ".agents" / "hooks" / "pkg" / "scripts" / "check.sh").is_file()


@pytest.mark.parametrize(
    ("matcher", "expected"),
    [
        ("run_command|read_file", "run_command|read_file"),
        ("Bash|run_command", "run_command"),
        # #5922: agy matches the active tool name verbatim (read_file, write_file,
        # edit_file); retired names such as write_to_file never fire.
        ("Write|Edit", "write_file|edit_file"),
        ("Write", "write_file"),
        ("Edit", "edit_file"),
        ("MultiEdit", "edit_file"),
        ("Edit|MultiEdit", "edit_file"),
        ("Read", "read_file"),
        ("read_file|write_file|edit_file", "read_file|write_file|edit_file"),
        ("*", "*"),
        ("", "*"),
        # The hooks doc shows `browser_.*` as a valid matcher.
        ("browser_.*", "browser_.*"),
        ("run_command|browser_.*", "run_command|browser_.*"),
    ],
)
def test_antigravity_hook_matcher_passthrough_and_dedupe(
    tmp_path: Path, matcher: str, expected: str
) -> None:
    (tmp_path / ".agents").mkdir()
    package_dir = _seed_matcher_hook_package(tmp_path, {"PreToolUse": matcher})

    HookIntegrator().integrate_hooks_for_target(
        KNOWN_TARGETS["antigravity"], _make_package_info(package_dir, "pkg"), tmp_path
    )

    written = json.loads((tmp_path / ".agents" / "hooks.json").read_text(encoding="utf-8"))
    assert written["apm"]["PreToolUse"][0]["matcher"] == expected


@pytest.mark.parametrize(
    ("matchers", "kept", "skipped"),
    [
        (["Bash", "Read"], ["run_command", "read_file"], []),
        (["NotebookEdit", "Bash"], ["run_command"], ["NotebookEdit"]),
        (["Bash", "run_.*", "*"], ["run_command", "*"], ["run_.*"]),
        (
            ["Glob", "TodoWrite", "mcp__.*", "Bash.*", "Bash | Write"],
            [],
            ["Glob", "TodoWrite", "mcp__.*", "Bash.*", "Bash | Write"],
        ),
        (["", "Write"], ["*", "write_file"], []),
        # #5922: the hooks doc names these retired; agy never fires them.
        (
            ["Bash", "view_file", "write_to_file", "replace_file_content"],
            ["run_command"],
            ["view_file", "write_to_file", "replace_file_content"],
        ),
    ],
    ids=["all-kept", "one-skipped", "regex-skipped", "all-skipped", "match-all", "retired"],
)
def test_antigravity_untranslatable_matcher_skips_only_its_entry(
    tmp_path: Path, matchers: list[str], kept: list[str], skipped: list[str]
) -> None:
    """R63 (regent 14:42): an unmappable matcher refuses only its own entry, with one
    warning naming package, file, event and matcher (was: the whole install failed)."""
    (tmp_path / ".agents").mkdir()
    hooks_file = tmp_path / ".agents" / "hooks.json"
    hooks_file.write_text('{"mine": {"Stop": []}}', encoding="utf-8")
    package_dir = _seed_matcher_hook_package(tmp_path, {"PreToolUse": matchers})

    with (
        patch("apm_cli.utils.console._rich_warning") as warn,
        patch("apm_cli.integration.hook_command_warnings._rich_warning") as empty_warn,
    ):
        result = HookIntegrator().integrate_hooks_for_target(
            KNOWN_TARGETS["antigravity"], _make_package_info(package_dir, "pkg"), tmp_path
        )

    written = json.loads(hooks_file.read_text(encoding="utf-8"))
    assert written["mine"] == {"Stop": []}
    # A file counts as registered only when one rendered entry survives; a refusal
    # adds no redundant "contributed no entries" warning.
    assert result.hooks_registered == (1 if kept else 0)
    assert not empty_warn.called
    rendered = written.get("apm", {}).get("PreToolUse", [])
    assert [entry["matcher"] for entry in rendered] == kept
    notices = [str(c.args[0]) for c in warn.call_args_list if "Antigravity" in str(c.args[0])]
    assert len(notices) == len(skipped)
    assert all(
        c.kwargs.get("symbol") == "warning"
        for c in warn.call_args_list
        if "Antigravity" in str(c.args[0])
    )  # the visible [!] prefix
    for matcher, notice in zip(skipped, notices, strict=True):
        assert notice.startswith("Hook entry not supported by Antigravity: package 'pkg'")
        assert f"(guard.json) PreToolUse matcher {matcher!r}" in notice
        assert "targets-matrix/#antigravity-hooks" in notice
        assert "remove" not in notice.lower()


def _install_bundle(project: Path, bundle: Path):
    from click.testing import CliRunner

    from apm_cli.cli import cli

    _approve_local_bundle(project, bundle)
    return CliRunner().invoke(cli, ["install", str(bundle), "--target", "antigravity"])


def _audit_ci(project: Path):
    from click.testing import CliRunner

    from apm_cli.cli import cli

    return CliRunner().invoke(cli, ["audit", "--ci"])


def _agy_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    project = tmp_path / "project"
    (project / ".agents").mkdir(parents=True)
    (project / "apm.yml").write_text("name: consumer\nversion: 1.0.0\n", encoding="utf-8")
    monkeypatch.chdir(project)
    return project


def test_antigravity_all_unmappable_fresh_install_writes_no_hooks_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R63 b1: a package whose only entry is unmappable creates no .agents/hooks.json."""
    project = _agy_project(tmp_path, monkeypatch)

    result = _install_bundle(project, _agy_local_bundle(tmp_path / "v1", "NotebookEdit"))

    assert result.exit_code == 0, result.output
    notices = [
        line for line in result.output.splitlines() if "not supported by Antigravity" in line
    ]
    assert len(notices) == 1, result.output
    assert notices[0].lstrip().startswith("[!] "), notices
    assert "contributed no entries" not in result.output
    assert not (project / ".agents" / "hooks.json").exists()
    # No script of a refused entry is deployed or claimed, so ownership stays whole.
    assert not (project / ".agents" / "hooks" / "agy-bundle").exists()
    audit = _audit_ci(project)
    assert audit.exit_code == 0, audit.output


def test_antigravity_all_unmappable_keeps_user_hooks_json_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R63 b2: a user's own hooks.json (indent 1) stays byte-identical."""
    project = _agy_project(tmp_path, monkeypatch)
    hooks_json = project / ".agents" / "hooks.json"
    user = {"mine": {"Stop": [{"type": "command", "command": "./mine.sh"}]}}
    hooks_json.write_text(json.dumps(user, indent=1), encoding="utf-8")
    before = hooks_json.read_bytes()

    result = _install_bundle(project, _agy_local_bundle(tmp_path / "v1", "NotebookEdit"))

    assert result.exit_code == 0, result.output
    assert hooks_json.read_bytes() == before


def test_antigravity_reinstall_with_all_entries_unmappable_retires_the_package_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R63: entries deployed earlier are retired when every new entry is refused;
    APM's emptied "apm" group is removed and the user's own hook names are kept."""
    project = _agy_project(tmp_path, monkeypatch)
    hooks_json = project / ".agents" / "hooks.json"
    hooks_json.write_text(json.dumps({"mine": {"Stop": []}}), encoding="utf-8")
    first = _install_bundle(project, _agy_local_bundle(tmp_path / "v1", "Bash"))
    assert first.exit_code == 0, first.output
    assert json.loads(hooks_json.read_bytes())["apm"]["PreToolUse"][0]["matcher"] == "run_command"

    second = _install_bundle(project, _agy_local_bundle(tmp_path / "v2", "NotebookEdit"))

    assert second.exit_code == 0, second.output
    assert json.loads(hooks_json.read_bytes()) == {"mine": {"Stop": []}}
    # The v1 script is retired with its lock claim, as when a bundle stops shipping hooks.
    assert not (project / ".agents" / "hooks" / "agy-bundle").exists()
    audit = _audit_ci(project)
    assert audit.exit_code == 0, audit.output


def test_antigravity_authored_path_after_a_rewritten_one_is_deployed(tmp_path: Path) -> None:
    """A separator with no whitespace keeps the authored ./ path a reference of its own."""
    (tmp_path / ".agents").mkdir()
    package_dir = tmp_path / "pkg"
    (package_dir / "hooks").mkdir(parents=True)
    (package_dir / "scripts").mkdir()
    (package_dir / "hooks" / "x.sh").write_text("# x\n", encoding="utf-8")
    (package_dir / "scripts" / "check.sh").write_text("# check\n", encoding="utf-8")
    command = "sh ${PLUGIN_ROOT}/hooks/x.sh;./scripts/check.sh"
    hook = {"hooks": {"Stop": [{"type": "command", "command": command}]}}
    (package_dir / "hooks" / "hooks.json").write_text(json.dumps(hook), encoding="utf-8")

    HookIntegrator().integrate_hooks_for_target(
        KNOWN_TARGETS["antigravity"], _make_package_info(package_dir, "pkg"), tmp_path
    )

    written = json.loads((tmp_path / ".agents" / "hooks.json").read_text(encoding="utf-8"))
    deployed = written["apm"]["Stop"][0]["command"]
    assert deployed == "sh ./hooks/pkg/hooks/x.sh;./hooks/pkg/scripts/check.sh"
    assert (tmp_path / ".agents" / "hooks" / "pkg" / "scripts" / "check.sh").is_file()


_USER_COPILOT = '{"version": 1, "hooks": {"Stop": [{"type": "command", "bash": "./mine.sh"}]}}\n'
_USER_AGY = {"mine": {"Stop": [{"type": "command", "command": "./mine.sh"}]}}


def _hook_package(base: Path, matcher: str) -> Path:
    package = base / "pkg"
    (package / ".apm" / "hooks").mkdir(parents=True)
    (package / "scripts").mkdir()
    (package / "apm.yml").write_text("name: pkg\nversion: 1.0.0\n", encoding="utf-8")
    (package / "scripts" / "check.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    entry = {"matcher": matcher, "hooks": [{"type": "command", "command": "./scripts/check.sh"}]}
    hooks = {"hooks": {"PreToolUse": [entry]}}
    (package / ".apm" / "hooks" / "guard.json").write_text(json.dumps(hooks), encoding="utf-8")
    return package


def _zip(bundle: Path) -> str:
    import shutil

    return shutil.make_archive(
        str(bundle.parent / "agy-bundle-1.0.0"), "zip", bundle.parent, "bundle"
    )


@pytest.mark.parametrize(
    "path",
    [
        "install",
        "bundle-zip",
        "reinstall-drops-hooks",
        "all-refused",
        "uninstall",
        "edited-all-refused",
        "edited-partly-refused",
    ],
)
def test_user_hook_files_survive_every_install_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    """A user-authored hook file APM never recorded keeps its bytes on every path.

    Copilot's per-file hook path holds the user's own file before any install, so
    the integrator must skip it; the user's container in the shared Antigravity
    hooks.json must stay as written. Regression: #5590 54d0280c retired a user's
    skipped Copilot file when no hook registered.
    """
    from click.testing import CliRunner

    from apm_cli.cli import cli

    project = _agy_project(tmp_path, monkeypatch)
    (project / ".github" / "hooks").mkdir(parents=True)
    agy = project / ".agents" / "hooks.json"
    agy.write_text(json.dumps(_USER_AGY, indent=1), encoding="utf-8")
    targets = ["--target", "copilot,antigravity"]

    def run(*args: str) -> None:
        result = CliRunner().invoke(cli, [*args])
        assert result.exit_code == 0, result.output

    def bundle(version: str, *matchers: str) -> str:
        built = _agy_local_bundle(tmp_path / version, *matchers)
        _approve_local_bundle(project, built)
        return _zip(built) if path == "bundle-zip" else str(built)

    if path in ("install", "uninstall"):
        user = project / ".github" / "hooks" / "pkg-guard.json"
        user.write_text(_USER_COPILOT, encoding="utf-8")
        package = _hook_package(tmp_path, "Bash")
        run("install", str(package), *targets)
        run("approve", str(package))
        run("install", *targets)
        if path == "uninstall":
            run("uninstall", str(package))
    elif path.startswith("edited-"):
        # APM writes the Copilot file, then the user edits it (as #4634's [edited] cell).
        user = project / ".github" / "hooks" / "agy-bundle-hooks.json"
        run("install", bundle("v1", "Bash"), *targets)
        edited = user.read_text(encoding="utf-8").replace("x.sh", "mine.sh")
        user.write_text(edited, encoding="utf-8")
        refused = ("NotebookEdit",) if path == "edited-all-refused" else ("NotebookEdit", "Read")
        run("install", bundle("v2", *refused), *targets)
        assert user.read_text(encoding="utf-8") == edited
    else:
        user = project / ".github" / "hooks" / "agy-bundle-hooks.json"
        user.write_text(_USER_COPILOT, encoding="utf-8")
        run("install", bundle("v1", "Bash"), *targets)
        if path == "reinstall-drops-hooks":
            run("install", bundle("v2"), *targets)
        elif path == "all-refused":
            run("install", bundle("v2", "NotebookEdit"), *targets)

    if not path.startswith("edited-"):
        assert user.read_text(encoding="utf-8") == _USER_COPILOT
    assert json.loads(agy.read_text(encoding="utf-8"))["mine"] == _USER_AGY["mine"]


def test_cursor_untranslatable_matcher_still_fails_closed(tmp_path: Path) -> None:
    """R63 is Antigravity-only: Cursor keeps refusing a matcher it cannot preserve."""
    from apm_cli.hook_contract import HookContractError

    (tmp_path / ".cursor").mkdir()
    package_dir = _seed_matcher_hook_package(tmp_path, {"PreToolUse": ["NotebookEdit", "Bash"]})

    with pytest.raises(HookContractError, match="Cursor cannot preserve this Claude matcher"):
        HookIntegrator().integrate_hooks_for_target(
            KNOWN_TARGETS["cursor"], _make_package_info(package_dir, "pkg"), tmp_path
        )

    assert not (tmp_path / ".cursor" / "hooks.json").exists()


def test_antigravity_user_scope_hook_paths_stay_absolute(tmp_path: Path) -> None:
    package_dir = _seed_matcher_hook_package(tmp_path, {"PreToolUse": "Bash"})
    deploy_root = tmp_path / "home" / ".gemini" / "config"

    rewritten, _scripts = HookIntegrator()._rewrite_hooks_data(
        json.loads((package_dir / ".apm" / "hooks" / "guard.json").read_text(encoding="utf-8")),
        package_dir,
        "pkg",
        "antigravity",
        hook_file_dir=package_dir / ".apm" / "hooks",
        root_dir=".gemini/config",
        deploy_root=deploy_root,
    )

    command = rewritten["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    assert command == str((deploy_root / ".gemini/config/hooks/pkg/scripts/check.sh").resolve())


def test_antigravity_instructions_included_without_rules_dir(tmp_path: Path) -> None:
    """Without .agents/rules/, instructions appear in AGENTS.md."""
    from apm_cli.utils.yaml_io import dump_yaml

    # Minimal apm.yml so discovery works
    dump_yaml({"name": "test-project", "version": "1.0.0"}, tmp_path / "apm.yml")
    # Create .apm/instructions with a sample instruction
    instr_dir = tmp_path / ".apm" / "instructions"
    instr_dir.mkdir(parents=True)
    (instr_dir / "style.instructions.md").write_text(
        "---\ndescription: Style guide\napplyTo: '**/*.py'\n---\nUse type hints.\n",
        encoding="utf-8",
    )

    from apm_cli.compilation.agents_compiler import AgentsCompiler, CompilationConfig

    compiler = AgentsCompiler(str(tmp_path))
    config = CompilationConfig(target="antigravity", dry_run=False)
    result = compiler.compile(config)
    assert result.success
    agents_md = tmp_path / "AGENTS.md"
    assert agents_md.exists()
    assert "Use type hints." in agents_md.read_text(encoding="utf-8")


def test_antigravity_instructions_skipped_with_populated_rules_dir(tmp_path: Path) -> None:
    """With .agents/rules/ containing .md files, instructions are skipped from AGENTS.md."""
    from apm_cli.utils.yaml_io import dump_yaml

    # Minimal apm.yml so discovery works
    dump_yaml({"name": "test-project", "version": "1.0.0"}, tmp_path / "apm.yml")
    # Create .apm/instructions with a sample instruction
    instr_dir = tmp_path / ".apm" / "instructions"
    instr_dir.mkdir(parents=True)
    (instr_dir / "style.instructions.md").write_text(
        "---\ndescription: Style guide\napplyTo: '**/*.py'\n---\nUse type hints.\n",
        encoding="utf-8",
    )

    rules_dir = tmp_path / ".agents" / "rules"
    rules_dir.mkdir(parents=True)
    (rules_dir / "style.md").write_text(
        "---\ntrigger: glob\nglobs: '**/*.py'\n---\nUse type hints.\n",
        encoding="utf-8",
    )

    from apm_cli.compilation.agents_compiler import AgentsCompiler, CompilationConfig

    compiler = AgentsCompiler(str(tmp_path))
    config = CompilationConfig(target="antigravity", dry_run=False)
    result = compiler.compile(config)
    assert result.success

    # No constitution or other content, so AGENTS.md should not be generated
    agents_md = tmp_path / "AGENTS.md"
    assert not agents_md.exists()


def test_a_declared_antigravity_team_keeps_the_released_rules_dir_skip(tmp_path: Path) -> None:
    """QL v4 (h): a team that declares antigravity (targets: [antigravity]) keeps the
    released skip over a populated .agents/rules/; only a Copilot-only team's AGENTS.md
    follows ruling A's source rule (its rules are not primitives, so nothing is native)."""
    from apm_cli.utils.yaml_io import dump_yaml

    dump_yaml(
        {"name": "test-project", "version": "1.0.0", "targets": ["antigravity"]},
        tmp_path / "apm.yml",
    )
    instr_dir = tmp_path / ".apm" / "instructions"
    instr_dir.mkdir(parents=True)
    (instr_dir / "style.instructions.md").write_text(
        "---\ndescription: Style guide\napplyTo: '**/*.py'\n---\nUse type hints.\n",
        encoding="utf-8",
    )
    rules_dir = tmp_path / ".agents" / "rules"
    rules_dir.mkdir(parents=True)
    (rules_dir / "style.md").write_text(
        "---\ntrigger: glob\nglobs: '**/*.py'\n---\nUse type hints.\n",
        encoding="utf-8",
    )

    from apm_cli.compilation.agents_compiler import AgentsCompiler, CompilationConfig
    from apm_cli.compilation.root_context_protection import team_target_names
    from apm_cli.core.target_detection import get_dedup_rules_dir

    # A [copilot] team's name resolves to the same rules dir as its family shape.
    assert get_dedup_rules_dir("copilot") == get_dedup_rules_dir(frozenset({"vscode"}))
    assert team_target_names(tmp_path) == ("antigravity",)
    result = AgentsCompiler(str(tmp_path)).compile(
        CompilationConfig(target="antigravity", dry_run=False)
    )

    assert result.success, result.errors
    assert not (tmp_path / "AGENTS.md").exists()


def test_antigravity_instructions_not_skipped_with_unrelated_md_file_in_rules_dir(
    tmp_path: Path,
) -> None:
    """With .agents/rules/ containing only unrelated .md files, instructions are NOT skipped from AGENTS.md."""
    from apm_cli.utils.yaml_io import dump_yaml

    # Minimal apm.yml so discovery works
    dump_yaml({"name": "test-project", "version": "1.0.0"}, tmp_path / "apm.yml")
    # Create .apm/instructions with a sample instruction
    instr_dir = tmp_path / ".apm" / "instructions"
    instr_dir.mkdir(parents=True)
    (instr_dir / "style.instructions.md").write_text(
        "---\ndescription: Style guide\napplyTo: '**/*.py'\n---\nUse type hints.\n",
        encoding="utf-8",
    )

    rules_dir = tmp_path / ".agents" / "rules"
    rules_dir.mkdir(parents=True)
    (rules_dir / "unrelated.md").write_text(
        "# Some unrelated rule\n\nManual note.\n",
        encoding="utf-8",
    )

    from apm_cli.compilation.agents_compiler import AgentsCompiler, CompilationConfig

    compiler = AgentsCompiler(str(tmp_path))
    config = CompilationConfig(target="antigravity", dry_run=False)
    result = compiler.compile(config)
    assert result.success

    # Since unrelated.md is not an expected rule file for style.instructions.md,
    # instructions should NOT be skipped, so AGENTS.md should be generated.
    agents_md = tmp_path / "AGENTS.md"
    assert agents_md.exists()
    assert "Use type hints." in agents_md.read_text(encoding="utf-8")
