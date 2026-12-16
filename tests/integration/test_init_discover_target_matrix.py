"""`apm init --discover --global` finds user skills for every target install -g serves (#6784).

The shipped CLI, an isolated HOME. pi, hermes, antigravity and (behind its
experimental flag) openclaw place user skills outside ``~/.agents/skills``
(``~/.pi/agent/skills``, ``~/.hermes/skills``, ``~/.gemini/config/skills``,
``~/.openclaw/skills``); discovery read none of them. The control pins the
exact findings for the roots that already worked, at both scopes, so the fix
changes nothing for them.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.requires_e2e_mode,
    pytest.mark.promise("P-INV-I5", "P-INV-I7"),
]

_SKILL = b"---\nname: demo\ndescription: d\n---\nBody\n"
_DISCOVER = ("init", "--discover", "--format", "json")
# The roots that already worked before #6784, at both scopes.
_WORKING = (".agents/skills", ".claude/skills", ".grok/skills", ".kiro/skills")


def _env(tmp_path: Path) -> IsolatedApmEnvironment:
    return IsolatedApmEnvironment.create(tmp_path / "scenario", base_env=dict(os.environ))


def _discover(env: IsolatedApmEnvironment, apm: Path, cwd: Path, *flags: str) -> CommandResult:
    return ApmLifecycleRunner((str(apm),)).run(
        (*_DISCOVER, *flags), cwd=cwd, env=env.subprocess_env()
    )


def _declared(report: dict, root: str, name: str) -> Path:
    """The dependency path discovery records: project-relative, or absolute at --global."""
    if report["scope"] == "global":
        return Path(report["root"]) / root / name
    return Path(f"./{root}/{name}")


def _skill(base: Path, root: str, name: str = "demo") -> None:
    (base / root / name).mkdir(parents=True)
    (base / root / name / "SKILL.md").write_bytes(_SKILL)


@pytest.mark.parametrize(
    ("root", "flag"),
    [
        (".pi/agent/skills", None),
        (".hermes/skills", None),
        (".gemini/config/skills", None),
        # install -g serves openclaw once its experimental flag is on; so does discovery.
        (".openclaw/skills", "openclaw"),
    ],
    ids=["pi", "hermes", "antigravity", "openclaw"],
)
def test_discover_global_finds_the_user_skill_install_g_places(
    tmp_path: Path, apm_binary_path: Path, root: str, flag: str | None
) -> None:
    env = _env(tmp_path)
    _skill(env.home, root)
    cwd = env.work_root / "cwd"
    cwd.mkdir()
    if flag is not None:
        enabled = ApmLifecycleRunner((str(apm_binary_path),)).run(
            ("experimental", "enable", flag), cwd=cwd, env=env.subprocess_env()
        )
        assert enabled.returncode == 0, enabled.stdout + enabled.stderr

    result = _discover(env, apm_binary_path, cwd, "--global")

    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(result.stdout)

    found = {f["path"]: (f["status"], f["kind"]) for f in report["findings"]}
    assert found.get(f"{root}/demo") == ("supported", "package"), sorted(found)
    assert [Path(a["path"]) for a in report["additions"]] == [_declared(report, root, "demo")]
    assert (env.home / root / "demo" / "SKILL.md").read_bytes() == _SKILL


@pytest.mark.skipif(os.name == "nt", reason="the cell needs a directory symlink")
def test_discover_reports_a_linked_target_root_without_dropping_valid_skills(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6784 review: a linked target root (.cursor -> elsewhere) is reported as unsafe
    beside the valid .claude/skills/demo finding; it never aborts the whole scan.
    Install itself still refuses to deploy through the link (control)."""
    env = _env(tmp_path)
    cwd = env.work_root / "project"
    cwd.mkdir()
    _skill(cwd, ".claude/skills")
    outside = env.work_root / "elsewhere"
    outside.mkdir()
    (cwd / ".cursor").symlink_to(outside, target_is_directory=True)

    result = _discover(env, apm_binary_path, cwd)

    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(result.stdout)
    found = {f["path"]: f["status"] for f in report["findings"]}
    assert found.get(".claude/skills/demo") == "supported", sorted(found)
    assert any(path.startswith(".cursor") and why == "unsafe" for path, why in found.items()), found
    (cwd / "apm.yml").write_text("name: c\nversion: 1.0.0\ntargets: [cursor]\n", "utf-8")
    refused = ApmLifecycleRunner((str(apm_binary_path),)).run(
        ("install", "--no-policy"), cwd=cwd, env=env.subprocess_env()
    )
    assert refused.returncode != 0, refused.stdout + refused.stderr
    assert not any(outside.iterdir()), sorted(outside.iterdir())


def test_an_unresolvable_user_root_hides_no_other_target(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6784 review: an invalid user-root setting (a relative CODEX_HOME) makes only
    that target unresolvable, as for install; ~/.claude/skills/demo is still found."""
    env = _env(tmp_path)
    _skill(env.home, ".claude/skills")
    cwd = env.work_root / "cwd"
    cwd.mkdir()
    run_env = {**env.subprocess_env(), "CODEX_HOME": "relative-codex"}

    result = ApmLifecycleRunner((str(apm_binary_path),)).run(
        (*_DISCOVER, "--global"), cwd=cwd, env=run_env
    )

    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(result.stdout)
    found = {f["path"]: f["status"] for f in report["findings"]}
    assert found.get(".claude/skills/demo") == "supported", sorted(found)


def test_copilot_app_database_root_blocks_no_project_discovery(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6784 review: Copilot App's root (~/.copilot, a database, no skills primitive)
    holds nothing to adopt. With the target opted in and data.db present, project
    discovery reports no unsafe finding for it and --apply records the project skill."""
    env = _env(tmp_path)
    cwd = env.work_root / "project"
    cwd.mkdir()
    _skill(cwd, ".claude/skills")
    (env.home / ".copilot").mkdir()
    (env.home / ".copilot" / "data.db").write_bytes(b"")
    runner = ApmLifecycleRunner((str(apm_binary_path),))
    enabled = runner.run(
        ("experimental", "enable", "copilot-app"), cwd=cwd, env=env.subprocess_env()
    )
    assert enabled.returncode == 0, enabled.stdout + enabled.stderr

    result = _discover(env, apm_binary_path, cwd)

    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(result.stdout)
    assert [f for f in report["findings"] if f["status"] == "unsafe"] == [], report["findings"]
    found = {f["path"]: f["status"] for f in report["findings"]}
    assert found.get(".claude/skills/demo") == "supported", sorted(found)
    applied = runner.run(
        ("init", "--discover", "--apply", "--yes"), cwd=cwd, env=env.subprocess_env()
    )
    assert applied.returncode == 0, applied.stdout + applied.stderr
    assert "./.claude/skills/demo" in (cwd / "apm.yml").read_text("utf-8")


def test_discover_global_keeps_install_s_experimental_gate_for_openclaw(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Parity includes install's gate: with openclaw's flag off, install -g deploys
    nothing there, so discovery records nothing under ~/.openclaw either."""
    env = _env(tmp_path)
    _skill(env.home, ".openclaw/skills")
    cwd = env.work_root / "cwd"
    cwd.mkdir()

    result = _discover(env, apm_binary_path, cwd, "--global")

    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(result.stdout)
    assert not [f for f in report["findings"] if f["path"].startswith(".openclaw/")], report
    assert report["additions"] == [], report["additions"]


@pytest.mark.parametrize("scope", ["project", "global"])
def test_install_places_grok_bot_skills_under_agent_data_workflows(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    """The decider for grok-bot (#6784): install deploys its skills to the skills
    mapping's folder, agent-data/workflows/<name>/SKILL.md, at both scopes."""
    env = _env(tmp_path)
    project = env.work_root / "project"
    if scope == "project":
        _skill(project / "pkgs" / "demo" / ".apm", "skills")
        (project / "pkgs" / "demo" / "apm.yml").write_text("name: demo\nversion: 1.0.0\n", "utf-8")
        (project / "apm.yml").write_text(
            "name: c\nversion: 1.0.0\ndependencies:\n  apm:\n    - path: ./pkgs/demo\n", "utf-8"
        )
        args, base = ("install", "--target", "grok-bot", "--no-policy"), project
    else:
        project.mkdir(parents=True)
        _skill(env.config_root, "skills")
        (env.config_root / "apm.yml").write_text(
            "name: u\nversion: 1.0.0\ndependencies:\n  apm: []\n", "utf-8"
        )
        args, base = ("install", "-g", "--target", "grok-bot", "--no-policy"), env.home

    result = ApmLifecycleRunner((str(apm_binary_path),)).run(
        args, cwd=project, env=env.subprocess_env()
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert (base / "agent-data" / "workflows" / "demo" / "SKILL.md").read_bytes() == _SKILL
    assert "skill(s) integrated -> agent-data/workflows/" in result.stdout, result.stdout


@pytest.mark.parametrize("scope", ["project", "global"])
def test_discover_finds_grok_bot_skills_where_install_places_them(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    env = _env(tmp_path)
    cwd = env.work_root / "project"
    cwd.mkdir()
    base = env.home if scope == "global" else cwd
    _skill(base, "agent-data/workflows")

    result = _discover(env, apm_binary_path, cwd, *(("--global",) if scope == "global" else ()))

    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(result.stdout)
    found = {f["path"]: (f["status"], f["kind"]) for f in report["findings"]}
    assert found.get("agent-data/workflows/demo") == ("supported", "package"), sorted(found)


@pytest.mark.parametrize("scope", ["project", "global"])
def test_discover_findings_for_the_roots_that_already_worked_are_unchanged(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    """Control for #6784: the same findings, field for field, as before the fix."""
    env = _env(tmp_path)
    cwd = env.work_root / "project"
    cwd.mkdir()
    base = env.home if scope == "global" else cwd
    for index, root in enumerate(_WORKING):
        _skill(base, root, f"demo{index}")

    result = _discover(env, apm_binary_path, cwd, *(("--global",) if scope == "global" else ()))

    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(result.stdout)

    assert report["scope"] == scope
    expected = sorted(enumerate(_WORKING), key=lambda item: item[1])
    findings = [
        {**finding, "dependency": Path(finding["dependency"]["path"])}
        for finding in report["findings"]
    ]
    assert findings == [
        {
            "dependency": _declared(report, root, f"demo{index}"),
            "kind": "package",
            "path": f"{root}/demo{index}",
            "reason": "Existing local package; only a dependency will be added.",
            "status": "supported",
        }
        for index, root in expected
    ], report["findings"]
    assert [Path(a["path"]) for a in report["additions"]] == [
        _declared(report, root, f"demo{index}") for index, root in expected
    ]
