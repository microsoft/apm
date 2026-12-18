"""Real CLI transitions from installed through failed deletion to recovered removal."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.utils.apm_launcher import apm_command, preloaded_env
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.artifact_snapshot import ArtifactSnapshot, assert_unchanged
from tests.utils.empty_lock import is_empty_lock_text
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.lifecycle_state import LifecycleStateRoot, LifecycleStateSnapshot
from tests.utils.local_git_repository import LocalGitRepositoryFactory
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.windows_compat,
]

# Inject only the OS deletion failure, not command logic or persisted state.
_DELETION_FAULT = """
import errno
import os
import shutil
from pathlib import Path

original_rmtree = shutil.rmtree
original_rename = Path.rename
def remove(path, *args, **kwargs):
    blocked = os.environ.get("APM_TEST_BLOCKED_PACKAGE")
    if blocked and Path(path).resolve() == Path(blocked).resolve():
        if os.environ.get("APM_TEST_PARTIAL_DELETE") == "1":
            (Path(path) / "disposable.txt").unlink(missing_ok=True)
        raise PermissionError(errno.EACCES, "injected package deletion failure", str(path))
    return original_rmtree(path, *args, **kwargs)
def rename(path, target):
    if (
        os.environ.get("APM_TEST_FAIL_REFRESH_RENAME") == "1"
        and path.name.startswith(".apm-uninstall-refresh-")
    ):
        raise PermissionError(errno.EACCES, "injected refresh activation failure", str(path))
    return original_rename(path, target)
shutil.rmtree = remove
Path.rename = rename

import apm_cli.utils.file_ops as file_ops
original_sleep = file_ops._retry_sleep
def noted_sleep(seconds):
    marker = os.environ.get("APM_TEST_RETRY_MARKER")
    if marker:
        Path(marker).write_text("retried", encoding="utf-8")
    original_sleep(seconds)
file_ops._retry_sleep = noted_sleep

if os.environ.get("APM_TEST_FAIL_LOCK_STAGE") == "1":
    # ENOSPC at the lockfile write itself, before anything is staged for the commit.
    import apm_cli.deps.lockfile as lockfile_module

    def failing_write(self, path, *args, **kwargs):
        raise OSError(errno.ENOSPC, "No space left on device", str(path))

    lockfile_module.LockFile.write = failing_write
"""


def _child_env(isolated: IsolatedApmEnvironment) -> dict[str, str]:
    """Apply only the deletion fault before the guarded engine starts."""
    return preloaded_env(isolated.subprocess_env(), _DELETION_FAULT, isolated.root / "fault")


def _skill_text(name: str, marker: str) -> str:
    """Return one valid skill fixture with distinctive content."""
    return f"---\nname: {name}\ndescription: Recovery fixture\n---\n# {marker}\n"


def _instruction_text(marker: str) -> str:
    """Return one valid instruction fixture with distinctive content."""
    return f"---\napplyTo: '**'\ndescription: Recovery fixture\n---\n# {marker}\n"


def _assert_same_lifecycle_state(
    before: LifecycleStateSnapshot,
    after: LifecycleStateSnapshot,
) -> None:
    """Assert exact persisted ownership and deployed bytes are unchanged."""
    assert after.manifest_bytes == before.manifest_bytes
    assert after.lockfile_bytes == before.lockfile_bytes
    assert after.deployment_records == before.deployment_records
    assert after.files == before.files


def _assert_no_local_refresh_artifacts(local_root: Path) -> None:
    """Assert shared-slot staging and backup directories were retired."""
    assert not list(local_root.glob(".apm-uninstall-refresh-*"))
    assert not list(local_root.glob(".*.apm-uninstall-backup"))


@pytest.mark.parametrize("partial_delete", [False, True], ids=["blocked", "partial"])
@pytest.mark.parametrize(
    ("package_count", "transitive", "cross_parent"),
    [(1, False, False), (2, False, False), (1, True, False), (2, True, False), (2, False, True)],
    ids=["direct-single", "direct-batch", "transitive-single", "transitive-batch", "cross-parent"],
)
def test_failed_package_deletion_retains_ownership_until_retry(
    tmp_path: Path, partial_delete: bool, package_count: int, transitive: bool, cross_parent: bool
) -> None:
    """Installed -> failed removal -> retry keeps recoverable ownership, not rollback."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env=os.environ)
    env = _child_env(isolated)
    factory = LocalPackageFactory(isolated.work_root)
    owner = "apm-fixture-org" if transitive else "_local"
    packages = [
        factory.create(
            f"package-{index}",
            dependencies=("apm-fixture-org/transitive",)
            if transitive and index == package_count - 1
            else (),
        )
        for index in range(package_count)
    ]
    owners = {
        package.name: f"apm-fixture-{index}" if cross_parent else owner
        for index, package in enumerate(packages)
    }
    consumer = factory.create(
        "consumer",
        targets=("copilot",),
        dependencies=tuple(f"{owners[package.name]}/{package.name}" for package in packages)
        if transitive or cross_parent
        else (),
    )
    if not transitive and not cross_parent:
        for package in packages:
            factory.add_relative_dependency(consumer, package)
    blocked_source = packages[-1]
    if transitive:
        blocked_source = factory.create("transitive")
        owners[blocked_source.name] = owner
    sources = [*packages, *([blocked_source] if transitive else [])]
    for package in sources:
        (package.root / "payload.txt").write_bytes(b"owned package payload\n")
        (package.root / "disposable.txt").write_bytes(b"may be partially deleted\n")
        factory.add_skill(
            package,
            package.name,
            f"---\nname: {package.name}\ndescription: Recovery fixture\n---\n# Recovery\n",
        )
    if transitive or cross_parent:
        repositories = LocalGitRepositoryFactory(isolated.repository_root, env=env)
        rewrites = []
        for package in sources:
            repository = repositories.create(package.name, source_tree=package.root)
            repositories.commit(repository, message=f"Seed {package.name}")
            rewrites.append(
                (repository, f"https://github.com/{owners[package.name]}/{package.name}")
            )
        env = repositories.url_rewrite_subprocess_env_many(rewrites)
    runner = ApmLifecycleRunner(apm_command(instrumented=True))
    installed = runner.run(
        ("install", "--no-policy", "--parallel-downloads", "0"),
        scenario_id="deletion-failure-install",
        cwd=consumer.root,
        env=env,
    )
    assert installed.returncode == 0, installed.stdout + installed.stderr
    before = LifecycleStateSnapshot.capture(consumer.root, targets=("copilot",))
    before_tree = ArtifactSnapshot.capture(consumer.root)
    assert before.lockfile_bytes is not None
    assert before.deployment_records
    materialized = [
        consumer.root / "apm_modules" / owners[package.name] / package.name for package in packages
    ]
    blocked = consumer.root / "apm_modules" / owners[blocked_source.name] / blocked_source.name
    assert (blocked / "payload.txt").read_bytes() == b"owned package payload\n"
    args = ("uninstall", *(f"{owners[package.name]}/{package.name}" for package in packages))
    failed = runner.run(
        args,
        scenario_id="deletion-failure-uninstall",
        cwd=consumer.root,
        env={
            **env,
            "APM_TEST_BLOCKED_PACKAGE": str(blocked),
            "APM_TEST_PARTIAL_DELETE": "1" if partial_delete else "0",
        },
    )
    output = failed.stdout + failed.stderr
    assert failed.returncode == 1, output
    assert "Uninstall complete" not in output
    assert "retry" in output
    after = LifecycleStateSnapshot.capture(consumer.root, targets=("copilot",))
    _assert_same_lifecycle_state(before, after)
    assert (blocked / "payload.txt").read_bytes() == b"owned package payload\n"
    assert (blocked / "disposable.txt").exists() is not partial_delete
    if package_count == 1 and not partial_delete and not transitive:
        assert_unchanged(before_tree, ArtifactSnapshot.capture(consumer.root))
    if package_count == 2:
        assert not materialized[0].exists()

    recovered = runner.run(args, scenario_id="deletion-failure-retry", cwd=consumer.root, env=env)
    assert recovered.returncode == 0, recovered.stdout + recovered.stderr
    assert "Uninstall complete" in recovered.stdout
    final = LifecycleStateSnapshot.capture(consumer.root, targets=("copilot",))
    assert not load_yaml(consumer.manifest_path)["dependencies"]["apm"]
    assert is_empty_lock_text(final.lockfile_bytes)
    assert final.deployment_records == ()
    assert all(not path.exists() for path in materialized)
    assert not blocked.exists()
    if cross_parent:
        assert all(not path.parent.exists() for path in materialized)


def test_global_failed_package_deletion_preserves_user_scope_until_retry(
    tmp_path: Path,
) -> None:
    """A global delete failure retains user ownership and names scoped recovery."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "global", base_env=os.environ)
    env = _child_env(isolated)
    factory = LocalPackageFactory(isolated.package_root)
    package = factory.create("global-package", targets=("copilot",))
    factory.add_skill(package, "global-skill", _skill_text("global-skill", "Global skill"))
    factory.add_instruction(package, "global", _instruction_text("Global instruction"))
    runner = ApmLifecycleRunner(apm_command(instrumented=True))
    install = runner.run(
        (
            "install",
            "--global",
            str(package.root),
            "--target",
            "copilot",
            "--no-policy",
            "--parallel-downloads",
            "0",
        ),
        scenario_id="global-deletion-failure-install",
        cwd=isolated.work_root,
        env=env,
    )
    assert install.returncode == 0, install.stdout + install.stderr
    materialized = isolated.config_root / "apm_modules" / "_local" / package.name
    external_roots = (
        LifecycleStateRoot(
            root_id="copilot-user",
            target="copilot",
            scope="user",
            path=isolated.home / ".copilot",
        ),
    )
    before = LifecycleStateSnapshot.capture(
        isolated.config_root,
        external_roots=external_roots,
    )
    materialized_before = ArtifactSnapshot.capture(materialized)
    project_before = ArtifactSnapshot.capture(isolated.work_root)
    args = ("uninstall", "--global", str(package.root))

    failed = runner.run(
        args,
        scenario_id="global-deletion-failure-uninstall",
        cwd=isolated.work_root,
        env={**env, "APM_TEST_BLOCKED_PACKAGE": str(materialized)},
    )
    output = failed.stdout + failed.stderr
    assert failed.returncode == 1, output
    assert "Uninstall complete" not in output
    assert "apm install --global" in " ".join(output.split())
    assert str(package.root) not in output
    after = LifecycleStateSnapshot.capture(
        isolated.config_root,
        external_roots=external_roots,
    )
    _assert_same_lifecycle_state(before, after)
    assert_unchanged(materialized_before, ArtifactSnapshot.capture(materialized))
    assert_unchanged(project_before, ArtifactSnapshot.capture(isolated.work_root))

    recovered = runner.run(
        args,
        scenario_id="global-deletion-failure-retry",
        cwd=isolated.work_root,
        env=env,
    )
    assert recovered.returncode == 0, recovered.stdout + recovered.stderr
    assert "Uninstall complete" in recovered.stdout
    assert str(package.root) not in recovered.stdout + recovered.stderr
    assert not (isolated.home / ".copilot").exists()
    final = LifecycleStateSnapshot.capture(isolated.config_root)
    assert not load_yaml(isolated.config_root / "apm.yml")["dependencies"]["apm"]
    assert is_empty_lock_text(final.lockfile_bytes)
    assert final.deployment_records == ()
    assert not materialized.exists()
    assert_unchanged(project_before, ArtifactSnapshot.capture(isolated.work_root))


def test_shared_local_slot_rename_failure_restores_original_until_retry(
    tmp_path: Path,
) -> None:
    """Failed survivor activation restores the original shared slot atomically."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "shared-slot", base_env=os.environ)
    env = _child_env(isolated)
    first_factory = LocalPackageFactory(isolated.root / "source-one")
    second_factory = LocalPackageFactory(isolated.root / "source-two")
    first = first_factory.create("Shared Package", targets=("copilot",))
    second = second_factory.create("Shared Package", targets=("copilot",))
    first_factory.add_skill(first, "first", _skill_text("first", "First survivor"))
    second_factory.add_skill(second, "second", _skill_text("second", "Second declaration"))
    project_factory = LocalPackageFactory(isolated.work_root)
    project = project_factory.create("consumer", targets=("copilot",))
    first_path = Path(os.path.relpath(first.root, project.root)).as_posix()
    second_path = Path(os.path.relpath(second.root, project.root)).as_posix()
    runner = ApmLifecycleRunner(apm_command(instrumented=True))
    # Install now refuses two local sources on one slot (#6544), so the shared
    # slot is the state an older APM left: both rows on _local/Shared Package
    # with no alias, the last declaration's content in the slot and deployed.
    rows = []
    for declared in (first_path, second_path):
        project_factory.replace_apm_dependencies(project, (declared,))
        install = runner.run(
            ("install", "--target", "copilot", "--no-policy", "--parallel-downloads", "0"),
            scenario_id="shared-slot-install",
            cwd=project.root,
            env=env,
        )
        assert install.returncode == 0, install.stdout + install.stderr
        (row,) = load_yaml(project.root / "apm.lock.yaml")["dependencies"]
        rows.append(row)
    for key in ("deployed_files", "deployed_file_hashes"):
        rows[0].pop(key, None)
    legacy_lock = load_yaml(project.root / "apm.lock.yaml")
    legacy_lock["dependencies"] = rows
    dump_yaml(legacy_lock, project.root / "apm.lock.yaml")
    project_factory.replace_apm_dependencies(project, (first_path, second_path))
    # Precondition: the world the pre-#6544 two-declaration install produced.
    legacy_rows = load_yaml(project.root / "apm.lock.yaml")["dependencies"]
    assert [row["local_path"] for row in legacy_rows] == [first_path, second_path]
    assert {row["repo_url"] for row in legacy_rows} == {"_local/Shared Package"}
    assert not any("alias" in row for row in legacy_rows)
    assert "deployed_files" not in legacy_rows[0]
    assert legacy_rows[1]["deployed_files"] == [
        ".agents/skills/second",
        ".agents/skills/second/SKILL.md",
    ]
    assert load_yaml(project.manifest_path)["dependencies"]["apm"] == [first_path, second_path]
    assert sorted(
        path.relative_to(project.root).as_posix()
        for base in ("apm_modules", ".agents")
        for path in (project.root / base).rglob("*")
        if path.is_file()
    ) == [
        ".agents/skills/second/SKILL.md",
        "apm_modules/_local/Shared Package/apm.yml",
        "apm_modules/_local/Shared Package/skills/second/SKILL.md",
    ]
    local_root = project.root / "apm_modules" / "_local"
    materialized = local_root / first.name
    original_materialized = ArtifactSnapshot.capture(materialized)
    before = LifecycleStateSnapshot.capture(project.root, targets=("copilot",))

    failed = runner.run(
        ("uninstall", second_path),
        scenario_id="shared-slot-rename-failure",
        cwd=project.root,
        env={**env, "APM_TEST_FAIL_REFRESH_RENAME": "1"},
    )
    output = failed.stdout + failed.stderr
    assert failed.returncode != 0, output
    assert "Uninstall complete" not in output
    normalized_output = " ".join(output.split())
    assert "Uninstall incomplete: shared-slot refresh failed" in normalized_output
    assert "lockfile ownership were retained" in normalized_output
    assert "retry the same uninstall command" in normalized_output
    assert "--verbose" in normalized_output
    after = LifecycleStateSnapshot.capture(project.root, targets=("copilot",))
    _assert_same_lifecycle_state(before, after)
    assert_unchanged(original_materialized, ArtifactSnapshot.capture(materialized))
    _assert_no_local_refresh_artifacts(local_root)

    recovered = runner.run(
        ("uninstall", second_path),
        scenario_id="shared-slot-rename-retry",
        cwd=project.root,
        env=env,
    )
    assert recovered.returncode == 0, recovered.stdout + recovered.stderr
    assert load_yaml(project.manifest_path)["dependencies"]["apm"] == [first_path]
    lock = load_yaml(project.root / "apm.lock.yaml")
    local_entries = [
        entry
        for entry in lock["dependencies"]
        if isinstance(entry, dict) and entry.get("source") == "local"
    ]
    assert len(local_entries) == 1
    assert local_entries[0]["local_path"] == first_path
    assert (materialized / "skills/first/SKILL.md").is_file()
    assert not (materialized / "skills/second").exists()
    assert (project.root / ".agents/skills/first/SKILL.md").is_file()
    assert not (project.root / ".agents/skills/second").exists()
    _assert_no_local_refresh_artifacts(local_root)


def test_user_edited_target_refusal_retains_ownership_after_package_deletion(
    tmp_path: Path,
) -> None:
    """An edited target refuses uninstall before any change, then retries (#3701)."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "target-refusal", base_env=os.environ)
    env = _child_env(isolated)
    factory = LocalPackageFactory(isolated.work_root)
    package = factory.create("source-package", targets=("copilot",))
    factory.add_skill(package, "owned-skill", _skill_text("owned-skill", "Managed bytes"))
    consumer = factory.create("consumer", targets=("copilot",))
    factory.add_relative_dependency(consumer, package)
    declared_path = Path(os.path.relpath(package.root, consumer.root)).as_posix()
    runner = ApmLifecycleRunner(apm_command(instrumented=True))
    install = runner.run(
        ("install", "--target", "copilot", "--no-policy", "--parallel-downloads", "0"),
        scenario_id="target-refusal-install",
        cwd=consumer.root,
        env=env,
    )
    assert install.returncode == 0, install.stdout + install.stderr
    materialized = consumer.root / "apm_modules" / "_local" / package.name
    target = consumer.root / ".agents" / "skills" / "owned-skill" / "SKILL.md"
    managed_bytes = target.read_bytes()
    user_bytes = managed_bytes + b"\n# User edit\n"
    target.write_bytes(user_bytes)
    before = LifecycleStateSnapshot.capture(consumer.root, targets=("copilot",))

    failed = runner.run(
        ("uninstall", declared_path),
        scenario_id="target-refusal-uninstall",
        cwd=consumer.root,
        env=env,
    )
    output = failed.stdout + failed.stderr
    assert failed.returncode != 0, output
    assert "Uninstall complete" not in output
    assert materialized.exists()
    after = LifecycleStateSnapshot.capture(consumer.root, targets=("copilot",))
    _assert_same_lifecycle_state(before, after)
    assert target.read_bytes() == user_bytes

    target.write_bytes(managed_bytes)
    recovered = runner.run(
        ("uninstall", declared_path),
        scenario_id="target-refusal-retry",
        cwd=consumer.root,
        env=env,
    )
    assert recovered.returncode == 0, recovered.stdout + recovered.stderr
    assert "Uninstall complete" in recovered.stdout
    final = LifecycleStateSnapshot.capture(consumer.root, targets=("copilot",))
    assert not load_yaml(consumer.manifest_path)["dependencies"]["apm"]
    assert is_empty_lock_text(final.lockfile_bytes)
    assert final.deployment_records == ()
    assert not target.exists()


_HOLD_SHARE_READ = 0x1


class _HeldFile:
    """Hold a file open without delete sharing, as an editor or scanner does (Windows)."""

    def __init__(self, path: Path) -> None:
        import ctypes

        self._kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self._kernel.CreateFileW.restype = ctypes.c_void_p
        self._kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        self._handle = self._kernel.CreateFileW(
            str(path), 0x80000000, _HOLD_SHARE_READ, None, 3, 0x80, None
        )
        assert self._handle not in (None, ctypes.c_void_p(-1).value), "could not hold the file"

    def release(self) -> None:
        if self._handle is not None:
            self._kernel.CloseHandle(self._handle)
            self._handle = None


def _installed_skill_world(tmp_path: Path) -> tuple[ApmLifecycleRunner, dict, Path, Path]:
    isolated = IsolatedApmEnvironment.create(tmp_path / "held", base_env=os.environ)
    env = _child_env(isolated)
    factory = LocalPackageFactory(isolated.work_root)
    package = factory.create("held-package")
    factory.add_skill(package, "held-skill", _skill_text("held-skill", "Held skill"))
    consumer = factory.create("consumer", targets=("copilot",))
    factory.add_relative_dependency(consumer, package)
    runner = ApmLifecycleRunner(apm_command(instrumented=True))
    installed = runner.run(
        ("install", "--no-policy", "--parallel-downloads", "0"),
        scenario_id="held-file-install",
        cwd=consumer.root,
        env=env,
    )
    assert installed.returncode == 0, installed.stdout + installed.stderr
    deployed = next((consumer.root / ".agents" / "skills").rglob("SKILL.md"))
    return runner, env, consumer.root, deployed


def test_a_failed_lockfile_commit_never_reports_uninstall_complete_and_install_converges(
    tmp_path: Path,
) -> None:
    """#6966: an uninstall whose lockfile commit fails exits 1 without the false
    "Uninstall complete" line (S2a), leaves apm.yml and apm.lock.yaml byte for byte
    as the user had them (its apm.yml edit rides the manifest journal), names the
    one command that converges (S2b), and that command, run once, reinstalls what
    the failed run deleted."""
    runner, env, root, deployed = _installed_skill_world(tmp_path)
    manifest_before = (root / "apm.yml").read_bytes()
    lock_before = (root / "apm.lock.yaml").read_bytes()

    failed = runner.run(
        ("uninstall", "_local/held-package"),
        scenario_id="lock-commit-fails-uninstall",
        cwd=root,
        env={**env, "APM_TEST_FAIL_LOCK_REPLACE": "1"},
    )

    output = " ".join((failed.stdout + failed.stderr).split())
    assert failed.returncode == 1, output
    assert "Uninstall complete" not in output, output
    assert "Run 'apm install' to bring apm.lock.yaml in line with apm.yml." in output, output
    assert (root / "apm.yml").read_bytes() == manifest_before, output
    assert (root / "apm.lock.yaml").read_bytes() == lock_before, output
    converged = runner.run(
        ("install", "--no-policy", "--parallel-downloads", "0"),
        scenario_id="lock-commit-fails-remedy",
        cwd=root,
        env=env,
    )
    assert converged.returncode == 0, converged.stdout + converged.stderr
    lock = (root / "apm.lock.yaml").read_text(encoding="utf-8")
    manifest = (root / "apm.yml").read_text(encoding="utf-8")
    assert "held-package" in manifest, manifest
    assert "held-package" in lock, lock
    assert deployed.exists(), deployed


def _converges(runner, env, root, args: tuple[str, ...], cwd: Path | None = None) -> None:
    """The named remedy, run twice: it succeeds and the second run changes nothing."""
    cwd = cwd or root
    first = runner.run(args, scenario_id="lock-stage-remedy", cwd=cwd, env=env)
    assert first.returncode == 0, first.stdout + first.stderr
    settled = ((root / "apm.yml").read_bytes(), (root / "apm.lock.yaml").read_bytes())
    second = runner.run(args, scenario_id="lock-stage-remedy-again", cwd=cwd, env=env)
    assert second.returncode == 0, second.stdout + second.stderr
    assert ((root / "apm.yml").read_bytes(), (root / "apm.lock.yaml").read_bytes()) == settled


def test_a_lock_write_that_fails_before_staging_never_reports_uninstall_complete(
    tmp_path: Path,
) -> None:
    """#6966 on the earlier path: the lockfile write itself fails (nothing staged).
    The uninstall exits 1 without "Uninstall complete", names apm.lock.yaml, leaves
    apm.yml and the lock byte for byte, and its deletions are designed progress: the
    named 'apm install' converges."""
    runner, env, root, deployed = _installed_skill_world(tmp_path)
    manifest_before = (root / "apm.yml").read_bytes()
    lock_before = (root / "apm.lock.yaml").read_bytes()

    failed = runner.run(
        ("uninstall", "_local/held-package"),
        scenario_id="lock-stage-fails-uninstall",
        cwd=root,
        env={**env, "APM_TEST_FAIL_LOCK_STAGE": "1"},
    )

    output = " ".join((failed.stdout + failed.stderr).split())
    assert failed.returncode == 1, output
    assert "Uninstall complete" not in output, output
    assert "apm.lock.yaml was not updated" in output, output
    assert "Run 'apm install' to bring apm.lock.yaml in line with apm.yml." in output, output
    assert (root / "apm.yml").read_bytes() == manifest_before, output
    assert (root / "apm.lock.yaml").read_bytes() == lock_before, output
    assert not deployed.exists(), output
    _converges(runner, env, root, ("install", "--no-policy", "--parallel-downloads", "0"))
    assert deployed.exists(), deployed


def test_a_prune_whose_lock_write_fails_before_staging_names_apm_prune(tmp_path: Path) -> None:
    """The same earlier-path fault on prune: exit 1 naming apm.lock.yaml, no success
    line, the lock as it was, and the named 'apm prune' converges."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "prune", base_env=os.environ)
    env = _child_env(isolated)
    factory = LocalPackageFactory(isolated.work_root)
    consumer = factory.create("consumer", targets=("copilot",))
    for name in ("held-package", "kept-package"):
        package = factory.create(name)
        factory.add_skill(package, f"{name}-skill", _skill_text(f"{name}-skill", name))
        factory.add_relative_dependency(consumer, package)
    runner = ApmLifecycleRunner(apm_command(instrumented=True))
    root = consumer.root
    installed = runner.run(
        ("install", "--no-policy", "--parallel-downloads", "0"),
        scenario_id="prune-world-install",
        cwd=root,
        env=env,
    )
    assert installed.returncode == 0, installed.stdout + installed.stderr
    manifest = (root / "apm.yml").read_text(encoding="utf-8")
    kept = [line for line in manifest.splitlines(keepends=True) if "held-package" not in line]
    (root / "apm.yml").write_text("".join(kept), encoding="utf-8")
    manifest_before = (root / "apm.yml").read_bytes()
    lock_before = (root / "apm.lock.yaml").read_bytes()

    failed = runner.run(
        ("prune",),
        scenario_id="lock-stage-fails-prune",
        cwd=root,
        env={**env, "APM_TEST_FAIL_LOCK_STAGE": "1"},
    )

    output = " ".join((failed.stdout + failed.stderr).split())
    assert failed.returncode == 1, output
    assert "Failed to update apm.lock.yaml" in output, output
    assert "apm prune" in output, output
    assert "complete" not in output.lower(), output
    assert (root / "apm.yml").read_bytes() == manifest_before, output
    assert (root / "apm.lock.yaml").read_bytes() == lock_before, output
    _converges(runner, env, root, ("prune",))
    assert "held-package" not in (root / "apm.lock.yaml").read_text(encoding="utf-8")


@pytest.mark.parametrize("fault", ["APM_TEST_FAIL_LOCK_STAGE", "APM_TEST_FAIL_LOCK_REPLACE"])
def test_a_failed_user_scope_lock_save_names_the_user_scope_install(
    tmp_path: Path, fault: str
) -> None:
    """'apm uninstall -g' whose user lockfile save fails names 'apm install -g' (not the
    project's 'apm install'); that remedy, run as printed, converges and is idempotent."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "user", base_env=os.environ)
    env = _child_env(isolated)
    factory = LocalPackageFactory(isolated.work_root)
    package = factory.create("user-package")
    factory.add_skill(package, "user-skill", _skill_text("user-skill", "User skill"))
    runner = ApmLifecycleRunner(apm_command(instrumented=True))
    elsewhere = isolated.work_root / "elsewhere"
    elsewhere.mkdir()
    install = ("install", "-g", "--no-policy", "--parallel-downloads", "0")
    installed = runner.run(
        (*install[:2], str(package.root), *install[2:], "--target", "claude"),
        scenario_id="user-lock-install",
        cwd=elsewhere,
        env=env,
    )
    assert installed.returncode == 0, installed.stdout + installed.stderr
    user_root = isolated.home / ".apm"
    manifest_before = (user_root / "apm.yml").read_bytes()
    lock_before = (user_root / "apm.lock.yaml").read_bytes()
    key = next(
        line.split("- ", 1)[1].strip()
        for line in manifest_before.decode("utf-8").splitlines()
        if "user-package" in line
    )

    failed = runner.run(
        ("uninstall", "-g", key),
        scenario_id="user-lock-fails-uninstall",
        cwd=elsewhere,
        env={**env, fault: "1"},
    )

    output = " ".join((failed.stdout + failed.stderr).split())
    assert failed.returncode == 1, output
    assert "Uninstall complete" not in output, output
    assert "Run 'apm install -g' to bring the user-scope apm.lock.yaml" in output, output
    assert "Run 'apm install' to" not in output, output
    assert (user_root / "apm.yml").read_bytes() == manifest_before, output
    assert (user_root / "apm.lock.yaml").read_bytes() == lock_before, output
    _converges(runner, env, user_root, install, cwd=elsewhere)
    assert "user-package" in (user_root / "apm.lock.yaml").read_text(encoding="utf-8")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows sharing violations")
def test_uninstall_waits_out_a_briefly_held_deployed_file(tmp_path: Path) -> None:
    """A file released inside the retry window no longer fails the uninstall (#5441)."""
    import threading
    import time

    runner, env, root, deployed = _installed_skill_world(tmp_path)
    marker = root.parent / "retry-marker"
    held = _HeldFile(deployed)

    def release_once_retrying() -> None:
        deadline = time.monotonic() + 60
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        held.release()

    releaser = threading.Thread(target=release_once_retrying)
    releaser.start()
    try:
        result = runner.run(
            ("uninstall", "_local/held-package"),
            scenario_id="held-file-uninstall-released",
            cwd=root,
            env={**env, "APM_TEST_RETRY_MARKER": str(marker)},
        )
    finally:
        marker.touch()
        releaser.join()
        held.release()
    assert marker.read_text(encoding="utf-8") == "retried", "uninstall never hit the sharing retry"
    assert result.returncode == 0, result.stdout + result.stderr
    assert not deployed.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows sharing violations")
def test_uninstall_of_a_still_held_file_fails_closed_then_recovers(tmp_path: Path) -> None:
    """A handle held past the window keeps today's outcome; a rerun after release removes it."""
    runner, env, root, deployed = _installed_skill_world(tmp_path)
    before = LifecycleStateSnapshot.capture(root, targets=("copilot",))
    held = _HeldFile(deployed)
    try:
        failed = runner.run(
            ("uninstall", "_local/held-package"),
            scenario_id="held-file-uninstall-blocked",
            cwd=root,
            env={**env, "APM_TEST_RETRY_MARKER": str(root.parent / "blocked-marker")},
        )
    finally:
        held.release()
    assert (root.parent / "blocked-marker").exists(), "the held file was never retried"
    assert failed.returncode == 1, failed.stdout + failed.stderr
    assert "Uninstall complete" not in failed.stdout + failed.stderr
    assert deployed.exists()
    after = LifecycleStateSnapshot.capture(root, targets=("copilot",))
    assert after.manifest_bytes == before.manifest_bytes
    assert after.lockfile_bytes == before.lockfile_bytes

    recovered = runner.run(
        ("uninstall", "_local/held-package"),
        scenario_id="held-file-uninstall-retry",
        cwd=root,
        env=env,
    )
    assert recovered.returncode == 0, recovered.stdout + recovered.stderr
    assert not deployed.exists()
