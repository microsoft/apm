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
# Captured from main edcf0b0b: the summary each single-harness project prints.
_SINGLE_HARNESS_ON_MAIN = {
    "claude": "1 native plugin(s) deployed to .agents/plugins/ and declared in "
    ".claude/settings.json (Claude Code) and .github/copilot/settings.json (GitHub Copilot)."
    + _CLAUDE_HINT,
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
    single-harness project prints main's summary byte for byte. The notice's printed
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
        assert summary == _SINGLE_HARNESS_ON_MAIN[targets[0]], _evidence(result)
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


# #7513: an Agent Plugin loads whole, so a skills: selection on it is not honored.
# The clause shares its reason and remedy with the Claude park text (admission.py).
_SELECTION_CLAUSE = (
    " GitHub Copilot loads whole plugins, so its skills: selection cannot be honored:"
    " every skill in the plugin is deployed. Remove the skills: selection from this"
    " dependency in apm.yml."
)
_AGENT_PLUGIN_SCHEMA = "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json"


def _agent_plugin(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "plugin.json").write_text(
        json.dumps({"$schema": _AGENT_PLUGIN_SCHEMA, "name": "kit", "version": "1.0.0"}),
        encoding="ascii",
    )
    for skill in ("one", "two"):
        path = root / "skills" / skill / "SKILL.md"
        path.parent.mkdir(parents=True)
        path.write_text(f"---\nname: {skill}\ndescription: {skill}\n---\n# {skill}\n", "ascii")


def _tree_bytes(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _notices(result: CommandResult) -> list[str]:
    lines = [" ".join(line.split()) for line in (result.stdout + result.stderr).splitlines()]
    return [line for line in lines if "installed as a native plugin" in line]


@pytest.mark.parametrize(
    ("scope", "targets", "source"),
    [
        ("project", ["copilot"], "local"),
        ("project", ["claude", "copilot"], "local"),
        ("user", ["copilot"], "local"),
        ("user", ["copilot"], "git"),
    ],
)
def test_agent_plugin_skills_selection_notice_names_the_whole_load(
    tmp_path: Path, apm_binary_path: Path, scope: str, targets: list[str], source: str
) -> None:
    """#7513: an Agent Plugin with skills: [two] deploys whole at both scopes; the one
    native-route notice says the selection cannot be honored, once per run, and its
    printed remedy, run verbatim, silences the clause without changing a deployed byte."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    user = scope == "user"
    root = isolated.home / ".apm" if user else isolated.work_root / "consumer"
    root.mkdir(parents=True, exist_ok=True)
    env = isolated.subprocess_env(overrides={"COLUMNS": "400"})
    if source == "git":
        factory = LocalGitRepositoryFactory(isolated.repository_root, env=env)
        repository = factory.create("kit")
        _agent_plugin(repository.worktree)
        factory.commit(repository, message="kit")
        env = factory.url_rewrite_subprocess_env(repository, "https://github.com/fixture/kit.git")
        env["COLUMNS"] = "400"
        source_root = repository.worktree
        dependency: dict[str, object] = {"git": "fixture/kit", "ref": "main"}
        key = "fixture/kit"
    else:
        source_root = root / "vendor" / "kit"
        _agent_plugin(source_root)
        path = str(source_root) if user else "./vendor/kit"
        dependency = {"path": path}
        key = path

    def install(skills: list[str] | None) -> CommandResult:
        entry = dict(dependency, skills=skills) if skills else dependency
        manifest = {"name": "consumer", "version": "1.0.0", "targets": targets}
        manifest["dependencies"] = {"apm": [entry]}
        (root / "apm.yml").write_text(json.dumps(manifest), encoding="ascii")
        # --policy is project-only; -g loads the configured policy-source below.
        argv = ("install", "-g") if user else ("install", "--policy", str(policy))
        cwd = isolated.work_root if user else root
        return runner.run(argv, cwd=cwd, env=env)

    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)
    policy = isolated.work_root / "org-policy.yml"
    policy.write_text(_POLICY, encoding="ascii")
    if user:
        configured = runner.run(
            ("config", "set", "policy-source", str(policy)), cwd=isolated.home, env=env
        )
        assert configured.returncode == 0, _evidence(configured)
    deployed = (isolated.home if user else root) / ".agents" / "plugins" / "kit"
    expected_bytes = {
        name: data
        for name, data in _tree_bytes(source_root).items()
        if not name.startswith(".git/")
    }

    selected = install(["two"])

    assert selected.returncode == 0, _evidence(selected)
    assert "enforcement=block" in selected.stdout + selected.stderr, _evidence(selected)
    assert (selected.stdout + selected.stderr).isascii(), _evidence(selected)
    assert _notices(selected) == [f"[!] [{key}] {_NOTICE}{_SELECTION_CLAUSE}"], _evidence(selected)
    # Native plugins ship whole: both skills, byte-equal to the source (as on main).
    assert _tree_bytes(deployed) == expected_bytes, _evidence(selected)
    lock = (root / "apm.lock.yaml").read_text(encoding="utf-8")
    assert "skill_subset:\n  - two\n" in lock, lock

    rerun = install(["two"])

    assert rerun.returncode == 0, _evidence(rerun)
    assert _notices(rerun) == [f"[!] [{key}] {_NOTICE}{_SELECTION_CLAUSE}"], _evidence(rerun)
    assert _tree_bytes(deployed) == expected_bytes, _evidence(rerun)

    # The printed remedy, run verbatim: remove the skills: selection.
    whole = install(None)

    assert whole.returncode == 0, _evidence(whole)
    assert _notices(whole) == [f"[!] [{key}] {_NOTICE}"], _evidence(whole)
    assert "skills: selection" not in whole.stdout + whole.stderr, _evidence(whole)
    assert _tree_bytes(deployed) == expected_bytes, _evidence(whole)
    assert "skill_subset" not in (root / "apm.lock.yaml").read_text(encoding="utf-8")
