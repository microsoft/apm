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
    if claude and copilot:
        assert summary.count("Start a new session") == 1, _evidence(result)
        assert "Claude Code" in summary and "GitHub Copilot" in summary, _evidence(result)


# A block-mode policy, so every install below runs with policy enforcement on.
_POLICY = "name: org\nversion: '1.0'\nenforcement: block\ndependencies:\n  deny:\n    - contoso/forbidden\n"
_COPILOT_HINT = " Start a new session in GitHub Copilot."
_CLAUDE_HINT = " Start a new session, or run /reload-plugins in Claude, to load them."
# The summary each single-harness project prints. A claude-only project writes
# Copilot's settings only to turn the plugin off there, so that file is named as
# turned off, not as declaring it (#7457); the copilot-only line is main's (edcf0b0b).
_SINGLE_HARNESS_SUMMARY = {
    "claude": "1 native plugin(s) deployed to .agents/plugins/ and declared in "
    ".claude/settings.json (Claude Code) and turned off in .github/copilot/settings.json "
    "(GitHub Copilot)." + _CLAUDE_HINT,
    "copilot": "1 native plugin(s) deployed to .agents/plugins/ and declared in "
    ".github/copilot/settings.json (GitHub Copilot)." + _COPILOT_HINT,
}
# Main prints both hints back to back here, so "Start a new session" twice.
_DUAL_HARNESS_SUMMARY = (
    "1 native plugin(s) deployed to .agents/plugins/ and declared in "
    ".claude/settings.json (Claude Code) and .github/copilot/settings.json (GitHub Copilot)."
    " Start a new session in GitHub Copilot, or run /reload-plugins in Claude Code."
)


def _kit_project(isolated: IsolatedApmEnvironment, targets: list[str], dependency: object) -> Path:
    project = isolated.work_root / "consumer"
    manifest = project / "vendor" / "kit" / ".claude-plugin" / "plugin.json"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(json.dumps({"name": "kit", "version": "1.0.0"}), encoding="ascii")
    skill = project / "vendor" / "kit" / "skills" / "alpha" / "SKILL.md"
    skill.parent.mkdir(parents=True, exist_ok=True)
    skill.write_text("---\nname: alpha\ndescription: alpha\n---\n# alpha\n", encoding="ascii")
    data = {"name": "consumer", "version": "1.0.0", "targets": targets}
    data["dependencies"] = {"apm": [dependency]}
    (project / "apm.yml").write_text(json.dumps(data), encoding="ascii")
    return project


@pytest.mark.promise("P-LAW-outcome.status_matches_state")
@pytest.mark.parametrize("targets", [["claude", "copilot"], ["claude"], ["copilot"]])
def test_reload_hint_says_start_a_new_session_once(
    tmp_path: Path, apm_binary_path: Path, targets: list[str]
) -> None:
    """#7224: with Claude Code and GitHub Copilot both loading ``kit``, the summary gives
    one reload step per harness and says "Start a new session" once (main: twice). A
    claude-only project names Copilot's settings as turned off, not as declaring it (#7457); a
    copilot-only project prints main's summary byte for byte. The notice's printed
    remedy (skills: ["*"]) is run and deploys the plugin's skills loose."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    project = _kit_project(isolated, targets, "./vendor/kit")
    # Claude trusts the project, so no trust remedy is printed (#6443).
    trusted = {"projects": {str(project.resolve()): {"hasTrustDialogAccepted": True}}}
    (isolated.home / ".claude.json").write_text(json.dumps(trusted), encoding="utf-8")
    policy = isolated.work_root / "org-policy.yml"
    policy.write_text(_POLICY, encoding="ascii")
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
    env = isolated.subprocess_env(overrides={"COLUMNS": "400"})

    result = runner.run(("install", "--policy", str(policy)), cwd=project, env=env)

    assert result.returncode == 0, _evidence(result)
    assert "enforcement=block" in result.stdout + result.stderr, _evidence(result)
    summaries = [
        ln.strip() for ln in result.stdout.splitlines() if "native plugin(s) deployed" in ln
    ]
    assert len(summaries) == 1, _evidence(result)
    summary = summaries[0]
    if len(targets) == 1:
        assert summary == _SINGLE_HARNESS_SUMMARY[targets[0]], _evidence(result)
        assert (result.stdout + result.stderr).isascii(), _evidence(result)
        return
    assert summary == _DUAL_HARNESS_SUMMARY, _evidence(result)
    assert summary.count("Start a new session") == 1, _evidence(result)
    assert (result.stdout + result.stderr).isascii(), _evidence(result)
    output = " ".join((result.stdout + result.stderr).split())
    assert _LOOSE_HINT.strip() in output, _evidence(result)

    _kit_project(isolated, targets, {"path": "./vendor/kit", "skills": ["*"]})
    loose = runner.run(("install", "--policy", str(policy)), cwd=project, env=env)

    assert loose.returncode == 0, _evidence(loose)
    assert "native plugin(s) deployed" not in loose.stdout, _evidence(loose)
    assert not (project / ".agents" / "plugins" / "kit").exists(), _evidence(loose)
    assert (project / ".claude" / "skills" / "alpha" / "SKILL.md").is_file(), _evidence(loose)


_SETTINGS = {"claude": ".claude/settings.json", "copilot": ".github/copilot/settings.json"}
_DUAL_HINT = " Start a new session in GitHub Copilot, or run /reload-plugins in Claude Code."
_DEPLOYED = "1 native plugin(s) deployed to .agents/plugins/ and declared"
# Both settings files hold only false for kit, so both are named as turned off (#7457).
_TURNED_OFF_IN_BOTH = (
    "1 native plugin(s) deployed to .agents/plugins/ and turned off in .claude/settings.json "
    "(Claude Code) and .github/copilot/settings.json (GitHub Copilot)."
)


class _ReloadWorld:
    """A trusted project with the local Claude plugin ``kit``, installed under a block policy."""

    def __init__(self, tmp_path: Path, binary: Path, targets: list[str]) -> None:
        from apm_cli.native_plugins.scopes import project_marketplace_name

        isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
        self.isolated, self.targets = isolated, targets
        self.project = _kit_project(isolated, targets, "./vendor/kit")
        # Claude trusts the project, so no trust remedy is printed (#6443).
        trusted = {"projects": {str(self.project.resolve()): {"hasTrustDialogAccepted": True}}}
        (isolated.home / ".claude.json").write_text(json.dumps(trusted), encoding="utf-8")
        self.policy = isolated.work_root / "org-policy.yml"
        self.policy.write_text(_POLICY, encoding="ascii")
        self.runner = ApmLifecycleRunner((str(binary),), timeout_seconds=120)
        self.env = isolated.subprocess_env(overrides={"COLUMNS": "400"})
        self.key = f"kit@{project_marketplace_name(self.project, None, None)}"

    def install(self) -> CommandResult:
        return self.runner.run(
            ("install", "--policy", str(self.policy)), cwd=self.project, env=self.env
        )

    def turn_off(self, harnesses: list[str]) -> None:
        for harness in harnesses:
            path = self.project / _SETTINGS[harness]
            data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
            data.setdefault("enabledPlugins", {})[self.key] = False
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    def touch_plugin(self) -> None:
        """A changed plugin file makes the next install redeploy the plugin and report it."""
        skill = self.project / "vendor" / "kit" / "skills" / "alpha" / "SKILL.md"
        skill.write_text("---\nname: alpha\ndescription: alpha\n---\n# alpha v2\n", "ascii")

    def enabled(self, harness: str) -> object:
        path = self.project / _SETTINGS[harness]
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        return data.get("enabledPlugins", {}).get(self.key)


@pytest.mark.promise("P-LAW-outcome.status_matches_state")
@pytest.mark.parametrize(
    ("targets", "off", "summary"),
    [
        (["claude", "copilot"], ["claude"], _DEPLOYED + "." + _COPILOT_HINT),
        (["claude", "copilot"], ["claude", "copilot"], _TURNED_OFF_IN_BOTH),
        (["claude"], ["claude"], _DEPLOYED + "."),
        (["copilot"], ["copilot"], _DEPLOYED + "."),
        (["claude", "copilot"], [], _DEPLOYED + "." + _DUAL_HINT),
    ],
    ids=["claude-off-dual", "both-off", "claude-only-off", "copilot-only-off", "both-on"],
)
def test_reload_hint_names_only_harnesses_that_will_load_the_plugin(
    tmp_path: Path, apm_binary_path: Path, targets: list[str], off: list[str], summary: str
) -> None:
    """#7204: the user set ``kit`` to false under enabledPlugins in a harness's settings
    file. APM keeps that false, so the reload hint does not name that harness; with it
    off for both, no hint at all (main names every declared harness). ``both-on`` is the
    control: main's summary, byte for byte. The hint names a harness exactly when its
    settings file holds true for ``kit`` after the install. Cells co-authored with
    @bodapatisaikrishna (#7403)."""
    world = _ReloadWorld(tmp_path, apm_binary_path, targets)
    project, key = world.project, world.key
    if len(off) == 2:
        # Both off before the first install: with no previous lock no enable value is
        # APM's, so neither false is flipped (with one, APM owns Copilot's value here).
        world.turn_off(off)
    else:
        first = world.install()
        assert first.returncode == 0, _evidence(first)
        world.turn_off(off)
        world.touch_plugin()
    before = {h: (project / p).read_bytes() for h, p in _SETTINGS.items() if (project / p).exists()}

    result = world.install()

    assert result.returncode == 0, _evidence(result)
    assert "enforcement=block" in result.stdout + result.stderr, _evidence(result)
    assert (result.stdout + result.stderr).isascii(), _evidence(result)
    lines = [ln.strip() for ln in result.stdout.splitlines() if "native plugin(s) deployed" in ln]
    assert lines == [summary], _evidence(result)
    loading = set()
    for harness, path in _SETTINGS.items():
        file = project / path
        data = json.loads(file.read_text(encoding="utf-8")) if file.exists() else {}
        if harness in off:
            assert data["enabledPlugins"][key] is False, _evidence(result)
        if data.get("enabledPlugins", {}).get(key) is True and harness in targets:
            loading.add(harness)
    assert ("/reload-plugins" in summary) == ("claude" in loading), _evidence(result)
    assert ("in GitHub Copilot" in summary) == ("copilot" in loading), _evidence(result)
    if len(off) < 2:
        after = {h: (project / p).read_bytes() for h, p in _SETTINGS.items() if h in before}
        assert after == before, _evidence(result)


def test_reload_hint_follows_the_copilot_key_apm_owns(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7204 (copilot-off-dual): in a claude+copilot project the Copilot key of a plugin
    APM declares to Claude Code is APM's (install-plugins.md, "Claude Code and Copilot read
    each other's file"). The user's false there is set back to true, the [!] line names
    the key once, and the hint names Copilot because it will load the plugin. The line's
    remedy is run: the dependency's targets: [claude] has APM write Copilot's key false
    and the hint name Claude Code only; a rerun then changes no byte and warns nothing."""
    world = _ReloadWorld(tmp_path, apm_binary_path, ["claude", "copilot"])
    first = world.install()
    assert first.returncode == 0, _evidence(first)
    world.turn_off(["copilot"])
    world.touch_plugin()

    result = world.install()

    _assert_clean(result)
    assert world.enabled("copilot") is True, _evidence(result)
    assert world.enabled("claude") is True, _evidence(result)
    warnings = [ln.strip() for ln in result.stdout.splitlines() if "it was false" in ln]
    assert len(warnings) == 1, _evidence(result)
    assert warnings[0].startswith(f"[!] Set {world.key} to true in "), _evidence(result)
    assert ".github/copilot/settings.json to follow the plugin's targets;" in warnings[0]
    assert _summaries(result) == [
        _DEPLOYED + " in .github/copilot/settings.json (GitHub Copilot)." + _DUAL_HINT
    ], _evidence(result)

    _kit_project(world.isolated, world.targets, {"path": "./vendor/kit", "targets": ["claude"]})
    remedy = world.install()

    _assert_clean(remedy)
    assert world.enabled("copilot") is False, _evidence(remedy)
    assert world.enabled("claude") is True, _evidence(remedy)
    assert "[!] Set " not in remedy.stdout + remedy.stderr, _evidence(remedy)
    # Copilot's key is now only false, so that file is named as turned off (#7457).
    assert _summaries(remedy) == [
        "1 native plugin(s) deployed to .agents/plugins/ and turned off in "
        ".github/copilot/settings.json (GitHub Copilot)." + _CLAUDE_HINT
    ], _evidence(remedy)

    before = _tree_bytes(world.project)
    rerun = world.install()

    _assert_clean(rerun)
    assert "[!] Set " not in rerun.stdout + rerun.stderr, _evidence(rerun)
    assert _tree_bytes(world.project) == before, _evidence(rerun)


def _assert_clean(result: CommandResult) -> None:
    assert result.returncode == 0, _evidence(result)
    assert "enforcement=block" in result.stdout + result.stderr, _evidence(result)
    assert (result.stdout + result.stderr).isascii(), _evidence(result)


def _summaries(result: CommandResult) -> list[str]:
    return [ln.strip() for ln in result.stdout.splitlines() if "native plugin(s) deployed" in ln]


def _tree_bytes(project: Path) -> dict[str, bytes]:
    return {
        path.relative_to(project).as_posix(): path.read_bytes()
        for path in sorted(project.rglob("*"))
        if path.is_file() and not path.is_symlink()
    }
