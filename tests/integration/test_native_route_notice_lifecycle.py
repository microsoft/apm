"""APMLifecycle: install names each dependency it installs as a native plugin (#4998).

PROMISE: P-OWN-claude-native-plugin-registration -- when a dependency takes
the native plugin route, the install summary says so, names where native
plugins are reported not to load, and names the loose route; a dependency
deployed loose gets no such notice (source: issue #4998 accepted scope).
CELL: OP=install SRC=git PRIM=plugin(skills) SCOPE=project TGT=claude
ROUTE=native | loose(skills: [name])
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_git_repository import LocalGitRepositoryFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-OWN-claude-native-plugin-registration", "P-INV-I6", "P-INV-I9"),
]

_NOTICE = (
    "installed as a native plugin. Native plugins are reported not to load in "
    "git worktrees, in non-interactive claude -p runs (including "
    "claude-code-action) and in Copilot CLI 1.0.106."
)
# Project scope only: at user scope a skills: selection parks the plugin.
_LOOSE_HINT = (
    ' To deploy its skills loose instead, set skills: ["*"] on this dependency in apm.yml.'
)


def _evidence(result: CommandResult) -> str:
    return (
        f"command={result.command!r}\nexit={result.returncode}\n"
        f"stdout={result.stdout!r}\nstderr={result.stderr!r}"
    )


def _plugin(factory: LocalGitRepositoryFactory, name: str):
    repository = factory.create(name)
    worktree = repository.worktree
    (worktree / ".claude-plugin").mkdir(parents=True)
    (worktree / ".claude-plugin/plugin.json").write_text(
        json.dumps({"name": name, "version": "1.0.0"}), encoding="ascii"
    )
    for skill in ("alpha", "beta"):
        path = worktree / "skills" / skill / "SKILL.md"
        path.parent.mkdir(parents=True)
        path.write_text(f"---\nname: {skill}\ndescription: {skill}\n---\n# {skill}\n", "ascii")
    factory.commit(repository, message=name)
    return repository


def test_install_summary_names_only_the_natively_installed_dependency(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    factory = LocalGitRepositoryFactory(isolated.repository_root, env=isolated.subprocess_env())
    native = _plugin(factory, "native-kit")
    loose = _plugin(factory, "loose-kit")
    env = factory.url_rewrite_subprocess_env_many(
        [
            (native, "https://github.com/fixture/native-kit.git"),
            (loose, "https://github.com/fixture/loose-kit.git"),
        ]
    )
    project = isolated.work_root / "consumer"
    project.mkdir()
    (project / "apm.yml").write_text(
        json.dumps(
            {
                "name": "consumer",
                "version": "1.0.0",
                "targets": ["claude"],
                "dependencies": {
                    "apm": [
                        {"git": "fixture/native-kit", "ref": "main"},
                        {"git": "fixture/loose-kit", "ref": "main", "skills": ["alpha"]},
                    ]
                },
            }
        ),
        encoding="utf-8",
    )

    result = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180).run(
        ("install",), cwd=project, env=env
    )

    assert result.returncode == 0, _evidence(result)
    output = result.stdout + result.stderr
    assert output.isascii(), _evidence(result)
    lines = [" ".join(line.split()) for line in output.splitlines()]
    notices = [line for line in lines if "installed as a native plugin" in line]
    assert notices == [f"[!] [fixture/native-kit] {_NOTICE}{_LOOSE_HINT}"], _evidence(result)
    # The routes are what the notice claims.
    assert (project / ".agents/plugins/native-kit/.claude-plugin/plugin.json").is_file()
    assert (project / ".claude/skills/alpha/SKILL.md").is_file()
    assert not (project / ".agents/plugins/loose-kit").exists()


def test_global_install_notice_omits_the_project_only_loose_hint(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    factory = LocalGitRepositoryFactory(isolated.repository_root, env=isolated.subprocess_env())
    native = _plugin(factory, "native-kit")
    env = factory.url_rewrite_subprocess_env(native, "https://github.com/fixture/native-kit.git")
    user_manifest = isolated.home / ".apm" / "apm.yml"
    user_manifest.parent.mkdir(parents=True, exist_ok=True)
    user_manifest.write_text(
        json.dumps(
            {
                "name": "user",
                "version": "1.0.0",
                "targets": ["claude"],
                "dependencies": {"apm": [{"git": "fixture/native-kit", "ref": "main"}]},
            }
        ),
        encoding="utf-8",
    )
    cwd = isolated.work_root / "anywhere"
    cwd.mkdir()

    result = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180).run(
        ("install", "-g"), cwd=cwd, env=env
    )

    assert result.returncode == 0, _evidence(result)
    output = result.stdout + result.stderr
    lines = [" ".join(line.split()) for line in output.splitlines()]
    notices = [line for line in lines if "installed as a native plugin" in line]
    assert notices == [f"[!] [fixture/native-kit] {_NOTICE}"], _evidence(result)


@pytest.mark.promise("P-LAW-outcome.status_matches_state")
@pytest.mark.parametrize(
    ("agent_plugin", "targets", "claude", "copilot"),
    [
        (True, ["claude", "copilot"], False, True),
        (False, ["claude"], True, False),
        (False, ["claude", "copilot"], True, True),
    ],
)
def test_reload_hint_matches_native_declarations(
    tmp_path: Path,
    apm_binary_path: Path,
    agent_plugin: bool,
    targets: list[str],
    claude: bool,
    copilot: bool,
) -> None:
    """#7166: the plugin format can exclude a selected target."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    project = isolated.work_root / "consumer"
    kit = project / "vendor" / "kit"
    manifest = kit / ("plugin.json" if agent_plugin else ".claude-plugin/plugin.json")
    manifest.parent.mkdir(parents=True)
    data = {"name": "kit", "version": "1.0.0"}
    if agent_plugin:
        data["$schema"] = "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json"
    manifest.write_text(json.dumps(data), encoding="ascii")
    skill = kit / "skills" / "alpha" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: alpha\ndescription: alpha\n---\n# alpha\n", encoding="ascii")
    (project / "apm.yml").write_text(
        json.dumps(
            {
                "name": "consumer",
                "version": "1.0.0",
                "targets": targets,
                "dependencies": {"apm": ["./vendor/kit"]},
            }
        ),
        encoding="ascii",
    )
    result = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120).run(
        ("install",), cwd=project, env=isolated.subprocess_env()
    )
    assert result.returncode == 0, _evidence(result)
    output = " ".join((result.stdout + result.stderr).split())
    assert "1 native plugin(s) deployed" in output, _evidence(result)
    summary = next(
        line for line in result.stdout.splitlines() if "native plugin(s) deployed" in line
    )
    for path, label, expected in (
        (project / ".claude/settings.json", "Claude Code", claude),
        (project / ".github/copilot/settings.json", "GitHub Copilot", copilot),
    ):
        settings = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        assert any(settings.get("enabledPlugins", {}).values()) == expected, _evidence(result)
        # Every settings file the install wrote is named, enabled or not (O6).
        assert (f"({label})" in summary) == path.exists(), _evidence(result)
    assert ("/reload-plugins" in output) == claude, _evidence(result)
    assert ("Start a new session in GitHub Copilot" in summary) == copilot, _evidence(result)
    if claude and not copilot:
        assert "Start a new session, or run /reload-plugins in Claude, to load them." in summary


# A block-mode policy, so every install below runs with policy enforcement on.
_POLICY = "name: org\nversion: '1.0'\nenforcement: block\ndependencies:\n  deny:\n    - contoso/forbidden\n"
_SETTINGS = {"claude": ".claude/settings.json", "copilot": ".github/copilot/settings.json"}
_COPILOT_HINT = " Start a new session in GitHub Copilot."
_CLAUDE_HINT = " Start a new session, or run /reload-plugins in Claude, to load them."


class _KitWorld:
    """A trusted project with a local Claude plugin ``kit`` and a block policy."""

    def __init__(self, tmp_path: Path, binary: Path, targets: list[str]) -> None:
        self.isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
        self.project = self.isolated.work_root / "consumer"
        self.kit = self.project / "vendor" / "kit"
        manifest = self.kit / ".claude-plugin" / "plugin.json"
        manifest.parent.mkdir(parents=True)
        manifest.write_text(json.dumps({"name": "kit", "version": "1.0.0"}), encoding="ascii")
        self.skill("alpha")
        self.manifest(targets, "./vendor/kit")
        # Claude trusts the project, so no trust remedy is printed (#6443).
        trusted = {"projects": {str(self.project.resolve()): {"hasTrustDialogAccepted": True}}}
        (self.isolated.home / ".claude.json").write_text(json.dumps(trusted), encoding="utf-8")
        self.policy = self.isolated.work_root / "org-policy.yml"
        self.policy.write_text(_POLICY, encoding="ascii")
        self.runner = ApmLifecycleRunner((str(binary),), timeout_seconds=120)
        self.env = self.isolated.subprocess_env(overrides={"COLUMNS": "400"})

    def skill(self, text: str) -> None:
        path = self.kit / "skills" / "alpha" / "SKILL.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"---\nname: alpha\ndescription: {text}\n---\n# {text}\n", "ascii")

    def manifest(self, targets: list[str], dependency: object) -> None:
        data = {"name": "consumer", "version": "1.0.0", "targets": targets}
        data["dependencies"] = {"apm": [dependency]}
        (self.project / "apm.yml").write_text(json.dumps(data), encoding="ascii")

    def install(self) -> CommandResult:
        return self.runner.run(
            ("install", "--policy", str(self.policy)), cwd=self.project, env=self.env
        )

    def turn_off(self, harness: str, marketplace: str) -> None:
        path = self.project / _SETTINGS[harness]
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        data.setdefault("enabledPlugins", {})[f"kit@{marketplace}"] = False
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _summary(result: CommandResult) -> str:
    lines = [ln.strip() for ln in result.stdout.splitlines() if "native plugin(s) deployed" in ln]
    assert len(lines) == 1, _evidence(result)
    return lines[0]


@pytest.mark.promise("P-LAW-outcome.status_matches_state")
@pytest.mark.parametrize(
    ("targets", "off", "hint"),
    [
        (["claude", "copilot"], ["claude"], _COPILOT_HINT),
        (["copilot"], ["copilot"], ""),
        (["claude", "copilot"], ["claude", "copilot"], ""),
    ],
    ids=["claude-off", "copilot-off", "both-off"],
)
def test_reload_hint_names_only_harnesses_that_will_load_the_plugin(
    tmp_path: Path, apm_binary_path: Path, targets: list[str], off: list[str], hint: str
) -> None:
    """#7204: the user set ``kit`` to false under enabledPlugins. APM keeps that false,
    so the reload hint never names that harness; with both turned off, no hint at all.
    Main names every declared harness. The settings files keep the user's bytes."""
    world = _KitWorld(tmp_path, apm_binary_path, targets)
    from apm_cli.native_plugins.scopes import project_marketplace_name

    marketplace = project_marketplace_name(world.project, None, None)
    if len(off) == len(targets):
        # Both off before the first install: the user's false is never APM's to flip.
        for harness in off:
            world.turn_off(harness, marketplace)
    else:
        first = world.install()
        assert first.returncode == 0, _evidence(first)
        for harness in off:
            world.turn_off(harness, marketplace)
        world.skill("alpha v2")  # the next install redeploys the plugin and reports it
    before = {h: (world.project / p).read_bytes() for h, p in _SETTINGS.items() if h in off}

    result = world.install()

    assert result.returncode == 0, _evidence(result)
    assert "enforcement=block" in result.stdout + result.stderr, _evidence(result)
    summary = _summary(result)
    assert summary.endswith(f"declared.{hint}") or summary.endswith(f"(GitHub Copilot).{hint}")
    assert summary.count("Start a new session") == (1 if hint else 0), _evidence(result)
    assert ("/reload-plugins" in summary) is False, _evidence(result)
    for harness in off:
        data = json.loads((world.project / _SETTINGS[harness]).read_text(encoding="utf-8"))
        assert data["enabledPlugins"][f"kit@{marketplace}"] is False, (harness, data)
        if len(off) < len(targets):
            assert (world.project / _SETTINGS[harness]).read_bytes() == before[harness], harness


# Captured from main edcf0b0b: the summary each single-harness project prints.
_SINGLE_HARNESS_ON_MAIN = {
    "claude": "1 native plugin(s) deployed to .agents/plugins/ and declared in "
    ".claude/settings.json (Claude Code) and .github/copilot/settings.json (GitHub Copilot)."
    + _CLAUDE_HINT,
    "copilot": "1 native plugin(s) deployed to .agents/plugins/ and declared in "
    ".github/copilot/settings.json (GitHub Copilot)." + _COPILOT_HINT,
}


@pytest.mark.promise("P-LAW-outcome.status_matches_state")
@pytest.mark.parametrize("targets", [["claude", "copilot"], ["claude"], ["copilot"]])
def test_reload_hint_says_start_a_new_session_once(
    tmp_path: Path, apm_binary_path: Path, targets: list[str]
) -> None:
    """#7224: with Claude Code and GitHub Copilot both loading ``kit``, the summary gives
    one reload step per harness and says "Start a new session" once (main: twice). A
    single-harness project prints main's summary byte for byte. The notice's printed
    remedy (skills: ["*"]) is run and deploys the plugin's skills loose."""
    world = _KitWorld(tmp_path, apm_binary_path, targets)

    result = world.install()

    assert result.returncode == 0, _evidence(result)
    assert "enforcement=block" in result.stdout + result.stderr, _evidence(result)
    summary = _summary(result)
    if len(targets) == 1:
        assert summary == _SINGLE_HARNESS_ON_MAIN[targets[0]], _evidence(result)
        return
    assert summary.count("Start a new session") == 1, _evidence(result)
    assert summary.endswith(
        "(GitHub Copilot). Start a new session in GitHub Copilot, "
        "or run /reload-plugins in Claude Code."
    ), _evidence(result)
    output = " ".join((result.stdout + result.stderr).split())
    assert _LOOSE_HINT.strip() in output, _evidence(result)

    world.manifest(targets, {"path": "./vendor/kit", "skills": ["*"]})
    loose = world.install()

    assert loose.returncode == 0, _evidence(loose)
    assert "native plugin(s) deployed" not in loose.stdout, _evidence(loose)
    assert not (world.project / ".agents" / "plugins" / "kit").exists(), _evidence(loose)
    assert (world.project / ".claude" / "skills" / "alpha" / "SKILL.md").is_file(), _evidence(loose)
