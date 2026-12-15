"""Acceptance tests for the Pi coding agent target (#2908).

Accepted layout (apm-scope:v1 record on #2908, CTO verdict 2026-12-02):
  - skills       -> .agents/skills/<n>/SKILL.md (project),
                    ~/.pi/agent/skills/<n>/SKILL.md (user)
  - commands     -> .pi/prompts/<n>.md (project), ~/.pi/agent/prompts/<n>.md (user),
                    rendered as Claude-style commands (Pi prompt templates)
  - instructions -> compile-only into AGENTS.md
  - detection    -> .pi/ directory; included in --target all
  - user root    -> $PI_CODING_AGENT_DIR (absolute), default ~/.pi/agent
  - trust        -> a project install prints one [i] hint that Pi loads project
                    resources only after project trust; APM never writes
                    Pi's trust.json or settings.json

These assert public behaviour (CLI output and files, resolved targets, the
integrators' writes), not the profile's data shape. Paths live in ``LAYOUT``.
Red-first: on main there is no ``pi`` target.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from apm_cli.integration.command_integrator import CommandIntegrator
from apm_cli.integration.skill_integrator import SkillIntegrator
from apm_cli.integration.targets import active_targets, resolve_targets
from apm_cli.models.apm_package import (
    APMPackage,
    GitReferenceType,
    PackageInfo,
    PackageType,
    ResolvedReference,
)

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-LAW-routing.authorized_targets_only"),
]

SKILL = "pi-kit"
COMMAND = "review"
INSTRUCTION_MARKER = "PI_KIT_INSTRUCTION_MARKER"
LAYOUT = {
    "project": {"skill": f".agents/skills/{SKILL}/SKILL.md", "prompt": f".pi/prompts/{COMMAND}.md"},
    "user": {"skill": f"skills/{SKILL}/SKILL.md", "prompt": f"prompts/{COMMAND}.md"},
}
USER_ROOT = ".pi/agent"


def trust_hints(output: str) -> list[str]:
    """``[i]`` status blocks (wrapped lines included) that mention trust."""
    blocks = re.split(r"(?m)^(?=\s*\[[a-z!*+>]\])", output)
    return [b for b in blocks if b.lstrip().startswith("[i]") and re.search(r"\btrust", b, re.I)]


def _package_info(package_dir: Path, name: str, package_type: PackageType | None = None):
    package = APMPackage(
        name=name, version="1.0.0", package_path=package_dir, source=f"github.com/test/{name}"
    )
    ref = ResolvedReference(
        original_ref="main",
        ref_type=GitReferenceType.BRANCH,
        resolved_commit="abc123",
        ref_name="main",
    )
    return PackageInfo(
        package=package,
        install_path=package_dir,
        resolved_reference=ref,
        installed_at=datetime.now().isoformat(),
        package_type=package_type,
    )


def _author(root: Path) -> Path:
    """An APM package with one skill, one command and one instruction."""
    (root / ".apm" / "skills" / SKILL).mkdir(parents=True)
    (root / ".apm" / "prompts").mkdir(parents=True)
    (root / ".apm" / "instructions").mkdir(parents=True)
    (root / "apm.yml").write_text(f"name: {SKILL}\nversion: 1.0.0\n", encoding="utf-8")
    (root / ".apm" / "skills" / SKILL / "SKILL.md").write_text(
        f"---\nname: {SKILL}\ndescription: Pi kit skill\n---\n\nUse the kit.\n", encoding="utf-8"
    )
    (root / ".apm" / "prompts" / f"{COMMAND}.prompt.md").write_text(
        "---\ndescription: Review the change\n---\n\nReview the change.\n", encoding="utf-8"
    )
    (root / ".apm" / "instructions" / "kit.instructions.md").write_text(
        f"---\napplyTo: '**'\ndescription: kit\n---\n\n{INSTRUCTION_MARKER}\n", encoding="utf-8"
    )
    return root


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(Path, "home", staticmethod(lambda: home))
    monkeypatch.delenv("PI_CODING_AGENT_DIR", raising=False)
    project = tmp_path / "project"
    (project / ".pi").mkdir(parents=True)
    (project / "apm.yml").write_text("name: consumer\nversion: 1.0.0\n", encoding="utf-8")
    monkeypatch.chdir(project)
    return SimpleNamespace(home=home, project=project, package=_author(tmp_path / "pkg"))


def _pi_profiles(root: Path, *, user_scope: bool = False) -> list:
    profiles = resolve_targets(root, user_scope=user_scope, explicit_target="pi")
    assert [p.name for p in profiles] == ["pi"], "no pi target resolved"
    return profiles


def _apm(*args: str):
    from apm_cli.cli import cli

    return CliRunner().invoke(cli, list(args))


def _files(root: Path) -> set[str]:
    if not root.exists():
        return set()
    return {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}


# -- catalog, detection, selection ---------------------------------------------


def test_apm_targets_lists_pi_with_its_signal(world) -> None:
    result = _apm("targets", "--json", "--all")

    assert result.exit_code == 0, result.output
    assert '"pi"' in result.output, result.output
    active = {p.name for p in active_targets(world.project, None)}
    assert "pi" in active


def _pi_status(output: str) -> str | None:
    # Skip status lines (such as "[!] A new version...") before the JSON array.
    start = next(i for i, line in enumerate(output.splitlines()) if line.strip() == "[")
    rows = json.loads("\n".join(output.splitlines()[start:]))
    return next((row["status"] for row in rows if row["target"] == "pi"), None)


def test_pi_is_detected_only_from_its_own_dir(world) -> None:
    (world.project / ".pi").rmdir()
    (world.project / ".agents" / "skills").mkdir(parents=True)

    shared_only = _apm("targets", "--json")

    assert shared_only.exit_code == 0, shared_only.output
    assert _pi_status(shared_only.output) == "inactive", shared_only.output

    (world.project / ".pi").mkdir()
    detected = _apm("targets", "--json")

    assert detected.exit_code == 0, detected.output
    assert _pi_status(detected.output) == "active", detected.output


def test_pi_is_included_in_target_all(world) -> None:
    result = _apm("install", str(world.package), "--target", "all")

    assert result.exit_code == 0, result.output
    assert (world.project / LAYOUT["project"]["prompt"]).is_file(), result.output
    assert (world.project / ".claude").is_dir(), "sanity: all also reaches claude"


# -- integrators: commands and skills at both scopes ---------------------------


def test_pi_commands_render_as_prompt_templates(world) -> None:
    (profile,) = _pi_profiles(world.project)

    result = CommandIntegrator().integrate_commands_for_target(
        profile, _package_info(world.package, SKILL), world.project
    )

    assert result.files_integrated == 1
    prompt = world.project / LAYOUT["project"]["prompt"]
    text = prompt.read_text(encoding="utf-8")
    assert "Review the change." in text
    assert "description: Review the change" in text, text
    assert _files(world.project / ".pi") == {f"prompts/{COMMAND}.md"}


def _skill_package(root: Path) -> Path:
    root.mkdir()
    (root / "SKILL.md").write_text(
        f"---\nname: {SKILL}\ndescription: Pi kit skill\n---\n\nUse the kit.\n", encoding="utf-8"
    )
    return root


def test_pi_project_skills_deploy_to_shared_agents_skills(world) -> None:
    profiles = _pi_profiles(world.project)
    package = _skill_package(world.project.parent / SKILL)

    result = SkillIntegrator().integrate_package_skill(
        _package_info(package, SKILL, PackageType.CLAUDE_SKILL), world.project, targets=profiles
    )

    assert result.skill_created is True
    assert (world.project / LAYOUT["project"]["skill"]).is_file()
    assert not (world.project / ".pi" / "skills").exists()


@pytest.mark.parametrize("override", [False, True], ids=["default", "PI_CODING_AGENT_DIR"])
def test_pi_user_skills_deploy_to_the_pi_user_root(world, monkeypatch, override) -> None:
    agent_dir = world.home.parent / "pi-agent-elsewhere"
    if override:
        monkeypatch.setenv("PI_CODING_AGENT_DIR", str(agent_dir))
    user_root = agent_dir if override else world.home / USER_ROOT
    profiles = _pi_profiles(world.home, user_scope=True)
    package = _skill_package(world.project.parent / SKILL)

    result = SkillIntegrator().integrate_package_skill(
        _package_info(package, SKILL, PackageType.CLAUDE_SKILL), world.home, targets=profiles
    )

    assert result.skill_created is True
    assert (user_root / LAYOUT["user"]["skill"]).is_file(), _files(world.home.parent)
    assert not (world.home / ".agents").exists(), "user-scope Pi skills belong under the Pi root"
    if override:
        assert not (world.home / ".pi").exists(), "PI_CODING_AGENT_DIR must replace ~/.pi/agent"


# -- CLI install: layout, compile hint, trust hint ------------------------------


def test_pi_project_install_deploys_layout_and_prints_one_trust_hint(world) -> None:
    result = _apm("install", str(world.package), "--target", "pi")

    assert result.exit_code == 0, result.output
    for rel in LAYOUT["project"].values():
        assert (world.project / rel).is_file(), f"{rel} missing\n{result.output}"
    hints = trust_hints(result.output)
    assert len(hints) == 1, f"expected one [i] Pi trust hint, got {hints}\n{result.output}"
    assert "apm compile" in result.output and "AGENTS.md" in result.output, result.output
    assert INSTRUCTION_MARKER not in "".join(
        p.read_text(encoding="utf-8") for p in (world.project / ".pi").rglob("*.md")
    ), "instructions are compile-only for Pi"
    assert not (world.home / USER_ROOT / "trust.json").exists()
    assert not (world.project / ".pi" / "settings.json").exists()


def test_pi_local_only_install_still_prints_the_trust_hint(world) -> None:
    """A project deploying only its own .apm skill (no dependency) gets the hint too."""
    skill = world.project / ".apm" / "skills" / "local-skill" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: local-skill\ndescription: local\n---\n\nUse local.\n", "utf-8")

    result = _apm("install", "--target", "pi")

    assert result.exit_code == 0, result.output
    assert (world.project / ".agents" / "skills" / "local-skill" / "SKILL.md").is_file()
    hints = trust_hints(result.output)
    assert len(hints) == 1, f"expected one [i] Pi trust hint, got {hints}\n{result.output}"


def test_pi_compile_writes_agents_md(world) -> None:
    installed = _apm("install", str(world.package), "--target", "pi")
    assert installed.exit_code == 0, installed.output

    result = _apm("compile", "--target", "pi")

    assert result.exit_code == 0, result.output
    assert INSTRUCTION_MARKER in (world.project / "AGENTS.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("override", [False, True], ids=["default", "PI_CODING_AGENT_DIR"])
def test_pi_user_install_uses_the_pi_user_root_without_trust_hint(
    world, monkeypatch, override
) -> None:
    agent_dir = world.home.parent / "pi-agent-elsewhere"
    if override:
        monkeypatch.setenv("PI_CODING_AGENT_DIR", str(agent_dir))
    user_root = agent_dir if override else world.home / USER_ROOT
    before_project = _files(world.project)

    result = _apm("install", "-g", str(world.package), "--target", "pi")

    assert result.exit_code == 0, result.output
    for rel in LAYOUT["user"].values():
        assert (user_root / rel).is_file(), f"{rel} missing under {user_root}\n{result.output}"
    assert not trust_hints(result.output), result.output
    assert not (user_root / "trust.json").exists()
    assert not (user_root / "settings.json").exists()
    assert _files(world.project) == before_project, "a user-scope install wrote the project"


def test_pi_settings_json_is_never_written(world) -> None:
    settings = world.project / ".pi" / "settings.json"
    settings.write_text(json.dumps({"theme": "dark"}) + "\n", encoding="utf-8")
    before = settings.read_bytes()

    result = _apm("install", str(world.package), "--target", "pi")

    assert result.exit_code == 0, result.output
    assert settings.read_bytes() == before
