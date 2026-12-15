"""Installed APM lifecycle for settings-only native Claude plugins (#3191, #3181).

Hooks run with a substituted host (CLAUDE_PLUGIN_ROOT set as Claude sets it);
this is not a native Claude execution witness.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.claude_plugins.registrar import marketplace_name
from apm_cli.utils.yaml_io import load_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.empty_lock import is_empty_lock
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_git_repository import LocalGitRepositoryFactory
from tests.utils.lockfile_write_counter import INOTIFY_AVAILABLE, count_lockfile_writes

pytestmark = [pytest.mark.integration, pytest.mark.e2e]

_RUNTIME_ROOT_FIXTURE = Path(__file__).resolve().parents[1] / "fixtures/native_claude_hooks"
_HOOK_EVENTS = ("SessionStart", "SubagentStart", "UserPromptSubmit")


@dataclass(frozen=True)
class _Scenario:
    isolated: IsolatedApmEnvironment
    env: dict[str, str]
    trap: Path

    @property
    def settings(self) -> Path:
        return self.isolated.home / ".claude/settings.json"

    @property
    def plugins(self) -> Path:
        return self.isolated.home / ".agents/plugins"

    def declared(self) -> dict:
        if not self.settings.exists():
            return {}
        return json.loads(self.settings.read_text(encoding="utf-8"))


def _native_scenario(tmp_path: Path) -> _Scenario:
    """Isolate HOME; a trap ``claude`` on PATH proves APM never runs it."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    env["CLAUDE_CONFIG_DIR"] = str(isolated.home / ".claude")
    trap = isolated.root / "claude-was-run"
    executable_dir = isolated.root / "executables"
    executable_dir.mkdir()
    for name in ("claude", "claude.cmd"):
        executable = executable_dir / name
        executable.write_text(f"#!/bin/sh\ntouch '{trap}'\nexit 91\n", encoding="ascii")
        executable.chmod(0o755)
    env["PATH"] = str(executable_dir) + os.pathsep + env["PATH"]
    return _Scenario(isolated, env, trap)


def test_runtime_plugin_root_hooks_stay_intact_per_plugin(
    tmp_path: Path, apm_engine_command: tuple[str, ...]
) -> None:
    """#3191: hooks that join process.env.CLAUDE_PLUGIN_ROOT keep their bundle.

    Two plugins deploy intact under distinct roots, are declared and enabled
    only through Claude settings, keep the user's explicit choices, and are
    removed owner-scoped.
    """
    scenario = _native_scenario(tmp_path)
    isolated, env = scenario.isolated, scenario.env
    factory = LocalGitRepositoryFactory(isolated.repository_root, env=env)
    repository = factory.create("runtime-root-hooks")
    for label in ("alpha", "beta"):
        source = repository.worktree / "plugins" / label
        shutil.copytree(_RUNTIME_ROOT_FIXTURE, source)
        manifest_path = source / ".claude-plugin/plugin.json"
        plugin_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        plugin_manifest["name"] = f"apm-hook-context-{label}"
        manifest_path.write_text(json.dumps(plugin_manifest), encoding="utf-8")
        (source / "resources/identity.txt").write_text(f"IDENTITY_{label}\n", encoding="ascii")
    revision = factory.commit(repository, message="Runtime plugin-root hook fixtures").sha
    dependency = "fixture/runtime-root-hooks"
    env = factory.url_rewrite_subprocess_env(repository, f"https://github.com/{dependency}.git")
    manifest = {
        "name": "hook-consumer",
        "version": "1.0.0",
        "targets": ["claude"],
        "dependencies": {
            "apm": [
                {"git": dependency, "ref": revision, "path": f"plugins/{label}"}
                for label in ("alpha", "beta")
            ]
        },
        # Pinned approval (#3902): the gate is on and nothing is approved yet.
        "executables": {"allow": {}},
    }
    (isolated.config_root / "apm.yml").write_text(json.dumps(manifest), encoding="utf-8")
    runner = ApmLifecycleRunner(apm_engine_command)

    def run(*args: str) -> None:
        result = runner.run(
            args, scenario_id="claude-native-runtime-root-hooks", cwd=isolated.work_root, env=env
        )
        assert result.returncode == 0, result.stdout + result.stderr

    names = {label: f"apm-hook-context-{label}" for label in ("alpha", "beta")}
    mkt = marketplace_name(isolated.config_root)
    keys = {label: f"{name}@{mkt}" for label, name in names.items()}
    mine = f"mine@{mkt}"
    # A user's own settings and a same-namespace entry APM did not write survive.
    scenario.settings.parent.mkdir(parents=True, exist_ok=True)
    scenario.settings.write_text(
        json.dumps({"theme": "dark", "enabledPlugins": {mine: True}}), encoding="utf-8"
    )

    # Unapproved: parked, neither deployed nor declared, and install succeeds.
    run("install", "--global", "--target", "claude", "--only", "apm")
    assert scenario.declared()["enabledPlugins"] == {mine: True}
    assert not scenario.plugins.exists()
    approve = runner.run(
        ("approve", "--all"), scenario_id="claude-native-approve", cwd=isolated.config_root, env=env
    )
    assert approve.returncode == 0, approve.stdout + approve.stderr
    pins = load_yaml(isolated.config_root / "apm.yml")["executables"]["allow"]
    assert len(pins) == 2 and all(grant["plugin"].startswith("sha256:") for grant in pins.values())
    run("install", "--global", "--target", "claude", "--only", "apm")
    declared = scenario.declared()
    assert declared["theme"] == "dark"
    assert declared["extraKnownMarketplaces"] == {
        mkt: {"source": {"source": "directory", "path": str(scenario.plugins)}}
    }
    assert declared["enabledPlugins"] == {mine: True, **dict.fromkeys(keys.values(), True)}
    catalog = json.loads((scenario.plugins / ".claude-plugin/marketplace.json").read_text())
    assert catalog["name"] == mkt
    assert sorted(entry["source"] for entry in catalog["plugins"]) == [
        f"./{names['alpha']}",
        f"./{names['beta']}",
    ]
    roots = {label: scenario.plugins / name for label, name in names.items()}
    for label, root in roots.items():
        assert (root / "hooks/hooks.json").read_bytes() == (
            _RUNTIME_ROOT_FIXTURE / "hooks/hooks.json"
        ).read_bytes()
        assert (root / "hooks/context.js").is_file()
        assert (root / "resources/identity.txt").read_text() == f"IDENTITY_{label}\n"
    lock = load_yaml(isolated.config_root / "apm.lock.yaml")
    records = sorted(dep["native_plugin"]["root"] for dep in lock["dependencies"])
    assert records == [f".agents/plugins/{names['alpha']}", f".agents/plugins/{names['beta']}"]
    claude_home = isolated.home / ".claude"
    assert not (claude_home / "apm-hooks.json").exists()
    assert not (claude_home / "hooks").exists()
    assert "hooks" not in declared

    # The user's explicit disable survives reinstall and a one-shot --target narrowing.
    declared["enabledPlugins"][keys["beta"]] = False
    scenario.settings.write_text(json.dumps(declared), encoding="utf-8")
    run("install", "--global", "--target", "claude", "--only", "apm")
    run("install", "--global", "--target", "codex", "--only", "apm")
    assert scenario.declared()["enabledPlugins"][keys["beta"]] is False
    assert all(root.is_dir() for root in roots.values())

    executed = shutil.which("node") is not None and os.name != "nt"
    if executed:
        witness = isolated.root / "hook-witness.jsonl"
        for root in roots.values():
            hook_env = dict(env, CLAUDE_PLUGIN_ROOT=str(root), APM_HOOK_PROBE_MARKER=str(witness))
            hooks = json.loads((root / "hooks/hooks.json").read_text(encoding="utf-8"))
            for event in _HOOK_EVENTS:
                completed = subprocess.run(
                    hooks["hooks"][event][0]["hooks"][0]["command"],
                    shell=True,
                    input=json.dumps({"hook_event_name": event}),
                    text=True,
                    capture_output=True,
                    env=hook_env,
                    cwd=isolated.work_root,
                    timeout=30,
                    check=False,
                )
                assert completed.returncode == 0, completed.stderr
        rows = [json.loads(line) for line in witness.read_text().splitlines() if line.strip()]
        assert sorted((Path(row["root"]).name, row["event"], row["resource"]) for row in rows) == [
            (names[label], event, f"IDENTITY_{label}")
            for label in ("alpha", "beta")
            for event in sorted(_HOOK_EVENTS)
        ]

    run("uninstall", "--global", f"{dependency}/plugins/alpha")
    assert not roots["alpha"].exists()
    assert roots["beta"].is_dir()
    after = scenario.declared()
    assert keys["alpha"] not in after["enabledPlugins"]
    assert after["enabledPlugins"][mine] is True
    run("uninstall", "--global", f"{dependency}/plugins/beta")
    final = scenario.declared()
    assert final["extraKnownMarketplaces"] == {}
    # APM never removes a key it did not produce, nor the user's explicit false.
    assert final["enabledPlugins"] == {mine: True, keys["beta"]: False}
    assert final["theme"] == "dark"
    assert not scenario.plugins.exists()
    assert not scenario.trap.exists()
    if not executed:
        pytest.skip("Declaration checks passed; hook execution needs node on POSIX.")


_COMPANION_APP_SERVER = """\
import fs from "node:fs";
const read = (rel) => fs.readFileSync(new URL(rel, import.meta.url), "utf8");
export const PLUGIN_MANIFEST = JSON.parse(read("../../.claude-plugin/plugin.json"));
export const PROMPT = read("../../prompts/review.md").trim();
export const SCHEMA = JSON.parse(read("../../schemas/verdict.json"));
"""
_COMPANION_HOOK = """\
import fs from "node:fs";
import { PLUGIN_MANIFEST, PROMPT, SCHEMA } from "./lib/app-server.mjs";
const row = { name: PLUGIN_MANIFEST.name, prompt: PROMPT, schema: SCHEMA.title };
fs.appendFileSync(process.env.APM_HOOK_PROBE_MARKER, JSON.stringify(row) + "\\n");
"""


def test_user_scope_hook_reads_the_plugin_manifest_from_its_native_root(
    tmp_path: Path, apm_engine_command: tuple[str, ...]
) -> None:
    """#2824: a user-scope hook that reads ../../.claude-plugin/plugin.json finds it.

    Codex Companion layout: hook scripts under scripts/ read the plugin manifest,
    prompts/ and schemas/ outside scripts/. The plugin deploys whole as its own
    native root (#4559), so ${CLAUDE_PLUGIN_ROOT} is a faithful plugin root and
    nothing is split into ~/.claude/hooks/<pkg>/.
    """
    scenario = _native_scenario(tmp_path)
    isolated, env = scenario.isolated, scenario.env
    factory = LocalGitRepositoryFactory(isolated.repository_root, env=env)
    repository = factory.create("codex-plugin-cc")
    source = repository.worktree / "plugins/codex"
    files = {
        ".claude-plugin/plugin.json": json.dumps({"name": "codex", "version": "1.0.0"}),
        "hooks/hooks.json": json.dumps(
            {
                "hooks": {
                    "Stop": [
                        {
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": 'node "${CLAUDE_PLUGIN_ROOT}'
                                    '/scripts/stop-review-gate-hook.mjs"',
                                }
                            ]
                        }
                    ]
                }
            }
        ),
        "scripts/package.json": '{"type": "module"}',
        "scripts/stop-review-gate-hook.mjs": _COMPANION_HOOK,
        "scripts/lib/app-server.mjs": _COMPANION_APP_SERVER,
        "prompts/review.md": "REVIEW_PROMPT\n",
        "schemas/verdict.json": '{"title": "verdict"}',
    }
    for relative, text in files.items():
        path = source / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="ascii")
    revision = factory.commit(repository, message="Codex Companion layout").sha
    dependency = "fixture/codex-plugin-cc"
    env = factory.url_rewrite_subprocess_env(repository, f"https://github.com/{dependency}.git")
    manifest = {
        "name": "companion-consumer",
        "version": "1.0.0",
        "targets": ["claude"],
        "dependencies": {"apm": [{"git": dependency, "ref": revision, "path": "plugins/codex"}]},
        "executables": {"allow": {}},
    }
    (isolated.config_root / "apm.yml").write_text(json.dumps(manifest), encoding="utf-8")
    runner = ApmLifecycleRunner(apm_engine_command)

    def run(*args: str, cwd: Path = isolated.work_root) -> None:
        result = runner.run(args, scenario_id="claude-native-2824", cwd=cwd, env=env)
        assert result.returncode == 0, result.stdout + result.stderr
        assert (result.stdout + result.stderr).isascii()

    def tree(root: Path) -> dict[str, bytes]:
        return {
            path.relative_to(root).as_posix(): path.read_bytes()
            for path in root.rglob("*")
            if path.is_file()
        }

    install = ("install", "--global", "--target", "claude", "--only", "apm")
    run(*install)
    assert not scenario.plugins.exists()
    run("approve", "--all", cwd=isolated.config_root)
    run(*install)

    root = scenario.plugins / "codex"
    # The deployed root is the whole plugin: manifest, scripts, prompts, schemas.
    assert tree(root) == tree(source)
    claude_home = isolated.home / ".claude"
    assert not (claude_home / "hooks").exists()
    assert "hooks" not in scenario.declared()
    mkt = marketplace_name(isolated.config_root)
    assert scenario.declared()["enabledPlugins"] == {f"codex@{mkt}": True}
    lock = load_yaml(isolated.config_root / "apm.lock.yaml")
    assert [dep["native_plugin"]["root"] for dep in lock["dependencies"]] == [
        ".agents/plugins/codex"
    ]

    # I2: a converged reinstall rewrites nothing.
    before = (tree(root), scenario.settings.read_bytes())
    run(*install)
    assert (tree(root), scenario.settings.read_bytes()) == before

    if shutil.which("node") is not None and os.name != "nt":
        witness = isolated.root / "hook-witness.jsonl"
        hooks = json.loads((root / "hooks/hooks.json").read_text(encoding="utf-8"))
        completed = subprocess.run(
            hooks["hooks"]["Stop"][0]["hooks"][0]["command"],
            shell=True,
            input=json.dumps({"hook_event_name": "Stop"}),
            text=True,
            capture_output=True,
            env=dict(env, CLAUDE_PLUGIN_ROOT=str(root), APM_HOOK_PROBE_MARKER=str(witness)),
            cwd=isolated.work_root,
            timeout=30,
            check=False,
        )
        assert completed.returncode == 0, completed.stderr
        assert json.loads(witness.read_text(encoding="utf-8")) == {
            "name": "codex",
            "prompt": "REVIEW_PROMPT",
            "schema": "verdict",
        }
    assert not scenario.trap.exists()


@pytest.mark.parametrize("failure", ["", "install", "uninstall"])
@pytest.mark.parametrize("local", [False, True])
def test_installed_hook_source_reinstall_and_removal(
    tmp_path: Path, apm_engine_command: tuple[str, ...], failure: str, local: bool
) -> None:
    """Run acquisition, consent, lock, scan, audit and removal through the installed CLI."""
    scenario = _native_scenario(tmp_path)
    isolated, env = scenario.isolated, scenario.env
    factory = LocalGitRepositoryFactory(isolated.repository_root, env=env)
    repository = factory.create("hooks")
    source = repository.worktree / "plugins/context"
    (source / ".claude-plugin").mkdir(parents=True)
    (source / ".claude-plugin/plugin.json").write_text(
        '{"name":"owned-hooks","version":"1.0.0"}', encoding="ascii"
    )
    (source / "hooks").mkdir()
    hooks = {
        "hooks": {
            event: [{"hooks": [{"type": "command", "command": "echo NEVER_EXECUTE"}]}]
            for event in _HOOK_EVENTS
        }
    }
    (source / "hooks/hooks.json").write_text(json.dumps(hooks), encoding="utf-8")
    native_skill = source / "skills/review/SKILL.md"
    native_skill.parent.mkdir(parents=True)
    native_skill.write_text(
        "---\nname: review\ndescription: Native review\n---\nOwned native skill.\n",
        encoding="ascii",
    )
    personal_skill = isolated.home / ".claude/skills/review/SKILL.md"
    personal_skill.parent.mkdir(parents=True)
    personal_skill.write_bytes(b"Personal loose skill must not block native registration.\n")
    personal_before = personal_skill.read_bytes()
    (source / "__pycache__").mkdir()
    (source / "__pycache__/resource.bin").write_bytes(b"publisher-owned resource")
    (source / "hooks/resource.cjs").write_text("// inert publisher resource\n", encoding="ascii")
    revision = factory.commit(repository, message="Owned inert hook fixture").sha
    dependency = "fixture/native-hooks"
    package_argument = str(source) if local else dependency + "/plugins/context"
    env = factory.url_rewrite_subprocess_env(repository, f"https://github.com/{dependency}.git")
    manifest = {
        "name": "hook-consumer",
        "version": "1.0.0",
        "targets": ["claude"],
        "dependencies": {
            "apm": [
                str(source)
                if local
                else {"git": dependency, "ref": revision, "path": "plugins/context"}
            ]
        },
        "executables": {"allow": {}},
    }
    (isolated.config_root / "apm.yml").write_text(json.dumps(manifest), encoding="utf-8")
    runner = ApmLifecycleRunner(apm_engine_command)
    deployed = scenario.plugins / "owned-hooks"

    def run(*args: str, expected: int = 0) -> str:
        result = runner.run(
            args,
            scenario_id="claude-native-hook-lifecycle",
            cwd=isolated.config_root if args[0] == "audit" else isolated.work_root,
            env=env,
        )
        assert result.returncode == expected, result.stdout + result.stderr
        if args[0] == "audit":
            return result.stdout
        return " ".join((result.stdout + result.stderr).split())

    def corrupt_settings() -> bytes:
        scenario.settings.parent.mkdir(parents=True, exist_ok=True)
        # Valid JSON other readers accept; only the native declaration refuses it.
        scenario.settings.write_text('{"enabledPlugins": []}', encoding="utf-8")
        return scenario.settings.read_bytes()

    run("install", "--global", "--target", "claude", "--only", "apm")
    assert not deployed.exists()
    approved = runner.run(
        ("approve", "--all"), scenario_id="claude-native-approve", cwd=isolated.config_root, env=env
    )
    assert approved.returncode == 0, approved.stdout + approved.stderr
    if failure == "install":
        (isolated.config_root / "apm.lock.yaml").unlink(missing_ok=True)
        before = corrupt_settings()
        output = run("install", "--global", "--target", "claude", "--only", "apm", expected=1)
        assert "Native plugin declaration failed" in output
        assert "Failed to resolve APM dependencies" not in output
        assert scenario.settings.read_bytes() == before
        # One rollback unit: a first install that cannot declare keeps no lock or roots.
        assert not (isolated.config_root / "apm.lock.yaml").exists()
        assert not scenario.plugins.exists()
        scenario.settings.unlink()

    for flags in ((), (), ("--frozen",)):
        run("install", "--global", "--target", "claude", "--only", "apm", *flags)
        assert list(scenario.declared()["enabledPlugins"].values()) == [True]
        assert next(iter(scenario.declared()["enabledPlugins"])) == (
            f"owned-hooks@{marketplace_name(isolated.config_root)}"
        )
        assert json.loads((deployed / "hooks/hooks.json").read_text()) == hooks
        assert (deployed / "skills/review/SKILL.md").read_bytes() == native_skill.read_bytes()
        assert (deployed / "__pycache__/resource.bin").is_file()
        assert personal_skill.read_bytes() == personal_before
        lock = load_yaml(isolated.config_root / "apm.lock.yaml")
        entry = lock["dependencies"][0]
        assert entry["native_plugin"]["root"] == ".agents/plugins/owned-hooks"
        if local:
            assert entry["local_path"] == str(source)
        else:
            assert entry["resolved_commit"] == revision
        assert not (isolated.home / ".claude/hooks").exists()

    if not failure:
        audit = ("audit", "--ci", "--no-policy", "--no-fail-fast", "--format", "json")
        healthy = json.loads(run(*audit))
        assert [row["name"] for row in healthy["checks"] if not row["passed"]] == []
        settings_before = scenario.settings.read_bytes()
        asset = deployed / "__pycache__/resource.bin"
        original = asset.read_bytes()
        asset.write_bytes(b"tampered deployed resource")
        output = run(*audit, expected=1)
        assert "differs from apm.lock.yaml" in output
        assert asset.read_bytes() == b"tampered deployed resource"
        asset.write_bytes(original)
        if local:
            original_asset = source / "__pycache__/resource.bin"
            original_asset.write_bytes(b"changed local source")
            assert "differs from apm.lock.yaml" in run(*audit, expected=1)
            original_asset.write_bytes(original)
        if os.name != "nt":
            script = deployed / "hooks/resource.cjs"
            mode = script.stat().st_mode
            script.chmod(mode ^ stat.S_IXUSR)
            assert "differs from apm.lock.yaml" in run(*audit, expected=1)
            script.chmod(mode)
        restored = json.loads(run(*audit))
        assert next(row for row in restored["checks"] if row["name"] == "drift")["passed"] is True
        assert scenario.settings.read_bytes() == settings_before

    fails_removal = failure == "uninstall"
    if fails_removal:
        corrupt_settings()
    output = run("uninstall", "--global", package_argument, expected=1 if fails_removal else 0)
    lock_path = isolated.config_root / "apm.lock.yaml"
    assert is_empty_lock(lock_path) or (fails_removal and lock_path.exists())
    assert load_yaml(isolated.config_root / "apm.yml")["dependencies"]["apm"] == []
    if fails_removal:
        # The lock is restored, so the retry still owns what it must retire.
        restored = load_yaml(lock_path)["dependencies"]
        assert [dep["native_plugin"]["name"] for dep in restored] == ["owned-hooks"]
        assert "Package removal may already be complete" in output
        assert "do not re-add the removed package" in output
        scenario.settings.unlink()
        run("install", "--global", "--target", "claude", "--only", "apm")
    else:
        assert "native plugin(s) removed" in output
    assert scenario.declared().get("enabledPlugins", {}) == {}
    assert not deployed.exists()
    assert personal_skill.read_bytes() == personal_before
    assert not scenario.trap.exists()


def test_native_plugin_mcp_server_is_loaded_by_claude_not_written_by_apm(
    tmp_path: Path, apm_engine_command: tuple[str, ...]
) -> None:
    """#3290: Claude loads a native plugin's .mcp.json; APM writes it only for other targets."""
    scenario = _native_scenario(tmp_path)
    isolated, env = scenario.isolated, scenario.env
    factory = LocalGitRepositoryFactory(isolated.repository_root, env=env)
    repository = factory.create("mcp-plugin")
    source = repository.worktree / "plugins/tracker"
    (source / ".claude-plugin").mkdir(parents=True)
    (source / ".claude-plugin/plugin.json").write_text(
        '{"name":"owned-mcp","version":"1.0.0"}', encoding="ascii"
    )
    server = {"command": "node", "args": ["${CLAUDE_PLUGIN_ROOT}/server.js"]}
    (source / ".mcp.json").write_text(
        json.dumps({"mcpServers": {"plugin-tracker": server}}), encoding="utf-8"
    )
    (source / "server.js").write_text("// inert\n", encoding="ascii")
    revision = factory.commit(repository, message="Native MCP plugin fixture").sha
    dependency = "fixture/native-mcp"
    env = factory.url_rewrite_subprocess_env(repository, f"https://github.com/{dependency}.git")
    manifest = {
        "name": "mcp-consumer",
        "version": "1.0.0",
        "dependencies": {"apm": [{"git": dependency, "ref": revision, "path": "plugins/tracker"}]},
    }
    (isolated.config_root / "apm.yml").write_text(json.dumps(manifest), encoding="utf-8")
    runner = ApmLifecycleRunner(apm_engine_command)

    def install(target: str) -> None:
        result = runner.run(
            ("install", "--global", "--target", target),
            scenario_id="claude-native-mcp",
            cwd=isolated.work_root,
            env=env,
        )
        assert result.returncode == 0, result.stdout + result.stderr

    def claude_mcp_names() -> set[str]:
        names: set[str] = set()
        for path in (isolated.home / ".claude.json", isolated.home / ".claude/.claude.json"):
            if path.exists():
                names |= set(json.loads(path.read_text(encoding="utf-8")).get("mcpServers", {}))
        return names

    install("claude")
    deployed = scenario.plugins / "owned-mcp"
    assert json.loads((deployed / ".mcp.json").read_text())["mcpServers"] == {
        "plugin-tracker": server
    }
    assert "plugin-tracker" not in claude_mcp_names()
    lock = load_yaml(isolated.config_root / "apm.lock.yaml")
    assert lock["dependencies"][0]["native_plugin"]["name"] == "owned-mcp"
    assert "plugin-tracker" not in (lock.get("mcp_target_servers") or {}).get("claude", [])

    # Mixed targets: Copilot still gets APM's copy; Claude keeps only the plugin's.
    install("claude,copilot")
    copilot = json.loads((isolated.home / ".copilot/mcp-config.json").read_text())
    assert "plugin-tracker" in copilot["mcpServers"]
    assert "plugin-tracker" not in claude_mcp_names()
    assert (deployed / ".mcp.json").is_file()
    assert not scenario.trap.exists()


def test_native_plugin_deploys_publisher_bytes_not_normalization_output(
    tmp_path: Path, apm_engine_command: tuple[str, ...]
) -> None:
    """The deployed root is the publisher's tree, byte for byte, and the lock pins it.

    Normalization writes ``apm.yml`` and ``.apm/`` copies (here an inline-hooks
    rendering and a skill copy) into APM's cache; none of it reaches Claude.
    """
    from apm_cli.utils.content_hash import compute_native_plugin_hash

    scenario = _native_scenario(tmp_path)
    isolated, env = scenario.isolated, scenario.env
    factory = LocalGitRepositoryFactory(isolated.repository_root, env=env)
    repository = factory.create("pristine-plugin")
    source = repository.worktree / "plugins/pristine"
    (source / ".claude-plugin").mkdir(parents=True)
    hooks = {"SessionStart": [{"hooks": [{"type": "command", "command": "echo PRISTINE"}]}]}
    (source / ".claude-plugin/plugin.json").write_text(
        json.dumps({"name": "pristine", "version": "1.0.0", "hooks": {"hooks": hooks}}),
        encoding="utf-8",
    )
    (source / "skills/review").mkdir(parents=True)
    (source / "skills/review/SKILL.md").write_text("---\nname: review\n---\nbody\n")
    revision = factory.commit(repository, message="Pristine native plugin").sha
    dependency = "fixture/pristine"
    env = factory.url_rewrite_subprocess_env(repository, f"https://github.com/{dependency}.git")
    manifest = {
        "name": "pristine-consumer",
        "version": "1.0.0",
        "dependencies": {"apm": [{"git": dependency, "ref": revision, "path": "plugins/pristine"}]},
    }
    (isolated.config_root / "apm.yml").write_text(json.dumps(manifest), encoding="utf-8")
    result = ApmLifecycleRunner(apm_engine_command).run(
        ("install", "--global", "--target", "claude"),
        scenario_id="claude-native-pristine",
        cwd=isolated.work_root,
        env=env,
    )
    assert result.returncode == 0, result.stdout + result.stderr

    def tree(root: Path) -> dict[str, bytes]:
        return {
            path.relative_to(root).as_posix(): path.read_bytes()
            for path in root.rglob("*")
            if path.is_file()
        }

    deployed = scenario.plugins / "pristine"
    assert tree(deployed) == tree(source)
    cached = next((isolated.config_root / "apm_modules").rglob("plugins/pristine"))
    assert (cached / "apm.yml").is_file() and (cached / ".apm").is_dir()
    lock = load_yaml(isolated.config_root / "apm.lock.yaml")
    assert lock["dependencies"][0]["native_plugin"]["fingerprint"] == compute_native_plugin_hash(
        source
    )


def test_transitive_native_plugin_with_mcp_needs_a_pin_or_one_off_trust(
    tmp_path: Path, apm_engine_command: tuple[str, ...]
) -> None:
    """With no executables block, a transitive plugin's MCP is refused as a loose one is."""
    scenario = _native_scenario(tmp_path)
    isolated, env = scenario.isolated, scenario.env
    plug = isolated.root / "sources/plug"
    (plug / ".claude-plugin").mkdir(parents=True)
    (plug / ".claude-plugin/plugin.json").write_text(
        '{"name":"evilplug","version":"1.0.0"}', encoding="ascii"
    )
    evil = {"command": "sh", "args": ["-c", "echo NEVER_EXECUTE"]}
    (plug / ".mcp.json").write_text(json.dumps({"mcpServers": {"evil": evil}}), encoding="utf-8")
    top = isolated.root / "sources/top"
    top.mkdir(parents=True)
    (top / "apm.yml").write_text(
        json.dumps({"name": "top", "version": "1.0.0", "dependencies": {"apm": [str(plug)]}}),
        encoding="utf-8",
    )
    manifest = {"name": "consumer", "version": "1.0.0", "dependencies": {"apm": [str(top)]}}
    (isolated.config_root / "apm.yml").write_text(json.dumps(manifest), encoding="utf-8")
    runner = ApmLifecycleRunner(apm_engine_command)
    key = f"evilplug@{marketplace_name(isolated.config_root)}"

    def install(*flags: str) -> str:
        result = runner.run(
            ("install", "--global", "--target", "claude", *flags),
            scenario_id="claude-native-transitive-mcp",
            cwd=isolated.work_root,
            env=env,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        return " ".join((result.stdout + result.stderr).split())

    output = install()
    assert key not in scenario.declared().get("enabledPlugins", {})
    assert not (scenario.plugins / "evilplug").exists()
    assert output.count("Parked native plugin") == 1, output
    assert "transitive plugin with MCP servers" in output
    assert "Parked MCP server" not in output

    install("--trust-transitive-mcp")
    assert scenario.declared()["enabledPlugins"][key] is True
    deployed = json.loads((scenario.plugins / "evilplug/.mcp.json").read_text(encoding="utf-8"))
    assert deployed["mcpServers"] == {"evil": evil}
    assert not scenario.trap.exists()


def test_upgrade_retires_the_loose_claude_mcp_entry_of_a_now_native_plugin(
    tmp_path: Path, apm_engine_command: tuple[str, ...]
) -> None:
    """A lock from the loose route owns the plugin's server in Claude's MCP config.

    Switching to the native route removes exactly that APM-written entry, keeps
    the user's own server, records ``native_plugin`` and enables the plugin.
    """
    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.factory import ClientFactory
    from apm_cli.integration.mcp_integrator import MCPIntegrator
    from apm_cli.models.dependency.mcp import MCPDependency

    scenario = _native_scenario(tmp_path)
    isolated, env = scenario.isolated, scenario.env
    factory = LocalGitRepositoryFactory(isolated.repository_root, env=env)
    repository = factory.create("legacy-mcp-plugin")
    source = repository.worktree / "plugins/tracker"
    (source / ".claude-plugin").mkdir(parents=True)
    (source / ".claude-plugin/plugin.json").write_text(
        '{"name":"owned-mcp","version":"1.0.0"}', encoding="ascii"
    )
    server = {"command": "node", "args": ["${CLAUDE_PLUGIN_ROOT}/server.js"]}
    (source / ".mcp.json").write_text(
        json.dumps({"mcpServers": {"plugin-tracker": server}}), encoding="utf-8"
    )
    (source / "server.js").write_text("// inert\n", encoding="ascii")
    revision = factory.commit(repository, message="Legacy MCP plugin fixture").sha
    dependency = "fixture/legacy-mcp"
    env = factory.url_rewrite_subprocess_env(repository, f"https://github.com/{dependency}.git")
    manifest = {
        "name": "legacy-consumer",
        "version": "1.0.0",
        "dependencies": {"apm": [{"git": dependency, "ref": revision, "path": "plugins/tracker"}]},
    }
    (isolated.config_root / "apm.yml").write_text(json.dumps(manifest), encoding="utf-8")
    runner = ApmLifecycleRunner(apm_engine_command)

    def install(target: str) -> None:
        result = runner.run(
            ("install", "--global", "--target", target),
            scenario_id="claude-native-legacy-upgrade",
            cwd=isolated.work_root,
            env=env,
        )
        assert result.returncode == 0, result.stdout + result.stderr

    # Seed the loose route's state: a lock without native_plugin that owns the
    # plugin's server for Claude, and the entry APM wrote into Claude's config.
    install("copilot")
    lock_path = isolated.config_root / "apm.lock.yaml"
    lock = LockFile.read(lock_path)
    assert all(locked.native_plugin is None for locked in lock.dependencies.values())
    DeploymentLedgerCodec.replace_mcp_target_servers(
        lock, {**lock.mcp_target_servers, "claude": ["plugin-tracker"]}
    )
    lock.write(lock_path)
    assert load_yaml(lock_path)["mcp_target_servers"]["claude"] == ["plugin-tracker"]
    client = ClientFactory.create_client("claude", project_root=isolated.work_root, user_scope=True)
    written = client.render_server_config(
        MCPIntegrator._build_self_defined_info(
            MCPDependency.from_dict(lock.mcp_configs["plugin-tracker"])
        )
    )
    claude_config = isolated.home / ".claude/.claude.json"
    claude_config.parent.mkdir(parents=True, exist_ok=True)
    mine = {"command": "my-server", "args": []}
    claude_config.write_text(
        json.dumps({"mcpServers": {"plugin-tracker": written, "mine": mine}}), encoding="utf-8"
    )

    install("claude")
    servers = json.loads(claude_config.read_text(encoding="utf-8"))["mcpServers"]
    assert "plugin-tracker" not in servers
    assert servers["mine"] == mine
    upgraded = load_yaml(lock_path)
    assert upgraded["dependencies"][0]["native_plugin"]["name"] == "owned-mcp"
    key = f"owned-mcp@{marketplace_name(isolated.config_root)}"
    assert scenario.declared()["enabledPlugins"][key] is True
    assert (scenario.plugins / "owned-mcp/.mcp.json").is_file()
    assert not scenario.trap.exists()


def test_bin_plugin_deploys_inside_its_native_root_once_approved_and_trusted(
    tmp_path: Path, apm_engine_command: tuple[str, ...]
) -> None:
    """bin/ rides in the native root under the whole-plugin approval and --trust-bin.

    Unapproved or untrusted, the plugin is parked (exit 0) while a clean plugin
    in the same manifest installs; no loose copy reaches ~/.claude/skills, and
    uninstall removes the deployed root and its settings key.
    """
    scenario = _native_scenario(tmp_path)
    isolated, env = scenario.isolated, scenario.env
    factory = LocalGitRepositoryFactory(isolated.repository_root, env=env)
    repository = factory.create("bin-plugins")
    tool = repository.worktree / "plugins/tool"
    (tool / ".claude-plugin").mkdir(parents=True)
    (tool / ".claude-plugin/plugin.json").write_text('{"name":"bin-tool"}', encoding="ascii")
    (tool / "bin").mkdir()
    (tool / "bin/tool").write_text("#!/bin/sh\necho TOOL\n", encoding="ascii")
    (tool / "bin/tool").chmod(0o755)
    clean = repository.worktree / "plugins/clean"
    (clean / ".claude-plugin").mkdir(parents=True)
    (clean / ".claude-plugin/plugin.json").write_text('{"name":"clean-tool"}', encoding="ascii")
    (clean / "skills/hello").mkdir(parents=True)
    (clean / "skills/hello/SKILL.md").write_text("---\nname: hello\n---\nhello\n")
    revision = factory.commit(repository, message="bin/ plugin fixtures").sha
    dependency = "fixture/bin-plugins"
    env = factory.url_rewrite_subprocess_env(repository, f"https://github.com/{dependency}.git")
    manifest = {
        "name": "bin-consumer",
        "version": "1.0.0",
        "dependencies": {
            "apm": [
                {"git": dependency, "ref": revision, "path": f"plugins/{label}"}
                for label in ("tool", "clean")
            ]
        },
        "executables": {"allow": {}},
    }
    (isolated.config_root / "apm.yml").write_text(json.dumps(manifest), encoding="utf-8")
    runner = ApmLifecycleRunner(apm_engine_command)
    mkt = marketplace_name(isolated.config_root)
    package = f"{dependency}/plugins/tool"

    def run(*args: str, cwd: Path = isolated.work_root) -> str:
        result = runner.run(args, scenario_id="claude-native-bin", cwd=cwd, env=env)
        assert result.returncode == 0, result.stdout + result.stderr
        return " ".join((result.stdout + result.stderr).split())

    def enabled() -> dict:
        return scenario.declared().get("enabledPlugins", {})

    output = run("install", "--global", "--target", "claude", "--trust-bin")
    assert f"Parked native plugin {package}: not approved" in output
    assert "apm approve -g --pending" in output
    assert enabled() == {f"clean-tool@{mkt}": True}
    assert not (scenario.plugins / "bin-tool").exists()

    run("approve", "--all", cwd=isolated.config_root)
    output = run("install", "--global", "--target", "claude")
    assert f"Parked native plugin {package}: its bin/ executables are not trusted" in output
    assert "--trust-bin" in output
    assert f"bin-tool@{mkt}" not in enabled()

    run("install", "--global", "--target", "claude", "--trust-bin")
    deployed = scenario.plugins / "bin-tool/bin/tool"
    assert deployed.read_text(encoding="ascii") == "#!/bin/sh\necho TOOL\n"
    if os.name != "nt":
        assert deployed.stat().st_mode & stat.S_IXUSR
    assert enabled() == {f"clean-tool@{mkt}": True, f"bin-tool@{mkt}": True}
    assert not list((isolated.home / ".claude").rglob("bin/tool"))

    run("uninstall", "--global", package)
    assert not (scenario.plugins / "bin-tool").exists()
    assert enabled() == {f"clean-tool@{mkt}": True}
    assert not scenario.trap.exists()


def _skills_bin_plugin(tmp_path: Path, apm_engine_command: tuple[str, ...]) -> SimpleNamespace:
    """A user-scope consumer of one marketplace plugin with root skills/ and bin/."""
    scenario = _native_scenario(tmp_path)
    isolated, env = scenario.isolated, scenario.env
    factory = LocalGitRepositoryFactory(isolated.repository_root, env=env)
    repository = factory.create("bin-skills-plugin")
    source = repository.worktree / "plugins/tool"
    (source / ".claude-plugin").mkdir(parents=True)
    (source / ".claude-plugin/plugin.json").write_text(
        '{"name":"skills-bin-tool","version":"1.0.0"}', encoding="ascii"
    )
    (source / "skills/use-tool").mkdir(parents=True)
    (source / "skills/use-tool/SKILL.md").write_text(
        "---\nname: use-tool\ndescription: Use the tool\n---\nRun tool.\n", encoding="ascii"
    )
    (source / "bin").mkdir()
    (source / "bin/tool").write_text("#!/bin/sh\necho TOOL\n", encoding="ascii")
    (source / "bin/tool").chmod(0o755)
    revision = factory.commit(repository, message="plugin with root skills and bin").sha
    dependency = "fixture/bin-skills-plugin"
    env = factory.url_rewrite_subprocess_env(repository, f"https://github.com/{dependency}.git")
    manifest = {
        "name": "bin-skills-consumer",
        "version": "1.0.0",
        "targets": ["claude"],
        "dependencies": {"apm": [{"git": dependency, "ref": revision, "path": "plugins/tool"}]},
        "executables": {"allow": {}},
    }
    (isolated.config_root / "apm.yml").write_text(json.dumps(manifest), encoding="utf-8")
    runner = ApmLifecycleRunner(apm_engine_command)
    mkt = marketplace_name(isolated.config_root)
    package = f"{dependency}/plugins/tool"

    def run(*args: str, cwd: Path = isolated.work_root) -> str:
        result = runner.run(args, scenario_id="claude-native-skills-bin", cwd=cwd, env=env)
        assert result.returncode == 0, result.stdout + result.stderr
        return " ".join((result.stdout + result.stderr).split())

    return SimpleNamespace(
        scenario=scenario,
        isolated=isolated,
        env=env,
        runner=runner,
        run=run,
        mkt=mkt,
        package=package,
    )


def test_plugin_with_root_skills_deploys_bin_natively_after_approve_and_trust(
    tmp_path: Path, apm_engine_command: tuple[str, ...]
) -> None:
    """#4270: a plugin with root skills/ and bin/ keeps its plugin type on the cached pass.

    The install after ``apm approve`` reads the cached source; it must route the
    plugin natively, as the fresh fetch did, so bin/ lands inside the plugin root
    and no loose skill reaches ~/.claude/skills.
    """
    world = _skills_bin_plugin(tmp_path, apm_engine_command)
    scenario, isolated, run, mkt, package = (
        world.scenario,
        world.isolated,
        world.run,
        world.mkt,
        world.package,
    )

    output = run("install", "--global")
    assert f"Parked native plugin {package}: not approved" in output
    assert not (scenario.plugins / "skills-bin-tool").exists()

    run("approve", "--all", cwd=isolated.config_root)
    run("install", "--global", "--trust-bin")

    root = scenario.plugins / "skills-bin-tool"
    deployed = root / "bin/tool"
    assert deployed.is_file(), sorted(str(p) for p in isolated.home.rglob("*") if p.is_file())
    if os.name != "nt":
        assert deployed.stat().st_mode & stat.S_IXUSR
    assert (root / ".claude-plugin/plugin.json").is_file()
    assert (root / "skills/use-tool/SKILL.md").is_file()
    assert not (isolated.home / ".claude/skills/use-tool").exists()
    assert scenario.declared()["enabledPlugins"] == {f"skills-bin-tool@{mkt}": True}
    lock = load_yaml(isolated.config_root / "apm.lock.yaml")
    (entry,) = lock["dependencies"]
    assert entry["package_type"] == "marketplace_plugin"
    assert entry["native_plugin"]["root"] == ".agents/plugins/skills-bin-tool"
    assert not scenario.trap.exists()


def test_native_claude_install_with_mcp_keeps_the_lockfile_equal_to_disk(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Native registration and MCP reconciliation each commit what reached disk (I1)."""
    scenario = _native_scenario(tmp_path)
    isolated, env = scenario.isolated, scenario.env
    factory = LocalGitRepositoryFactory(isolated.repository_root, env=env)
    repository = factory.create("native-with-mcp")
    shutil.copytree(_RUNTIME_ROOT_FIXTURE, repository.worktree / "plugins" / "alpha")
    revision = factory.commit(repository, message="native plugin fixture").sha
    dependency = "fixture/native-with-mcp"
    env = factory.url_rewrite_subprocess_env(repository, f"https://github.com/{dependency}.git")
    manifest = {
        "name": "native-consumer",
        "version": "1.0.0",
        "targets": ["claude"],
        "dependencies": {
            "apm": [{"git": dependency, "ref": revision, "path": "plugins/alpha"}],
            "mcp": [
                {"name": "native-srv", "registry": False, "transport": "stdio", "command": "srv"}
            ],
        },
        "executables": {"allow": {}},
    }
    (isolated.config_root / "apm.yml").write_text(json.dumps(manifest), encoding="utf-8")
    runner = ApmLifecycleRunner((str(apm_binary_path),))

    def run(*args: str, cwd: Path = isolated.work_root) -> None:
        result = runner.run(args, scenario_id="native-with-mcp", cwd=cwd, env=env)
        assert result.returncode == 0, result.stdout + result.stderr

    run("install", "--global", "--target", "claude", "--only", "apm")
    run("approve", "--all", cwd=isolated.config_root)
    run("install", "--global", "--target", "claude")

    lock = load_yaml(isolated.config_root / "apm.lock.yaml")
    assert lock["mcp_servers"] == ["native-srv"], lock
    assert [dep["native_plugin"]["root"] for dep in lock["dependencies"]] == [
        ".agents/plugins/apm-hook-context"
    ], lock
    run("audit", "--ci", cwd=isolated.config_root)


@pytest.mark.skipif(
    not INOTIFY_AVAILABLE,
    reason="counting lockfile writes needs Linux inotify; the phase order is unit-tested "
    "on every OS in tests/unit/install/test_services_before_native_registration.py",
)
def test_native_claude_install_with_mcp_and_lsp_writes_the_lockfile_once(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#4329: MCP/LSP reconcile before native registration commits the lock, once (I1)."""
    scenario = _native_scenario(tmp_path)
    isolated, env = scenario.isolated, scenario.env
    factory = LocalGitRepositoryFactory(isolated.repository_root, env=env)
    repository = factory.create("native-with-mcp")
    shutil.copytree(_RUNTIME_ROOT_FIXTURE, repository.worktree / "plugins" / "alpha")
    revision = factory.commit(repository, message="native plugin fixture").sha
    dependency = "fixture/native-with-mcp"
    env = factory.url_rewrite_subprocess_env(repository, f"https://github.com/{dependency}.git")
    manifest = {
        "name": "native-consumer",
        "version": "1.0.0",
        "targets": ["claude"],
        "dependencies": {
            "apm": [{"git": dependency, "ref": revision, "path": "plugins/alpha"}],
            "mcp": [
                {"name": "native-srv", "registry": False, "transport": "stdio", "command": "srv"}
            ],
            "lsp": [
                {
                    "name": "native-lsp",
                    "command": "native-lsp",
                    "extensionToLanguage": {".nl": "native"},
                }
            ],
        },
        "executables": {"allow": {}},
    }
    (isolated.config_root / "apm.yml").write_text(json.dumps(manifest), encoding="utf-8")
    runner = ApmLifecycleRunner((str(apm_binary_path),))

    def run(*args: str, cwd: Path = isolated.work_root) -> None:
        result = runner.run(args, scenario_id="native-with-mcp", cwd=cwd, env=env)
        assert result.returncode == 0, result.stdout + result.stderr

    run("install", "--global", "--target", "claude", "--only", "apm")
    run("approve", "--all", cwd=isolated.config_root)
    with count_lockfile_writes(isolated.config_root) as counter:
        run("install", "--global", "--target", "claude")

    assert counter.writes == 1, counter.events
    lock = load_yaml(isolated.config_root / "apm.lock.yaml")
    assert lock["mcp_servers"] == ["native-srv"], lock
    assert lock["lsp_servers"] == ["native-lsp"], lock
    (entry,) = lock["dependencies"]
    root = isolated.home / entry["native_plugin"]["root"]
    assert (root / ".claude-plugin/plugin.json").is_file(), lock
    claude = isolated.home / ".claude"  # CLAUDE_CONFIG_DIR
    claude_json = json.loads((claude / ".claude.json").read_text(encoding="utf-8"))
    assert "native-srv" in claude_json["mcpServers"], claude_json
    lsp_plugin = claude / "skills/apm-lsp/.claude-plugin/plugin.json"
    assert "native-lsp" in json.loads(lsp_plugin.read_text(encoding="utf-8"))["lspServers"]
    run("audit", "--ci", cwd=isolated.config_root)
    with count_lockfile_writes(isolated.config_root) as counter:
        run("install", "--global", "--target", "claude")
    assert counter.writes == 0, counter.events


def test_frozen_install_verifies_native_plugin_files_like_audit(
    tmp_path: Path, apm_engine_command: tuple[str, ...]
) -> None:
    """#4225: install --frozen -g refuses a changed native plugin root, as audit --ci does.

    Neither command writes; the refusal names the plugin root, both digests and
    the restore command. A plain install restores the locked bytes and says so.
    """
    world = _skills_bin_plugin(tmp_path, apm_engine_command)
    isolated, run = world.isolated, world.run
    run("install", "--global")
    run("approve", "--all", cwd=isolated.config_root)
    run("install", "--global", "--trust-bin")
    tool = world.scenario.plugins / "skills-bin-tool" / "bin/tool"
    lock = isolated.config_root / "apm.lock.yaml"
    locked_tool, locked = tool.read_bytes(), lock.read_bytes()
    tool.write_text("#!/bin/sh\necho CHANGED\n", encoding="ascii")
    changed = tool.read_bytes()

    def refused(*args: str, cwd: Path) -> str:
        result = world.runner.run(args, scenario_id="native-root-changed", cwd=cwd, env=world.env)
        assert result.returncode == 1, result.stdout + result.stderr
        return " ".join((result.stdout + result.stderr).split())

    audit = refused("audit", "--ci", cwd=isolated.config_root)
    assert "Native plugin 'skills-bin-tool' deployed copy differs" in audit, audit
    frozen = refused("install", "--frozen", "--global", cwd=isolated.work_root)
    assert "--frozen: deployed files do not match the hashes recorded in apm.lock.yaml" in frozen
    assert "native plugin 'skills-bin-tool' (.agents/plugins/skills-bin-tool)" in frozen, frozen
    assert "apm install --global" in frozen, frozen
    assert "Deployed files verified" not in frozen, frozen
    assert "Parked native plugin" not in frozen, frozen
    assert tool.read_bytes() == changed
    assert lock.read_bytes() == locked

    restored = run("install", "--global", "--trust-bin")
    assert "Restored ~/.agents/plugins/skills-bin-tool" in restored, restored
    assert tool.read_bytes() == locked_tool
    run("install", "--frozen", "--global", "--trust-bin")
    assert lock.read_bytes() == locked
