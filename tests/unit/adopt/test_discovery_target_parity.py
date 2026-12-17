"""`apm init --discover` reads skills where `apm install` puts them, per target and scope (#6784).

Parity, not a parallel map: for every registered target and scope the expected root
comes from install's own owner (``resolve_targets`` -> ``skills_rel_root``), and a
skill folder placed there must be a ``supported`` discovery finding. A target with
no skill folder to pin at a scope is classified from install's resolution and the
registry (no profile, or no skills primitive), never from a folder name.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from apm_cli.adopt.discovery import discover
from apm_cli.integration.targets import (
    KNOWN_TARGETS,
    USER_ROOT_ENV_VARS,
    resolve_targets,
    scoped_profile_or_none,
)

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-INV-I5", "P-INV-I7"),
]

_SCOPES = ("project", "user")


def _install_profile(base: Path, name: str, *, user_scope: bool):
    """The profile ``apm install [--global] --target <name>`` deploys through, or None."""
    profiles = resolve_targets(
        base, user_scope=user_scope, explicit_target=name, create_config=False
    )
    return profiles[0] if profiles else None


def _exclusion(profile, *, user_scope: bool) -> str | None:
    """Why install's *profile* gives init no skill folder to pin, from registry facts."""
    if profile is None:
        return "install resolves no profile at this scope"
    if profile.primitives.get("skills") is None:
        return "no skills primitive"
    if not user_scope and not profile.project_scope_supported:
        return "a dynamic user-only root: install refuses it at project scope"
    return None  # a skills primitive is always a cell, whatever its folder is named


def _cells() -> list[tuple[str, str]]:
    return [(name, scope) for name in KNOWN_TARGETS for scope in _SCOPES]


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An isolated HOME where every flag-gated target is opted in, as a user would."""
    import json

    from apm_cli import config

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("APM_HOME", raising=False)
    for variable in set(USER_ROOT_ENV_VARS.values()):
        monkeypatch.delenv(variable, raising=False)
    # Copilot Cowork deploys to a dynamic root (a OneDrive skills folder under HOME).
    cowork = home / "OneDrive" / "cowork-skills"
    cowork.mkdir(parents=True)
    monkeypatch.setenv("APM_COPILOT_COWORK_SKILLS_DIR", str(cowork))
    flags = {
        flag: True
        for profile in KNOWN_TARGETS.values()
        if (flag := profile.capability.experimental_flag) is not None
    }
    (home / ".apm").mkdir()
    (home / ".apm" / "config.json").write_text(json.dumps({"experimental": flags}), "utf-8")
    config._invalidate_config_cache()
    return home


@pytest.mark.parametrize(("name", "scope"), _cells(), ids=[f"{n}-{s}" for n, s in _cells()])
def test_discovery_finds_a_skill_where_install_puts_it(
    home: Path, tmp_path: Path, name: str, scope: str
) -> None:
    user_scope = scope == "user"
    base = home if user_scope else tmp_path / "project"
    base.mkdir(exist_ok=True)
    # The harness is set up: its scoped root exists, as install's detection expects.
    scoped = scoped_profile_or_none(KNOWN_TARGETS[name], user_scope=user_scope)
    if scoped is not None and "skills" in scoped.primitives:
        scoped.skills_deploy_path(base).mkdir(parents=True, exist_ok=True)
    profile = _install_profile(base, name, user_scope=user_scope)
    if _exclusion(profile, user_scope=user_scope) is not None:
        _assert_nothing_recorded(base, name, user_scope=user_scope)
        return
    # Where install actually writes the skill (a dynamic root included), not a label.
    skills = profile.skills_deploy_path(base)
    root = skills.relative_to(base).as_posix()
    skill = skills / "demo"
    skill.mkdir(parents=True, exist_ok=True)
    body = b"---\nname: demo\ndescription: d\n---\nBody\n"
    (skill / "SKILL.md").write_bytes(body)

    report = discover(base, base / "apm.yml", user_scope=user_scope)

    found = {f["path"]: f["status"] for f in report["findings"]}
    assert found.get(f"{root}/demo") == "supported", (root, sorted(found))
    assert (skill / "SKILL.md").read_bytes() == body  # discovery reads, never writes


def _installed_roots(base: Path, *, user_scope: bool) -> set[str]:
    """Every skill root some included target installs to at this scope."""
    roots = set()
    for name in KNOWN_TARGETS:
        profile = _install_profile(base, name, user_scope=user_scope)
        if _exclusion(profile, user_scope=user_scope) is None:
            roots.add(profile.skills_deploy_path(base).relative_to(base).as_posix())
    return roots


def _assert_nothing_recorded(base: Path, name: str, *, user_scope: bool) -> None:
    """A named exclusion: its raw skill folder is an init pin only when another target
    installs to the same root (then that target's cell covers it); else nothing is."""
    raw = KNOWN_TARGETS[name].primitives.get("skills")
    if raw is not None:
        root = f"{raw.deploy_root or KNOWN_TARGETS[name].root_dir}/{raw.subdir}"
        if root in _installed_roots(base, user_scope=user_scope):
            return  # a shared root (e.g. .agents/skills): owned by an included cell
        (base / root / "demo").mkdir(parents=True)
        (base / root / "demo" / "SKILL.md").write_text("---\nname: demo\n---\nBody\n", "utf-8")
    report = discover(base, base / "apm.yml", user_scope=user_scope)
    assert [f for f in report["findings"] if f["status"] == "supported"] == [], report


def test_every_excluded_cell_names_a_registry_reason(home: Path, tmp_path: Path) -> None:
    """The exclusions come from install's resolution and the registry, never a hand list
    and never a folder name: a target with a skills primitive is always a cell."""
    from dataclasses import replace

    reasons = {
        (name, scope): _exclusion(
            _install_profile(
                home if scope == "user" else tmp_path, name, user_scope=scope == "user"
            ),
            user_scope=scope == "user",
        )
        for name, scope in _cells()
    }
    excluded = {cell: why for cell, why in reasons.items() if why is not None}
    assert ("copilot-app", "user") in excluded
    assert ("grok-bot", "project") not in excluded and ("grok-bot", "user") not in excluded
    assert ("copilot-cowork", "user") not in excluded, excluded
    # Control: a skills primitive under any folder name is never a reason to exclude.
    grok = KNOWN_TARGETS["grok-bot"]
    renamed = replace(grok.primitives["skills"], subdir="anything-but-skills")
    renamed_grok = replace(grok, primitives={**grok.primitives, "skills": renamed})
    assert _exclusion(renamed_grok, user_scope=False) is None
    assert set(excluded.values()) <= {
        "install resolves no profile at this scope",
        "no skills primitive",
        "a dynamic user-only root: install refuses it at project scope",
    }, excluded
    # Resolving every target's profile wrote nothing outside the isolated HOME.
    assert sorted(path.name for path in tmp_path.iterdir()) == ["home"]


_SKILL_BODY = b"---\nname: shared\ndescription: d\n---\nBody\n"


def _link(kind: str, link: Path, target: Path) -> None:
    """A directory symlink, or (Windows only) a junction, at *link*."""
    if kind == "junction":
        if os.name != "nt":
            pytest.skip("junctions exist only on Windows")
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
        return
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("this host cannot create directory symlinks")


@pytest.mark.parametrize("kind", ["symlink", "junction"])
@pytest.mark.parametrize("variable", ["ONEDRIVECOMMERCIAL", "ONEDRIVE"])
def test_a_linked_windows_onedrive_folder_stays_unsafe(
    home: Path, monkeypatch: pytest.MonkeyPatch, variable: str, kind: str
) -> None:
    """#6784 review: Cowork's Windows auto-detection picks %ONEDRIVECOMMERCIAL% or
    %ONEDRIVE%; a link or junction there is checked as the folder the variable names,
    never as its target, so the linked skills are unsafe and apply refuses."""
    import sys

    from apm_cli.adopt.materialize import apply_report

    real = home / "OneDrive-real"
    skill = real / "Documents" / "Cowork" / "skills" / "shared"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_bytes(_SKILL_BODY)
    _link(kind, home / "OneDrive-link", real)
    monkeypatch.delenv("APM_COPILOT_COWORK_SKILLS_DIR")
    for name in ("ONEDRIVECOMMERCIAL", "ONEDRIVE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(variable, str(home / "OneDrive-link"))
    monkeypatch.setattr(sys, "platform", "win32")

    report = discover(home, home / "apm.yml", user_scope=True)

    found = {f["path"]: f["status"] for f in report["findings"]}
    onedrive = {path: status for path, status in found.items() if path.startswith("OneDrive")}
    assert onedrive and set(onedrive.values()) == {"unsafe"}, found
    with pytest.raises(ValueError, match="Unsafe paths"):
        apply_report(report)
    assert not (home / "apm.yml").exists()
    assert (skill / "SKILL.md").read_bytes() == _SKILL_BODY


@pytest.mark.parametrize(
    "source", ["env", "relative-env", "config", "ONEDRIVECOMMERCIAL", "ONEDRIVE", "macos"]
)
def test_the_lexical_cowork_folder_is_the_one_install_resolves(
    home: Path, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    """One ordered source list: for every source the lexical folder discovery checks is
    absolute and resolves to exactly the folder install deploys to (#6784)."""
    import sys

    from apm_cli import config
    from apm_cli.integration.copilot_cowork_paths import (
        configured_cowork_skills_dir,
        resolve_copilot_cowork_skills_dir,
    )

    folder = home / "chosen" / "Documents" / "Cowork" / "skills"
    folder.mkdir(parents=True)
    monkeypatch.delenv("APM_COPILOT_COWORK_SKILLS_DIR")
    for name in ("ONEDRIVECOMMERCIAL", "ONEDRIVE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(home)
    if source == "env":
        monkeypatch.setenv("APM_COPILOT_COWORK_SKILLS_DIR", str(folder))
    elif source == "relative-env":
        monkeypatch.setenv("APM_COPILOT_COWORK_SKILLS_DIR", "chosen/Documents/Cowork/skills")
    elif source == "config":
        config.set_copilot_cowork_skills_dir(str(folder))
    elif source == "macos":
        monkeypatch.setattr(sys, "platform", "darwin")
        tenant = home / "Library" / "CloudStorage" / "OneDrive-Contoso"
        (tenant / "Documents" / "Cowork" / "skills").mkdir(parents=True)
        folder = tenant / "Documents" / "Cowork" / "skills"
    else:
        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.setenv(source, str(home / "chosen"))

    lexical = configured_cowork_skills_dir()
    installed = resolve_copilot_cowork_skills_dir()

    assert lexical is not None and lexical.is_absolute(), lexical
    assert installed is not None and lexical.resolve() == installed.resolve() == folder.resolve()
    assert folder.is_dir()


def test_a_relative_cowork_override_is_read_where_install_resolves_it(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6784 review: install resolves a relative APM_COPILOT_COWORK_SKILLS_DIR from the
    working directory; discovery reads the same folder, never names it outside HOME."""
    skill = home / "cowork-skills" / "shared"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_bytes(_SKILL_BODY)
    monkeypatch.chdir(home)
    monkeypatch.setenv("APM_COPILOT_COWORK_SKILLS_DIR", "cowork-skills")

    report = discover(home, home / "apm.yml", user_scope=True)

    found = {f["path"]: f["status"] for f in report["findings"]}
    assert found.get("cowork-skills/shared") == "supported", found
    assert (skill / "SKILL.md").read_bytes() == _SKILL_BODY


@pytest.mark.parametrize("cowork", [True, False], ids=["cowork-on", "cowork-off"])
def test_several_onedrive_tenants_never_abort_discovery_through_another_dynamic_root(
    home: Path, monkeypatch: pytest.MonkeyPatch, cowork: bool
) -> None:
    """#6784 review: Copilot App's database root (data.db present) is a dynamic root with
    no skills; with two OneDrive tenants it never asks Cowork's selection, so discovery
    completes whether Cowork is on (named unresolved) or off (absent)."""
    import json
    import sys

    from apm_cli import config

    monkeypatch.delenv("APM_COPILOT_COWORK_SKILLS_DIR")
    # Several tenants are a CloudStorage condition; Windows selects by its env variables.
    for name in ("ONEDRIVECOMMERCIAL", "ONEDRIVE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(sys, "platform", "darwin")
    for tenant in ("OneDrive-Contoso", "OneDrive-Fabrikam"):
        (home / "Library" / "CloudStorage" / tenant).mkdir(parents=True)
    (home / ".copilot").mkdir(exist_ok=True)
    (home / ".copilot" / "data.db").write_bytes(b"")
    settings = home / ".apm" / "config.json"
    data = json.loads(settings.read_text("utf-8"))
    data["experimental"]["copilot_cowork"] = cowork
    settings.write_text(json.dumps(data), "utf-8")
    config._invalidate_config_cache()
    skill = home / ".claude" / "skills" / "kept"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_bytes(_SKILL_BODY)

    report = discover(home, home / "apm.yml", user_scope=True)

    found = {f["path"]: f["status"] for f in report["findings"]}
    assert found.get("copilot-cowork") == ("unsupported" if cowork else None), found
    assert found.get(".claude/skills/kept") == "supported", found
    assert (skill / "SKILL.md").read_bytes() == _SKILL_BODY


def test_an_outside_env_root_is_read_only_through_the_harness_layout(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6784 (QL): a mis-set HERMES_HOME such as /opt costs a few listings of the known
    layout (<root>/skills/*), never a walk of the rest of the root."""
    opt = tmp_path / "opt"
    skill = opt / "skills" / "demo"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_bytes(_SKILL_BODY)
    deep = opt / "unrelated"
    for depth in range(30):
        deep = deep / f"d{depth}"
    deep.mkdir(parents=True)
    for index in range(50):
        (opt / f"file{index}.txt").write_text("x", encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(opt))
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    listed: list[Path] = []
    real_iterdir = Path.iterdir

    def recording_iterdir(self: Path):
        listed.append(self)
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", recording_iterdir)

    report = discover(home, home / "apm.yml", user_scope=True)

    under_opt = [path.relative_to(opt).as_posix() for path in listed if path.is_relative_to(opt)]
    assert set(under_opt) <= {"skills", "skills/demo"}, under_opt
    # By the dependency path: CI redacts an outside root's finding path (GITHUB_ACTIONS).
    found = {
        f["dependency"]["path"]: f["status"]
        for f in report["findings"]
        if f["dependency"] and f["dependency"]["path"].startswith(opt.as_posix())
    }  # package_entry spells a global dependency path with forward slashes
    assert found == {skill.as_posix(): "supported"}, report["findings"]
    # Discovery is read-only: no manifest is written and the skill keeps its bytes.
    assert not (home / "apm.yml").exists()
    assert (skill / "SKILL.md").read_bytes() == _SKILL_BODY


@pytest.mark.parametrize("variable", ["CLAUDE_CONFIG_DIR", "CODEX_HOME"])
def test_an_outside_env_root_admits_its_skills_only(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, variable: str
) -> None:
    """#6784 (QL): an env root outside the home folder is read through its skills
    layout only; its rules, agents, commands and hooks are never listed or recorded."""
    outside = tmp_path / "outside"
    skill = outside / "skills" / "demo"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_bytes(_SKILL_BODY)
    for folder in ("rules", "agents", "commands", "hooks"):
        (outside / folder).mkdir()
        (outside / folder / "other.md").write_text("# other\n", encoding="utf-8")
    monkeypatch.setenv(variable, str(outside))
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    listed: list[Path] = []
    real_iterdir = Path.iterdir

    def recording_iterdir(self: Path):
        listed.append(self)
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", recording_iterdir)

    report = discover(home, home / "apm.yml", user_scope=True)

    under = {
        path.relative_to(outside).as_posix() for path in listed if path.is_relative_to(outside)
    }
    assert under <= {"skills", "skills/demo"}, under
    recorded = [f["status"] for f in report["findings"] if f["status"] == "supported"]
    assert recorded == ["supported"], report["findings"]
    # Discovery is read-only: no manifest is written and the skill keeps its bytes.
    assert not (home / "apm.yml").exists()
    assert (skill / "SKILL.md").read_bytes() == _SKILL_BODY


def test_an_env_root_that_is_a_junction_is_refused(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6784: a configured root that is a link of any kind is refused, including a
    Windows junction, which ``Path.is_symlink`` does not report (simulated here)."""
    real = tmp_path / "real-hermes"
    skill = real / "skills" / "demo"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_bytes(_SKILL_BODY)
    link = tmp_path / "hermes"
    try:
        link.symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("this host cannot create a directory link")
    monkeypatch.setenv("HERMES_HOME", str(link))
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    monkeypatch.setattr(Path, "is_symlink", lambda self: False)  # a junction's answer

    report = discover(home, home / "apm.yml", user_scope=True)

    assert [f for f in report["findings"] if f["status"] == "supported"] == [], report
    named = [f["reason"] for f in report["findings"] if f["reason"].startswith("hermes ")]
    assert len(named) == 1 and named[0].endswith("is not a real directory"), named
    # Discovery is read-only: no manifest is written and the skill keeps its bytes.
    assert not (home / "apm.yml").exists()
    assert (skill / "SKILL.md").read_bytes() == _SKILL_BODY


def test_one_skill_reached_through_an_alias_of_home_is_recorded_once(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6784 review: HERMES_HOME=/alias/.claude with /alias -> HOME reaches HOME's own
    claude skill a second time. Both paths pass their own checks, and the one source is
    recorded once, so --apply never refuses it as an install-identity collision."""
    skill = home / ".claude" / "skills" / "demo"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_bytes(_SKILL_BODY)
    alias = tmp_path / "alias"
    try:
        alias.symlink_to(home, target_is_directory=True)
    except OSError:
        pytest.skip("this host cannot create a directory link")
    monkeypatch.setenv("HERMES_HOME", str(alias / ".claude"))
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)

    report = discover(home, home / "apm.yml", user_scope=True)

    assert [f for f in report["findings"] if f["status"] == "unsafe"] == [], report["findings"]
    assert len(report["additions"]) == 1, report["findings"]
    assert Path(report["additions"][0]["path"]).resolve() == skill.resolve(), report["additions"]
    # Discovery is read-only: no manifest is written and the skill keeps its bytes.
    assert not (home / "apm.yml").exists()
    assert (skill / "SKILL.md").read_bytes() == _SKILL_BODY


def test_an_env_root_inside_the_project_is_left_to_the_project_scan(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6784 (QL): an env root inside the project is named once as left to the project
    scan, never recorded at user scope too; the project scan records its skill once."""
    project = tmp_path / "project"
    skill = project / ".claude" / "skills" / "demo"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_bytes(_SKILL_BODY)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(project / ".claude"))
    monkeypatch.chdir(project)

    report = discover(home, home / "apm.yml", user_scope=True)

    named = [f for f in report["findings"] if f["reason"].startswith("claude ")]
    assert [f["status"] for f in named] == ["unsupported"], report["findings"]
    assert named[0]["reason"].endswith("is inside the project, so it is left to the project scan")
    assert "not scanned" not in named[0]["reason"], named
    assert report["additions"] == [], report["additions"]
    project_report = discover(project, project / "apm.yml", user_scope=False)
    recorded = [f for f in project_report["findings"] if f["path"] == ".claude/skills/demo"]
    assert [f["status"] for f in recorded] == ["supported"], project_report["findings"]
    # Discovery is read-only: no manifest is written and the skill keeps its bytes.
    assert not (home / "apm.yml").exists() and not (project / "apm.yml").exists()
    assert (skill / "SKILL.md").read_bytes() == _SKILL_BODY


_LOCK_OWNING_DEMO = (
    "lockfile_version: '1'\ngenerated_at: '2025-01-01T00:00:00Z'\ndependencies:\n"
    "  - repo_url: org/pkg\n    deployed_files:\n      - .agents/skills/demo\n"
)


def _alias(tmp_path: Path, home: Path) -> Path:
    alias = tmp_path / "alias"
    try:
        alias.symlink_to(home, target_is_directory=True)
    except OSError:
        pytest.skip("this host cannot create a directory link")
    return alias


def _cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)


def test_an_escaping_link_stays_unsafe_beside_an_outside_root_notice(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6838 review (:151): a configured root that is itself an escaping link under
    another admitted root keeps its 'unsafe' finding; the outside-root notice never
    overwrites it, so --apply still refuses."""
    hermes = tmp_path / "mnt" / "hermes"
    (hermes / "skills").mkdir(parents=True)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    escaped = hermes / "skills" / "escaped"
    try:
        escaped.symlink_to(elsewhere, target_is_directory=True)
    except OSError:
        pytest.skip("this host cannot create a directory link")
    monkeypatch.setenv("HERMES_HOME", str(hermes))
    monkeypatch.setenv("CODEX_HOME", str(escaped))
    _cwd(tmp_path, monkeypatch)

    report = discover(home, home / "apm.yml", user_scope=True)

    assert [f["status"] for f in report["findings"] if f["status"] == "unsafe"] == ["unsafe"], (
        report["findings"]
    )
    assert report["additions"] == []
    assert not (home / "apm.yml").exists()


def test_a_ledger_owned_skill_reached_through_an_alias_stays_managed(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6838 review (:365): ~/.agents/skills/demo is owned by the ledger; reached again
    through /alias -> HOME it is still owned, so --apply adds no dependency for it."""
    skill = home / ".agents" / "skills" / "demo"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_bytes(_SKILL_BODY)
    (home / "apm.lock.yaml").write_text(_LOCK_OWNING_DEMO, encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(_alias(tmp_path, home) / ".agents"))
    _cwd(tmp_path, monkeypatch)

    report = discover(home, home / "apm.yml", user_scope=True)

    assert report["additions"] == [], report["findings"]
    assert [f for f in report["findings"] if f["status"] == "supported"] == []
    assert not (home / "apm.yml").exists()
    assert (skill / "SKILL.md").read_bytes() == _SKILL_BODY


def test_nested_package_roots_reached_through_an_alias_are_refused(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6838 review (:417): .claude/skills/parent and, through /alias -> HOME,
    parent/runtime/skills/child are physically nested package roots: both are refused."""
    parent = home / ".claude" / "skills" / "parent"
    child = parent / "runtime" / "skills" / "child"
    child.mkdir(parents=True)
    (parent / "SKILL.md").write_bytes(_SKILL_BODY)
    (child / "SKILL.md").write_bytes(_SKILL_BODY)
    alias = _alias(tmp_path, home)
    monkeypatch.setenv("HERMES_HOME", str(alias / ".claude" / "skills" / "parent" / "runtime"))
    _cwd(tmp_path, monkeypatch)

    report = discover(home, home / "apm.yml", user_scope=True)

    assert report["additions"] == [], report["findings"]
    overlapping = [f for f in report["findings"] if "Overlapping" in f["reason"]]
    assert len(overlapping) == 2, report["findings"]
    assert not (home / "apm.yml").exists()


def test_a_plain_world_reports_what_its_aliased_twin_reports(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Negative control: the same skills and ledger with no alias give the same
    statuses and additions as before (managed stays managed, a free skill is added)."""
    owned = home / ".agents" / "skills" / "demo"
    free = home / ".claude" / "skills" / "free"
    for folder in (owned, free):
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_bytes(_SKILL_BODY)
    (home / "apm.lock.yaml").write_text(_LOCK_OWNING_DEMO, encoding="utf-8")
    _cwd(tmp_path, monkeypatch)

    report = discover(home, home / "apm.yml", user_scope=True)

    statuses = {f["path"]: f["status"] for f in report["findings"]}
    assert statuses.get(".agents/skills/demo") == "managed", statuses
    assert statuses.get(".claude/skills/free") == "supported", statuses
    assert len(report["additions"]) == 1, report["additions"]
    assert not (home / "apm.yml").exists()
    assert (free / "SKILL.md").read_bytes() == _SKILL_BODY
