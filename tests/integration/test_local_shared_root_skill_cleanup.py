"""Install regressions for local skills deployed under the shared ``.agents`` root (#3179)."""

from __future__ import annotations

import shutil
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml
from click.testing import CliRunner

from apm_cli.cli import cli
from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
from apm_cli.core.scope import InstallScope
from apm_cli.deps.lockfile import FRAMED_CONTENT_HASH_VERSION, LockFile
from apm_cli.models.apm_package import clear_apm_yml_cache
from apm_cli.utils.content_hash import compute_file_hash

pytestmark = pytest.mark.component

_PATCH_UPDATES = "apm_cli.commands._helpers.check_for_updates"


def _write_skill(root: Path, name: str) -> None:
    skill = root / ".apm" / "skills" / name
    skill.mkdir(parents=True, exist_ok=True)
    (skill / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: Demo\n---\n\nBody.\n", encoding="utf-8"
    )


def _write_project(project: Path, targets: tuple[str, ...] | None) -> None:
    """Write a consumer with one local dependency so the lockfile phase runs in full."""
    dependency = project / "dep"
    if not dependency.exists():
        dependency.mkdir()
        (dependency / "apm.yml").write_text("name: dep\nversion: 1.0.0\n", encoding="utf-8")
        _write_skill(dependency, "dep-skill")
    declared = "".join(f"  - {target}\n" for target in targets or ())
    (project / "apm.yml").write_text(
        "name: shared-root-consumer\nversion: 1.0.0\n"
        + (f"targets:\n{declared}" if targets else "")
        + "dependencies:\n  apm:\n    - ./dep\n",
        encoding="utf-8",
    )


def _rename_skill(project: Path, old: str, new: str) -> None:
    skills = project / ".apm" / "skills"
    (skills / old).rename(skills / new)
    _write_skill(project, new)


def _run(project: Path, monkeypatch: pytest.MonkeyPatch, *argv: str) -> None:
    clear_apm_yml_cache()
    monkeypatch.chdir(project)
    with patch(_PATCH_UPDATES, return_value=None):
        result = CliRunner().invoke(cli, list(argv), catch_exceptions=False)
    assert result.exit_code == 0, result.output


def _install(project: Path, monkeypatch: pytest.MonkeyPatch, *args: str) -> None:
    _run(project, monkeypatch, "install", *args)


def _lock(project: Path) -> dict:
    return yaml.safe_load((project / "apm.lock.yaml").read_text(encoding="utf-8"))


def _deployment_targets(lock: dict) -> dict[str, str]:
    return {row["value"]: row["target"] for row in lock.get("deployments") or []}


def _mark_shared_root_rows_unattributed(project: Path, *, owner: str) -> None:
    """Rewrite *owner*'s ``.agents`` rows as an earlier release recorded them."""
    lock = _lock(project)
    for row in lock["deployments"]:
        if row["value"].startswith(".agents/") and row["owners"] == [owner]:
            row["target"] = "legacy"
    (project / "apm.lock.yaml").write_text(yaml.safe_dump(lock, sort_keys=False), encoding="utf-8")


@pytest.mark.parametrize(
    ("targets", "flags"),
    [(("claude", "copilot"), ()), (None, ("--target", "claude,copilot"))],
    ids=["apm-yml-targets", "target-flag-only"],
)
def test_renamed_local_skill_leaves_no_shared_root_copy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    targets: tuple[str, ...] | None,
    flags: tuple[str, ...],
) -> None:
    """A rename removes the old copy from every target root, not just dedicated ones."""
    _write_project(tmp_path, targets)
    _write_skill(tmp_path, "demo-v1")
    _install(tmp_path, monkeypatch, *flags)

    _rename_skill(tmp_path, "demo-v1", "demo-v2")
    _install(tmp_path, monkeypatch, *flags)

    lock = _lock(tmp_path)
    assert lock["local_deployed_files"] == [
        ".agents/skills/demo-v2",
        ".agents/skills/demo-v2/SKILL.md",
        ".claude/skills/demo-v2",
        ".claude/skills/demo-v2/SKILL.md",
    ]
    assert _deployment_targets(lock)[".agents/skills/demo-v2/SKILL.md"] == "copilot"
    assert not (tmp_path / ".agents" / "skills" / "demo-v1").exists()


def test_dropped_target_removes_local_shared_root_skill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Removing the only ``.agents/skills`` target removes the local copy there."""
    _write_project(tmp_path, ("claude", "copilot"))
    _write_skill(tmp_path, "demo")
    _install(tmp_path, monkeypatch)

    _write_project(tmp_path, ("claude",))
    _install(tmp_path, monkeypatch)

    assert _lock(tmp_path)["local_deployed_files"] == [
        ".claude/skills/demo",
        ".claude/skills/demo/SKILL.md",
    ]
    assert not (tmp_path / ".agents" / "skills" / "demo").exists()


def test_install_preserves_unattributed_local_rows_from_older_lockfile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ambiguous historical rows stay while newly deployed rows retain their target."""
    _write_project(tmp_path, ("claude", "copilot"))
    _write_skill(tmp_path, "demo-v1")
    _install(tmp_path, monkeypatch)
    _mark_shared_root_rows_unattributed(tmp_path, owner=".")

    _rename_skill(tmp_path, "demo-v1", "demo-v2")
    _install(tmp_path, monkeypatch)

    lock = _lock(tmp_path)
    assert ".agents/skills/demo-v1/SKILL.md" in lock["local_deployed_files"]
    assert _deployment_targets(lock)[".agents/skills/demo-v1/SKILL.md"] == "legacy"
    assert _deployment_targets(lock)[".agents/skills/demo-v2/SKILL.md"] == "copilot"
    assert (tmp_path / ".agents" / "skills" / "demo-v1" / "SKILL.md").is_file()
    assert not (tmp_path / ".claude" / "skills" / "demo-v1").exists()
    _install(tmp_path, monkeypatch)
    assert _lock(tmp_path) == lock


def test_dependency_rows_follow_a_target_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Carried-forward local provenance never pins dependency rows to an old target."""
    _write_project(tmp_path, ("claude", "copilot"))
    _write_skill(tmp_path, "demo")
    _install(tmp_path, monkeypatch)

    _write_project(tmp_path, ("claude", "codex"))
    _install(tmp_path, monkeypatch)

    targets = _deployment_targets(_lock(tmp_path))
    assert targets[".agents/skills/dep-skill/SKILL.md"] == "codex"
    assert targets[".agents/skills/demo/SKILL.md"] == "codex"


def _record_bundle(project: Path, name: str) -> str:
    """Record ``.agents`` output the way ``apm install <bundle>`` does."""
    bundled = f".agents/skills/{name}/SKILL.md"
    (project / bundled).parent.mkdir(parents=True, exist_ok=True)
    (project / bundled).write_text("bundled", encoding="utf-8")
    lockfile = LockFile.read(project / "apm.lock.yaml")
    DeploymentLedgerCodec.record_local_bundle_files(
        lockfile,
        [bundled],
        {bundled: compute_file_hash(project / bundled)},
        scope=InstallScope.PROJECT,
    )
    lockfile.save(project / "apm.lock.yaml")
    return bundled


def _assert_bundle_kept(project: Path, bundled: str) -> None:
    assert (project / bundled).exists()
    assert DeploymentLedgerCodec.local_bundle_paths(
        LockFile.read(project / "apm.lock.yaml")
    ) == frozenset({bundled})


def _assert_replacement_intent_preserves_receipts(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock_path = project / "apm.lock.yaml"
    before = LockFile.read(lock_path)
    manifest_path = project / "apm.yml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["$schema"] = (
        "https://microsoft.github.io/apm/specs/schemas/manifest-source-replacements-v1.schema.json"
    )
    rule = {"for": {"git": "https://github.com/example/base.git"}, "with": {"path": "./absent"}}
    for declared in ([rule], []):
        manifest["replace"] = declared
        manifest_path.write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")
        _install(project, monkeypatch, "--no-policy")
        after = LockFile.read(lock_path)
        assert before is not None and after is not None
        assert after.replacements == declared
        # Local deployed-file hashes and no package hash: the current schema (RA-018).
        assert after.lockfile_version == FRAMED_CONTENT_HASH_VERSION
        after.replacements = before.replacements
        after.lockfile_version = before.lockfile_version
        assert after.is_semantically_equivalent(before)
        stable = lock_path.read_bytes()
        _install(project, monkeypatch, "--no-policy")
        assert lock_path.read_bytes() == stable
        assert not (project / "absent").exists()


@pytest.mark.parametrize("targets", [None, ("claude", "copilot")])
def test_bundle_only_receipts_allow_replacement_intent_persistence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, targets: tuple[str, ...] | None
) -> None:
    manifest: dict[str, object] = {"name": "bundle-only", "version": "1.0.0"}
    if targets:
        manifest["targets"] = list(targets)
    (tmp_path / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    LockFile(replacements=[]).save(tmp_path / "apm.lock.yaml")
    bundled = _record_bundle(tmp_path, "bundled")

    _assert_replacement_intent_preserves_receipts(tmp_path, monkeypatch)

    _assert_bundle_kept(tmp_path, bundled)
    assert (tmp_path / bundled).read_text(encoding="utf-8") == "bundled"
    assert not (tmp_path / "apm_modules").exists()


@pytest.mark.parametrize(
    "between",
    [("install",), ("uninstall", "./dep"), ("install", "--legacy-skill-paths")],
    ids=["install", "uninstall-dependency", "legacy-skill-path-migration"],
)
def test_local_bundle_output_survives_lockfile_mutations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, between: tuple[str, ...]
) -> None:
    """Shared-root bundle output keeps its provenance through commands that rewrite rows."""
    _write_project(tmp_path, ("claude", "copilot"))
    _write_skill(tmp_path, "demo")
    _install(tmp_path, monkeypatch)
    bundled = _record_bundle(tmp_path, "bundled")

    _run(tmp_path, monkeypatch, *between)
    _install(tmp_path, monkeypatch)

    _assert_bundle_kept(tmp_path, bundled)


def test_local_bundle_output_survives_an_authored_skill_coming_and_going(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Authoring a skill over bundle output never hands the path to a sweepable target."""
    _write_project(tmp_path, ("claude", "copilot"))
    _install(tmp_path, monkeypatch)
    bundled = _record_bundle(tmp_path, "shared")

    _write_skill(tmp_path, "shared")
    _install(tmp_path, monkeypatch)
    shutil.rmtree(tmp_path / ".apm" / "skills" / "shared")
    _install(tmp_path, monkeypatch)

    _assert_bundle_kept(tmp_path, bundled)


def test_narrowed_install_attributes_local_rows_to_the_run_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A ``--target`` run records its own target, so its next rename still contracts."""
    _write_project(tmp_path, ("codex", "copilot"))
    _write_skill(tmp_path, "demo-v1")
    _install(tmp_path, monkeypatch)
    _install(tmp_path, monkeypatch, "--target", "copilot")
    assert _deployment_targets(_lock(tmp_path))[".agents/skills/demo-v1/SKILL.md"] == "copilot"

    _rename_skill(tmp_path, "demo-v1", "demo-v2")
    _install(tmp_path, monkeypatch, "--target", "copilot")

    assert ".agents/skills/demo-v1/SKILL.md" not in _lock(tmp_path)["local_deployed_files"]
    assert not (tmp_path / ".agents" / "skills" / "demo-v1").exists()


def test_alias_target_contracts_attributed_local_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``targets: [vscode]`` retains concrete copilot provenance through a rename."""
    _write_project(tmp_path, ("vscode",))
    _write_skill(tmp_path, "demo-v1")
    _install(tmp_path, monkeypatch)
    assert _deployment_targets(_lock(tmp_path))[".agents/skills/demo-v1/SKILL.md"] == "copilot"

    _rename_skill(tmp_path, "demo-v1", "demo-v2")
    _install(tmp_path, monkeypatch)

    assert ".agents/skills/demo-v1/SKILL.md" not in _lock(tmp_path)["local_deployed_files"]
    assert not (tmp_path / ".agents" / "skills" / "demo-v1").exists()


def test_install_does_not_expand_unattributed_dependency_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Retire proven absent members without sweeping still-present historical skills."""
    _write_project(tmp_path, ("claude", "copilot"))
    _write_skill(tmp_path / "dep", "dep-extra")
    obsolete_source = tmp_path / "dep/.apm/skills/dep-skill/obsolete.md"
    obsolete_source.write_text("Old member.\n", encoding="ascii")
    _install(tmp_path, monkeypatch)
    _mark_shared_root_rows_unattributed(tmp_path, owner="./dep")
    shared_skill = tmp_path / ".agents/skills/dep-extra/SKILL.md"
    expected_bytes = shared_skill.read_bytes()
    expected_hash = compute_file_hash(shared_skill)

    shutil.rmtree(tmp_path / "dep" / ".apm" / "skills" / "dep-extra")
    obsolete_source.unlink()
    obsolete = {
        ".agents/skills/dep-skill/obsolete.md",
        ".claude/skills/dep-skill/obsolete.md",
    }
    for path in obsolete:
        (tmp_path / path).unlink()
    _install(tmp_path, monkeypatch)

    dependency = next(
        row for row in _lock(tmp_path)["dependencies"] if row["repo_url"] == "_local/dep"
    )
    assert ".agents/skills/dep-extra/SKILL.md" in dependency["deployed_files"]
    # An unattributed surviving claim is not deletion authority, even when the
    # current source no longer contains the file. The attributed twin can retire.
    assert shared_skill.read_bytes() == expected_bytes
    assert dependency["deployed_file_hashes"][".agents/skills/dep-extra/SKILL.md"] == expected_hash
    assert not (tmp_path / ".claude" / "skills" / "dep-extra").exists()
    assert _deployment_targets(_lock(tmp_path))[".agents/skills/dep-extra/SKILL.md"] == "legacy"
    assert obsolete.isdisjoint(dependency["deployed_files"])
    assert obsolete.isdisjoint(dependency["deployed_file_hashes"])
    assert obsolete.isdisjoint(_deployment_targets(_lock(tmp_path)))
    assert all(not (tmp_path / path).exists() for path in obsolete)


def test_historical_bundle_without_owner_evidence_survives_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A saved hash cannot distinguish old bundle output from a stale local skill."""
    _write_project(tmp_path, ("claude", "copilot"))
    _install(tmp_path, monkeypatch)
    bundled = _record_bundle(tmp_path, "historical-bundle")
    lock = _lock(tmp_path)
    for row in lock["deployments"]:
        if row["value"] == bundled:
            row["owners"] = ["."]
            row["active_owner"] = "."
            row["target"] = "legacy"
    (tmp_path / "apm.lock.yaml").write_text(yaml.safe_dump(lock, sort_keys=False), encoding="utf-8")
    _write_skill(tmp_path, "new-local")

    _install(tmp_path, monkeypatch)
    settled = _lock(tmp_path)
    _install(tmp_path, monkeypatch)

    assert (tmp_path / bundled).read_text(encoding="utf-8") == "bundled"
    assert _deployment_targets(settled)[bundled] == "legacy"
    assert _lock(tmp_path) == settled


def test_deleted_local_tree_without_known_targets_stays_a_no_op(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no declared or explicit target, retained rows are left alone instead of failing."""
    (tmp_path / "apm.yml").write_text("name: no-targets\nversion: 1.0.0\n", encoding="utf-8")
    _write_skill(tmp_path, "demo")
    _install(tmp_path, monkeypatch, "--target", "claude,copilot")
    shutil.rmtree(tmp_path / ".apm")
    shutil.rmtree(tmp_path / ".claude")
    before = (tmp_path / "apm.lock.yaml").read_bytes()

    _install(tmp_path, monkeypatch)

    assert (tmp_path / "apm.lock.yaml").read_bytes() == before
    assert (tmp_path / ".agents" / "skills" / "demo" / "SKILL.md").exists()
    _assert_replacement_intent_preserves_receipts(tmp_path, monkeypatch)
    assert (tmp_path / ".agents" / "skills" / "demo" / "SKILL.md").exists()


def test_dry_run_flags_unpreviewed_local_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A dry run must not imply nothing changes when local stale cleanup is pending."""
    _write_project(tmp_path, ("claude", "copilot"))
    _write_skill(tmp_path, "demo")
    _install(tmp_path, monkeypatch)
    _rename_skill(tmp_path, "demo", "demo-v2")

    def preview(*args: str) -> str:
        clear_apm_yml_cache()
        with patch(_PATCH_UPDATES, return_value=None):
            result = CliRunner().invoke(
                cli, ["install", "--dry-run", *args], catch_exceptions=False
            )
        assert result.exit_code == 0, result.output
        return " ".join(result.output.split())

    assert "project's .apm/ content" in preview()
    assert "project's .apm/ content" not in preview("--only=mcp")


def test_deleted_local_tree_is_cleaned_on_the_install_that_migrates_a_legacy_lockfile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cleanup decision reads the lockfile after the legacy ``apm.lock`` migration."""
    (tmp_path / "apm.yml").write_text(
        "name: legacy-lock\nversion: 1.0.0\ntargets:\n  - claude\n  - copilot\n", encoding="utf-8"
    )
    _write_skill(tmp_path, "old")
    _install(tmp_path, monkeypatch)
    (tmp_path / "apm.lock.yaml").rename(tmp_path / "apm.lock")
    shutil.rmtree(tmp_path / ".apm")

    _install(tmp_path, monkeypatch)

    assert not (tmp_path / ".agents" / "skills" / "old").exists()
    assert not (tmp_path / ".claude" / "skills" / "old").exists()
    assert _lock(tmp_path).get("local_deployed_files") in (None, [])


def test_dry_run_refuses_an_unreadable_lockfile_as_the_install_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A dry run refuses a lockfile the install refuses (#6224), with no cleanup-path error.

    Before #6224 a dry run previewed over a lockfile that does not parse and
    exited 0. It now names the loader's cause and remedy and exits 1; the
    local-cleanup check never adds a crash of its own, and the printed remedy
    recovers.
    """
    _write_project(tmp_path, ("claude", "copilot"))
    (tmp_path / "apm.lock.yaml").write_text("x: [unclosed\n", encoding="utf-8")
    # Exact bytes of the whole tree: a snapshot that parses the lockfile cannot read this one.
    tree = lambda: {p: p.read_bytes() if p.is_file() else None for p in tmp_path.rglob("*")}  # noqa: E731
    before = tree()

    clear_apm_yml_cache()
    monkeypatch.chdir(tmp_path)
    with patch(_PATCH_UPDATES, return_value=None):
        result = CliRunner().invoke(cli, ["install", "--dry-run"], catch_exceptions=False)

    assert result.exit_code == 1, result.output
    assert "Invalid lockfile YAML" in result.output
    assert "Move apm.lock.yaml aside, then run 'apm install'" in result.output
    assert "Traceback" not in result.output
    assert "local_rows_need_reconciling" not in result.output
    assert tree() == before
    (tmp_path / "apm.lock.yaml").rename(tmp_path / "apm.lock.yaml.aside")
    clear_apm_yml_cache()
    with patch(_PATCH_UPDATES, return_value=None):
        remedy = CliRunner().invoke(cli, ["install"], catch_exceptions=False)
    assert remedy.exit_code == 0, remedy.output
    assert isinstance(_lock(tmp_path), dict)


def test_deleted_local_tree_is_cleaned_for_a_detected_harness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without declared targets, a detected harness still reconciles its own rows."""
    (tmp_path / "apm.yml").write_text("name: detected\nversion: 1.0.0\n", encoding="utf-8")
    (tmp_path / ".claude").mkdir()
    _write_skill(tmp_path, "demo")
    _install(tmp_path, monkeypatch)
    assert (tmp_path / ".claude" / "skills" / "demo" / "SKILL.md").exists()
    shutil.rmtree(tmp_path / ".apm")

    _install(tmp_path, monkeypatch)

    assert not (tmp_path / ".claude" / "skills" / "demo").exists()
    assert _lock(tmp_path).get("local_deployed_files") in (None, [])
