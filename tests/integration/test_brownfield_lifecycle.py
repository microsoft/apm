"""Real CLI onboarding transitions preserve author-owned content and install state."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml

from apm_cli.deps.lockfile import LockFile
from apm_cli.models.dependency import DependencyReference
from apm_cli.utils.yaml_io import load_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.artifact_snapshot import (
    ArtifactSnapshot,
    ArtifactSnapshotSet,
    assert_only_snapshot_paths_changed,
    assert_snapshot_set_unchanged,
    assert_unchanged,
)
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.lifecycle_state import LifecycleStateSnapshot
from tests.utils.local_git_repository import LocalGitRepositoryFactory
from tests.utils.local_github_https_fixture import (
    local_github_https_fixture,
    openssl_executable,
)
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.lifecycle_smoke,
    pytest.mark.requires_apm_binary,
    pytest.mark.requires_e2e_mode,
]

_SKILL = (
    b"---\r\nname: review\r\ndescription: Review author-provided code\r\n---\r\n"
    b"# Review\r\nKeep this author's formatting unchanged.\r\n"
)
_REFERENCE = "./.claude/skills/review"
_DISCOVER = ("init", "--discover", "--format", "json")
_APPLY = (*_DISCOVER, "--apply", "--yes")
_INSTALL = ("install", "--target", "copilot", "--no-policy")
# The in-place claims init records for the review skill, as install records them (#6550).
_REVIEW_IN_PLACE = {
    ".claude/skills/review",
    ".claude/skills/review/SKILL.md",
    ".claude/skills/review/resources/sample.bin",
}
# The OS-user deployment-root lock that serializes every APM_HOME.
_DEPLOYMENT_ROOT_LOCK_PATHS = (".apm-local", ".apm-local/.apm-lifecycle.lock")


@dataclass(frozen=True)
class _Onboarding:
    isolated: IsolatedApmEnvironment
    root: Path
    source: Path
    runner: ApmLifecycleRunner

    def run(self, args: tuple[str, ...], phase: str) -> CommandResult:
        result = self.runner.run(
            args,
            scenario_id=f"onboarding-{phase}",
            cwd=self.root,
            env=self.isolated.subprocess_env(),
        )
        assert result.returncode == 0, (
            f"{phase}: {result.command}\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        )
        return result

    def artifacts(self) -> ArtifactSnapshotSet:
        return ArtifactSnapshotSet.capture(
            {
                "project": self.root,
                "home": self.isolated.home,
                "cache": self.isolated.cache_root,
            }
        )

    def state(self) -> LifecycleStateSnapshot:
        return LifecycleStateSnapshot.capture(self.root, targets=("copilot", "claude"))


def _onboarding(tmp_path: Path, apm_binary_path: Path) -> _Onboarding:
    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env=dict(os.environ))
    consumer = LocalPackageFactory(isolated.work_root).create("consumer", targets=("copilot",))
    # A brownfield project has author content but no APM manifest yet.
    consumer.manifest_path.unlink()
    source = consumer.root / ".claude" / "skills" / "review"
    source.mkdir(parents=True)
    (source / "SKILL.md").write_bytes(_SKILL)
    (source / "resources").mkdir()
    (source / "resources" / "sample.bin").write_bytes(b"\x00\xff\r\npayload")
    (consumer.root / "AGENTS.md").write_text("# User context\nKeep me.\n", encoding="ascii")
    return _Onboarding(
        isolated,
        consumer.root,
        source,
        ApmLifecycleRunner((str(apm_binary_path),)),
    )


def _declared_local_paths(root: Path) -> list[str]:
    manifest = load_yaml(root / "apm.yml")
    references = [
        DependencyReference.parse(entry)
        if isinstance(entry, str)
        else DependencyReference.parse_from_dict(entry)
        for entry in manifest["dependencies"]["apm"]
    ]
    return [reference.local_path for reference in references if reference.is_local]


@pytest.mark.parametrize("existing_manifest", [False, True], ids=["new-manifest", "existing"])
def test_discover_declare_install_rerun_state_machine(
    tmp_path: Path, apm_binary_path: Path, existing_manifest: bool
) -> None:
    """Each command phase has an explicit write set and ownership invariant."""
    onboarding = _onboarding(tmp_path, apm_binary_path)
    if existing_manifest:
        (onboarding.root / "apm.yml").write_text(
            "# Preserve this author's metadata\n"
            "name: consumer\nversion: 1.0.0\ntargets: [copilot]\n"
            "scripts:\n  review: echo unchanged\n"
            "dependencies:\n  apm: []\n",
            encoding="ascii",
        )
    original = onboarding.artifacts()
    source = ArtifactSnapshot.capture(onboarding.source)
    before = onboarding.state()

    result = onboarding.run(_DISCOVER, "discover")
    report = json.loads(result.stdout)
    skill = next(
        finding for finding in report["findings"] if finding["path"] == ".claude/skills/review"
    )
    assert skill["status"] == "supported"
    assert skill["dependency"] == {"path": _REFERENCE}
    assert report["additions"] == [{"path": _REFERENCE}]
    assert_snapshot_set_unchanged(original, onboarding.artifacts())
    assert onboarding.state().semantic_bytes == before.semantic_bytes

    onboarding.run(_APPLY, "declare")
    declared = onboarding.state()
    assert_only_snapshot_paths_changed(
        original,
        onboarding.artifacts(),
        {
            # Apply declares and pins the skill in place (#6550); nothing is deployed.
            "project": {"apm.yml", "apm.lock.yaml"},
            "home": {".apm/.apm-lifecycle.lock", *_DEPLOYMENT_ROOT_LOCK_PATHS},
        },
    )
    assert _declared_local_paths(onboarding.root) == [_REFERENCE]
    pinned = LockFile.read(onboarding.root / "apm.lock.yaml")
    assert pinned is not None
    assert [row.local_path for row in pinned.dependencies.values()] == [_REFERENCE]
    assert set(pinned.dependencies[_REFERENCE].deployed_files) == _REVIEW_IN_PLACE
    if existing_manifest:
        assert declared.manifest_bytes.startswith(b"# Preserve this author's metadata\n")
        assert b"scripts:\n  review: echo unchanged\n" in declared.manifest_bytes
        assert load_yaml(onboarding.root / "apm.yml")["scripts"] == {"review": "echo unchanged"}

    after_declaration = onboarding.artifacts()
    onboarding.run(_APPLY, "repeat-declare")
    assert_snapshot_set_unchanged(after_declaration, onboarding.artifacts())
    assert onboarding.state().manifest_bytes == declared.manifest_bytes

    onboarding.run(_INSTALL, "install")
    installed = onboarding.state()
    assert installed.lockfile_bytes is not None
    assert {
        record.locator.value: record.active_owner for record in installed.deployment_records
    } == {
        ".agents/skills/review": _REFERENCE,
        ".agents/skills/review/SKILL.md": _REFERENCE,
        ".agents/skills/review/resources/sample.bin": _REFERENCE,
    }
    lock = LockFile.read(onboarding.root / "apm.lock.yaml")
    local = [dependency for dependency in lock.dependencies.values() if dependency.local_path]
    assert len(local) == 1
    assert local[0].local_path == _REFERENCE
    staged = local[0].to_dependency_ref().get_install_path(onboarding.root / "apm_modules")
    assert (staged / "SKILL.md").read_bytes() == _SKILL
    assert (staged / "resources" / "sample.bin").read_bytes() == b"\x00\xff\r\npayload"
    deployed = onboarding.root / ".agents" / "skills" / "review"
    assert (deployed / "SKILL.md").read_bytes() == _SKILL
    assert (deployed / "resources" / "sample.bin").read_bytes() == b"\x00\xff\r\npayload"
    assert_unchanged(source, ArtifactSnapshot.capture(onboarding.source))
    assert (onboarding.root / "AGENTS.md").read_bytes() == b"# User context\nKeep me.\n"

    after_install = onboarding.artifacts()
    onboarding.run(_DISCOVER, "rediscover")
    assert_snapshot_set_unchanged(after_install, onboarding.artifacts())
    onboarding.run(_APPLY, "repeat-after-install")
    assert_snapshot_set_unchanged(after_install, onboarding.artifacts())
    repeated = onboarding.state()
    assert repeated.semantic_bytes == installed.semantic_bytes
    assert repeated.lockfile_bytes == installed.lockfile_bytes
    assert repeated.deployment_records == installed.deployment_records
    assert _declared_local_paths(onboarding.root) == [_REFERENCE]

    edited_skill = _SKILL + b"\r\nAuthor's later edit.\r\n"
    (onboarding.source / "SKILL.md").write_bytes(edited_skill)
    after_edit = onboarding.artifacts()
    onboarding.run(_APPLY, "source-edited")
    assert_snapshot_set_unchanged(after_edit, onboarding.artifacts())
    assert (deployed / "SKILL.md").read_bytes() == _SKILL
    assert onboarding.state().lockfile_bytes == installed.lockfile_bytes
    assert onboarding.state().deployment_records == installed.deployment_records
    findings = {finding["path"]: finding for finding in report["findings"]}
    assert "AGENTS.md" in findings, report
    assert findings["AGENTS.md"]["status"] == "unsupported"
    assert findings["AGENTS.md"]["dependency"] is None


def test_onboarding_does_not_grant_install_collision_ownership(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Declaring a package never authorizes replacement of native user content."""
    onboarding = _onboarding(tmp_path, apm_binary_path)
    destination = onboarding.root / ".agents" / "skills" / "review"
    destination.mkdir(parents=True)
    user_skill = _SKILL + b"\nDifferent, user-maintained target content.\n"
    (destination / "SKILL.md").write_bytes(user_skill)
    # Predeclare the intended source so discovery cannot choose the conflicting
    # same-name target skill as a second package.
    (onboarding.root / "apm.yml").write_text(
        "name: consumer\nversion: 1.0.0\ntargets: [copilot]\n"
        f"dependencies:\n  apm:\n    - path: {_REFERENCE}\n",
        encoding="ascii",
    )
    before = onboarding.artifacts()
    result = onboarding.runner.run(
        _APPLY,
        scenario_id="onboarding-collision-apply",
        cwd=onboarding.root,
        env=onboarding.isolated.subprocess_env(),
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert_snapshot_set_unchanged(before, onboarding.artifacts())
    source = ArtifactSnapshot.capture(onboarding.source)
    target = ArtifactSnapshot.capture(destination)
    install_before = onboarding.state()
    install = onboarding.runner.run(
        _INSTALL,
        scenario_id="onboarding-collision-install",
        cwd=onboarding.root,
        env=onboarding.isolated.subprocess_env(),
    )
    assert install.returncode != 0, install.stdout + install.stderr
    assert "Installation refused" in install.stdout + install.stderr
    install_after = onboarding.state()
    assert install_after.manifest_bytes == install_before.manifest_bytes
    assert install_after.lockfile_bytes == install_before.lockfile_bytes
    assert install_after.deployment_records == install_before.deployment_records
    assert (destination / "SKILL.md").read_bytes() == user_skill
    assert_unchanged(target, ArtifactSnapshot.capture(destination))
    assert_unchanged(source, ArtifactSnapshot.capture(onboarding.source))
    assert _declared_local_paths(onboarding.root) == [_REFERENCE]
    assert not any(
        record.locator.value == ".agents/skills/review"
        or record.locator.value.startswith(".agents/skills/review/")
        for record in onboarding.state().deployment_records
    )


def test_discover_rejects_target_selection_without_writes(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Target selection belongs to install, not the read-only inventory."""
    onboarding = _onboarding(tmp_path, apm_binary_path)
    before = onboarding.artifacts()
    result = onboarding.runner.run(
        (*_DISCOVER, "--target", "copilot"),
        scenario_id="onboarding-target-rejected",
        cwd=onboarding.root,
        env=onboarding.isolated.subprocess_env(),
    )
    assert result.returncode == 2, result.stdout + result.stderr
    assert "--discover cannot" in result.stderr
    assert "select targets" in result.stderr
    assert_snapshot_set_unchanged(before, onboarding.artifacts())


def test_global_declaration_reports_matching_install_scope(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The separate install hint must consume the manifest just declared."""
    onboarding = _onboarding(tmp_path, apm_binary_path)
    source = onboarding.isolated.home / ".claude" / "skills" / "review"
    source.parent.mkdir(parents=True)
    onboarding.source.rename(source)
    before = onboarding.artifacts()
    result = onboarding.run(
        ("init", "--discover", "--global", "--apply", "--yes"), "global-declare"
    )
    assert "Run 'apm install --global' separately." in result.stdout
    assert_only_snapshot_paths_changed(
        before,
        onboarding.artifacts(),
        {"home": {".apm/apm.yml", ".apm/.apm-lifecycle.lock", *_DEPLOYMENT_ROOT_LOCK_PATHS}},
    )
    assert _declared_local_paths(onboarding.isolated.home / ".apm") == [str(source)]


# A non-GitHub host keeps validation off the public GitHub API: the packaged
# binary is not under the in-process network guard (#4198 CI parity).
_TOOLS_HOST = "git.example.invalid"
_TOOLS = f"{_TOOLS_HOST}/acme/tools"
_REMOTE = f"https://{_TOOLS}.git"
_TOOLS_SKILL = b"---\nname: tools-skill\ndescription: Tools.\n---\n\nUse tools.\n"


def _assert_output_oracles(result: CommandResult) -> None:
    """I6 ASCII and I9 no duplicate status lines per stream."""
    for stream in (result.stdout, result.stderr):
        assert stream.isascii(), result.stdout + result.stderr
        lines = [line.strip() for line in stream.splitlines() if line.lstrip().startswith("[")]
        assert len(lines) == len(set(lines)), result.stdout + result.stderr


def _assert_lock_claims_deployed(root: Path, lock: LockFile) -> None:
    """I1: every recorded file exists with its recorded hash."""
    from apm_cli.utils.content_hash import compute_file_hash

    for dependency in lock.dependencies.values():
        for path, digest in dependency.deployed_file_hashes.items():
            assert compute_file_hash(root / path) == digest, path


def test_install_package_locks_declared_local_dependency_and_reports_adoption(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """``apm install <pkg>`` after discovery locks the declared local skill and
    reports a byte-identical pre-existing skill as adopted (#4198)."""
    onboarding = _onboarding(tmp_path, apm_binary_path)
    repositories = LocalGitRepositoryFactory(
        onboarding.isolated.repository_root, env=onboarding.isolated.subprocess_env()
    )
    tools = LocalPackageFactory(onboarding.isolated.package_root).create("tools")
    skill_source = tools.root / ".apm" / "skills" / "tools-skill" / "SKILL.md"
    skill_source.parent.mkdir(parents=True)
    skill_source.write_bytes(_TOOLS_SKILL)
    repository = repositories.create("tools", source_tree=tools.root)
    repositories.tag(repository, "v1.0.0", repositories.commit(repository, message="v1"))
    env = repositories.url_rewrite_subprocess_env(repository, _REMOTE)

    def apm(*args: str) -> CommandResult:
        result = onboarding.runner.run(args, cwd=onboarding.root, env=env)
        _assert_output_oracles(result)
        assert result.returncode == 0, (
            f"{result.command}\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        )
        return result

    apm(*_APPLY)
    # A hand-copied skill that is byte-identical to what the package installs.
    copy = onboarding.root / ".claude" / "skills" / "tools-skill" / "SKILL.md"
    copy.parent.mkdir(parents=True)
    copy.write_bytes(_TOOLS_SKILL)
    source = ArtifactSnapshot.capture(onboarding.source)

    installed = apm("install", f"{_TOOLS}#v1.0.0", "--target", "claude")

    lines = installed.stdout.splitlines()
    assert "  |-- 1 skill(s) adopted -> .claude/skills/" in lines, installed.stdout
    assert not any("skill(s) integrated" in line for line in lines), installed.stdout
    assert not any(line.lstrip().startswith(("[!]", "[x]")) for line in lines), installed.stdout
    lock = LockFile.read(onboarding.root / "apm.lock.yaml")
    local = lock.dependencies[_REFERENCE]
    # Init pinned the skill in place with install's own claims (#6550).
    assert set(local.deployed_files) == _REVIEW_IN_PLACE
    assert ".claude/skills/tools-skill/SKILL.md" in lock.dependencies[_TOOLS].deployed_files
    _assert_lock_claims_deployed(onboarding.root, lock)
    assert copy.read_bytes() == _TOOLS_SKILL
    assert_unchanged(source, ArtifactSnapshot.capture(onboarding.source))

    audit = apm("audit")
    assert "[+] No drift detected" in audit.stdout + audit.stderr
    apm("audit", "--ci")

    # I2: a converged install repeats as a byte no-op.
    converged = onboarding.state()
    apm("install", "--target", "claude")
    assert onboarding.state() == converged


def test_native_only_context_stays_in_place_through_init_discover_and_compile(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Native context is listed, never adopted, copied or disclosed, and compile stays exit 1."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env=dict(os.environ))
    root = isolated.work_root / "native-only"
    (root / "demo-repo").mkdir(parents=True)
    native = {
        "CLAUDE.md": b"# Root memory\r\nPRIVATE-ROOT-CONTEXT\r\n",
        "CLAUDE.local.md": b"PRIVATE-LOCAL-CONTEXT\n",
        "demo-repo/CLAUDE.md": b"PRIVATE-NESTED-CONTEXT\n",
    }
    for relative, payload in native.items():
        (root / relative).write_bytes(payload)
    onboarding = _Onboarding(isolated, root, root, ApmLifecycleRunner((str(apm_binary_path),)))
    onboarding.run(("init", "--yes"), "native-init")
    assert (root / "apm.yml").is_file()
    initialized = onboarding.artifacts()

    reports = {
        fmt: onboarding.run(("init", "--discover", "--format", fmt), f"native-discover-{fmt}")
        for fmt in ("text", "json", "yaml")
    }
    for result in reports.values():
        assert "PRIVATE-" not in result.stdout + result.stderr
    findings = json.loads(reports["json"].stdout)["findings"]
    assert [(item["path"], item["status"]) for item in findings] == [("CLAUDE.md", "unsupported")]
    assert yaml.safe_load(reports["yaml"].stdout)["findings"] == findings
    reason = findings[0]["reason"]
    assert "Copies outside known target directories such as .claude/ are not inventoried" in reason
    assert f"unsupported: CLAUDE.md -- {reason}" in " ".join(reports["text"].stdout.split())
    assert_snapshot_set_unchanged(initialized, onboarding.artifacts())

    onboarding.run(_APPLY, "native-apply")
    applied = onboarding.artifacts()
    assert_only_snapshot_paths_changed(
        initialized,
        applied,
        {"home": {".apm/.apm-lifecycle.lock", *_DEPLOYMENT_ROOT_LOCK_PATHS}},
    )
    onboarding.run(_APPLY, "native-repeat-apply")
    assert_snapshot_set_unchanged(applied, onboarding.artifacts())

    compiled = onboarding.runner.run(
        ("compile", "--validate"),
        scenario_id="onboarding-native-compile",
        cwd=root,
        env=isolated.subprocess_env(),
    )
    output = " ".join((compiled.stdout + compiled.stderr).split())
    assert compiled.returncode == 1, output
    assert "No APM content found to compile" in output
    assert "root context files (" in output
    assert "CLAUDE.md" in output
    assert (
        "Hand-authored root context files (AGENTS.md, CLAUDE.md, GEMINI.md) are never overwritten."
        in output
    )
    assert_snapshot_set_unchanged(applied, onboarding.artifacts())
    assert {relative: (root / relative).read_bytes() for relative in native} == native


# -- #5755 slice 1: apply records AND pins the skills `apm list` shows as untracked --

_TRIAGE = b"---\nname: triage\ndescription: Triage issues\n---\n# Triage\n"


def _two_harness_skills(onboarding: _Onboarding) -> dict[str, Path]:
    """One skill per harness folder, with both harnesses detected (#5755)."""
    triage = onboarding.root / ".agents" / "skills" / "triage"
    triage.mkdir(parents=True)
    (triage / "SKILL.md").write_bytes(_TRIAGE)
    # An existing Copilot instructions folder makes Copilot a detected harness.
    instructions = onboarding.root / ".github" / "instructions"
    instructions.mkdir(parents=True, exist_ok=True)
    (instructions / "python.instructions.md").write_bytes(
        b"---\napplyTo: '**/*.py'\n---\nUse ruff.\n"
    )
    return {"review": onboarding.source, "triage": triage}


def _skill_rows(onboarding: _Onboarding) -> dict[str, list[str]]:
    """``apm list -f json`` location statuses per project-scope skill name."""
    listed = json.loads(onboarding.run(("list", "-f", "json"), "list").stdout)
    return {
        item["name"]: [location["status"] for location in item["locations"]]
        for item in listed["items"]
        if item["kind"] == "skill" and item["scope"] == "project"
    }


def _skill_copies(root: Path) -> set[str]:
    return {
        path.relative_to(root).as_posix()
        for path in root.rglob("SKILL.md")
        if "apm_modules" not in path.relative_to(root).parts
    }


def test_apply_records_and_pins_untracked_list_skills_in_one_step(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5755 slice 1: after consent, apply pins what it records; no source byte or copy changes.

    Promises 2, 3 and 5 of #5755 for skills: every recorded item appears in
    apm.yml and apm.lock.yaml, a rerun changes nothing, and `apm list` shows
    the items as managed instead of untracked.
    """
    onboarding = _onboarding(tmp_path, apm_binary_path)
    skills = _two_harness_skills(onboarding)
    sources = {name: ArtifactSnapshot.capture(path) for name, path in skills.items()}
    copies = _skill_copies(onboarding.root)
    assert set(_skill_rows(onboarding)) >= {"review", "triage"}
    assert all(statuses == ["untracked"] for statuses in _skill_rows(onboarding).values()), (
        _skill_rows(onboarding)
    )

    onboarding.run(_APPLY, "apply-and-pin")

    assert sorted(_declared_local_paths(onboarding.root)) == [
        "./.agents/skills/triage",
        "./.claude/skills/review",
    ]
    lock_path = onboarding.root / "apm.lock.yaml"
    assert lock_path.is_file(), "apply must pin what it records in the same step"
    lock = LockFile.read(lock_path)
    assert lock is not None
    assert {dependency.local_path for dependency in lock.dependencies.values()} >= {
        "./.agents/skills/triage",
        "./.claude/skills/review",
    }
    rows = _skill_rows(onboarding)
    assert rows["review"] and all(status != "untracked" for status in rows["review"]), rows
    assert rows["triage"] and all(status != "untracked" for status in rows["triage"]), rows
    for name, snapshot in sources.items():
        assert_unchanged(snapshot, ArtifactSnapshot.capture(skills[name]))
    assert _skill_copies(onboarding.root) == copies, "no skill is copied into another harness"

    settled = onboarding.artifacts()
    onboarding.run(_APPLY, "apply-rerun")
    assert_snapshot_set_unchanged(settled, onboarding.artifacts())


def test_declined_apply_writes_nothing(tmp_path: Path, apm_binary_path: Path) -> None:
    """#5755 slice 1 condition 2: apply without consent leaves every byte, lock included."""
    onboarding = _onboarding(tmp_path, apm_binary_path)
    _two_harness_skills(onboarding)
    before = onboarding.artifacts()

    result = onboarding.runner.run(
        ("init", "--discover", "--apply"),
        scenario_id="onboarding-declined",
        cwd=onboarding.root,
        env=onboarding.isolated.subprocess_env(),
    )

    assert result.returncode != 0, result.stdout + result.stderr
    assert "requires consent" in result.stdout + result.stderr, result.stdout + result.stderr
    assert not (onboarding.root / "apm.yml").exists()
    assert not (onboarding.root / "apm.lock.yaml").exists()
    assert_snapshot_set_unchanged(before, onboarding.artifacts())


def test_colliding_skills_are_refused_and_nothing_is_pinned(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5755 slice 1 condition 3: two same-name skills are refused; no manifest or lock."""
    onboarding = _onboarding(tmp_path, apm_binary_path)
    twin = onboarding.root / ".agents" / "skills" / "review"
    twin.mkdir(parents=True)
    (twin / "SKILL.md").write_bytes(_SKILL)
    before = onboarding.artifacts()

    report = json.loads(onboarding.run(_DISCOVER, "collision-discover").stdout)
    statuses = {item["path"]: item["status"] for item in report["findings"]}
    assert statuses.get(".claude/skills/review") == "unsafe", statuses
    assert statuses.get(".agents/skills/review") == "unsafe", statuses
    refused = onboarding.runner.run(
        _APPLY,
        scenario_id="onboarding-collision-apply",
        cwd=onboarding.root,
        env=onboarding.isolated.subprocess_env(),
    )

    assert refused.returncode != 0, refused.stdout + refused.stderr
    assert "collision" in (refused.stdout + refused.stderr).lower(), refused.stderr
    assert not (onboarding.root / "apm.lock.yaml").exists()
    assert_snapshot_set_unchanged(before, onboarding.artifacts())


@pytest.mark.skipif(openssl_executable() is None, reason="openssl CLI not available")
def test_apply_pins_only_recorded_skills_and_never_fetches_pending_dependencies(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5755 slice 1 condition 4: an unrelated declared dependency is not fetched or deployed."""
    onboarding = _onboarding(tmp_path, apm_binary_path)
    pending_source = onboarding.isolated.package_root / "pending"
    pending_source.mkdir(parents=True)
    (pending_source / "apm.yml").write_text("name: pending\nversion: 1.0.0\n", encoding="ascii")
    repositories = LocalGitRepositoryFactory(
        onboarding.isolated.repository_root, env=onboarding.isolated.subprocess_env()
    )
    pending = repositories.create("pending", source_tree=pending_source)
    repositories.commit(pending, message="pending")
    (onboarding.root / "apm.yml").write_text(
        "name: consumer\nversion: 1.0.0\ntargets: [claude]\n"
        "dependencies:\n  apm:\n    - contoso/pending\n",
        encoding="ascii",
    )

    with local_github_https_fixture(tmp_path / "certs", {"contoso/pending": pending}) as fx:
        result = onboarding.runner.run(
            _APPLY,
            scenario_id="onboarding-pending-apply",
            cwd=onboarding.root,
            env=fx.child_environment(onboarding.isolated.subprocess_env()),
        )
        requests = [seen for seen in fx.observations if "/contoso/" in seen.path]

    assert result.returncode == 0, result.stdout + result.stderr
    assert requests == [], requests
    lock_path = onboarding.root / "apm.lock.yaml"
    assert lock_path.is_file(), "apply must pin the recorded skill"
    lock = LockFile.read(lock_path)
    assert lock is not None
    locked = {
        dependency.local_path or dependency.repo_url for dependency in lock.dependencies.values()
    }
    assert locked == {_REFERENCE}, locked
    assert set(lock.dependencies[_REFERENCE].deployed_files) == _REVIEW_IN_PLACE
    assert not (onboarding.root / "apm_modules" / "contoso").exists()
    assert "contoso/pending" in (onboarding.root / "apm.yml").read_text(encoding="ascii")


def test_init_pin_agrees_with_install_and_audit(tmp_path: Path, apm_binary_path: Path) -> None:
    """#6550 I2: after init pins in place, audit --ci passes and install rewrites no lock byte."""
    onboarding = _onboarding(tmp_path, apm_binary_path)
    (onboarding.root / "AGENTS.md").unlink()  # one harness owns the skill folder
    source = ArtifactSnapshot.capture(onboarding.source)

    onboarding.run(_APPLY, "pin")
    pinned = (onboarding.root / "apm.lock.yaml").read_bytes()
    lock = LockFile.read(onboarding.root / "apm.lock.yaml")
    assert set(lock.dependencies[_REFERENCE].deployed_files) == _REVIEW_IN_PLACE

    onboarding.run(("audit", "--ci", "--no-policy"), "pin-audit-ci")
    onboarding.run(("install", "--no-policy"), "pin-install")

    assert (onboarding.root / "apm.lock.yaml").read_bytes() == pinned
    assert_unchanged(source, ArtifactSnapshot.capture(onboarding.source))
