"""Real CLI onboarding transitions preserve author-owned content and install state."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml

from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.install.manifest_reconcile import declared_target_names
from apm_cli.models.dependency import DependencyReference
from apm_cli.utils.yaml_io import dump_yaml_roundtrip, load_yaml, load_yaml_roundtrip
from tests.lifecycle.crash.seam import KILLED
from tests.utils.apm_launcher import apm_command, preloaded_env
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.artifact_snapshot import (
    ArtifactSnapshot,
    ArtifactSnapshotSet,
    assert_only_snapshot_paths_changed,
    assert_snapshot_set_unchanged,
    assert_unchanged,
)
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.lifecycle_evidence import expect_output_violation
from tests.utils.lifecycle_state import LifecycleStateSnapshot
from tests.utils.local_git_repository import LocalGitRepositoryFactory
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


@pytest.mark.promise(
    "P-LAW-ownership.consented_apply_records_offered_in_place", "P-OWN-onboarding-metadata-only"
)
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
            "project": {"apm.yml", "apm.lock.yaml"},
            "home": {".apm/.apm-lifecycle.lock", *_DEPLOYMENT_ROOT_LOCK_PATHS},
        },
    )
    assert _declared_local_paths(onboarding.root) == [_REFERENCE]
    # Pinned in place through local_path, deploying nothing (#6550).
    pinned = LockFile.read(onboarding.root / "apm.lock.yaml")
    assert [(row.local_path, row.deployed_files) for row in pinned.dependencies.values()] == [
        (_REFERENCE, [])
    ]
    assert declared.deployment_records == ()
    assert not (onboarding.root / "apm_modules").exists()
    if existing_manifest:
        assert declared.manifest_bytes.startswith(b"# Preserve this author's metadata\n")
        assert b"scripts:\n  review: echo unchanged\n" in declared.manifest_bytes
        assert load_yaml(onboarding.root / "apm.yml")["scripts"] == {"review": "echo unchanged"}

    after_declaration = onboarding.artifacts()
    onboarding.run(_APPLY, "repeat-declare")
    assert_snapshot_set_unchanged(after_declaration, onboarding.artifacts())
    assert onboarding.state().manifest_bytes == declared.manifest_bytes

    # The pin is not a deployment: the next install still deploys every copy, and
    # neither the no-op replay nor the verified-state record may skip it.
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


@pytest.mark.promise(
    "P-LAW-ownership.consented_apply_records_offered_in_place", "P-OWN-onboarding-metadata-only"
)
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
    assert set(local.deployed_files) == {
        ".claude/skills/review",
        ".claude/skills/review/SKILL.md",
        ".claude/skills/review/resources/sample.bin",
    }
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


def test_a_local_that_deploys_nothing_stays_a_no_op_through_partial_and_full_installs(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control for #6550: a partial install re-integrates every local row that claims no
    file, and a local package with nothing to deploy for the target yields zero files, so
    the run writes nothing and the converged install keeps its one-liner."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env=dict(os.environ))
    root = isolated.work_root / "project"
    (root / "pkgs" / "empty").mkdir(parents=True)
    (root / "pkgs" / "empty" / "apm.yml").write_text(
        "name: empty\nversion: 1.0.0\n", encoding="ascii"
    )
    skill = root / "pkgs" / "b" / ".apm" / "skills" / "b"
    skill.mkdir(parents=True)
    (root / "pkgs" / "b" / "apm.yml").write_text("name: b\nversion: 1.0.0\n", encoding="ascii")
    (skill / "SKILL.md").write_bytes(b"---\nname: b\ndescription: b\n---\nB\n")
    (root / "apm.yml").write_text(
        "name: consumer\nversion: 1.0.0\ntargets: [claude]\n"
        "dependencies:\n  apm:\n    - path: ./pkgs/empty\n    - path: ./pkgs/b\n",
        encoding="ascii",
    )
    runner = ApmLifecycleRunner((str(apm_binary_path),))

    def apm(*args: str) -> CommandResult:
        result = runner.run(args, cwd=root, env=isolated.subprocess_env())
        assert result.returncode == 0, f"{result.command}\n{result.stdout}\n{result.stderr}"
        return result

    apm("install", "--no-policy")
    empty = LockFile.read(root / "apm.lock.yaml").dependencies["./pkgs/empty"]
    assert empty.deployed_files == []
    converged = ArtifactSnapshot.capture(root)

    apm("install", "./pkgs/b", "--no-policy")
    assert_unchanged(converged, ArtifactSnapshot.capture(root))
    full = apm("install", "--no-policy")
    assert_unchanged(converged, ArtifactSnapshot.capture(root))
    assert "[i] No changes -- install state already up to date" in full.stdout, full.stdout


def test_a_partial_force_install_keeps_a_skill_its_collision_blocked(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6550 thread: an installed skill folder can hold a row that claims no file, as an
    earlier release wrote one when a collision skipped the skill. That install still
    recorded its package type and hash, so it is no init pin: an unrelated partial
    --force install leaves the user's skill alone."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env=dict(os.environ))
    root = isolated.work_root / "project"
    (root / "skills" / "a").mkdir(parents=True)
    (root / "skills" / "a" / "SKILL.md").write_bytes(b"---\nname: a\ndescription: a\n---\nA\n")
    skill = root / "pkgs" / "b" / ".apm" / "skills" / "b"
    skill.mkdir(parents=True)
    (root / "pkgs" / "b" / "apm.yml").write_text("name: b\nversion: 1.0.0\n", encoding="ascii")
    (skill / "SKILL.md").write_bytes(b"---\nname: b\ndescription: b\n---\nB\n")
    user_skill = root / ".claude" / "skills" / "a" / "SKILL.md"
    user_skill.parent.mkdir(parents=True)
    mine = b"---\nname: a\ndescription: mine\n---\nThe user's own skill.\n"
    user_skill.write_bytes(mine)
    manifest = "name: consumer\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n"
    (root / "apm.yml").write_text(manifest + "    - path: ./pkgs/b\n", encoding="ascii")
    runner = ApmLifecycleRunner((str(apm_binary_path),))
    env = isolated.subprocess_env()
    first = runner.run(("install", "--no-policy"), cwd=root, env=env)
    assert first.returncode == 0, first.stdout + first.stderr
    # The earlier release's row for the skipped skill: install evidence, no claim.
    (root / "apm.yml").write_text(
        manifest + "    - path: ./pkgs/b\n    - path: ./skills/a\n", encoding="ascii"
    )
    lock_path = root / "apm.lock.yaml"
    lock = load_yaml_roundtrip(lock_path)
    lock["dependencies"].append(
        {
            "repo_url": "_local/a",
            "source": "local",
            "local_path": "./skills/a",
            "package_type": "claude_skill",
            "content_hash": "sha256:" + "0" * 64,
        }
    )
    dump_yaml_roundtrip(lock, lock_path)
    assert LockFile.read(lock_path).dependencies["./skills/a"].deployed_files == []

    forced = runner.run(("install", "./pkgs/b", "--force", "--no-policy"), cwd=root, env=env)

    assert forced.returncode == 0, forced.stdout + forced.stderr
    assert user_skill.read_bytes() == mine, forced.stdout
    assert LockFile.read(lock_path).dependencies["./skills/a"].deployed_files == []


def test_apply_keeps_every_row_of_a_legacy_apm_lock(tmp_path: Path, apm_binary_path: Path) -> None:
    """#6550 thread: a project still on the supported legacy apm.lock keeps every row
    it recorded. The pin reads that lock and writes apm.lock.yaml with its rows plus
    the pin, so no later command loses a revision or a deployment claim."""
    onboarding = _onboarding(tmp_path, apm_binary_path)
    kept = LockedDependency(
        repo_url="owner/kept",
        resolved_commit="a" * 40,
        deployed_files=[".github/skills/kept/SKILL.md"],
    )
    legacy = LockFile()
    legacy.add_dependency(kept)
    legacy_text = legacy.to_yaml()
    (onboarding.root / "apm.lock").write_text(legacy_text, encoding="utf-8")

    onboarding.run(_APPLY, "apply-over-legacy-lock")

    # The legacy lock is read, not rewritten; the canonical lock carries its rows.
    assert (onboarding.root / "apm.lock").read_text(encoding="utf-8") == legacy_text
    assert "owner/kept" in (onboarding.root / "apm.lock.yaml").read_text(encoding="utf-8")
    rows = LockFile.read(onboarding.root / "apm.lock.yaml").dependencies
    assert sorted(rows) == sorted(["owner/kept", _REFERENCE]), sorted(rows)
    assert rows["owner/kept"].resolved_commit == "a" * 40
    assert rows["owner/kept"].deployed_files == [".github/skills/kept/SKILL.md"]
    assert rows[_REFERENCE].deployed_files == []


def test_apply_over_a_legacy_apm_lock_keeps_its_untranslated_mcp_stamp(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6550 thread: a pre-0.37 apm.lock whose ``copilot`` claims still mean
    .github/mcp.json keeps its apm_version when the pin writes apm.lock.yaml, as a
    plain install's carry-forward does; a fresh stamp would read them as .mcp.json."""
    onboarding = _onboarding(tmp_path, apm_binary_path)
    legacy = LockFile()
    legacy.add_dependency(LockedDependency(repo_url="owner/kept", resolved_commit="a" * 40))
    legacy.set_content_hash_stream(framed=False)
    legacy.apm_version = "0.36.0"
    legacy.mcp_servers = ["legacy-srv"]
    legacy.mcp_target_servers = {"copilot": ["legacy-srv"]}
    (onboarding.root / "apm.lock").write_text(legacy.to_yaml(), encoding="utf-8")

    onboarding.run(_APPLY, "apply-over-pre-037-lock")

    lock_path = onboarding.root / "apm.lock.yaml"
    assert "legacy-srv" in lock_path.read_text(encoding="utf-8")
    pinned = LockFile.read(lock_path)
    assert pinned.apm_version == "0.36.0", lock_path.read_text(encoding="utf-8")
    assert pinned.mcp_target_servers == {"copilot": ["legacy-srv"]}
    assert _REFERENCE in pinned.dependencies


@pytest.mark.parametrize(
    ("name", "key"),
    [
        ("apm.lock", "apm_version"),
        ("apm.lock", "lockfile_version"),
        ("apm.lock.yaml", "apm_version"),
    ],
    ids=["legacy-apm-version", "legacy-lockfile-version", "canonical-apm-version"],
)
def test_apply_refuses_a_lock_that_declares_a_format_key_twice(
    tmp_path: Path, apm_binary_path: Path, name: str, key: str
) -> None:
    """#6550 thread: a lock declaring apm_version or lockfile_version twice has no
    verifiable format; a loader would silently keep one. Apply refuses it with one
    [x] naming the key, before it writes a lock or apm.yml."""
    onboarding = _onboarding(tmp_path, apm_binary_path)
    legacy = LockFile()
    legacy.add_dependency(LockedDependency(repo_url="owner/kept", resolved_commit="a" * 40))
    text = legacy.to_yaml()
    value = {"apm_version": "0.37.0", "lockfile_version": "'1'"}[key]
    lock_text = text + f"{key}: {value}\n" * (2 - text.count(f"\n{key}:"))
    (onboarding.root / name).write_text(lock_text, encoding="utf-8")
    before = onboarding.artifacts()

    refused = onboarding.runner.run(
        ("init", "--discover", "--apply", "--yes"),
        cwd=onboarding.root,
        env=onboarding.isolated.subprocess_env(),
    )

    said = refused.stdout + refused.stderr
    assert refused.returncode == 1, said
    assert [line for line in said.splitlines() if line.startswith("[x]")] == [
        line for line in said.splitlines() if key in line and line.startswith("[x]")
    ] and said.count("[x]") == 1, said
    assert (onboarding.root / name).read_text(encoding="utf-8") == lock_text
    assert not (onboarding.root / "apm.yml").exists(), said
    assert_snapshot_set_unchanged(before, onboarding.artifacts())


def test_a_pin_turned_into_a_package_is_still_completed_by_a_partial_install(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6550 thread: a pin whose skill becomes an APM package before its first install
    (SKILL.md moved under .apm/skills/, apm.yml added) is still a pin: an unrelated
    partial install completes it and deploys it, never reading it as installed."""
    onboarding = _onboarding(tmp_path, apm_binary_path)
    onboarding.run(_APPLY, "pin")
    moved = onboarding.source / ".apm" / "skills" / "review"
    moved.mkdir(parents=True)
    (onboarding.source / "SKILL.md").rename(moved / "SKILL.md")
    (onboarding.source / "apm.yml").write_text("name: review\nversion: 1.0.0\n", "ascii")
    other = onboarding.root / "pkgs" / "other"
    (other / ".apm" / "skills" / "other").mkdir(parents=True)
    (other / "apm.yml").write_text("name: other\nversion: 1.0.0\n", "ascii")
    (other / ".apm" / "skills" / "other" / "SKILL.md").write_bytes(
        b"---\nname: other\ndescription: o\n---\nO\n"
    )

    # Copilot deploys skills outside the pinned source folder (.agents/skills/).
    onboarding.run(
        ("install", "./pkgs/other", "--target", "copilot", "--no-policy"), "partial-install"
    )

    lock_path = onboarding.root / "apm.lock.yaml"
    row = LockFile.read(lock_path).dependencies[_REFERENCE]
    assert row.deployed_files, lock_path.read_text("utf-8")
    assert all((onboarding.root / path).exists() for path in row.deployed_files), row


def _legacy_row(root: Path, local_path: str, **fields: str) -> str:
    """A lockfile_version '1' row with the legacy-stream hash v0.8.6-v0.31 recorded."""
    from apm_cli.utils.content_hash import compute_package_digests

    digest = compute_package_digests(root / local_path, legacy=True).select(framed=False)
    extra = "".join(f"  {key}: {value}\n" for key, value in fields.items())
    name = local_path.rsplit("/", 1)[-1]
    return (
        f"- repo_url: _local/{name}\n  source: local\n  local_path: {local_path}\n"
        f"{extra}  content_hash: {digest}\n"
    )


def test_an_old_format_lock_with_a_hash_only_local_row_replays_as_before(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6550, QL (1'): v0.8.6-v0.8.11 wrote lockfile_version '1' with a local row that
    carries content_hash but no package_type or deployed files. Init's pin rule reads
    only a format-4 lock, so that row replays under --frozen and audit --ci as on main."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env=dict(os.environ))
    root = isolated.work_root / "project"
    (root / "pkgs" / "empty").mkdir(parents=True)
    (root / "pkgs" / "empty" / "apm.yml").write_text("name: empty\nversion: 1.0.0\n", "ascii")
    (root / "apm.yml").write_text(
        "name: consumer\nversion: 1.0.0\ntargets: [claude]\n"
        "dependencies:\n  apm:\n    - path: ./pkgs/empty\n",
        encoding="ascii",
    )
    lock = "lockfile_version: '1'\napm_version: 0.8.11\ndependencies:\n"
    (root / "apm.lock.yaml").write_text(lock + _legacy_row(root, "./pkgs/empty"), "ascii")
    before = (root / "apm.lock.yaml").read_bytes()
    runner = ApmLifecycleRunner((str(apm_binary_path),))

    for args in (("install", "--frozen", "--no-policy"), ("audit", "--ci")):
        replayed = runner.run(args, cwd=root, env=isolated.subprocess_env())
        output = replayed.stdout + replayed.stderr
        assert "pinned by apm init" not in output, output
        assert replayed.returncode == 0, output
    assert (root / "apm.lock.yaml").read_bytes() == before


_LEGACY_REMEDY = (
    "[x] apm.lock.yaml predates the format a pin needs. Run 'apm install' to upgrade "
    "it to content-hash format 4, then apply discovery again."
)


def _legacy_hashed_onboarding(tmp_path: Path, apm_binary_path: Path) -> _Onboarding:
    """A project with one local package and a legacy-stream lock that hashes it."""
    onboarding = _onboarding(tmp_path, apm_binary_path)
    lib = onboarding.root / "pkgs" / "lib"
    (lib / ".apm" / "skills" / "lib").mkdir(parents=True)
    (lib / "apm.yml").write_text("name: lib\nversion: 1.0.0\n", "ascii")
    (lib / ".apm" / "skills" / "lib" / "SKILL.md").write_bytes(
        b"---\nname: lib\ndescription: l\n---\nL\n"
    )
    (onboarding.root / "apm.yml").write_text(
        "name: consumer\nversion: 1.0.0\ntargets: [copilot]\n"
        "dependencies:\n  apm:\n    - path: ./pkgs/lib\n",
        encoding="ascii",
    )
    lock = "lockfile_version: '1'\napm_version: 0.31.0\ndependencies:\n"
    (onboarding.root / "apm.lock.yaml").write_text(
        lock + _legacy_row(onboarding.root, "./pkgs/lib"), "ascii"
    )
    return onboarding


def test_apply_over_a_legacy_hashed_lock_names_a_remedy_that_converges(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6550, QL (1'): a pin is written only into a format-4 lock, so apply over a
    legacy-stream lock refuses before any write and names the command that upgrades it;
    running exactly that, then apply again, writes the pin."""
    onboarding = _legacy_hashed_onboarding(tmp_path, apm_binary_path)
    lock_path = onboarding.root / "apm.lock.yaml"
    before = onboarding.artifacts()
    apply = ("init", "--discover", "--apply", "--yes")
    env = onboarding.isolated.subprocess_env()

    refused = onboarding.runner.run(apply, cwd=onboarding.root, env=env)

    said = " ".join((refused.stdout + refused.stderr).split())
    assert refused.returncode == 1, said
    assert _LEGACY_REMEDY in said and said.count("[x]") == 1, said
    # Project state is untouched; HOME gains only the lifecycle locks every apply takes
    # before it reads the lock (install/locking.py acquire_lifecycle_lock), as at :151.
    assert_only_snapshot_paths_changed(
        before,
        onboarding.artifacts(),
        {"home": {".apm/.apm-lifecycle.lock", *_DEPLOYMENT_ROOT_LOCK_PATHS}},
    )
    # The remedy, exactly as printed, then apply again: the pin is written.
    onboarding.run(("install", "--no-policy"), "remedy")
    assert load_yaml(lock_path)["lockfile_version"] == "4", lock_path.read_text("utf-8")
    onboarding.run(apply, "apply-again")
    row = LockFile.read(lock_path).dependencies[_REFERENCE]
    assert row.content_hash and not row.package_type and not row.deployed_files, row


def test_apply_under_ci_over_a_legacy_hashed_lock_names_a_remedy_that_converges(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6917 review (remediation.py:928), QL: under CI a plain `apm install` is frozen
    and keeps a legacy stream, so the format remedy could never converge there. CI's
    freeze is named first; following it (apply outside CI, then that run's remedy)
    writes the pin."""
    onboarding = _legacy_hashed_onboarding(tmp_path, apm_binary_path)
    lock_path = onboarding.root / "apm.lock.yaml"
    before = lock_path.read_bytes()
    apply = ("init", "--discover", "--apply", "--yes")
    ci_env = {**onboarding.isolated.subprocess_env(), "CI": "true"}

    refused = onboarding.runner.run(apply, cwd=onboarding.root, env=ci_env)

    said = " ".join((refused.stdout + refused.stderr).split())
    assert refused.returncode == 1, said
    assert said.count("Apply discovery outside CI") == 1, said  # named once, as main renders it
    assert "predates the format a pin needs" not in said, said
    assert "apm install" not in said, said  # no command CI's freeze would refuse
    assert lock_path.read_bytes() == before, said
    # The remedy as printed: apply outside CI, then the remedy that run names.
    outside = onboarding.runner.run(
        apply, cwd=onboarding.root, env=onboarding.isolated.subprocess_env()
    )
    assert _LEGACY_REMEDY in " ".join((outside.stdout + outside.stderr).split()), outside
    onboarding.run(("install",), "remedy")  # exactly the printed 'apm install'
    onboarding.run(apply, "apply-again")
    row = LockFile.read(lock_path).dependencies[_REFERENCE]
    assert row.content_hash and not row.package_type and not row.deployed_files, row


def test_apply_moves_a_legacy_lock_without_hashes_to_format_4_itself(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6550, QL: a legacy lock that records no content hash has no stream to mix, and
    apm install would not promote it, so apply writes the pin and the lock reads '4';
    the other row keeps every field and nothing is refused."""
    onboarding = _onboarding(tmp_path, apm_binary_path)
    kept = "- repo_url: owner/kept\n  resolved_commit: " + "a" * 40 + "\n"
    lock_path = onboarding.root / "apm.lock.yaml"
    lock_path.write_text("lockfile_version: '1'\napm_version: 0.31.0\ndependencies:\n" + kept)
    (kept_row,) = load_yaml(lock_path)["dependencies"]

    applied = onboarding.runner.run(
        ("init", "--discover", "--apply", "--yes"),
        cwd=onboarding.root,
        env=onboarding.isolated.subprocess_env(),
    )

    assert applied.returncode == 0, applied.stdout + applied.stderr
    assert "[x]" not in applied.stdout + applied.stderr
    data = load_yaml(lock_path)
    assert data["lockfile_version"] == "4", lock_path.read_text("utf-8")
    rows = {row["repo_url"]: row for row in data["dependencies"]}
    assert rows["owner/kept"] == kept_row
    pin = LockFile.read(lock_path).dependencies[_REFERENCE]
    assert pin.content_hash and not pin.package_type and not pin.deployed_files, pin


def test_a_pin_edited_before_install_is_never_trusted_by_its_stale_hash(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6550, req-lk-016 (a consumer verifies every content_hash): the user edits the
    pinned skill before the first install. --frozen refuses the pin with the pin reason;
    a plain install deploys the edited bytes and records their hash, not the pin's."""
    onboarding = _onboarding(tmp_path, apm_binary_path)
    onboarding.run(_APPLY, "pin")
    lock_path = onboarding.root / "apm.lock.yaml"
    pinned = LockFile.read(lock_path).dependencies[_REFERENCE].content_hash
    edited = _SKILL.replace(b"Review", b"Reviewed", 1)
    assert edited != _SKILL
    (onboarding.source / "SKILL.md").write_bytes(edited)
    env = onboarding.isolated.subprocess_env()

    frozen = onboarding.runner.run(
        ("install", "--frozen", "--no-policy"), cwd=onboarding.root, env=env
    )

    output = " ".join((frozen.stdout + frozen.stderr).split())
    assert frozen.returncode != 0, output
    assert "is a pin init --discover --apply wrote, not installed" in output, output
    onboarding.run(("install", "--no-policy"), "install-edited")
    row = LockFile.read(lock_path).dependencies[_REFERENCE]
    assert row.content_hash and row.content_hash != pinned, (pinned, row.content_hash)
    deployed = [onboarding.root / path for path in row.deployed_files if path.endswith("SKILL.md")]
    assert deployed and all(path.read_bytes() == edited for path in deployed), row


# SIGKILL right after the pin commits and before apm.yml is written (#6550, QL (A)).
_KILL_AFTER_PIN = """
import os
import signal

import apm_cli.adopt.lock_pin as _pin

_pin_original = _pin.pin_in_place


# Windows has no SIGKILL: os.kill there is TerminateProcess, exiting with this code.
_KILL = getattr(signal, "SIGKILL", 128 + 9)


def _pin_then_die(*args, **kwargs):
    result = _pin_original(*args, **kwargs)
    os.kill(os.getpid(), _KILL)
    return result


_pin.pin_in_place = _pin_then_die
"""


@pytest.mark.parametrize("next_command", ["apply", "install", "audit"])
def test_an_apply_killed_between_the_pin_and_apm_yml_converges(
    tmp_path: Path, apm_binary_path: Path, next_command: str
) -> None:
    """The pin commits first: a kill before apm.yml leaves an orphan pin. A rerun of
    apply converges to declared plus pinned; a plain install drops the orphan and
    deletes nothing; audit reports the window plainly."""
    onboarding = _onboarding(tmp_path, apm_binary_path)
    manifest = b"name: consumer\nversion: 1.0.0\ntargets: [copilot]\n"
    (onboarding.root / "apm.yml").write_bytes(manifest)
    env = preloaded_env(
        onboarding.isolated.subprocess_env(), _KILL_AFTER_PIN, tmp_path / "kill-hook"
    )
    killer = ApmLifecycleRunner(apm_command(instrumented=True))
    with expect_output_violation("I8", reason="the test SIGKILLs apply after the pin"):
        killed = killer.run(_APPLY, cwd=onboarding.root, env=env, scenario_id="onboarding-kill")
    assert killed.returncode in KILLED, killed.stdout + killed.stderr
    assert (onboarding.root / "apm.yml").read_bytes() == manifest
    orphan = LockFile.read(onboarding.root / "apm.lock.yaml")
    assert [(row.local_path, row.deployed_files) for row in orphan.dependencies.values()] == [
        (_REFERENCE, [])
    ]
    source = ArtifactSnapshot.capture(onboarding.source)
    window = onboarding.artifacts()
    lock_bytes = (onboarding.root / "apm.lock.yaml").read_bytes()

    if next_command == "apply":
        onboarding.run(_APPLY, "rerun-after-kill")
        assert _declared_local_paths(onboarding.root) == [_REFERENCE]
        assert (onboarding.root / "apm.lock.yaml").read_bytes() == lock_bytes
    elif next_command == "install":
        onboarding.run(("install", "--no-policy"), "install-after-kill")
        assert LockFile.read(onboarding.root / "apm.lock.yaml").dependencies == {}
        for layout in (".github", "apm_modules"):
            assert not [p for p in (onboarding.root / layout).rglob("*") if p.is_file()]
        # The orphan claimed nothing, so dropping it deletes nothing on disk.
        assert_only_snapshot_paths_changed(
            window,
            onboarding.artifacts(),
            {
                # Created, never deleted: install's own empty layout directories.
                "project": {"apm.lock.yaml", ".gitignore", ".github", "apm_modules"},
                "home": {".apm/.apm-lifecycle.lock", *_DEPLOYMENT_ROOT_LOCK_PATHS},
                # The install's empty git cache layout, not project or user state.
                "cache": {"git", "git/checkouts_v1", "git/db_v1"},
            },
        )
    else:
        audit = onboarding.run(("audit",), "audit-after-kill")
        assert "Traceback" not in audit.stdout + audit.stderr, audit.stderr
        assert_snapshot_set_unchanged(window, onboarding.artifacts())
    assert_unchanged(source, ArtifactSnapshot.capture(onboarding.source))


def test_a_pin_is_declared_not_installed_until_a_plain_install(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """QL ruling (b) on #6550. The pin and the apm.yml written after it agree on the
    declared targets. A pin is not an install: --frozen and audit --ci refuse it plainly,
    naming apm install. After one plain install both pass and the lock stays still."""
    onboarding = _onboarding(tmp_path, apm_binary_path)
    # Outside CI (a runner sets CI): the plain install is the remedy that works there.
    env = {k: v for k, v in onboarding.isolated.subprocess_env().items() if k != "CI"}
    onboarding.run(_APPLY, "pin")
    lock_path = onboarding.root / "apm.lock.yaml"
    assert LockFile.read(lock_path).manifest_targets == declared_target_names(onboarding.root)

    for args in (("audit", "--ci"), ("install", "--frozen", "--no-policy")):
        refused = onboarding.runner.run(args, cwd=onboarding.root, env=env)
        output = refused.stdout + refused.stderr
        assert refused.returncode != 0, output
        assert "apm install" in output and "Traceback" not in output, output
        if args[0] == "audit":  # J15 step 18 is the CI side (--no-frozen)
            sentence = "Run 'apm install' to install the dependencies apm.yml declares."
            assert sentence in " ".join(output.split()), output
        # The pin's fingerprint is never read as an install or integrity verdict (#6550).
        assert "is a pin init --discover --apply wrote, not installed" in " ".join(
            output.split()
        ), output
        assert "no locked content hash" not in output and "mismatch" not in output, output

    onboarding.run(("install", "--no-policy"), "first-install")
    installed = lock_path.read_bytes()
    # The install records the row as its own: type, files and its hash together.
    row = LockFile.read(lock_path).dependencies[_REFERENCE]
    assert row.package_type and row.deployed_files and row.content_hash, row
    assert all((onboarding.root / path).exists() for path in row.deployed_files), row
    onboarding.run(("audit", "--ci"), "audit-after-install")
    onboarding.run(("install", "--frozen", "--no-policy"), "frozen-after-install")
    onboarding.run(("install", "--no-policy"), "converged-install")
    assert lock_path.read_bytes() == installed
