"""A deployed skill's missing shipped file is a presence failure (#7760).

The lockfile's ``deployments`` ledger still records the skill's files after
the ``deployed_files`` mirror rows are lost (the state the stale-file
removal in #7697 left behind). ``apm audit --ci --no-drift`` passed that
state; only the drift replay noticed the skill was incomplete. The
presence check must read what the lock records and fail, naming the
skill and the missing file, with ``apm install`` as the remedy.
"""

from __future__ import annotations

import sys
import textwrap
from pathlib import Path

import pytest

pytestmark = [pytest.mark.component, pytest.mark.promise("P-INV-I8")]

_SKILL_DIR = ".claude/skills/review"
_CHECKLIST = f"{_SKILL_DIR}/references/checklist.md"


def _write_lock(tmp_path: Path, *, ledger: bool = True) -> None:
    deployments = (
        textwrap.dedent(
            f"""\
            deployments:
            - kind: project-relative
              target: claude
              value: {_SKILL_DIR}
              runtime: null
              scope: project
              owners: [owner/repo]
              active_owner: owner/repo
              content_hash: null
            - kind: project-relative
              target: claude
              value: {_SKILL_DIR}/SKILL.md
              runtime: null
              scope: project
              owners: [owner/repo]
              active_owner: owner/repo
              content_hash: sha256:{"a" * 64}
            - kind: project-relative
              target: claude
              value: {_CHECKLIST}
              runtime: null
              scope: project
              owners: [owner/repo]
              active_owner: owner/repo
              content_hash: sha256:{"b" * 64}
            """
        )
        if ledger
        else ""
    )
    (tmp_path / "apm.lock.yaml").write_text(
        "lockfile_version: '4'\n"
        "manifest_targets: [claude]\n"
        "dependencies:\n"
        "- repo_url: owner/repo\n"
        "  deployed_files: []\n" + deployments,
        encoding="utf-8",
    )


def _deploy_skill(tmp_path: Path, *, checklist: bool) -> None:
    skill = tmp_path / _SKILL_DIR
    (skill / "references").mkdir(parents=True)
    (skill / "SKILL.md").write_text("# Review\n", encoding="utf-8")
    if checklist:
        (tmp_path / _CHECKLIST).write_text("# Checklist\n", encoding="utf-8")


def _check(tmp_path: Path, targets=()):
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path
    from apm_cli.policy.ci_checks import _check_deployed_files_present

    lock = LockFile.read(get_lockfile_path(tmp_path))
    return _check_deployed_files_present(tmp_path, lock, targets)


def test_missing_shipped_file_fails_and_names_skill_and_file(tmp_path: Path) -> None:
    """Red on main: the ledger records the file, the mirror rows are gone."""
    _write_lock(tmp_path)
    _deploy_skill(tmp_path, checklist=False)

    result = _check(tmp_path)

    assert not result.passed
    assert "review" in result.message
    assert _CHECKLIST in result.message or any(_CHECKLIST in d for d in result.details)
    assert "apm install" in result.message
    result.message.encode("ascii")  # ASCII-only output


def test_mirror_rows_intact_still_names_skill_once(tmp_path: Path) -> None:
    """The [x] line names the skill even when the mirror check caught it.

    Daniel's done-when has no mirror-rows-lost qualifier: a shipped file
    removed with the lock rows intact still names skill and file, once.
    """
    _write_lock(tmp_path)
    lock_path = tmp_path / "apm.lock.yaml"
    lock_path.write_text(
        lock_path.read_text(encoding="utf-8").replace(
            "deployed_files: []", f"deployed_files: [{_CHECKLIST}]"
        ),
        encoding="utf-8",
    )
    _deploy_skill(tmp_path, checklist=False)

    result = _check(tmp_path)

    assert not result.passed
    assert "skill 'review' is missing shipped file" in result.message
    assert result.details.count(_CHECKLIST) == 1


def test_non_skill_ledger_paths_are_not_named_as_skills(tmp_path: Path) -> None:
    """A ``skills`` segment alone does not make a deployed file a skill.

    Only a known skill root (project-relative) or a target-relative
    locator names a skill; a URI value is never a local file to judge.
    """
    (tmp_path / "apm.lock.yaml").write_text(
        "lockfile_version: '4'\n"
        "manifest_targets: [claude]\n"
        "dependencies:\n"
        "- repo_url: owner/repo\n"
        "  deployed_files: []\n"
        "deployments:\n"
        "- kind: project-relative\n"
        "  target: claude\n"
        "  value: docs/skills/foo/bar.md\n"
        "  runtime: null\n"
        "  scope: project\n"
        "  owners: [owner/repo]\n"
        "  active_owner: owner/repo\n"
        "  content_hash: null\n"
        "- kind: project-relative\n"
        "  target: claude\n"
        "  value: https://example.com/skills/review/SKILL.md\n"
        "  runtime: null\n"
        "  scope: project\n"
        "  owners: [owner/repo]\n"
        "  active_owner: owner/repo\n"
        "  content_hash: null\n",
        encoding="utf-8",
    )

    assert _check(tmp_path).passed


def test_intact_skill_passes(tmp_path: Path) -> None:
    """Control: every shipped file present keeps today's pass."""
    _write_lock(tmp_path)
    _deploy_skill(tmp_path, checklist=True)

    assert _check(tmp_path).passed


def test_uninstalled_skill_is_not_reported(tmp_path: Path) -> None:
    """Control: no ledger rows (removed through uninstall) reports nothing."""
    _write_lock(tmp_path, ledger=False)
    _deploy_skill(tmp_path, checklist=False)

    assert _check(tmp_path).passed


def test_cli_both_audit_forms_fail_and_printed_remedy_restores(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End to end (#7760): missing shipped file, remedy, controls.

    Installs a local package shipping a skill with a references file,
    drops the mirror rows the lock lost in #7697's state, deletes the
    shipped files, and checks both audit forms fail naming the skill,
    the printed ``apm install`` remedy restores exit 0, and a file
    removed through ``apm uninstall`` is not reported.
    """
    import yaml
    from click.testing import CliRunner

    from apm_cli.cli import cli

    package = tmp_path / "pkg"
    skill_source = package / ".apm" / "skills" / "review" / "references"
    skill_source.mkdir(parents=True)
    (package / "apm.yml").write_text(
        "name: review-skills\nversion: 1.0.0\nincludes: auto\n", encoding="utf-8"
    )
    (skill_source.parent / "SKILL.md").write_text(
        "---\nname: review\ndescription: Review skill\n---\n\nReview.\n", encoding="utf-8"
    )
    (skill_source / "checklist.md").write_text("# Checklist\n", encoding="utf-8")

    consumer = tmp_path / "consumer"
    consumer.mkdir()
    (consumer / "apm.yml").write_text(
        "name: consumer\nversion: 1.0.0\ntargets: [claude]\n", encoding="utf-8"
    )
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.chdir(consumer)
    runner = CliRunner()

    def run(*args: str):
        return runner.invoke(cli, list(args), catch_exceptions=False)

    assert run("install", "../pkg").exit_code == 0
    # Control: intact install keeps today's exit code under both forms.
    assert run("audit", "--ci", "--no-policy").exit_code == 0
    assert run("audit", "--ci", "--no-policy", "--no-drift").exit_code == 0

    lock_path = consumer / "apm.lock.yaml"
    lock = yaml.safe_load(lock_path.read_text(encoding="utf-8"))
    dependency = lock["dependencies"][0]
    dependency["deployed_files"] = []
    dependency.pop("deployed_file_hashes", None)
    for record in lock["deployments"]:
        record["content_hash"] = None
    lock_path.write_text(yaml.safe_dump(lock, sort_keys=False), encoding="utf-8")
    (consumer / _SKILL_DIR / "SKILL.md").unlink()
    (consumer / _CHECKLIST).unlink()

    for args in (("--no-drift",), ()):
        result = run("audit", "--ci", "--no-policy", *args)
        assert result.exit_code == 1, result.output
        # The table wraps the [x] line; judge it with whitespace folded.
        folded = " ".join(result.output.replace("|", " ").split())
        assert "skill 'review' is missing shipped file" in folded
        assert "apm install" in result.output
        result.output.encode("ascii")  # ASCII-only output

    # The printed remedy, run as printed, restores the skill.
    assert run("install").exit_code == 0
    assert (consumer / _CHECKLIST).is_file()
    assert run("audit", "--ci", "--no-policy").exit_code == 0
    assert run("audit", "--ci", "--no-policy", "--no-drift").exit_code == 0

    # Control: a skill removed through uninstall is not reported.
    assert run("uninstall", "../pkg").exit_code == 0
    assert not (consumer / _CHECKLIST).exists()
    assert run("audit", "--ci", "--no-policy", "--no-drift").exit_code == 0


def _write_ledger_value(tmp_path: Path, value: str) -> None:
    (tmp_path / "apm.lock.yaml").write_text(
        "lockfile_version: '4'\n"
        "manifest_targets: [claude]\n"
        "dependencies:\n"
        "- repo_url: owner/repo\n"
        "  deployed_files: []\n"
        "deployments:\n"
        "- kind: project-relative\n"
        "  target: claude\n"
        f"  value: {value}\n"
        "  runtime: null\n"
        "  scope: project\n"
        "  owners: [owner/repo]\n"
        "  active_owner: owner/repo\n"
        "  content_hash: null\n",
        encoding="utf-8",
    )


def test_windows_absolute_skill_file_is_named(tmp_path: Path) -> None:
    """A recorded ``C:/`` path is absolute even when judged off Windows."""
    _write_ledger_value(tmp_path, "C:/Users/u/.claude/skills/review/SKILL.md")

    result = _check(tmp_path)

    assert not result.passed
    assert "skill 'review' is missing shipped file" in result.message


def test_relocated_claude_root_names_rightmost_skill(tmp_path: Path) -> None:
    """A relocated root containing ``skills`` does not shadow the skill name."""
    _write_ledger_value(
        tmp_path, "/home/u/skills/claude-config/skills/review/references/checklist.md"
    )

    result = _check(tmp_path)

    assert not result.passed
    assert "skill 'review' is missing shipped file" in result.message


def test_shared_verifier_ledger_read_is_opt_in(tmp_path: Path) -> None:
    """Frozen's default stays mirror-only; audit opts into recorded files."""
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path
    from apm_cli.policy.ci_checks import find_missing_deployed_files

    _write_lock(tmp_path)
    _deploy_skill(tmp_path, checklist=False)
    lock = LockFile.read(get_lockfile_path(tmp_path))

    # Direct observation, not only return values (AQ003): the shipped
    # file really is absent, and the default read leaves it absent.
    assert (tmp_path / _SKILL_DIR / "SKILL.md").is_file()
    assert not (tmp_path / _CHECKLIST).exists()
    assert find_missing_deployed_files(tmp_path, lock) == ([], False, [])
    assert not (tmp_path / _CHECKLIST).exists()
    missing, _skipped, skill_pairs = find_missing_deployed_files(
        tmp_path, lock, include_recorded_skill_files=True
    )
    assert _CHECKLIST in missing
    assert ("review", _CHECKLIST) in skill_pairs


def test_frozen_caller_does_not_pass_the_switch() -> None:
    """The frozen post-deploy caller keeps the default (mirror-only) read."""
    source = (
        Path(__file__).resolve().parents[3] / "src/apm_cli/install/frozen_retirement.py"
    ).read_text(encoding="utf-8")

    assert "find_missing_deployed_files(deploy_root, committed, targets)" in source
    assert "include_recorded_skill_files" not in source


def _write_ledger_row(
    tmp_path: Path, *, kind: str, target: str, value: str, scope: str = "project"
) -> None:
    (tmp_path / "apm.lock.yaml").write_text(
        "lockfile_version: '4'\n"
        "dependencies:\n"
        "- repo_url: owner/repo\n"
        "  deployed_files: []\n"
        "deployments:\n"
        f"- kind: {kind}\n"
        f"  target: {target}\n"
        f"  value: '{value}'\n"
        "  runtime: null\n"
        f"  scope: {scope}\n"
        "  owners: [owner/repo]\n"
        "  active_owner: owner/repo\n"
        "  content_hash: null\n",
        encoding="utf-8",
    )


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="a backslash is a separator on Windows, not a filename character",
)
def test_posix_backslash_filename_is_preserved(tmp_path: Path) -> None:
    """A backslash in a POSIX filename is not a separator (#8057 review).

    The intact file ``a\\b.md`` must pass, and when it is missing the
    recorded path is reported verbatim, never respelled ``a/b.md``.
    """
    recorded = f"{_SKILL_DIR}/a\\b.md"
    _write_ledger_row(tmp_path, kind="project-relative", target="claude", value=recorded)
    skill = tmp_path / _SKILL_DIR
    skill.mkdir(parents=True)
    (skill / "a\\b.md").write_text("# Notes\n", encoding="utf-8")
    assert (skill / "a\\b.md").is_file()

    assert _check(tmp_path).passed

    (skill / "a\\b.md").unlink()
    assert not (skill / "a\\b.md").exists()
    result = _check(tmp_path)
    assert not result.passed
    assert "skill 'review' is missing shipped file" in result.message
    assert recorded in result.details
    assert f"{_SKILL_DIR}/a/b.md" not in result.details


def test_grok_bot_absolute_skill_file_is_named(tmp_path: Path) -> None:
    """Grok Bot roots skills at ``agent-data/workflows``, not ``skills``.

    An absolute older-lock value with the mirror rows gone must fail
    naming the skill; the same file present under the actual root
    passes.
    """
    _write_ledger_row(
        tmp_path,
        kind="project-relative",
        target="grok-bot",
        value="/home/u/agent-data/workflows/review/SKILL.md",
        scope="user",
    )

    result = _check(tmp_path)

    assert not result.passed
    assert "skill 'review' is missing shipped file" in result.message

    present = tmp_path / "agent-data" / "workflows" / "review" / "SKILL.md"
    present.parent.mkdir(parents=True)
    present.write_text("# Review\n", encoding="utf-8")
    _write_ledger_row(
        tmp_path,
        kind="project-relative",
        target="grok-bot",
        value=present.as_posix(),
        scope="user",
    )
    assert present.is_file()
    assert _check(tmp_path).passed


def test_nested_skills_segment_does_not_shadow_the_skill(tmp_path: Path) -> None:
    """Classification follows the owning target's actual skill root.

    ``references/skills/helpers`` inside the skill must not rename it,
    with the external Claude root resolved or not.
    """
    from dataclasses import replace

    from apm_cli.integration.targets import KNOWN_TARGETS

    value = "/srv/skills/claude-config/skills/review/references/skills/helpers/checklist.md"
    _write_ledger_row(tmp_path, kind="project-relative", target="claude", value=value, scope="user")
    external = replace(KNOWN_TARGETS["claude"], root_dir="/srv/skills/claude-config")

    for targets in ([external], []):
        result = _check(tmp_path, targets)
        assert not result.passed
        assert "skill 'review' is missing shipped file" in result.message
        assert "helpers" not in result.message.split("missing shipped file")[0]


def test_target_relative_skill_file_names_the_skill(tmp_path: Path) -> None:
    """A target-relative value keeps its skill identity in the report.

    ``skills/review/SKILL.md`` under an external Claude root is
    identified from the ledger; the report must not drop to the
    generic missing-file line.
    """
    from dataclasses import replace

    from apm_cli.integration.targets import KNOWN_TARGETS

    external_root = tmp_path / "claude-config"
    external_root.mkdir()
    _write_ledger_row(
        tmp_path,
        kind="target-relative",
        target="claude",
        value="skills/review/SKILL.md",
        scope="user",
    )
    external = replace(KNOWN_TARGETS["claude"], resolved_deploy_root=external_root)
    assert not (external_root / "skills" / "review" / "SKILL.md").exists()

    result = _check(tmp_path, [external])

    assert not result.passed
    assert "skill 'review' is missing shipped file skills/review/SKILL.md" in (result.message)
    assert result.details == ["skills/review/SKILL.md"]


def test_no_drift_help_names_bare_and_ci_forms() -> None:
    """Bare ``apm audit`` honours ``--no-drift`` too; help says so."""
    from click.testing import CliRunner

    from apm_cli.cli import cli

    result = CliRunner().invoke(cli, ["audit", "--help"])
    assert result.exit_code == 0, result.output
    folded = " ".join(result.output.split())
    assert (
        "Skip the install-replay drift check (reduces coverage). With "
        "--ci, baseline checks still run, including shipped files the "
        "lockfile records for a deployed skill."
    ) in folded


def test_absolute_value_escaping_root_with_dotdot_is_missing(tmp_path: Path) -> None:
    """A ``..`` escape from the skill root is not presence (#8057 review).

    The recorded absolute value starts with the root as text, so a
    prefix test passed it while the file it resolves to sits outside
    the root. Containment is judged on the resolved path.
    """
    outside = tmp_path / "agent-data" / "outside" / "SKILL.md"
    outside.parent.mkdir(parents=True)
    outside.write_text("# Review\n", encoding="utf-8")
    value = (
        tmp_path / "agent-data" / "workflows" / "review" / ".." / ".." / "outside" / "SKILL.md"
    ).as_posix()
    _write_ledger_row(
        tmp_path, kind="project-relative", target="grok-bot", value=value, scope="user"
    )

    result = _check(tmp_path)

    assert not result.passed
    assert "skill 'review' is missing shipped file" in result.message


@pytest.mark.skipif(sys.platform == "win32", reason="symlink creation needs privilege on Windows")
def test_absolute_value_through_ancestor_symlink_is_missing(tmp_path: Path) -> None:
    """An ancestor symlink out of the skill root is not presence.

    The skill folder itself is a link to a folder outside the root;
    the file exists through it, but containment resolves the link.
    """
    outside = tmp_path / "outside" / "review"
    outside.mkdir(parents=True)
    (outside / "SKILL.md").write_text("# Review\n", encoding="utf-8")
    workflows = tmp_path / "agent-data" / "workflows"
    workflows.mkdir(parents=True)
    (workflows / "review").symlink_to(outside, target_is_directory=True)
    value = (workflows / "review" / "SKILL.md").as_posix()
    assert (workflows / "review" / "SKILL.md").is_file()
    _write_ledger_row(
        tmp_path, kind="project-relative", target="grok-bot", value=value, scope="user"
    )

    result = _check(tmp_path)

    assert not result.passed
    assert "skill 'review' is missing shipped file" in result.message


def test_absolute_value_under_managed_root_outside_skills_is_not_a_skill(
    tmp_path: Path,
) -> None:
    """Under the owning target's managed root, only its skills folder judges.

    ``/srv/claude-config/rules/skills/helper/note.md`` sits under the
    resolved Claude root but outside its ``skills`` folder; the
    segment fallback must not rename it a skill file.
    """
    from dataclasses import replace

    from apm_cli.integration.targets import KNOWN_TARGETS

    value = "/srv/claude-config/rules/skills/helper/note.md"
    _write_ledger_row(tmp_path, kind="project-relative", target="claude", value=value, scope="user")
    external = replace(KNOWN_TARGETS["claude"], root_dir="/srv/claude-config")

    result = _check(tmp_path, [external])

    assert result.passed
    assert value not in result.details


def test_directory_at_recorded_path_counts_present_like_mirror(tmp_path: Path) -> None:
    """exists(), matching the mirror half; both halves together is #8064."""
    _write_ledger_row(
        tmp_path,
        kind="project-relative",
        target="claude",
        value=f"{_SKILL_DIR}/SKILL.md",
    )
    (tmp_path / _SKILL_DIR / "SKILL.md").mkdir(parents=True)
    assert (tmp_path / _SKILL_DIR / "SKILL.md").is_dir()

    result = _check(tmp_path)

    assert result.passed


def test_live_profile_dotdot_out_of_skills_folder_is_missing(tmp_path: Path) -> None:
    """Resolving inside the managed root is not enough; stay in skills."""
    from dataclasses import replace

    from apm_cli.integration.targets import KNOWN_TARGETS

    external_root = tmp_path / "claude-config"
    rules = external_root / "rules"
    rules.mkdir(parents=True)
    (rules / "SKILL.md").write_text("# Rules\n", encoding="utf-8")
    value = (external_root / "skills" / "review" / ".." / ".." / "rules" / "SKILL.md").as_posix()
    _write_ledger_row(tmp_path, kind="project-relative", target="claude", value=value, scope="user")
    external = replace(KNOWN_TARGETS["claude"], root_dir=str(external_root))

    result = _check(tmp_path, [external])

    assert not result.passed
    assert "skill 'review' is missing shipped file" in result.message


def _skills_named_config_layout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """``CLAUDE_CONFIG_DIR`` inside a folder named ``skills`` (#8057 review)."""
    config = tmp_path / "skills" / "claude-config"
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    return config


def test_intact_hook_under_skills_named_config_passes_audit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hook is not a skill just because its config dir sits in ``skills/``.

    The segment fallback named ``claude-config`` the skill and the
    containment check then reported the intact hook missing.
    """
    import yaml
    from click.testing import CliRunner

    from apm_cli.cli import cli

    config = _skills_named_config_layout(tmp_path, monkeypatch)
    package = tmp_path / "pkg"
    skill_source = package / ".apm" / "skills" / "review"
    skill_source.mkdir(parents=True)
    (package / "apm.yml").write_text(
        "name: review-skills\nversion: 1.0.0\nincludes: auto\n", encoding="utf-8"
    )
    (skill_source / "SKILL.md").write_text(
        "---\nname: review\ndescription: Review skill\n---\n\nReview.\n",
        encoding="utf-8",
    )
    consumer = tmp_path / "consumer"
    consumer.mkdir()
    (consumer / "apm.yml").write_text(
        "name: consumer\nversion: 1.0.0\ntargets: [claude]\n", encoding="utf-8"
    )
    monkeypatch.chdir(consumer)
    runner = CliRunner()
    assert runner.invoke(cli, ["install", "../pkg"], catch_exceptions=False).exit_code == 0

    hook = config / "hooks" / "x.sh"
    hook.parent.mkdir(parents=True)
    hook.write_text("#!/bin/sh\n", encoding="utf-8")
    lock_path = consumer / "apm.lock.yaml"
    lock = yaml.safe_load(lock_path.read_text(encoding="utf-8"))
    owner = lock["deployments"][0]["owners"][0]
    lock["deployments"].append(
        {
            "kind": "project-relative",
            "target": "claude",
            "value": hook.as_posix(),
            "runtime": None,
            "scope": "user",
            "owners": [owner],
            "active_owner": owner,
            "content_hash": None,
        }
    )
    lock_path.write_text(yaml.safe_dump(lock, sort_keys=False), encoding="utf-8")
    assert hook.is_file()

    result = runner.invoke(cli, ["audit", "--ci", "--no-drift"], catch_exceptions=False)

    assert result.exit_code == 0, result.output
    assert hook.is_file()


def test_missing_skill_under_skills_named_config_still_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The primitive-root check must not swallow a real missing skill."""
    from dataclasses import replace

    from apm_cli.integration.targets import KNOWN_TARGETS

    config = _skills_named_config_layout(tmp_path, monkeypatch)
    value = (config / "skills" / "review" / "SKILL.md").as_posix()
    _write_ledger_row(tmp_path, kind="project-relative", target="claude", value=value, scope="user")
    external = replace(KNOWN_TARGETS["claude"], root_dir="skills/claude-config")
    assert not (config / "skills" / "review" / "SKILL.md").exists()

    result = _check(tmp_path, [external])

    assert not result.passed
    assert "skill 'review' is missing shipped file" in result.message


def test_hook_named_skill_without_primitive_root_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mutation: without the primitive-root check a hook is named a skill.

    An intact hook passes either way (it exists under the matched
    root); the check is what stops a removed hook being reported as
    skill ``claude-config`` missing its shipped file.
    """
    import types
    from dataclasses import replace

    from apm_cli.deps.lockfile import LockFile, get_lockfile_path
    from apm_cli.integration.targets import KNOWN_TARGETS
    from apm_cli.policy import skill_presence_check

    config = _skills_named_config_layout(tmp_path, monkeypatch)
    hook = config / "hooks" / "x.sh"
    hook.parent.mkdir(parents=True)
    hook.write_text("#!/bin/sh\n", encoding="utf-8")
    _write_ledger_row(
        tmp_path,
        kind="project-relative",
        target="claude",
        value=hook.as_posix(),
        scope="user",
    )
    external = replace(KNOWN_TARGETS["claude"], root_dir="skills/claude-config")
    assert hook.is_file()
    assert _check(tmp_path, [external]).passed

    # Isolated source override (AQ004): never monkeypatch the imported
    # owner. Load a private copy of the module with the primitive-root
    # check disabled in its source and run the mutation there.
    source = Path(skill_presence_check.__file__).read_text(encoding="utf-8")
    needle = "return any(resolved.is_relative_to(root) for root in resolved_primitive_roots)"
    assert source.count(needle) == 1
    mutated = types.ModuleType("skill_presence_check_mutated")
    mutated.__package__ = "apm_cli.policy"
    exec(  # noqa: S102
        compile(source.replace(needle, "return False"), mutated.__name__, "exec"), mutated.__dict__
    )
    lock = LockFile.read(get_lockfile_path(tmp_path))
    assert mutated.missing_skill_files(tmp_path, lock, [external]) == []

    hook.unlink()
    assert skill_presence_check.missing_skill_files(tmp_path, lock, [external]) == []
    assert mutated.missing_skill_files(tmp_path, lock, [external]) == [
        ("claude-config", hook.as_posix())
    ]


def test_absolute_dotdot_to_other_skill_is_missing(tmp_path: Path) -> None:
    """Another skill's file cannot satisfy a ``..`` record (#8057 review).

    ``workflows/review/../other/SKILL.md`` resolves inside the skill
    root, so containment alone passed it while ``other`` exists.
    """
    other = tmp_path / "agent-data" / "workflows" / "other" / "SKILL.md"
    other.parent.mkdir(parents=True)
    other.write_text("# Other\n", encoding="utf-8")
    value = (
        tmp_path / "agent-data" / "workflows" / "review" / ".." / "other" / "SKILL.md"
    ).as_posix()
    _write_ledger_row(
        tmp_path, kind="project-relative", target="grok-bot", value=value, scope="user"
    )
    assert other.is_file()
    assert not (tmp_path / "agent-data" / "workflows" / "review" / "SKILL.md").exists()

    result = _check(tmp_path)

    assert not result.passed
    assert "skill 'review' is missing shipped file" in result.message


def test_cowork_intact_and_missing_skill_files(tmp_path: Path) -> None:
    """Cowork's managed root already is the skills directory (#8057 review)."""
    from dataclasses import replace

    from apm_cli.integration.targets import KNOWN_TARGETS

    skills_root = tmp_path / "Cowork" / "skills"
    skill_file = skills_root / "review" / "SKILL.md"
    skill_file.parent.mkdir(parents=True)
    skill_file.write_text("# Review\n", encoding="utf-8")
    cowork = replace(KNOWN_TARGETS["copilot-cowork"], resolved_deploy_root=skills_root)

    _write_ledger_row(
        tmp_path,
        kind="project-relative",
        target="copilot-cowork",
        value=skill_file.as_posix(),
        scope="user",
    )
    assert _check(tmp_path, [cowork]).passed

    _write_ledger_row(
        tmp_path,
        kind="target-relative",
        target="copilot-cowork",
        value="review/SKILL.md",
        scope="user",
    )
    assert _check(tmp_path, [cowork]).passed

    skill_file.unlink()
    result = _check(tmp_path, [cowork])
    assert not result.passed
    assert "skill 'review' is missing shipped file" in result.message


def test_intact_root_level_config_under_skills_named_config_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A root-level settings.json is not a skill file (#8057 review)."""
    from dataclasses import replace

    from apm_cli.integration.targets import KNOWN_TARGETS

    config = _skills_named_config_layout(tmp_path, monkeypatch)
    settings = config / "settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text("{}\n", encoding="utf-8")
    _write_ledger_row(
        tmp_path,
        kind="project-relative",
        target="claude",
        value=settings.as_posix(),
        scope="user",
    )
    external = replace(KNOWN_TARGETS["claude"], root_dir="skills/claude-config")

    assert settings.is_file()
    assert _check(tmp_path, [external]).passed


def test_intact_skill_under_historical_config_root_passes(tmp_path: Path) -> None:
    """Retained other-profile ledger rows stay judged at their own root."""
    from dataclasses import replace

    from apm_cli.integration.targets import KNOWN_TARGETS

    old_file = tmp_path / "old-config" / "skills" / "review" / "SKILL.md"
    old_file.parent.mkdir(parents=True)
    old_file.write_text("# Review\n", encoding="utf-8")
    _write_ledger_row(
        tmp_path,
        kind="project-relative",
        target="claude",
        value=old_file.as_posix(),
        scope="user",
    )
    current = replace(KNOWN_TARGETS["claude"], root_dir=str(tmp_path / "new-config"))

    assert old_file.is_file()
    assert _check(tmp_path, [current]).passed

    old_file.unlink()
    result = _check(tmp_path, [current])
    assert not result.passed
    assert "skill 'review' is missing shipped file" in result.message


@pytest.mark.skipif(sys.platform == "win32", reason="symlink semantics differ on Windows")
def test_historical_skill_symlink_escape_repeating_suffix_is_missing(tmp_path: Path) -> None:
    """Ancestor symlink to outside/skills/review must not pass (#8057 review)."""
    from dataclasses import replace

    from apm_cli.integration.targets import KNOWN_TARGETS

    outside = tmp_path / "outside" / "skills" / "review"
    outside.mkdir(parents=True)
    (outside / "SKILL.md").write_text("# Review\n", encoding="utf-8")
    old_skills = tmp_path / "old-config" / "skills"
    old_skills.mkdir(parents=True)
    (old_skills / "review").symlink_to(outside, target_is_directory=True)
    recorded = old_skills / "review" / "SKILL.md"
    _write_ledger_row(
        tmp_path, kind="project-relative", target="claude", value=recorded.as_posix(), scope="user"
    )
    current = replace(KNOWN_TARGETS["claude"], root_dir=str(tmp_path / "new-config"))

    result = _check(tmp_path, [current])

    assert not result.passed
    assert "skill 'review' is missing shipped file" in result.message


def test_intact_historical_skill_primitive_subdir_passes(tmp_path: Path) -> None:
    """A retained skill may ship its own hooks/ folder (#8057 review)."""
    from dataclasses import replace

    from apm_cli.integration.targets import KNOWN_TARGETS

    old_file = tmp_path / "old-config" / "skills" / "review" / "hooks" / "x.md"
    old_file.parent.mkdir(parents=True)
    old_file.write_text("# Hook\n", encoding="utf-8")
    _write_ledger_row(
        tmp_path, kind="project-relative", target="claude", value=old_file.as_posix(), scope="user"
    )
    current = replace(KNOWN_TARGETS["claude"], root_dir=str(tmp_path / "new-config"))

    assert old_file.is_file()
    assert _check(tmp_path, [current]).passed


def test_retained_home_relative_skill_row_is_judged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """profiles/b/skills/... retained after switching roots (#8057 review)."""
    from dataclasses import replace

    from apm_cli.integration.targets import KNOWN_TARGETS

    monkeypatch.setenv("HOME", str(tmp_path))
    old_file = tmp_path / "profiles" / "b" / "skills" / "review" / "SKILL.md"
    old_file.parent.mkdir(parents=True)
    old_file.write_text("# Review\n", encoding="utf-8")
    _write_ledger_row(
        tmp_path,
        kind="project-relative",
        target="claude",
        value="profiles/b/skills/review/SKILL.md",
        scope="user",
    )
    current = replace(KNOWN_TARGETS["claude"], root_dir="profiles/a")

    assert old_file.is_file()
    assert _check(tmp_path, [current]).passed

    old_file.unlink()
    result = _check(tmp_path, [current])
    assert not result.passed
    assert "skill 'review' is missing shipped file" in result.message


def test_intact_historical_dotclaude_root_passes(tmp_path: Path) -> None:
    """old-config/.claude/skills/... suffix match stays present (#8057 review)."""
    from dataclasses import replace

    from apm_cli.integration.targets import KNOWN_TARGETS

    old_file = tmp_path / "old-config" / ".claude" / "skills" / "review" / "SKILL.md"
    old_file.parent.mkdir(parents=True)
    old_file.write_text("# Review\n", encoding="utf-8")
    _write_ledger_row(
        tmp_path, kind="project-relative", target="claude", value=old_file.as_posix(), scope="user"
    )
    current = replace(KNOWN_TARGETS["claude"], root_dir=str(tmp_path / "new-config"))

    assert old_file.is_file()
    assert _check(tmp_path, [current]).passed

    old_file.unlink()
    result = _check(tmp_path, [current])
    assert not result.passed
    assert "skill 'review' is missing shipped file" in result.message
