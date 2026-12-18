"""Unit tests for the ``apm update`` Click command.

Issue: https://github.com/microsoft/apm/issues/1203 (P0).

These tests mock the underlying ``_install_apm_dependencies`` so the
focus is on:

* Plan callback wiring (assume_yes / dry-run / non-TTY paths).
* Back-compat shim: ``apm update`` outside an apm.yml project forwards
  to ``apm self-update``.
* Mutex enforcement on ``apm install --frozen --update``.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch
from unittest.mock import patch as _patch

import click
import pytest
from click.testing import CliRunner

from apm_cli.cli import cli
from apm_cli.commands.update import _handle_service_only_update, _module_cache_needs_rehydration
from apm_cli.core.scope import InstallScope
from apm_cli.core.target_detection import EffectiveTargetDecision
from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.deps.revision_pins import RevisionPinResolutionResult
from apm_cli.install.errors import RequiredIntegrationError
from apm_cli.install.plan import PlanEntry, UpdatePlan

pytestmark = pytest.mark.component


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


def _stub_plan_with_changes() -> UpdatePlan:
    return UpdatePlan(
        entries=(
            PlanEntry(
                dep_key="o/r",
                action="update",
                display_name="o/r",
                old_resolved_ref="main",
                new_resolved_ref="main",
                old_resolved_commit="a" * 40,
                new_resolved_commit="b" * 40,
            ),
        )
    )


def _make_apm_yml(project_dir: Path) -> None:
    (project_dir / "apm.yml").write_text(
        "name: test\nversion: 1.0.0\ndependencies:\n  apm:\n    - microsoft/apm\n"
    )


def _revision_pin_result(*updates, skips=()) -> RevisionPinResolutionResult:
    """Build the resolver's typed result for command-level tests."""
    return RevisionPinResolutionResult(updates=tuple(updates), skips=tuple(skips))


def test_service_only_required_failure_renders_before_exit(tmp_path: Path) -> None:
    """Service-only updates must not expose an unhandled integration error."""
    package = MagicMock()
    package.has_any_apm_dependencies.return_value = False
    package.get_all_mcp_dependencies.return_value = [MagicMock()]
    package.get_lsp_dependencies.return_value = []
    logger = MagicMock()
    decision = EffectiveTargetDecision("claude", "apm config target")

    with (
        patch("apm_cli.core.scope.get_apm_dir", return_value=tmp_path),
        patch("apm_cli.core.scope.get_deploy_root", return_value=tmp_path),
        patch("apm_cli.deps.lockfile.get_lockfile_path", return_value=tmp_path / "apm.lock.yaml"),
        patch("apm_cli.deps.lockfile.LockFile.read", return_value=None),
        patch(
            "apm_cli.core.target_detection.resolve_package_target_decision",
            return_value=decision,
        ),
        patch(
            "apm_cli.commands.update._run_mcp_lsp_integration",
            side_effect=RequiredIntegrationError("required write failed"),
        ),
        pytest.raises(SystemExit) as exc_info,
    ):
        _handle_service_only_update(
            apm_package=package,
            scope=InstallScope.PROJECT,
            target=None,
            dry_run=False,
            logger=logger,
            verbose=False,
            force=False,
        )

    assert exc_info.value.code == 1
    logger.error.assert_called_once_with("required write failed")
    logger.render_summary.assert_called_once_with()


# -----------------------------------------------------------------------------
# apm update -- core flow
# -----------------------------------------------------------------------------


class TestUpdateDryRun:
    def test_dry_run_renders_plan_without_install(self, runner, tmp_path):
        with runner.isolated_filesystem(temp_dir=tmp_path):
            _make_apm_yml(Path.cwd())
            captured = {}

            def fake_install(_apm, **kwargs):
                cb = kwargs["plan_callback"]
                proceed = cb(_stub_plan_with_changes())
                captured["proceeded"] = proceed
                from apm_cli.models.results import InstallResult

                return InstallResult()

            with patch(
                "apm_cli.commands.install._install_apm_dependencies", side_effect=fake_install
            ):
                result = runner.invoke(cli, ["update", "--dry-run"])

            assert result.exit_code == 0, result.output
            assert "Update plan" in result.output
            assert "Dry run" in result.output
            assert captured["proceeded"] is False

    def test_dry_run_renders_revision_pin_and_standard_plans_without_writing_manifest(
        self, runner, tmp_path
    ):
        old_sha = "abcdef1234567890abcdef1234567890abcdef12"
        new_sha = "1234567890abcdef1234567890abcdef12345678"
        with runner.isolated_filesystem(temp_dir=tmp_path):
            manifest = Path.cwd() / "apm.yml"
            manifest.write_text(
                f"name: test\nversion: 1.0.0\ndependencies:\n  apm:\n    - org/pkg#{old_sha}\n",
                encoding="utf-8",
            )
            original = manifest.read_text(encoding="utf-8")

            from apm_cli.deps.revision_pins import RevisionPinUpdate
            from apm_cli.models.results import InstallResult

            captured = {}

            def fake_install(_apm, **kwargs):
                captured["proceeded"] = kwargs["plan_callback"](_stub_plan_with_changes())
                return InstallResult()

            with (
                patch(
                    "apm_cli.commands.update.resolve_revision_pin_updates",
                    return_value=_revision_pin_result(
                        RevisionPinUpdate("org/pkg", old_sha, new_sha, "v2.0.0", "org/pkg")
                    ),
                ),
                patch(
                    "apm_cli.commands.install._install_apm_dependencies",
                    side_effect=fake_install,
                ),
            ):
                result = runner.invoke(cli, ["update", "--dry-run"])

            assert result.exit_code == 0, result.output
            assert "Checking upstream for revision-pin freshness" in result.output
            assert "Revision pin updates" in result.output
            assert "Update plan" in result.output
            assert "Total: 1 revision pin rewrite + 1 dependency change." in result.output
            assert "abcdef12 -> 12345678 (v2.0.0)" in result.output
            assert "abcdef1 -> 1234567" not in result.output
            assert "# v2.0.0" not in result.output
            assert captured["proceeded"] is False
            assert manifest.read_text(encoding="utf-8") == original

    def test_dry_run_warns_for_retained_pin_and_plans_unrelated_update(
        self, runner, tmp_path
    ) -> None:
        """Skipped pins remain immutable while another dependency's plan is shown."""
        retained_sha = "a" * 40
        old_sha = "b" * 40
        new_sha = "c" * 40
        with runner.isolated_filesystem(temp_dir=tmp_path):
            manifest = Path.cwd() / "apm.yml"
            manifest.write_text(
                "name: test\n"
                "version: 1.0.0\n"
                "dependencies:\n"
                "  apm:\n"
                f"    - org/no-release#{retained_sha}\n"
                f"    - org/released#{old_sha}\n",
                encoding="utf-8",
            )
            original = manifest.read_text(encoding="utf-8")

            from apm_cli.models.dependency.reference import DependencyReference
            from apm_cli.models.dependency.types import GitReferenceType, RemoteRef
            from apm_cli.models.results import InstallResult

            class MixedTagDownloader:
                def list_remote_tag_refs(self, dep_ref: DependencyReference) -> list[RemoteRef]:
                    if dep_ref.repo_url == "org/no-release":
                        return []
                    return [RemoteRef("v2.0.0", GitReferenceType.TAG, new_sha, annotated=True)]

            captured: dict[str, list[str] | bool] = {}
            lock_path = Path.cwd() / "apm.lock.yaml"
            LockFile().save(lock_path)
            original_lock = lock_path.read_bytes()

            def fake_install(apm_package, **kwargs):
                captured["references"] = [
                    dep.reference for dep in apm_package.get_apm_dependencies()
                ]
                captured["proceeded"] = kwargs["plan_callback"](_stub_plan_with_changes())
                return InstallResult()

            with (
                patch(
                    "apm_cli.commands.update._build_revision_pin_downloader",
                    return_value=MixedTagDownloader(),
                ),
                patch(
                    "apm_cli.commands.install._install_apm_dependencies",
                    side_effect=fake_install,
                ),
                patch("apm_cli.commands.update._annotate_lockfile_revision_tags") as annotate,
            ):
                result = runner.invoke(cli, ["update", "--dry-run"])

            assert result.exit_code == 0, result.output
            assert "Retained 1 revision pin" in result.output
            assert "Keeping the current SHA" in result.output
            assert "Revision pin updates" in result.output
            assert "Update plan" in result.output
            assert captured["references"] == [retained_sha, new_sha]
            assert captured["proceeded"] is False
            assert manifest.read_text(encoding="utf-8") == original
            assert lock_path.read_bytes() == original_lock
            annotate.assert_not_called()

    def test_dry_run_retained_only_does_not_claim_latest_refs(self, runner, tmp_path) -> None:
        retained_sha = "a" * 40
        with runner.isolated_filesystem(temp_dir=tmp_path):
            Path("apm.yml").write_text(
                "name: test\n"
                "version: 1.0.0\n"
                "dependencies:\n"
                "  apm:\n"
                f"    - org/no-release#{retained_sha}\n",
                encoding="utf-8",
            )
            from apm_cli.deps.revision_pins import RevisionPinSkip
            from apm_cli.models.results import InstallResult

            def fake_install(_apm, **kwargs):
                assert kwargs["plan_callback"](UpdatePlan(entries=())) is False
                return InstallResult()

            with (
                patch(
                    "apm_cli.commands.update.resolve_revision_pin_updates",
                    return_value=_revision_pin_result(
                        skips=(RevisionPinSkip("org/no-release", retained_sha, "org/no-release"),)
                    ),
                ),
                patch(
                    "apm_cli.commands.install._install_apm_dependencies",
                    side_effect=fake_install,
                ),
            ):
                result = runner.invoke(cli, ["update", "--dry-run"])

            assert result.exit_code == 0, result.output
            assert "No dependencies updated; retained 1 revision pin" in result.output
            assert "already at their latest matching refs" not in result.output


class TestUpdateAssumeYes:
    def test_yes_skips_prompt_and_proceeds(self, runner, tmp_path):
        with runner.isolated_filesystem(temp_dir=tmp_path):
            _make_apm_yml(Path.cwd())
            captured = {}

            def fake_install(_apm, **kwargs):
                cb = kwargs["plan_callback"]
                captured["proceeded"] = cb(_stub_plan_with_changes())
                from apm_cli.models.results import InstallResult

                return InstallResult(installed_count=1)

            with patch(
                "apm_cli.commands.install._install_apm_dependencies", side_effect=fake_install
            ):
                result = runner.invoke(cli, ["update", "--yes"])

            assert result.exit_code == 0, result.output
            assert captured["proceeded"] is True

    def test_yes_updates_revision_pin_manifest_before_install(self, runner, tmp_path):
        old_sha = "a" * 40
        new_sha = "b" * 40
        with runner.isolated_filesystem(temp_dir=tmp_path):
            manifest = Path.cwd() / "apm.yml"
            manifest.write_text(
                f"name: test\nversion: 1.0.0\ndependencies:\n  apm:\n    - org/pkg#{old_sha}\n",
                encoding="utf-8",
            )

            from apm_cli.deps.revision_pins import RevisionPinUpdate
            from apm_cli.models.results import InstallResult

            captured = {}

            def fake_install(apm_package, **kwargs):
                captured["dep_ref"] = apm_package.get_apm_dependencies()[0].reference
                captured["plan_proceeded"] = kwargs["plan_callback"](_stub_plan_with_changes())
                return InstallResult(installed_count=1)

            with (
                patch(
                    "apm_cli.commands.update.resolve_revision_pin_updates",
                    return_value=_revision_pin_result(
                        RevisionPinUpdate("org/pkg", old_sha, new_sha, "v2.0.0", "org/pkg")
                    ),
                ),
                patch(
                    "apm_cli.commands.install._install_apm_dependencies",
                    side_effect=fake_install,
                ),
                patch("apm_cli.commands.update._annotate_lockfile_revision_tags"),
            ):
                result = runner.invoke(cli, ["update", "--yes"])

            assert result.exit_code == 0, result.output
            assert f"org/pkg#{new_sha} # v2.0.0" in manifest.read_text(encoding="utf-8")
            assert captured["dep_ref"] == new_sha
            assert captured["plan_proceeded"] is True
            assert "Updated 1 APM dependency and 1 revision pin in apm.yml." in result.output

    def test_yes_reports_revision_pin_only_update_count(self, runner, tmp_path):
        old_sha = "a" * 40
        new_sha = "b" * 40
        with runner.isolated_filesystem(temp_dir=tmp_path):
            manifest = Path.cwd() / "apm.yml"
            manifest.write_text(
                f"name: test\nversion: 1.0.0\ndependencies:\n  apm:\n    - org/pkg#{old_sha}\n",
                encoding="utf-8",
            )

            from apm_cli.deps.revision_pins import RevisionPinUpdate
            from apm_cli.models.results import InstallResult

            def fake_install(_apm, **kwargs):
                assert kwargs["plan_callback"](UpdatePlan(entries=())) is True
                return InstallResult(installed_count=0)

            with (
                patch(
                    "apm_cli.commands.update.resolve_revision_pin_updates",
                    return_value=_revision_pin_result(
                        RevisionPinUpdate("org/pkg", old_sha, new_sha, "v2.0.0", "org/pkg")
                    ),
                ),
                patch(
                    "apm_cli.commands.install._install_apm_dependencies",
                    side_effect=fake_install,
                ),
                patch("apm_cli.commands.update._annotate_lockfile_revision_tags"),
            ):
                result = runner.invoke(cli, ["update", "--yes"])

            assert result.exit_code == 0, result.output
            assert "Updated 1 revision pin in apm.yml." in result.output

    def test_yes_updates_resolved_pin_and_retains_skipped_sha(self, runner, tmp_path) -> None:
        """Only resolver-provided updates are written or passed to lock annotation."""
        retained_sha = "a" * 40
        old_sha = "b" * 40
        new_sha = "c" * 40
        with runner.isolated_filesystem(temp_dir=tmp_path):
            manifest = Path.cwd() / "apm.yml"
            manifest.write_text(
                "name: test\n"
                "version: 1.0.0\n"
                "dependencies:\n"
                "  apm:\n"
                f"    - org/no-release#{retained_sha}\n"
                f"    - org/released#{old_sha}\n",
                encoding="utf-8",
            )

            from apm_cli.deps.revision_pins import RevisionPinSkip, RevisionPinUpdate
            from apm_cli.models.results import InstallResult

            update = RevisionPinUpdate("org/released", old_sha, new_sha, "v2.0.0", "org/released")

            def fake_install(_apm, **kwargs):
                assert kwargs["plan_callback"](UpdatePlan(entries=())) is True
                return InstallResult()

            with (
                patch(
                    "apm_cli.commands.update.resolve_revision_pin_updates",
                    return_value=_revision_pin_result(
                        update,
                        skips=(RevisionPinSkip("org/no-release", retained_sha, "org/no-release"),),
                    ),
                ),
                patch(
                    "apm_cli.commands.install._install_apm_dependencies",
                    side_effect=fake_install,
                ),
                patch("apm_cli.commands.update._annotate_lockfile_revision_tags") as annotate,
            ):
                result = runner.invoke(cli, ["update", "--yes"])

            assert result.exit_code == 0, result.output
            manifest_text = manifest.read_text(encoding="utf-8")
            assert f"org/no-release#{retained_sha}" in manifest_text
            assert f"org/released#{new_sha} # v2.0.0" in manifest_text
            annotate.assert_called_once_with(Path.cwd(), (update,))

    def test_revision_pin_decline_keeps_manifest_unchanged(self, runner, tmp_path):
        old_sha = "a" * 40
        new_sha = "b" * 40
        with runner.isolated_filesystem(temp_dir=tmp_path):
            manifest = Path.cwd() / "apm.yml"
            manifest.write_text(
                f"name: test\nversion: 1.0.0\ndependencies:\n  apm:\n    - org/pkg#{old_sha}\n",
                encoding="utf-8",
            )
            original = manifest.read_text(encoding="utf-8")

            from apm_cli.deps.revision_pins import RevisionPinUpdate
            from apm_cli.models.results import InstallResult

            captured = {}

            def fake_install(apm_package, **kwargs):
                captured["dep_ref"] = apm_package.get_apm_dependencies()[0].reference
                captured["plan_proceeded"] = kwargs["plan_callback"](_stub_plan_with_changes())
                return InstallResult(installed_count=1 if captured["plan_proceeded"] else 0)

            with (
                patch(
                    "apm_cli.commands.update.resolve_revision_pin_updates",
                    return_value=_revision_pin_result(
                        RevisionPinUpdate("org/pkg", old_sha, new_sha, "v2.0.0", "org/pkg")
                    ),
                ),
                patch(
                    "apm_cli.commands.install._install_apm_dependencies",
                    side_effect=fake_install,
                ),
                patch("apm_cli.commands.update._annotate_lockfile_revision_tags") as annotate,
                patch("apm_cli.commands.update._stdin_is_tty", return_value=True),
                patch("apm_cli.commands.update.click.confirm", return_value=False) as confirm,
            ):
                result = runner.invoke(cli, ["update"])

            assert result.exit_code == 0, result.output
            assert manifest.read_text(encoding="utf-8") == original
            assert captured["dep_ref"] == new_sha
            assert captured["plan_proceeded"] is False
            confirm.assert_called_once_with(
                "Apply these changes?", default=False, show_default=True
            )
            annotate.assert_not_called()
            assert "no changes" in result.output.lower()


class TestRevisionPinLockfileAnnotation:
    def test_annotates_lockfile_with_resolved_tag(self, tmp_path) -> None:
        from apm_cli.commands.update import _annotate_lockfile_revision_tags
        from apm_cli.deps.lockfile import LockedDependency, LockFile, get_lockfile_path
        from apm_cli.deps.revision_pins import RevisionPinUpdate

        new_sha = "b" * 40
        lockfile = LockFile()
        lockfile.add_dependency(
            LockedDependency(
                repo_url="org/pkg",
                resolved_ref=new_sha,
                resolved_commit=new_sha,
            )
        )
        lockfile.save(get_lockfile_path(tmp_path))

        _annotate_lockfile_revision_tags(
            tmp_path,
            [RevisionPinUpdate("org/pkg", "a" * 40, new_sha, "v2.0.0", "org/pkg")],
        )

        updated = LockFile.read(get_lockfile_path(tmp_path))
        assert updated is not None
        assert updated.get_dependency("org/pkg").resolved_tag == "v2.0.0"
        assert "resolved_tag: v2.0.0" in get_lockfile_path(tmp_path).read_text(encoding="utf-8")

    def test_lockfile_annotation_refuses_sha_mismatch(self, tmp_path) -> None:
        from apm_cli.commands.update import _annotate_lockfile_revision_tags
        from apm_cli.deps.lockfile import LockedDependency, LockFile, get_lockfile_path
        from apm_cli.deps.revision_pins import RevisionPinUpdate

        lockfile = LockFile()
        lockfile.add_dependency(
            LockedDependency(
                repo_url="org/pkg",
                resolved_ref="c" * 40,
                resolved_commit="c" * 40,
            )
        )
        lockfile.save(get_lockfile_path(tmp_path))

        with pytest.raises(RuntimeError, match="SHA does not match"):
            _annotate_lockfile_revision_tags(
                tmp_path,
                [RevisionPinUpdate("org/pkg", "a" * 40, "b" * 40, "v2.0.0", "org/pkg")],
            )


class TestUpdateNonTty:
    def test_revision_pin_non_tty_aborts_without_manifest_write(self, runner, tmp_path):
        old_sha = "a" * 40
        new_sha = "b" * 40
        with runner.isolated_filesystem(temp_dir=tmp_path):
            manifest = Path.cwd() / "apm.yml"
            manifest.write_text(
                f"name: test\nversion: 1.0.0\ndependencies:\n  apm:\n    - org/pkg#{old_sha}\n",
                encoding="utf-8",
            )
            original = manifest.read_text(encoding="utf-8")

            from apm_cli.deps.revision_pins import RevisionPinUpdate
            from apm_cli.models.results import InstallResult

            def fake_install(_apm, **kwargs):
                kwargs["plan_callback"](_stub_plan_with_changes())
                return InstallResult()

            with (
                patch(
                    "apm_cli.commands.update.resolve_revision_pin_updates",
                    return_value=_revision_pin_result(
                        RevisionPinUpdate("org/pkg", old_sha, new_sha, "v2.0.0", "org/pkg")
                    ),
                ),
                patch(
                    "apm_cli.commands.install._install_apm_dependencies",
                    side_effect=fake_install,
                ),
            ):
                result = runner.invoke(cli, ["update"])

            assert result.exit_code == 1, result.output
            assert "non-interactive" in result.output
            assert manifest.read_text(encoding="utf-8") == original

    def test_non_tty_aborts_without_yes_flag(self, runner, tmp_path):
        """No --yes + non-TTY stdin -> exit 1 (CI-safe failure, do not mutate).

        Regression guard for the exit-code bug: non-TTY callers must see
        a non-zero exit code so CI pipelines fail fast on accidental
        'apm update' invocations.
        """
        with runner.isolated_filesystem(temp_dir=tmp_path):
            _make_apm_yml(Path.cwd())

            def fake_install(_apm, **kwargs):
                cb = kwargs["plan_callback"]
                # The callback should sys.exit(1) -- propagate as SystemExit
                cb(_stub_plan_with_changes())
                from apm_cli.models.results import InstallResult

                return InstallResult()

            with patch(
                "apm_cli.commands.install._install_apm_dependencies", side_effect=fake_install
            ):
                result = runner.invoke(cli, ["update"])

            assert result.exit_code == 1, result.output
            assert "non-interactive" in result.output


class TestUpdateNoChanges:
    def test_locked_local_dependency_rehydrates_canonical_cache_once(
        self,
        runner,
        tmp_path,
    ) -> None:
        with runner.isolated_filesystem(temp_dir=tmp_path):
            project = Path.cwd()
            local_source = project / "packages" / "local-pkg"
            local_source.mkdir(parents=True)
            (local_source / "apm.yml").write_text(
                "name: local-pkg\nversion: 1.0.0\n",
                encoding="utf-8",
            )
            (project / "apm.yml").write_text(
                "name: test\n"
                "version: 1.0.0\n"
                "dependencies:\n"
                "  apm:\n"
                "    - path: ./packages/local-pkg\n",
                encoding="utf-8",
            )
            locked = LockedDependency(
                repo_url="_local/local-pkg",
                source="local",
                local_path="./packages/local-pkg",
            )
            lockfile = LockFile()
            lockfile.add_dependency(locked)
            lockfile.write(project / "apm.lock.yaml")
            modules_dir = project / "apm_modules"
            install_path = locked.to_dependency_ref().get_install_path(modules_dir)
            install_calls = 0

            def fake_install(_apm, **kwargs):
                nonlocal install_calls
                install_calls += 1
                assert kwargs["plan_callback"](UpdatePlan(entries=())) is True
                install_path.mkdir(parents=True)
                from apm_cli.models.results import InstallResult

                return InstallResult(installed_count=1)

            with (
                patch(
                    "apm_cli.commands.install._install_apm_dependencies",
                    side_effect=fake_install,
                ),
                patch("apm_cli.install.manifest_reconcile.reconcile_project_deployed_state"),
                patch(
                    "apm_cli.commands.update.click.confirm",
                    side_effect=AssertionError("unchanged local refs must not prompt"),
                ),
            ):
                result = runner.invoke(cli, ["update"])

            assert result.exit_code == 0, result.output
            assert install_calls == 1
            assert install_path == modules_dir / "_local" / "local-pkg"
            assert install_path.is_dir()
            assert _module_cache_needs_rehydration(lockfile, modules_dir) is False
            assert "Restored dependency cache without changing refs." in result.output
            assert "Apply these changes?" not in result.output

    def test_locked_empty_module_cache_rehydrates_without_prompt(
        self,
        runner,
        tmp_path,
    ) -> None:
        with runner.isolated_filesystem(temp_dir=tmp_path):
            project = Path.cwd()
            _make_apm_yml(project)
            modules_dir = project / "apm_modules"
            modules_dir.mkdir()
            lockfile = LockFile(
                dependencies={
                    "microsoft/apm": LockedDependency(
                        repo_url="microsoft/apm",
                        host="github.com",
                        resolved_ref="main",
                        resolved_commit="a" * 40,
                    )
                }
            )
            lockfile.write(project / "apm.lock.yaml")
            captured = {}

            def fake_install(_apm, **kwargs):
                captured["proceeded"] = kwargs["plan_callback"](UpdatePlan(entries=()))
                (modules_dir / "microsoft" / "apm").mkdir(parents=True)
                from apm_cli.models.results import InstallResult

                return InstallResult(installed_count=1)

            with (
                patch(
                    "apm_cli.commands.install._install_apm_dependencies",
                    side_effect=fake_install,
                ),
                patch("apm_cli.install.manifest_reconcile.reconcile_project_deployed_state"),
            ):
                result = runner.invoke(cli, ["update"])

            assert result.exit_code == 0, result.output
            assert captured["proceeded"] is True
            assert "Restored dependency cache without changing refs." in result.output
            assert "Apply these changes?" not in result.output

    def test_unchanged_plan_short_circuits(self, runner, tmp_path):
        with runner.isolated_filesystem(temp_dir=tmp_path):
            _make_apm_yml(Path.cwd())

            def fake_install(_apm, **kwargs):
                cb = kwargs["plan_callback"]
                proceed = cb(UpdatePlan(entries=()))
                assert proceed is False
                from apm_cli.models.results import InstallResult

                return InstallResult()

            with patch(
                "apm_cli.commands.install._install_apm_dependencies", side_effect=fake_install
            ):
                result = runner.invoke(cli, ["update"])

            assert result.exit_code == 0, result.output
            assert "already at their latest" in result.output

    def test_unchanged_plan_with_pending_pin_repairs_proceeds_with_yes(self, runner, tmp_path):
        """A conflicting legacy pin repair commits even when the dependency plan is unchanged (#5243)."""
        from apm_cli.marketplace.version_pins import open_ref_pin_stage, stage_ref_pin

        with runner.isolated_filesystem(temp_dir=tmp_path):
            _make_apm_yml(Path.cwd())
            captured = {}

            def fake_install(_apm, **kwargs):
                stage = open_ref_pin_stage()
                try:
                    stage_ref_pin("mkt", "plug", "v1", repair=True)
                    cb = kwargs["plan_callback"]
                    captured["proceed"] = cb(UpdatePlan(entries=()))
                finally:
                    stage.discard()
                from apm_cli.models.results import InstallResult

                return InstallResult()

            with patch(
                "apm_cli.commands.install._install_apm_dependencies", side_effect=fake_install
            ):
                result = runner.invoke(cli, ["update", "--yes"])

            assert result.exit_code == 0, result.output
            assert captured.get("proceed") is True
            assert "No dependency changes were applied" in result.output

    def test_unchanged_plan_with_real_staged_pin_repair_commits_and_reports_summary(
        self, runner, tmp_path
    ):
        """Real staged pin repairs render before confirmation, commit on --yes, and summarize."""
        import json
        from types import SimpleNamespace

        from apm_cli.marketplace.version_pins import enforce_ref_pin, open_ref_pin_stage

        with runner.isolated_filesystem(temp_dir=tmp_path):
            _make_apm_yml(Path.cwd())
            pins_dir = Path.cwd() / "pins"
            pins_dir.mkdir()
            pins_file = pins_dir / "version-pins.json"
            legacy_pins = {"alias-a/plug": "v1", "alias-b/plug": "v2"}
            pins_file.write_text(json.dumps(legacy_pins), encoding="utf-8")

            sources = [
                SimpleNamespace(name="alias-a", url="https://example.com/org/cat", path="m.json"),
                SimpleNamespace(name="alias-b", url="https://example.com/org/cat", path="m.json"),
            ]
            catalog = "example.com/org/cat:m.json"

            def fake_install(_apm, **kwargs):
                stage = open_ref_pin_stage()
                try:
                    with (
                        patch(
                            "apm_cli.marketplace.registry.get_registered_marketplaces",
                            return_value=sources,
                        ),
                        patch(
                            "apm_cli.marketplace.source_identity.catalog_pin_identity",
                            return_value=catalog,
                        ),
                    ):
                        enforce_ref_pin(
                            "alias-a",
                            "plug",
                            "v1",
                            pins_dir=str(pins_dir),
                            accept_change=True,
                            catalog=catalog,
                        )
                        proceed = kwargs["plan_callback"](UpdatePlan(entries=()))
                        assert proceed is True
                        stage.commit(pins_dir=str(pins_dir))
                finally:
                    stage.discard()
                from apm_cli.models.results import InstallResult

                return InstallResult()

            with patch(
                "apm_cli.commands.install._install_apm_dependencies", side_effect=fake_install
            ):
                result = runner.invoke(cli, ["update", "--yes"])

            assert result.exit_code == 0, result.output
            assert "Marketplace ref pin repairs:" in result.output
            assert "replace conflicting legacy pins (alias-a=v1, alias-b=v2) -> v1" in result.output
            assert (
                "Repaired 1 marketplace ref pin. No dependency changes were applied."
                in result.output
            )
            assert json.loads(pins_file.read_text(encoding="utf-8")) == {f"{catalog}#plug": "v1"}

    def test_unchanged_plan_with_real_staged_pin_repair_dry_run_and_decline(self, runner, tmp_path):
        """Dry-run and declined confirmation render pin repairs and leave pins unchanged."""
        import json
        from types import SimpleNamespace

        from apm_cli.marketplace.version_pins import enforce_ref_pin, open_ref_pin_stage

        with runner.isolated_filesystem(temp_dir=tmp_path):
            _make_apm_yml(Path.cwd())
            pins_dir = Path.cwd() / "pins"
            pins_dir.mkdir()
            pins_file = pins_dir / "version-pins.json"
            legacy_pins = {"alias-a/plug": "v1", "alias-b/plug": "v2"}
            pins_file.write_text(json.dumps(legacy_pins), encoding="utf-8")

            sources = [
                SimpleNamespace(name="alias-a", url="https://example.com/org/cat", path="m.json"),
                SimpleNamespace(name="alias-b", url="https://example.com/org/cat", path="m.json"),
            ]
            catalog = "example.com/org/cat:m.json"

            decline_tty = False

            def fake_install(_apm, **kwargs):
                import sys

                stage = open_ref_pin_stage()
                orig_stdin = sys.stdin
                if decline_tty:

                    class _TtyStream:
                        def __init__(self, inner):
                            self._inner = inner

                        def isatty(self):
                            return True

                        def __getattr__(self, name):
                            return getattr(self._inner, name)

                    sys.stdin = _TtyStream(orig_stdin)
                try:
                    with (
                        patch(
                            "apm_cli.marketplace.registry.get_registered_marketplaces",
                            return_value=sources,
                        ),
                        patch(
                            "apm_cli.marketplace.source_identity.catalog_pin_identity",
                            return_value=catalog,
                        ),
                    ):
                        enforce_ref_pin(
                            "alias-a",
                            "plug",
                            "v1",
                            pins_dir=str(pins_dir),
                            accept_change=True,
                            catalog=catalog,
                        )
                    proceed = kwargs["plan_callback"](UpdatePlan(entries=()))
                    assert proceed is False
                    stage.discard()
                finally:
                    sys.stdin = orig_stdin
                    stage.discard()
                from apm_cli.models.results import InstallResult

                return InstallResult()

            with patch(
                "apm_cli.commands.install._install_apm_dependencies", side_effect=fake_install
            ):
                dry_result = runner.invoke(cli, ["update", "--dry-run"])

            assert dry_result.exit_code == 0, dry_result.output
            assert "Marketplace ref pin repairs:" in dry_result.output
            assert (
                "replace conflicting legacy pins (alias-a=v1, alias-b=v2) -> v1"
                in dry_result.output
            )
            assert "Dry run: no changes applied" in dry_result.output
            assert json.loads(pins_file.read_text(encoding="utf-8")) == legacy_pins

            decline_tty = True
            with (
                patch(
                    "apm_cli.commands.install._install_apm_dependencies", side_effect=fake_install
                ),
                patch(
                    "apm_cli.install.manifest_reconcile.reconcile_project_deployed_state"
                ) as reconcile,
            ):
                decline_result = runner.invoke(cli, ["update"], input="n\n")

            assert decline_result.exit_code == 0, decline_result.output
            assert "Marketplace ref pin repairs:" in decline_result.output
            assert "Apply these changes?" in decline_result.output
            assert "No changes applied." in decline_result.output
            assert json.loads(pins_file.read_text(encoding="utf-8")) == legacy_pins
            # A declined repair is a refusal: the no-op reconcile never runs (#5243).
            assert reconcile.call_count == 0
            assert not (Path.cwd() / "apm.lock.yaml").exists()

    def test_a_pin_repair_the_commit_could_not_save_is_not_reported_as_repaired(
        self, runner, tmp_path
    ):
        """A skipped advisory pins write reports the repair as unsaved (#5243)."""
        from apm_cli.marketplace.version_pins import open_ref_pin_stage, stage_ref_pin

        with runner.isolated_filesystem(temp_dir=tmp_path):
            _make_apm_yml(Path.cwd())

            def fake_install(_apm, **kwargs):
                stage = open_ref_pin_stage()
                stage_ref_pin("mkt", "plug", "v1", repair=True)
                assert kwargs["plan_callback"](UpdatePlan(entries=())) is True
                # The I/O boundary fails: a file stands where the pins directory goes.
                blocked = Path.cwd() / "pins"
                blocked.write_text("not a directory", encoding="utf-8")
                stage.commit(pins_dir=str(blocked))
                from apm_cli.models.results import InstallResult

                return InstallResult()

            with patch(
                "apm_cli.commands.install._install_apm_dependencies", side_effect=fake_install
            ):
                result = runner.invoke(cli, ["update", "--yes"])

            assert result.exit_code == 0, result.output
            output = " ".join(result.output.split())
            assert "Repaired" not in output, output
            assert "Could not save 1 marketplace ref pin repair" in output, output
            assert "No dependency changes were applied." in output, output


def test_module_cache_rehydration_requires_locked_dependencies(tmp_path: Path) -> None:
    """An empty cache is actionable only when the lock expects packages."""
    modules_dir = tmp_path / "apm_modules"
    modules_dir.mkdir()

    assert _module_cache_needs_rehydration(None, modules_dir) is False
    assert _module_cache_needs_rehydration(LockFile(), modules_dir) is False


def test_module_cache_rehydration_ignores_empty_resolution_staging(
    tmp_path: Path,
) -> None:
    """A transaction staging directory is not a materialized package cache."""
    modules_dir = tmp_path / "apm_modules"
    (modules_dir / ".apm-resolution-staging").mkdir(parents=True)
    lockfile = LockFile(dependencies={"org/pkg": LockedDependency(repo_url="org/pkg")})

    assert _module_cache_needs_rehydration(lockfile, modules_dir) is True
    (modules_dir / "org" / "pkg").mkdir(parents=True)
    assert _module_cache_needs_rehydration(lockfile, modules_dir) is False


def test_module_cache_rehydration_local_dependency_uses_canonical_local_path(
    tmp_path: Path,
) -> None:
    """A local-only locked dep's absent cache lives under ``_local/<name>``.

    Local (filesystem) dependencies have no host/repo segments, so their
    canonical install path is ``apm_modules/_local/<pkg_name>``
    (``DependencyReference.get_install_path``), not a naive
    ``apm_modules/<repo_url>`` split. This guards against a regression
    that would check the wrong path and either loop (never see the cache
    as present) or misfire (treat an absent cache as present).
    """
    modules_dir = tmp_path / "apm_modules"
    modules_dir.mkdir()
    lockfile = LockFile(
        dependencies={
            "_local/my-pkg": LockedDependency(
                repo_url="_local/my-pkg",
                source="local",
                local_path="./my-pkg",
            )
        }
    )

    assert _module_cache_needs_rehydration(lockfile, modules_dir) is True

    # A misclassified path (e.g. splitting repo_url naively) must not
    # satisfy the check.
    (modules_dir / "_local" / "wrong-name").mkdir(parents=True)
    assert _module_cache_needs_rehydration(lockfile, modules_dir) is True

    # Only the canonical path resolves the absent cache.
    (modules_dir / "_local" / "my-pkg").mkdir(parents=True)
    assert _module_cache_needs_rehydration(lockfile, modules_dir) is False


def test_module_cache_rehydration_transitive_local_dependency_uses_hashed_parent_slot(
    tmp_path: Path,
) -> None:
    """A transitive local dep's cache lives under a hashed parent slot.

    When a local dependency is declared by another package rather than
    the root project (``declaring_parent`` set), its canonical path is
    ``apm_modules/_local/<sha256(identity)[:12]>/<pkg_name>`` -- distinct
    from the top-level ``_local/<pkg_name>`` shape. The rehydration check
    must follow this exact same canonical path, not a flattened one.
    """
    import hashlib

    modules_dir = tmp_path / "apm_modules"
    modules_dir.mkdir()
    parent_identity = "../sibling-parent"
    parent_slot = hashlib.sha256(parent_identity.encode("utf-8")).hexdigest()[:12]
    lockfile = LockFile(
        dependencies={
            "_local/nested-pkg": LockedDependency(
                repo_url="_local/nested-pkg",
                source="local",
                local_path="../nested-pkg",
                declaring_parent=parent_identity,
                anchored_local_path=parent_identity,
            )
        }
    )

    assert _module_cache_needs_rehydration(lockfile, modules_dir) is True

    # The flattened (non-hashed) path must not be mistaken for the cache.
    (modules_dir / "_local" / "nested-pkg").mkdir(parents=True)
    assert _module_cache_needs_rehydration(lockfile, modules_dir) is True

    # Only the hashed parent-slot path is canonical.
    (modules_dir / "_local" / parent_slot / "nested-pkg").mkdir(parents=True)
    assert _module_cache_needs_rehydration(lockfile, modules_dir) is False


# -----------------------------------------------------------------------------
# apm update outside an apm.yml project -> back-compat shim
# -----------------------------------------------------------------------------


class TestUpdateBackCompatShim:
    def test_update_without_apm_yml_forwards_to_self_update(self, runner, tmp_path):
        with runner.isolated_filesystem(temp_dir=tmp_path):
            with patch("apm_cli.commands.self_update.self_update.callback") as mock_self_update:
                mock_self_update.return_value = None
                result = runner.invoke(cli, ["update"])

            assert "self-update" in result.output
            assert mock_self_update.called


# -----------------------------------------------------------------------------
# apm update --target flag
# -----------------------------------------------------------------------------


class TestUpdateTarget:
    def test_target_forwarded_to_install(self, runner, tmp_path):
        """--target value is passed through to _install_apm_dependencies."""
        with runner.isolated_filesystem(temp_dir=tmp_path):
            _make_apm_yml(Path.cwd())
            captured = {}

            def fake_install(_apm, **kwargs):
                captured["target"] = kwargs.get("target")
                cb = kwargs["plan_callback"]
                cb(UpdatePlan(entries=()))
                from apm_cli.models.results import InstallResult

                return InstallResult()

            with patch(
                "apm_cli.commands.install._install_apm_dependencies", side_effect=fake_install
            ):
                result = runner.invoke(cli, ["update", "--target", "claude"])

            assert result.exit_code == 0, result.output
            assert captured["target"] == "claude"

    def test_short_target_flag(self, runner, tmp_path):
        """-t short form is accepted and forwarded."""
        with runner.isolated_filesystem(temp_dir=tmp_path):
            _make_apm_yml(Path.cwd())
            captured = {}

            def fake_install(_apm, **kwargs):
                captured["target"] = kwargs.get("target")
                cb = kwargs["plan_callback"]
                cb(UpdatePlan(entries=()))
                from apm_cli.models.results import InstallResult

                return InstallResult()

            with patch(
                "apm_cli.commands.install._install_apm_dependencies", side_effect=fake_install
            ):
                result = runner.invoke(cli, ["update", "-t", "copilot"])

            assert result.exit_code == 0, result.output
            assert captured["target"] == "copilot"

    def test_no_target_defaults_to_none(self, runner, tmp_path):
        """Omitting --target passes None to _install_apm_dependencies."""
        with runner.isolated_filesystem(temp_dir=tmp_path):
            _make_apm_yml(Path.cwd())
            captured = {}

            def fake_install(_apm, **kwargs):
                captured["target"] = kwargs.get("target")
                cb = kwargs["plan_callback"]
                cb(UpdatePlan(entries=()))
                from apm_cli.models.results import InstallResult

                return InstallResult()

            with patch(
                "apm_cli.commands.install._install_apm_dependencies", side_effect=fake_install
            ):
                result = runner.invoke(cli, ["update"])

            assert result.exit_code == 0, result.output
            assert captured["target"] is None

    def test_target_with_assume_yes(self, runner, tmp_path):
        """--target and --yes work together; target is forwarded and install proceeds."""
        with runner.isolated_filesystem(temp_dir=tmp_path):
            _make_apm_yml(Path.cwd())
            captured = {}

            def fake_install(_apm, **kwargs):
                captured["target"] = kwargs.get("target")
                cb = kwargs["plan_callback"]
                captured["proceeded"] = cb(_stub_plan_with_changes())
                from apm_cli.models.results import InstallResult

                return InstallResult(installed_count=1)

            with patch(
                "apm_cli.commands.install._install_apm_dependencies", side_effect=fake_install
            ):
                result = runner.invoke(cli, ["update", "--yes", "--target", "cursor"])

            assert result.exit_code == 0, result.output
            assert captured["target"] == "cursor"
            assert captured["proceeded"] is True

    def test_multi_target_comma_separated(self, runner, tmp_path):
        """--target claude,cursor (comma-separated) is parsed to a list and forwarded."""
        with runner.isolated_filesystem(temp_dir=tmp_path):
            _make_apm_yml(Path.cwd())
            captured = {}

            def fake_install(_apm, **kwargs):
                captured["target"] = kwargs.get("target")
                cb = kwargs["plan_callback"]
                cb(UpdatePlan(entries=()))
                from apm_cli.models.results import InstallResult

                return InstallResult()

            with patch(
                "apm_cli.commands.install._install_apm_dependencies", side_effect=fake_install
            ):
                result = runner.invoke(cli, ["update", "--target", "claude,cursor"])

            assert result.exit_code == 0, result.output
            assert isinstance(captured["target"], list), (
                f"Expected list for multi-target, got {type(captured['target'])}"
            )
            assert "claude" in captured["target"]
            assert "cursor" in captured["target"]

    def test_target_ignored_warning_on_shim_path(self, runner, tmp_path):
        """--target outside an apm.yml project emits a warning that it will be ignored."""
        with runner.isolated_filesystem(temp_dir=tmp_path):
            with patch("apm_cli.commands.self_update.self_update.callback") as mock_self_update:
                mock_self_update.return_value = None
                result = runner.invoke(cli, ["update", "--target", "claude"])

            assert "ignored" in result.output.lower() or "warning" in result.output.lower(), (
                f"Expected an ignored/warning message, got: {result.output}"
            )


# -----------------------------------------------------------------------------
# apm install --frozen / --update mutex
# -----------------------------------------------------------------------------


class TestFrozenUpdateMutex:
    def test_frozen_and_update_together_rejected(self, runner, tmp_path):
        with runner.isolated_filesystem(temp_dir=tmp_path):
            _make_apm_yml(Path.cwd())
            result = runner.invoke(cli, ["install", "--frozen", "--update"])

            assert result.exit_code != 0
            assert "frozen" in result.output.lower()
            assert "update" in result.output.lower()


# -----------------------------------------------------------------------------
# Additional coverage for missed lines
# -----------------------------------------------------------------------------


class TestStdinIsTtyExceptionPath:
    """Lines 92-93: _stdin_is_tty() absorbs AttributeError/ValueError."""

    def test_stdin_is_tty_returns_false_when_stdin_none(self) -> None:
        from apm_cli.commands.update import _stdin_is_tty

        mock_sys = MagicMock()
        mock_sys.stdin = None
        with _patch("apm_cli.commands.update.sys", mock_sys):
            assert _stdin_is_tty() is False

    def test_stdin_is_tty_returns_false_when_isatty_raises_value_error(self) -> None:
        from apm_cli.commands.update import _stdin_is_tty

        mock_stdin = MagicMock()
        mock_stdin.isatty.side_effect = ValueError("closed")
        mock_sys = MagicMock()
        mock_sys.stdin = mock_stdin
        with _patch("apm_cli.commands.update.sys", mock_sys):
            assert _stdin_is_tty() is False


class TestUpdateCheckOnlyWithTarget:
    """Line 185: check_only + target emits warning about target being ignored."""

    def test_check_only_with_target_warns_about_ignore(self, runner, tmp_path) -> None:
        with runner.isolated_filesystem(temp_dir=tmp_path):
            _make_apm_yml(Path.cwd())
            with _patch("apm_cli.commands.self_update.self_update.callback") as mock_self:
                mock_self.return_value = None
                result = runner.invoke(cli, ["update", "--check", "--target", "claude"])
            # Should warn that --target is ignored
            assert result.exit_code == 0
            assert "--target" in result.output or "ignored" in result.output.lower()


class TestUpdateCIEnvironment:
    """Line 242: CI env var triggers info message."""

    def test_ci_env_triggers_info_message(self, runner, tmp_path) -> None:
        import os

        with runner.isolated_filesystem(temp_dir=tmp_path):
            _make_apm_yml(Path.cwd())

            def fake_install(_apm, **kwargs):
                from apm_cli.models.results import InstallResult

                cb = kwargs["plan_callback"]
                cb(UpdatePlan(entries=()))
                return InstallResult()

            with (
                _patch(
                    "apm_cli.commands.install._install_apm_dependencies",
                    side_effect=fake_install,
                ),
                _patch.dict(os.environ, {"CI": "true"}),
            ):
                result = runner.invoke(cli, ["update"])
            assert result.exit_code == 0, result.output
            # The CI banner should mention self-update or CLI binary
            assert "self-update" in result.output.lower() or "cli" in result.output.lower()


class TestUpdateApmYmlParseError:
    """Lines 258-260: FileNotFoundError/ValueError in apm.yml parse."""

    def test_value_error_in_parse_exits_with_error(self, runner, tmp_path) -> None:
        with runner.isolated_filesystem(temp_dir=tmp_path):
            _make_apm_yml(Path.cwd())
            with _patch(
                "apm_cli.models.apm_package.APMPackage.from_apm_yml",
                side_effect=ValueError("invalid yaml"),
            ):
                result = runner.invoke(cli, ["update"])
            assert result.exit_code == 1
            assert "apm.yml" in result.output.lower() or "parse" in result.output.lower()

    def test_file_not_found_exits_with_error(self, runner, tmp_path) -> None:
        with runner.isolated_filesystem(temp_dir=tmp_path):
            _make_apm_yml(Path.cwd())
            with _patch(
                "apm_cli.models.apm_package.APMPackage.from_apm_yml",
                side_effect=FileNotFoundError("apm.yml not found"),
            ):
                result = runner.invoke(cli, ["update"])
            assert result.exit_code == 1


class TestRevisionPinResolutionErrors:
    """Revision-pin resolution failures exit before install side effects."""

    def test_revision_pin_resolution_error_exits_1(self, runner, tmp_path) -> None:
        from apm_cli.deps.revision_pins import RevisionPinResolutionError

        with runner.isolated_filesystem(temp_dir=tmp_path):
            _make_apm_yml(Path.cwd())
            with _patch(
                "apm_cli.commands.update.resolve_revision_pin_updates",
                side_effect=RevisionPinResolutionError("Remote returned an invalid SHA"),
            ):
                result = runner.invoke(cli, ["update"])

        assert result.exit_code == 1
        assert "Remote returned an invalid SHA" in result.output

    def test_revision_pin_parse_error_has_verbose_context_without_stale_hint(
        self,
        runner,
        tmp_path,
    ) -> None:
        from apm_cli.deps.git_remote_ops import RemoteRefParseError
        from apm_cli.deps.revision_pins import RevisionPinResolutionError

        parse_error = RemoteRefParseError("Malformed git ls-remote tag output.")
        resolution_error = RevisionPinResolutionError("Malformed remote tag data for org/pkg")
        resolution_error.__cause__ = parse_error
        with runner.isolated_filesystem(temp_dir=tmp_path):
            _make_apm_yml(Path.cwd())
            with _patch(
                "apm_cli.commands.update.resolve_revision_pin_updates",
                side_effect=resolution_error,
            ):
                result = runner.invoke(cli, ["update", "--verbose"])

        assert result.exit_code == 1
        assert "Parser cause: Malformed git ls-remote tag output." in result.output
        assert "report the upstream response" in result.output
        assert "Run with --verbose" not in result.output

    def test_revision_pin_git_error_exits_1_with_verbose_hint(self, runner, tmp_path) -> None:
        from git.exc import GitCommandError

        with runner.isolated_filesystem(temp_dir=tmp_path):
            _make_apm_yml(Path.cwd())
            with _patch(
                "apm_cli.commands.update.resolve_revision_pin_updates",
                side_effect=GitCommandError("ls-remote", 128, stderr="network down"),
            ):
                result = runner.invoke(cli, ["update"])

        assert result.exit_code == 1
        assert "Failed to resolve revision pins" in result.output
        assert "Run with --verbose" in result.output


class TestUpdatePlanCallbackPaths:
    """Lines 282->286, 304-308: plan render and interactive confirm."""

    def test_plan_changes_empty_rendered_text_non_tty(self, runner, tmp_path) -> None:
        """Line 282->286: empty rendered string (no echo)."""
        with runner.isolated_filesystem(temp_dir=tmp_path):
            _make_apm_yml(Path.cwd())

            def fake_install(_apm, **kwargs):
                from apm_cli.models.results import InstallResult

                cb = kwargs["plan_callback"]
                cb(_stub_plan_with_changes())
                return InstallResult()

            with (
                _patch(
                    "apm_cli.commands.install._install_apm_dependencies",
                    side_effect=fake_install,
                ),
                _patch("apm_cli.commands.update.render_plan_text", return_value=""),
                _patch("apm_cli.commands.update._stdin_is_tty", return_value=False),
            ):
                result = runner.invoke(cli, ["update"])
            assert result.exit_code == 1  # non-TTY without --yes

    def test_plan_with_changes_confirm_yes(self, runner, tmp_path) -> None:
        """Lines 304-308: user confirms → plan proceeds."""
        with runner.isolated_filesystem(temp_dir=tmp_path):
            _make_apm_yml(Path.cwd())

            def fake_install(_apm, **kwargs):
                from apm_cli.models.results import InstallResult

                cb = kwargs["plan_callback"]
                cb(_stub_plan_with_changes())
                return InstallResult(installed_count=1)

            with (
                _patch(
                    "apm_cli.commands.install._install_apm_dependencies",
                    side_effect=fake_install,
                ),
                _patch("apm_cli.commands.update._stdin_is_tty", return_value=True),
                _patch("apm_cli.commands.update.click.confirm", return_value=True),
            ):
                result = runner.invoke(cli, ["update"])
            assert result.exit_code == 0, result.output

    def test_plan_with_changes_confirm_no(self, runner, tmp_path) -> None:
        """Lines 304-308: user declines → no changes."""
        with runner.isolated_filesystem(temp_dir=tmp_path):
            _make_apm_yml(Path.cwd())

            def fake_install(_apm, **kwargs):
                from apm_cli.models.results import InstallResult

                cb = kwargs["plan_callback"]
                cb(_stub_plan_with_changes())
                return InstallResult()

            with (
                _patch(
                    "apm_cli.commands.install._install_apm_dependencies",
                    side_effect=fake_install,
                ),
                _patch("apm_cli.commands.update._stdin_is_tty", return_value=True),
                _patch("apm_cli.commands.update.click.confirm", return_value=False),
            ):
                result = runner.invoke(cli, ["update"])
            assert result.exit_code == 0, result.output
            assert "no changes" in result.output.lower()


class TestUpdateErrorHandling:
    """Lines 321-339: exception handling in _run_dep_update."""

    def test_frozen_install_error_exits(self, runner, tmp_path) -> None:
        """Lines 321-324: FrozenInstallError shows reasons and exits 1."""
        from apm_cli.install.errors import FrozenInstallError

        with runner.isolated_filesystem(temp_dir=tmp_path):
            _make_apm_yml(Path.cwd())
            err = FrozenInstallError("frozen", reasons=["reason1"])
            with _patch(
                "apm_cli.commands.install._install_apm_dependencies",
                side_effect=err,
            ):
                result = runner.invoke(cli, ["update", "--yes"])
            assert result.exit_code == 1
            assert "frozen" in result.output.lower()

    def test_authentication_error_with_context(self, runner, tmp_path) -> None:
        """Lines 326-329: AuthenticationError with diagnostic_context."""
        from apm_cli.install.errors import AuthenticationError

        with runner.isolated_filesystem(temp_dir=tmp_path):
            _make_apm_yml(Path.cwd())
            err = AuthenticationError("auth failed")
            err.diagnostic_context = "check your token"
            with _patch(
                "apm_cli.commands.install._install_apm_dependencies",
                side_effect=err,
            ):
                result = runner.invoke(cli, ["update", "--yes"])
            assert result.exit_code == 1

    def test_authentication_error_without_context(self, runner, tmp_path) -> None:
        """Lines 326-329: AuthenticationError without diagnostic_context."""
        from apm_cli.install.errors import AuthenticationError

        with runner.isolated_filesystem(temp_dir=tmp_path):
            _make_apm_yml(Path.cwd())
            err = AuthenticationError("auth error")
            with _patch(
                "apm_cli.commands.install._install_apm_dependencies",
                side_effect=err,
            ):
                result = runner.invoke(cli, ["update", "--yes"])
            assert result.exit_code == 1

    def test_direct_dependency_error_exits(self, runner, tmp_path) -> None:
        """Lines 331-332: DirectDependencyError."""
        from apm_cli.install.errors import DirectDependencyError

        with runner.isolated_filesystem(temp_dir=tmp_path):
            _make_apm_yml(Path.cwd())
            with _patch(
                "apm_cli.commands.install._install_apm_dependencies",
                side_effect=DirectDependencyError("dep error"),
            ):
                result = runner.invoke(cli, ["update", "--yes"])
            assert result.exit_code == 1

    def test_policy_violation_error_exits(self, runner, tmp_path) -> None:
        """Lines 331-332: PolicyViolationError."""
        from apm_cli.install.errors import PolicyViolationError

        with runner.isolated_filesystem(temp_dir=tmp_path):
            _make_apm_yml(Path.cwd())
            with _patch(
                "apm_cli.commands.install._install_apm_dependencies",
                side_effect=PolicyViolationError("policy violation"),
            ):
                result = runner.invoke(cli, ["update", "--yes"])
            assert result.exit_code == 1

    def test_usage_error_propagates(self, runner, tmp_path) -> None:
        """Line 334: click.UsageError is re-raised (exit code 2)."""
        with runner.isolated_filesystem(temp_dir=tmp_path):
            _make_apm_yml(Path.cwd())
            with _patch(
                "apm_cli.commands.install._install_apm_dependencies",
                side_effect=click.UsageError("bad usage"),
            ):
                result = runner.invoke(cli, ["update", "--yes"])
            assert result.exit_code == 2

    def test_generic_exception_exits_with_error(self, runner, tmp_path) -> None:
        """Lines 336-339: generic Exception shows error message."""
        with runner.isolated_filesystem(temp_dir=tmp_path):
            _make_apm_yml(Path.cwd())
            with _patch(
                "apm_cli.commands.install._install_apm_dependencies",
                side_effect=RuntimeError("unexpected error"),
            ):
                result = runner.invoke(cli, ["update", "--yes"])
            assert result.exit_code == 1
            assert "error" in result.output.lower()

    def test_generic_exception_verbose_no_hint(self, runner, tmp_path) -> None:
        """Lines 337-338: with --verbose, no 'run with --verbose' hint shown."""
        with runner.isolated_filesystem(temp_dir=tmp_path):
            _make_apm_yml(Path.cwd())
            with _patch(
                "apm_cli.commands.install._install_apm_dependencies",
                side_effect=RuntimeError("boom"),
            ):
                result = runner.invoke(cli, ["update", "--yes", "--verbose"])
            assert result.exit_code == 1


class TestUpdatePlanStatePaths:
    """Lines 343, 350: plan_state post-install checks."""

    def test_plan_none_returns_early_no_success_message(self, runner, tmp_path) -> None:
        """Line 343: plan is None → return without emitting success."""
        with runner.isolated_filesystem(temp_dir=tmp_path):
            _make_apm_yml(Path.cwd())

            def fake_install(_apm, **kwargs):
                from apm_cli.models.results import InstallResult

                # Never call plan_callback → plan stays None
                return InstallResult()

            with _patch(
                "apm_cli.commands.install._install_apm_dependencies",
                side_effect=fake_install,
            ):
                result = runner.invoke(cli, ["update", "--yes"])
            assert result.exit_code == 0, result.output
            # Without plan_callback being invoked, no "Updated" or "applied" lines
            assert "updated" not in result.output.lower() or "refreshes" in result.output.lower()

    def test_proceeded_zero_installed_reports_no_dependency_changes(self, runner, tmp_path) -> None:
        """Line 350: proceeded=True but installed_count=0 reports the no-op outcome."""
        with runner.isolated_filesystem(temp_dir=tmp_path):
            _make_apm_yml(Path.cwd())

            def fake_install(_apm, **kwargs):
                from apm_cli.models.results import InstallResult

                cb = kwargs["plan_callback"]
                cb(_stub_plan_with_changes())
                return InstallResult(installed_count=0)

            with (
                _patch(
                    "apm_cli.commands.install._install_apm_dependencies",
                    side_effect=fake_install,
                ),
                _patch("apm_cli.commands.update._stdin_is_tty", return_value=True),
                _patch("apm_cli.commands.update.click.confirm", return_value=True),
            ):
                result = runner.invoke(cli, ["update"])
            assert result.exit_code == 0, result.output
            assert "no dependency changes were applied" in result.output.lower()

    def test_summary_reports_plan_changed_count_not_install_count(self, runner, tmp_path) -> None:
        """Summary reflects the plan's changed count, not the re-materialized tree.

        Regression: a single-dep change in a multi-dep tree printed "Updated 3
        APM dependencies" (installed_count, the whole tree) -- contradicting the
        plan's "1 updated" line. The summary must report the changed count.
        """
        with runner.isolated_filesystem(temp_dir=tmp_path):
            _make_apm_yml(Path.cwd())

            def fake_install(_apm, **kwargs):
                from apm_cli.models.results import InstallResult

                plan = UpdatePlan(
                    entries=(
                        PlanEntry(
                            dep_key="o/r",
                            action="update",
                            display_name="o/r",
                            old_resolved_ref="1.1.0",
                            new_resolved_ref="1.3.0",
                        ),
                        PlanEntry(
                            dep_key="o/t1",
                            action="unchanged",
                            display_name="o/t1",
                            old_resolved_ref="1.0.0",
                            new_resolved_ref="1.0.0",
                        ),
                        PlanEntry(
                            dep_key="o/t2",
                            action="unchanged",
                            display_name="o/t2",
                            old_resolved_ref="1.0.0",
                            new_resolved_ref="1.0.0",
                        ),
                    )
                )
                kwargs["plan_callback"](plan)
                # Whole 3-dep tree re-materialized, but only one changed.
                return InstallResult(installed_count=3)

            with (
                _patch(
                    "apm_cli.commands.install._install_apm_dependencies",
                    side_effect=fake_install,
                ),
                _patch("apm_cli.commands.update._stdin_is_tty", return_value=True),
                _patch("apm_cli.commands.update.click.confirm", return_value=True),
            ):
                result = runner.invoke(cli, ["update"])
            assert result.exit_code == 0, result.output
            assert "Updated 1 APM dependency." in result.output
            assert "Updated 3" not in result.output


# -----------------------------------------------------------------------------
# apm update -- superset flags from issue #1525:
# [PACKAGES]... / --force / --parallel-downloads / -g
# -----------------------------------------------------------------------------


def _capturing_install(captured: dict, *, installed_count: int = 0):
    """Build a fake _install_apm_dependencies that records kwargs.

    Drives the plan_callback with an empty (no-change) plan so the command
    completes the happy path without prompting.
    """

    def fake_install(_apm, **kwargs):
        from apm_cli.models.results import InstallResult

        captured.update(kwargs)
        kwargs["plan_callback"](UpdatePlan(entries=()))
        return InstallResult(installed_count=installed_count)

    return fake_install


class TestUpdatePerPackage:
    def test_packages_forwarded_as_only_packages(self, runner, tmp_path):
        with runner.isolated_filesystem(temp_dir=tmp_path):
            _make_apm_yml(Path.cwd())
            captured: dict = {}
            with patch(
                "apm_cli.commands.install._install_apm_dependencies",
                side_effect=_capturing_install(captured),
            ):
                result = runner.invoke(cli, ["update", "microsoft/apm"])
            assert result.exit_code == 0, result.output
            assert captured["only_packages"] == ["microsoft/apm"]

    def test_no_packages_forwards_none(self, runner, tmp_path):
        with runner.isolated_filesystem(temp_dir=tmp_path):
            _make_apm_yml(Path.cwd())
            captured: dict = {}
            with patch(
                "apm_cli.commands.install._install_apm_dependencies",
                side_effect=_capturing_install(captured),
            ):
                result = runner.invoke(cli, ["update"])
            assert result.exit_code == 0, result.output
            assert captured["only_packages"] is None

    def test_unknown_package_exits_1_without_installing(self, runner, tmp_path):
        with runner.isolated_filesystem(temp_dir=tmp_path):
            _make_apm_yml(Path.cwd())
            engine = MagicMock()
            with patch("apm_cli.commands.install._install_apm_dependencies", engine):
                result = runner.invoke(cli, ["update", "no/such-pkg"])
            assert result.exit_code == 1
            assert "not found in apm.yml" in result.output
            assert "Available:" in result.output
            engine.assert_not_called()


class TestUpdateForceAndParallel:
    def test_force_forwarded(self, runner, tmp_path):
        with runner.isolated_filesystem(temp_dir=tmp_path):
            _make_apm_yml(Path.cwd())
            captured: dict = {}
            with patch(
                "apm_cli.commands.install._install_apm_dependencies",
                side_effect=_capturing_install(captured),
            ):
                result = runner.invoke(cli, ["update", "--force"])
            assert result.exit_code == 0, result.output
            assert captured["force"] is True

    def test_parallel_downloads_forwarded(self, runner, tmp_path):
        with runner.isolated_filesystem(temp_dir=tmp_path):
            _make_apm_yml(Path.cwd())
            captured: dict = {}
            with patch(
                "apm_cli.commands.install._install_apm_dependencies",
                side_effect=_capturing_install(captured),
            ):
                result = runner.invoke(cli, ["update", "--parallel-downloads", "0"])
            assert result.exit_code == 0, result.output
            assert captured["parallel_downloads"] == 0


class TestUpdateLegacySkillPaths:
    """``apm update`` keeps a per-client skill layout like ``apm deps update`` (#3841)."""

    @pytest.mark.parametrize(
        ("args", "env", "expected"),
        [
            (["update", "--legacy-skill-paths"], {}, True),
            (["update"], {"APM_LEGACY_SKILL_PATHS": "1"}, True),
            (["update"], {"APM_LEGACY_SKILL_PATHS": ""}, False),
        ],
    )
    def test_legacy_skill_paths_forwarded(self, runner, tmp_path, args, env, expected):
        with runner.isolated_filesystem(temp_dir=tmp_path):
            _make_apm_yml(Path.cwd())
            captured: dict = {}
            with patch(
                "apm_cli.commands.install._install_apm_dependencies",
                side_effect=_capturing_install(captured),
            ):
                result = runner.invoke(cli, args, env=env)
            assert result.exit_code == 0, result.output
            assert captured["legacy_skill_paths"] is expected


class TestUpdateGlobalScope:
    def test_global_flag_uses_user_scope(self, runner, tmp_path):
        from apm_cli.core.scope import InstallScope

        with runner.isolated_filesystem(temp_dir=tmp_path):
            user_apm = Path.cwd() / "user_apm"
            user_apm.mkdir()
            _make_apm_yml(user_apm)
            captured: dict = {}
            with (
                patch("apm_cli.core.scope.get_apm_dir", return_value=user_apm),
                patch(
                    "apm_cli.commands.install._install_apm_dependencies",
                    side_effect=_capturing_install(captured),
                ),
            ):
                result = runner.invoke(cli, ["update", "-g"])
            assert result.exit_code == 0, result.output
            assert captured["scope"] == InstallScope.USER

    def test_global_flag_missing_user_manifest_exits_1(self, runner, tmp_path):
        with runner.isolated_filesystem(temp_dir=tmp_path):
            user_apm = Path.cwd() / "user_apm"  # intentionally not created
            engine = MagicMock()
            with (
                patch("apm_cli.core.scope.get_apm_dir", return_value=user_apm),
                patch("apm_cli.commands.install._install_apm_dependencies", engine),
            ):
                result = runner.invoke(cli, ["update", "-g"])
            assert result.exit_code == 1
            assert "No apm.yml found" in result.output
            engine.assert_not_called()


class TestResolveRequestedPackages:
    """Direct unit tests for the shared package-token resolver."""

    @staticmethod
    def _dep(repo_url, *, unique_key=None, display=None, alias=None):
        dep = MagicMock()
        dep.repo_url = repo_url
        dep.alias = alias
        dep.get_unique_key.return_value = unique_key or repo_url
        dep.get_display_name.return_value = display or repo_url
        return dep

    def test_empty_returns_none(self):
        from apm_cli.commands._helpers import resolve_requested_packages

        assert resolve_requested_packages((), [self._dep("org/a")]) is None

    def test_short_name_maps_to_canonical(self):
        from apm_cli.commands._helpers import resolve_requested_packages

        deps = [self._dep("owner/compliance-rules")]
        assert resolve_requested_packages(("compliance-rules",), deps) == ["owner/compliance-rules"]

    def test_dedup_preserves_order(self):
        from apm_cli.commands._helpers import resolve_requested_packages

        deps = [self._dep("org/a"), self._dep("org/b")]
        assert resolve_requested_packages(("org/b", "org/a", "org/b"), deps) == ["org/b", "org/a"]

    def test_unknown_token_raises(self):
        from apm_cli.commands._helpers import UnknownPackageError, resolve_requested_packages

        with pytest.raises(UnknownPackageError) as exc:
            resolve_requested_packages(("nope",), [self._dep("org/a")])
        assert exc.value.token == "nope"
        assert "org/a" in exc.value.available

    def test_alias_maps_to_canonical(self):
        from apm_cli.commands._helpers import resolve_requested_packages

        deps = [self._dep("org/compliance-rules", alias="my-rules")]
        assert resolve_requested_packages(("my-rules",), deps) == ["org/compliance-rules"]


@pytest.mark.parametrize("changed", [0, 1], ids=["revision-pin-only", "with-dependency-change"])
def test_a_revision_pin_summary_still_reports_an_unsaved_pin_repair(changed: int, capsys) -> None:
    """Every outcome line reports what the pin repairs did (#5243)."""
    from apm_cli.commands.update import _render_update_completion_summary, _UpdateRunState
    from apm_cli.marketplace.version_pins import StagedPinRepair, open_ref_pin_stage

    open_ref_pin_stage().discard()  # no commit saved anything
    repair = StagedPinRepair("mkt", "plug", "", "v1")
    logger = MagicMock()

    _render_update_completion_summary(
        installed=changed,
        changed=changed,
        revision_pin_updates=[object()],
        plan_state=_UpdateRunState(pin_repairs=(repair,)),
        exec_reconcile_required=False,
        restored_provenance=False,
        logger=logger,
    )

    output = " ".join(capsys.readouterr().out.split())
    assert "revision pin" in output, output
    assert "Could not save 1 marketplace ref pin repair" in output, output


def test_json_update_reports_an_unexpected_failure_as_one_document(tmp_path, monkeypatch):
    """#2070: an exception inside the flow still yields one update-failed document."""
    import json

    (tmp_path / "apm.yml").write_text("name: demo\nversion: 1.0.0\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    def boom(**_kwargs):
        raise RuntimeError("exploded at https://u:tok@h.example/x")

    with _patch("apm_cli.commands.update._run_dep_update", boom):
        result = CliRunner().invoke(cli, ["update", "--yes", "--format", "json"])

    assert result.exit_code == 1, result.output
    doc = json.loads(result.stdout)
    assert doc["ok"] is False and doc["errors"][0]["code"] == "update-failed"
    assert "tok" not in result.stdout


def test_json_update_refuses_check_in_user_scope_too(tmp_path, monkeypatch):
    """#2070: -g --check never applies in JSON output."""
    import json

    def never(**_kwargs):
        raise AssertionError("the update flow must not run")

    with _patch("apm_cli.commands.update._run_dep_update", never):
        result = CliRunner().invoke(cli, ["update", "-g", "--check", "--yes", "-f", "json"])

    assert result.exit_code == 1, result.output
    assert json.loads(result.stdout)["errors"][0]["code"] == "self-update-forward-refused"


def test_json_update_reports_a_click_refusal_and_never_prompts(tmp_path, monkeypatch):
    """#2070: a ClickException refusal is a document; every prompt site sees non-interactive."""
    import json
    import os

    (tmp_path / "apm.yml").write_text("name: demo\nversion: 1.0.0\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("APM_NON_INTERACTIVE", raising=False)
    seen = {}

    def refuse(**_kwargs):
        seen["non_interactive"] = os.environ.get("APM_NON_INTERACTIVE")
        raise click.ClickException("unsupported host_type 'sekret-host-7f3a' in apm.lock.yaml")

    with _patch("apm_cli.commands.update._run_dep_update", refuse):
        result = CliRunner().invoke(cli, ["update", "--yes", "-f", "json"])

    assert result.exit_code == 1, result.output
    doc = json.loads(result.stdout)
    assert doc["errors"][0]["code"] == "update-failed"
    assert doc["errors"][0]["message"] == "apm update failed (ClickException)"
    assert "sekret-host-7f3a" not in result.stdout
    assert seen["non_interactive"] == "1"
    assert "APM_NON_INTERACTIVE" not in os.environ


@pytest.mark.parametrize("error", [click.ClickException, RuntimeError])
def test_json_update_failure_outside_the_flow_never_echoes_exception_text(
    tmp_path, monkeypatch, error
):
    """#2070: a failure before the flow runs names only its class in the JSON document."""
    import json

    (tmp_path / "apm.yml").write_text("name: demo\nversion: 1.0.0\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    def boom(*_args, **_kwargs):
        raise error("lockfile value sekret-outer-7f3a")

    with _patch("apm_cli.commands._update_json._resolve_scope", boom):
        result = CliRunner().invoke(cli, ["update", "--yes", "-f", "json"])

    assert result.exit_code == 1, result.output
    doc = json.loads(result.stdout)
    assert doc["errors"][0]["message"] == f"apm update failed ({error.__name__})"
    assert "sekret-outer-7f3a" not in result.stdout


_ERROR_DETAIL = (
    "ghp_" + "Zq9" * 12,
    "https://x-access-token:zqfake@github.com/acme/x.git",
    "/home/Zq Alice Smith/Client Qx/zqtool",
)


@pytest.mark.parametrize("error", [click.ClickException, RuntimeError])
@pytest.mark.parametrize(
    "target",
    ["apm_cli.commands.update._run_dep_update", "apm_cli.commands._update_json._resolve_scope"],
    ids=["in-flow", "before-flow"],
)
def test_update_json_errors_use_the_shared_safe_formatter(tmp_path, monkeypatch, target, error):
    """#2070: a handled ``apm update -f json`` error is printed to stderr by the shared
    formatter (its class only), so none of the exception's own text reaches either stream."""
    import json

    (tmp_path / "apm.yml").write_text("name: demo\nversion: 1.0.0\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    def refuse(*_args, **_kwargs):
        raise error("cannot use " + " and ".join(_ERROR_DETAIL))

    with _patch(target, refuse):
        result = CliRunner().invoke(cli, ["update", "--yes", "-f", "json"])

    assert result.exit_code == 1, result.output
    assert json.loads(result.stdout)["errors"][0]["message"].startswith("apm update failed")
    assert f"[x] apm update failed ({error.__name__})" in result.stderr
    for detail in (*_ERROR_DETAIL, "Zq9Zq9", "zqfake", "Smith", "Qx", "zqtool"):
        assert detail not in result.stdout, result.stdout
        assert detail not in result.stderr, result.stderr


def test_json_update_reports_a_busy_lifecycle_lock_as_one_document(tmp_path, monkeypatch):
    """#2070: a contended lifecycle lock under -f json is one update-failed document.

    The real waiting notice and busy error run; only the lock I/O times out.
    """
    import json

    import filelock

    home = tmp_path / "home"
    project = tmp_path / "project"
    home.mkdir()
    project.mkdir()
    (project / "apm.yml").write_text("name: demo\nversion: 1.0.0\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("APM_HOME", str(home / ".apm"))
    monkeypatch.chdir(project)

    def held(self, *args, **kwargs):
        raise filelock.Timeout(self.lock_file)

    monkeypatch.setattr(filelock.FileLock, "acquire", held)
    result = CliRunner().invoke(cli, ["update", "--yes", "-f", "json"])

    assert result.exit_code == 1, result.output
    doc = json.loads(result.stdout)
    assert doc["ok"] is False and doc["errors"][0]["code"] == "update-failed"
    assert doc["errors"][0]["message"] == "apm update failed (LifecycleBusyError)"
    assert "[x] apm update failed (LifecycleBusyError)" in result.stderr
    assert "waiting up to" in result.stderr


def test_json_update_keeps_stray_stdout_before_the_run_off_the_document(tmp_path, monkeypatch):
    """#2070: anything printed before the JSON run (inside the lock) goes to stderr."""
    import json

    from apm_cli.commands import update as update_module

    (tmp_path / "apm.yml").write_text("name: demo\nversion: 1.0.0\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    discover = update_module.discover_project_manifest

    def noisy_discover(*args, **kwargs):
        print("stray notice")
        return discover(*args, **kwargs)

    monkeypatch.setattr(update_module, "discover_project_manifest", noisy_discover)
    result = CliRunner().invoke(cli, ["update", "--dry-run", "-f", "json"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["command"] == "update"
    assert "stray notice" in result.stderr


_PLACEHOLDER_PREVIEW = ["apm", "update", "<packages>", "--dry-run", "--format", "json"]


@pytest.mark.parametrize(
    ("selection", "printed"),
    [
        (
            ["acme/release-kit", "acme/tools"],
            ["apm", "update", "acme/release-kit", "acme/tools", "--dry-run", "--format", "json"],
        ),
        ([], ["apm", "update", "--dry-run", "--format", "json"]),
        (
            ["acme/release-kit"],
            ["apm", "update", "acme/release-kit", "--dry-run", "--format", "json"],
        ),
        # A word any shell would expand or split is never printed, on any OS, and is
        # never dropped either: the preview names a <packages> placeholder. The old
        # pin printed the bare form, whose "add --yes to apply" step updates EVERY
        # dependency when the user named one (#6923 Copilot, a destructive widening).
        (["acme/kit$HOME"], _PLACEHOLDER_PREVIEW),
        (["acme/kit`x"], _PLACEHOLDER_PREVIEW),
        (["acme/release-kit", "acme/my kit"], _PLACEHOLDER_PREVIEW),
        # A local path the JSON sanitizer would mask as [local-path] is never printed.
        (["/work/local-kit"], _PLACEHOLDER_PREVIEW),
        (["C:/work/local-kit"], _PLACEHOLDER_PREVIEW),
        # An option-like operand keeps the "--" that made it an operand, so the
        # preview runs as printed instead of failing as an unknown option.
        (["--", "-weird"], ["apm", "update", "--dry-run", "--format", "json", "--", "-weird"]),
        (
            ["--", "acme/kit", "-weird"],
            ["apm", "update", "--dry-run", "--format", "json", "--", "acme/kit", "-weird"],
        ),
    ],
    ids=[
        "two-packages",
        "no-selection",
        "one-owner-repo",
        "dollar-names-a-placeholder",
        "backtick-names-a-placeholder",
        "space-names-a-placeholder",
        "absolute-posix-path-names-a-placeholder",
        "absolute-windows-path-names-a-placeholder",
        "option-like-operand-keeps-double-dash",
        "mixed-selection-keeps-double-dash",
    ],
)
def test_a_json_update_outside_a_project_prints_its_own_selection(
    tmp_path, monkeypatch, selection, printed
):
    """The no-project refusal's preview keeps the packages the user named, word for
    word, or names a placeholder; it never widens to every dependency (#6923)."""
    import json
    import re
    import shlex

    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.chdir(outside)

    def preview(argv: list[str]) -> list[str]:
        result = CliRunner().invoke(cli, argv)
        assert result.exit_code == 1, result.output
        error = json.loads(result.stdout)["errors"][0]
        assert error["code"] == "project-scope-required"
        command = re.search(r"run '(apm update[^']*)' to preview", error["message"])
        assert command is not None, error["message"]
        assert not set('"$`') & set(error["message"])
        assert "[local-path]" not in error["message"]
        # Following the apply step must apply: it drops --dry-run, it does not keep it.
        assert error["message"].endswith("then remove --dry-run and add --yes to apply."), error
        return shlex.split(command.group(1))

    shown = preview(["update", "--dry-run", "--format", "json", *selection])
    assert shown == printed
    # Run as printed, the preview selects what the user selected: it prints itself.
    assert preview(shown[1:]) == printed
