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
import yaml

from apm_cli.lens.ci_scope import CI_ENV_VARS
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
    # Outside CI unless a cell sets it: a CI runner's own markers redact local paths.
    base = {k: v for k, v in os.environ.items() if k not in CI_ENV_VARS}
    return IsolatedApmEnvironment.create(tmp_path / "scenario", base_env=base)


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


@pytest.mark.parametrize(
    ("outside", "ci"),
    [(True, True), (True, False), (False, False)],
    ids=["outside-home-ci", "outside-home", "inside-home"],
)
def test_a_hermes_home_outside_the_home_folder_is_read_within_its_root(
    tmp_path: Path, apm_binary_path: Path, outside: bool, ci: bool
) -> None:
    """#6784: an env-configured target root outside the scan root is read within that
    root, its per-target source boundary, in traversal and admission, so --apply
    records its skill like one under HOME. In CI the finding is named by its local-path
    label, never its parents (#6357). Inside HOME the same HERMES_HOME is discovered
    as before (control)."""
    env = _env(tmp_path)
    hermes = (env.work_root / "external-hermes") if outside else (env.home / "alt-hermes")
    _skill(hermes, "skills")
    _skill(env.home, ".claude/skills", "kept")
    cwd = env.work_root / "cwd"
    cwd.mkdir()
    run_env = {**env.subprocess_env(), "HERMES_HOME": str(hermes)}
    if ci:
        run_env["CI"] = "true"
    runner = ApmLifecycleRunner((str(apm_binary_path),))

    result = runner.run((*_DISCOVER, "--global"), cwd=cwd, env=run_env)

    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(result.stdout)
    assert not [f for f in report["findings"] if "outside the home folder" in f["reason"]]
    hermes_findings = [
        f
        for f in report["findings"]
        if "hermes" in f["path"] or f["path"].startswith("[local-path] demo #")
    ]
    assert [f["status"] for f in hermes_findings] == ["supported"], report["findings"]
    if outside and ci:
        assert hermes_findings[0]["path"].startswith("[local-path] demo #"), hermes_findings
        assert str(env.work_root) not in json.dumps([f["path"] for f in report["findings"]]), (
            report["findings"]
        )
    elif outside:
        assert hermes_findings[0]["path"] == str(hermes / "skills" / "demo"), hermes_findings
    else:
        assert hermes_findings[0]["path"] == "alt-hermes/skills/demo", hermes_findings
    applied = runner.run(
        ("init", "--discover", "--apply", "--yes", "--global"), cwd=cwd, env=run_env
    )
    assert applied.returncode == 0, applied.stdout + applied.stderr
    declared = (env.config_root / "apm.yml").read_text("utf-8")
    assert "kept" in declared, declared
    assert (hermes / "skills" / "demo").as_posix() in declared, declared


def test_a_hermes_home_that_holds_the_home_folder_is_not_read(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6784 boundary: a configured root that contains HOME would widen the scan past one
    target's root, so it is named with why and never scanned or recorded."""
    env = _env(tmp_path)
    wide = env.home.parent
    _skill(wide, "skills", "wide")
    cwd = env.work_root / "cwd"
    cwd.mkdir()
    run_env = {**env.subprocess_env(), "HERMES_HOME": str(wide)}
    runner = ApmLifecycleRunner((str(apm_binary_path),))

    result = runner.run((*_DISCOVER, "--global"), cwd=cwd, env=run_env)

    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(result.stdout)
    (finding,) = [f for f in report["findings"] if "hermes files" in f["reason"]]
    assert finding["status"] == "unsupported", finding
    assert finding["reason"].endswith(
        "are outside the home folder and were not scanned: "
        "the configured root contains the home folder"
    ), finding
    assert not [f for f in report["findings"] if "wide" in f["path"]], report["findings"]
    applied = runner.run(
        ("init", "--discover", "--apply", "--yes", "--global"), cwd=cwd, env=run_env
    )
    assert applied.returncode == 0, applied.stdout + applied.stderr
    manifest = env.config_root / "apm.yml"
    assert not manifest.exists() or "wide" not in manifest.read_text("utf-8")


@pytest.mark.skipif(os.name == "nt", reason="the cell needs a directory symlink")
def test_a_link_out_of_an_outside_hermes_home_is_refused(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6784 boundary: under an outside HERMES_HOME a skill that links out of that root is
    unsafe in traversal and refused by --apply, never recorded."""
    env = _env(tmp_path)
    hermes = env.work_root / "external-hermes"
    (hermes / "skills").mkdir(parents=True)
    elsewhere = env.work_root / "elsewhere"
    _skill(elsewhere, "skills", "escaped")
    (hermes / "skills" / "escaped").symlink_to(
        elsewhere / "skills" / "escaped", target_is_directory=True
    )
    cwd = env.work_root / "cwd"
    cwd.mkdir()
    run_env = {**env.subprocess_env(), "HERMES_HOME": str(hermes)}
    runner = ApmLifecycleRunner((str(apm_binary_path),))

    result = runner.run((*_DISCOVER, "--global"), cwd=cwd, env=run_env)

    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(result.stdout)
    escaped = [f for f in report["findings"] if "escaped" in f["path"]]
    assert escaped and {f["status"] for f in escaped} == {"unsafe"}, report["findings"]
    applied = runner.run(
        ("init", "--discover", "--apply", "--yes", "--global"), cwd=cwd, env=run_env
    )
    said = applied.stdout + applied.stderr
    assert applied.returncode == 1, said  # --apply refuses while a path is unsafe
    assert "Unsafe paths" in said, said
    manifest = env.config_root / "apm.yml"
    assert not manifest.exists() or "escaped" not in manifest.read_text("utf-8")


@pytest.mark.skipif(os.name == "nt", reason="the cell needs a directory symlink")
def test_a_linked_hermes_root_under_home_stays_unsafe(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """QL check on the outside-HOME fold: only a root an env variable places outside the
    scan root is named and skipped. A ~/.hermes symlink that resolves outside HOME is a
    link under the scan root, so it is still reported unsafe, never downgraded."""
    env = _env(tmp_path)
    elsewhere = env.work_root / "elsewhere-hermes"
    _skill(elsewhere, "skills")
    (env.home / ".hermes").symlink_to(elsewhere, target_is_directory=True)
    cwd = env.work_root / "cwd"
    cwd.mkdir()

    result = _discover(env, apm_binary_path, cwd, "--global")

    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(result.stdout)
    hermes = {f["path"]: f["status"] for f in report["findings"] if ".hermes" in f["path"]}
    assert hermes and set(hermes.values()) == {"unsafe"}, report["findings"]
    assert "outside the home folder" not in result.stdout, result.stdout


@pytest.mark.skipif(os.name == "nt", reason="the cell needs a directory symlink")
def test_a_linked_configured_hermes_home_under_home_stays_unsafe(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6784 review: HERMES_HOME set to a link under HOME is checked as configured, not
    as the folder it resolves to, so the linked skills stay unsafe and --apply refuses."""
    env = _env(tmp_path)
    private = env.home / "private-hermes"
    _skill(private, "skills")
    (env.home / "linked-hermes").symlink_to(private, target_is_directory=True)
    cwd = env.work_root / "cwd"
    cwd.mkdir()
    run_env = {**env.subprocess_env(), "HERMES_HOME": str(env.home / "linked-hermes")}
    runner = ApmLifecycleRunner((str(apm_binary_path),))

    result = runner.run((*_DISCOVER, "--global"), cwd=cwd, env=run_env)

    assert result.returncode == 0, result.stdout + result.stderr
    found = {f["path"]: f["status"] for f in json.loads(result.stdout)["findings"]}
    hermes = {path: status for path, status in found.items() if "hermes" in path.split("/")[0]}
    assert hermes and set(hermes.values()) == {"unsafe"}, found
    applied = runner.run(
        ("init", "--discover", "--apply", "--yes", "--global"), cwd=cwd, env=run_env
    )
    assert applied.returncode != 0, applied.stdout + applied.stderr
    assert not (env.config_root / "apm.yml").exists()


def test_several_onedrive_tenants_name_cowork_and_keep_discovering(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6784 review: Cowork with two OneDrive tenants and no override cannot pick a root.
    Discovery names it once with the remedy and still reports every other target;
    install keeps refusing it (strict)."""
    env = _env(tmp_path)
    for tenant in ("OneDrive-Contoso", "OneDrive-Fabrikam"):
        (env.home / "Library" / "CloudStorage" / tenant).mkdir(parents=True)
    _skill(env.home, ".claude/skills", "kept")
    cwd = env.work_root / "cwd"
    cwd.mkdir()
    run_env = {**env.subprocess_env()}
    run_env.pop("APM_COPILOT_COWORK_SKILLS_DIR", None)
    runner = ApmLifecycleRunner((str(apm_binary_path),))
    enabled = runner.run(("experimental", "enable", "copilot-cowork"), cwd=cwd, env=run_env)
    assert enabled.returncode == 0, enabled.stdout + enabled.stderr

    result = runner.run((*_DISCOVER, "--global"), cwd=cwd, env=run_env)

    assert result.returncode == 0, result.stdout + result.stderr
    findings = json.loads(result.stdout)["findings"]
    cowork = [f for f in findings if f["path"] == "copilot-cowork"]
    assert [f["status"] for f in cowork] == ["unsupported"], findings
    assert "Set APM_COPILOT_COWORK_SKILLS_DIR to the Cowork skills folder" in cowork[0]["reason"]
    assert "CloudStorage" not in result.stdout, result.stdout
    assert {f["path"]: f["status"] for f in findings}.get(".claude/skills/kept") == "supported"
    applied = runner.run(
        ("init", "--discover", "--apply", "--yes", "--global"), cwd=cwd, env=run_env
    )
    assert applied.returncode == 0, applied.stdout + applied.stderr
    assert "kept" in (env.config_root / "apm.yml").read_text("utf-8")
    strict = runner.run(("install", "--target", "copilot-cowork", "--global"), cwd=cwd, env=run_env)
    assert strict.returncode != 0 and "Multiple OneDrive" in strict.stdout + strict.stderr
    # The named remedy converges: with the override set, Cowork's skills are scanned.
    chosen = env.home / "Library" / "CloudStorage" / "OneDrive-Contoso" / "cowork-skills"
    _skill(chosen, ".", "shared")
    fixed_env = {**run_env, "APM_COPILOT_COWORK_SKILLS_DIR": str(chosen)}
    fixed = runner.run((*_DISCOVER, "--global"), cwd=cwd, env=fixed_env)
    assert fixed.returncode == 0, fixed.stdout + fixed.stderr
    after = {f["path"]: f["status"] for f in json.loads(fixed.stdout)["findings"]}
    assert "copilot-cowork" not in after, after
    shared = "Library/CloudStorage/OneDrive-Contoso/cowork-skills/shared"
    assert after.get(shared) == "supported", after


@pytest.mark.skipif(os.name == "nt", reason="the cell needs a directory symlink")
@pytest.mark.parametrize("source", ["env", "config"])
def test_a_linked_cowork_skills_dir_under_home_stays_unsafe(
    tmp_path: Path, apm_binary_path: Path, source: str
) -> None:
    """#6784 review: a Cowork skills folder chosen by APM_COPILOT_COWORK_SKILLS_DIR or the
    persisted config that is a link under HOME is checked as configured, not as the folder
    it resolves to: its skills stay unsafe and --apply refuses."""
    env = _env(tmp_path)
    _skill(env.home / "real-cowork", ".", "shared")
    linked = env.home / "linked-cowork"
    linked.symlink_to(env.home / "real-cowork", target_is_directory=True)
    cwd = env.work_root / "cwd"
    cwd.mkdir()
    run_env = {**env.subprocess_env()}
    run_env.pop("APM_COPILOT_COWORK_SKILLS_DIR", None)
    runner = ApmLifecycleRunner((str(apm_binary_path),))
    enabled = runner.run(("experimental", "enable", "copilot-cowork"), cwd=cwd, env=run_env)
    assert enabled.returncode == 0, enabled.stdout + enabled.stderr
    if source == "env":
        run_env["APM_COPILOT_COWORK_SKILLS_DIR"] = str(linked)
    else:
        chosen = runner.run(
            ("config", "set", "copilot-cowork-skills-dir", str(linked)), cwd=cwd, env=run_env
        )
        assert chosen.returncode == 0, chosen.stdout + chosen.stderr

    result = runner.run((*_DISCOVER, "--global"), cwd=cwd, env=run_env)

    assert result.returncode == 0, result.stdout + result.stderr
    found = {f["path"]: f["status"] for f in json.loads(result.stdout)["findings"]}
    cowork = {path: status for path, status in found.items() if "cowork" in path.split("/")[0]}
    assert cowork and set(cowork.values()) == {"unsafe"}, found
    applied = runner.run(
        ("init", "--discover", "--apply", "--yes", "--global"), cwd=cwd, env=run_env
    )
    assert applied.returncode != 0, applied.stdout + applied.stderr
    assert not (env.config_root / "apm.yml").exists()


@pytest.mark.parametrize(
    ("variable", "natives"),
    [
        ("CODEX_HOME", ("agents/reviewer.toml",)),
        ("CLAUDE_CONFIG_DIR", ("agents/reviewer.md", "rules/style.md", "hooks/hooks.json")),
    ],
    ids=["codex", "claude"],
)
def test_every_env_rooted_target_outside_home_admits_its_skills_only(
    tmp_path: Path, apm_binary_path: Path, variable: str, natives: tuple[str, ...]
) -> None:
    """#6784 (QL): the outside-HOME boundary holds for every target whose root an env
    variable sets (USER_ROOT_VARIABLES), not just hermes: its skills are discovered and
    applied beside the ones inside HOME, and its other native folders are never read."""
    env = _env(tmp_path)
    external = env.work_root / f"ext-{variable.lower()}"
    for native in natives:
        (external / native).parent.mkdir(parents=True, exist_ok=True)
        (external / native).write_text("x\n", "utf-8")
    _skill(external, "skills", "remote")
    _skill(env.home, ".agents/skills", "kept")
    cwd = env.work_root / "cwd"
    cwd.mkdir()
    run_env = {**env.subprocess_env(), variable: str(external)}
    runner = ApmLifecycleRunner((str(apm_binary_path),))

    result = runner.run((*_DISCOVER, "--global"), cwd=cwd, env=run_env)

    assert result.returncode == 0, result.stdout + result.stderr
    findings = json.loads(result.stdout)["findings"]
    assert [f for f in findings if f["status"] == "unsafe"] == [], findings
    assert [f for f in findings if "outside the home folder" in f["reason"]] == [], findings
    # Matched by the dependency path: CI redacts an outside root's finding path.
    # package_entry spells a global dependency path with forward slashes.
    outside = [
        f
        for f in findings
        if f["dependency"] and f["dependency"]["path"].startswith(external.as_posix())
    ]
    assert [f["status"] for f in outside] == ["supported"], findings
    assert outside[0]["dependency"]["path"] == (external / "skills" / "remote").as_posix(), outside
    assert {f["path"]: f["status"] for f in findings}.get(".agents/skills/kept") == "supported"
    applied = runner.run(
        ("init", "--discover", "--apply", "--yes", "--global"), cwd=cwd, env=run_env
    )
    said = applied.stdout + applied.stderr
    assert applied.returncode == 0, said
    assert "outside the home folder" not in said, said
    declared = yaml.safe_load((env.config_root / "apm.yml").read_text("utf-8"))
    paths = {Path(dep["path"]).name for dep in declared["dependencies"]["apm"]}
    assert paths == {"kept", "remote"}, declared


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


@pytest.mark.parametrize("outside", [True, False], ids=["outside-home", "inside-home"])
def test_discovery_after_a_global_install_into_an_outside_hermes_home_completes(
    tmp_path: Path, apm_binary_path: Path, outside: bool
) -> None:
    """Copilot on #6930: once apm install -g deployed into HERMES_HOME outside HOME,
    discovery read that deployment claim against the scan root (HOME) and aborted.
    Claims are read through the same per-target client-root boundary, so discovery
    completes and still lists the hermes skill. Inside HOME: unchanged (control)."""
    env = _env(tmp_path)
    hermes = (env.work_root / "external-hermes") if outside else (env.home / "alt-hermes")
    _skill(hermes, "skills")
    cwd = env.work_root / "cwd"
    cwd.mkdir()
    run_env = {**env.subprocess_env(), "HERMES_HOME": str(hermes)}
    runner = ApmLifecycleRunner((str(apm_binary_path),))
    applied = runner.run(
        ("init", "--discover", "--apply", "--yes", "--global"), cwd=cwd, env=run_env
    )
    assert applied.returncode == 0, applied.stdout + applied.stderr
    installed = runner.run(("install", "--global", "--target", "hermes"), cwd=cwd, env=run_env)
    assert installed.returncode == 0, installed.stdout + installed.stderr
    assert (hermes / "skills" / "demo" / "SKILL.md").is_file() or any(
        "hermes" in line for line in installed.stdout.splitlines()
    ), installed.stdout

    again = runner.run((*_DISCOVER, "--global"), cwd=cwd, env=run_env)

    assert again.returncode == 0, again.stdout + again.stderr
    report = json.loads(again.stdout)
    named = [f for f in report["findings"] if "demo" in f["path"]]
    # Negative control (#6941): a plain claim under a root the scan reads stays managed.
    assert named and {f["status"] for f in named} == {"managed"}, report["findings"]


def test_a_claim_outside_every_read_root_is_named_once_and_never_offered(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """QL on #6941: a deployment claim under no root discovery reads (HERMES_HOME was
    unset after a global install into it) is skipped and named once; its file is never
    reported as unmanaged or offered for adoption, and discovery still completes."""
    env = _env(tmp_path)
    hermes = env.work_root / "external-hermes"
    _skill(hermes, "skills")
    cwd = env.work_root / "cwd"
    cwd.mkdir()
    with_root = {**env.subprocess_env(), "HERMES_HOME": str(hermes)}
    runner = ApmLifecycleRunner((str(apm_binary_path),))
    applied = runner.run(
        ("init", "--discover", "--apply", "--yes", "--global"), cwd=cwd, env=with_root
    )
    assert applied.returncode == 0, applied.stdout + applied.stderr
    installed = runner.run(("install", "--global", "--target", "hermes"), cwd=cwd, env=with_root)
    assert installed.returncode == 0, installed.stdout + installed.stderr

    again = runner.run((*_DISCOVER, "--global"), cwd=cwd, env=env.subprocess_env())

    assert again.returncode == 0, again.stdout + again.stderr
    findings = json.loads(again.stdout)["findings"]
    named = [f for f in findings if "every configured client root" in f["reason"]]
    paths = [f["path"] for f in named]
    # Two claims (the skill folder and its SKILL.md), each named once, never offered.
    assert len(set(paths)) == len(paths) == 2, findings
    assert sum("SKILL.md" in path for path in paths) == 1, findings
    assert {f["status"] for f in named} == {"unsupported"}, findings
    others = [f for f in findings if f not in named and "demo" in f["path"]]
    assert others == [], findings


def _global_hermes_install(tmp_path: Path, apm_binary_path: Path, hermes_parts: tuple[str, ...]):
    """apm install -g --target hermes into a HERMES_HOME outside HOME (scenario/<parts>)."""
    env = _env(tmp_path)
    hermes = env.home.parent.joinpath(*hermes_parts)
    _skill(hermes, "skills")
    cwd = env.work_root / "cwd"
    cwd.mkdir()
    with_root = {**env.subprocess_env(), "HERMES_HOME": str(hermes)}
    runner = ApmLifecycleRunner((str(apm_binary_path),))
    steps = [
        runner.run(("init", "--discover", "--apply", "--yes", "--global"), cwd=cwd, env=with_root),
        runner.run(("install", "--global", "--target", "hermes"), cwd=cwd, env=with_root),
    ]
    return env, hermes, cwd, runner, with_root, steps


def test_a_claim_under_coworks_chosen_folder_is_managed_never_offered(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Copilot on #6941 (:292): claims are admitted through the very roots the scan reads,
    Cowork's chosen folder included, so a deployed skill under it reads as managed and is
    never also named skipped or offered for adoption."""
    env, hermes, cwd, runner, _, steps = _global_hermes_install(
        tmp_path, apm_binary_path, ("external-hermes",)
    )
    assert [step.returncode for step in steps] == [0, 0], [s.stdout + s.stderr for s in steps]
    cowork = {**env.subprocess_env(), "APM_COPILOT_COWORK_SKILLS_DIR": str(hermes / "skills")}
    enabled = runner.run(("experimental", "enable", "copilot-cowork"), cwd=cwd, env=cowork)
    assert enabled.returncode == 0, enabled.stdout + enabled.stderr

    again = runner.run((*_DISCOVER, "--global"), cwd=cwd, env=cowork)

    assert again.returncode == 0, again.stdout + again.stderr
    findings = json.loads(again.stdout)["findings"]
    demo = [f for f in findings if "demo" in f["path"]]
    assert demo and {f["status"] for f in demo} == {"managed"}, findings


@pytest.mark.skipif(os.name == "nt", reason="needs an unprivileged directory symlink")
def test_a_claim_relinked_into_another_client_root_is_never_managed(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Copilot on #6941 (:314, security): the claim is checked for links within the root
    that holds it as written, before it is resolved, and never retried on another root.
    A Hermes claim swapped for a link to Codex's own skill is named and skipped; the
    Codex skill is never read as managed."""
    env, hermes, cwd, runner, with_root, steps = _global_hermes_install(
        tmp_path, apm_binary_path, ("external-hermes",)
    )
    assert [step.returncode for step in steps] == [0, 0], [s.stdout + s.stderr for s in steps]
    codex = env.home.parent / "external-codex"
    _skill(codex, "skills", "native")
    claimed = hermes / "skills" / "demo"
    for member in claimed.iterdir():
        member.unlink()
    claimed.rmdir()
    claimed.symlink_to(codex / "skills" / "native", target_is_directory=True)

    again = runner.run(
        (*_DISCOVER, "--global"), cwd=cwd, env={**with_root, "CODEX_HOME": str(codex)}
    )

    assert again.returncode == 0, again.stdout + again.stderr
    findings = json.loads(again.stdout)["findings"]
    native = [f for f in findings if "native" in f["path"]]
    assert native and "managed" not in {f["status"] for f in native}, findings
    assert any("crosses a link" in f["reason"] for f in findings), findings


def _escaping_relative_world(tmp_path: Path, apm_binary_path: Path):
    """A global hermes install into HERMES_HOME=scenario/storage/hermes whose lock claims
    are then rewritten to '../hermes/...' from HOME: a relative claim escaping the scan root
    whose suffix also names a real HERMES_HOME folder (Copilot on #6941, :317)."""
    env, hermes, cwd, runner, with_root, steps = _global_hermes_install(
        tmp_path, apm_binary_path, ("storage", "hermes")
    )
    if [step.returncode for step in steps] != [0, 0]:
        raise AssertionError([s.stdout + s.stderr for s in steps])
    lock_path = env.home / ".apm" / "apm.lock.yaml"
    lock = yaml.safe_load(lock_path.read_text(encoding="utf-8"))
    spellings = sorted({str(hermes), os.path.realpath(hermes)}, key=len, reverse=True)
    rewritten = []

    def relative(value):  # every recorded HERMES_HOME path becomes '../hermes/...' from HOME
        if isinstance(value, dict):
            return {key: relative(item) for key, item in value.items()}
        if isinstance(value, list):
            return [relative(item) for item in value]
        if isinstance(value, str):
            for spelling in spellings:
                if value.startswith(spelling + "/"):
                    rewritten.append(value)
                    return "../hermes" + value[len(spelling) :]
        return value

    lock = relative(lock)
    for row in lock.get("deployments") or ():  # the canonical claims: skills/demo under hermes
        if row.get("target") == "hermes" and row.get("kind") == "target-relative":
            rewritten.append(row["value"])
            row["kind"], row["value"] = "project-relative", "../hermes/" + row["value"]
    if not rewritten:
        raise AssertionError(lock)
    lock_path.write_text(yaml.safe_dump(lock, sort_keys=False), encoding="utf-8")

    return env, hermes, cwd, runner, with_root


def test_a_relative_claim_is_never_reanchored_on_a_client_root(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Copilot on #6941 (:317): a relative locator names a path under the scan root that
    wrote it. '../hermes/skills/demo' from HOME is never read as the same suffix under
    HERMES_HOME (scenario/storage/hermes): the claim is named as escaping, and the
    unrelated HERMES_HOME skill is never suppressed as managed."""
    _env, _hermes, cwd, runner, with_root = _escaping_relative_world(tmp_path, apm_binary_path)

    again = runner.run((*_DISCOVER, "--global"), cwd=cwd, env=with_root)

    assert again.returncode == 0, again.stdout + again.stderr
    findings = json.loads(again.stdout)["findings"]
    demo = [f for f in findings if "demo" in f["path"] and "storage" in f["path"]]
    assert demo and "managed" not in {f["status"] for f in demo}, findings
    named = [f for f in findings if "outside the folder that recorded it" in f["reason"]]
    assert named, findings


def test_an_escaping_relative_claim_survives_a_later_prune_and_uninstall(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """QL on #6941 (:317, data-loss oracle): the folder an escaping relative claim names
    ('../hermes/skills/demo' from HOME) is the user's, never APM's. After discovery names
    the claim, a later prune and an uninstall of the dependency leave its bytes untouched."""
    env, _hermes, cwd, runner, with_root = _escaping_relative_world(tmp_path, apm_binary_path)
    users = env.home.parent / "hermes" / "skills" / "demo" / "SKILL.md"
    users.parent.mkdir(parents=True)
    users.write_bytes(b"---\nname: demo\ndescription: Mine\n---\nThe user's own skill.\n")
    before = users.read_bytes()
    discovered = runner.run((*_DISCOVER, "--global"), cwd=cwd, env=with_root)
    assert discovered.returncode == 0, discovered.stdout + discovered.stderr
    manifest = yaml.safe_load((env.home / ".apm" / "apm.yml").read_text(encoding="utf-8"))
    entry = manifest["dependencies"]["apm"][0]
    reference = entry["path"] if isinstance(entry, dict) else entry

    pruned = runner.run(("prune", "--global"), cwd=cwd, env=with_root)
    uninstalled = runner.run(("uninstall", "--global", reference), cwd=cwd, env=with_root)

    args = (pruned.stdout + pruned.stderr, uninstalled.stdout + uninstalled.stderr)
    assert users.is_file() and users.read_bytes() == before, args
