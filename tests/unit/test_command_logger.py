"""Unit tests for CommandLogger, InstallLogger, and _ValidationOutcome."""

from unittest.mock import MagicMock, call, patch

import pytest

from apm_cli.core.command_logger import (
    CommandLogger,
    InstallDisposition,
    InstallLogger,
    _ValidationOutcome,
)
from apm_cli.core.remediation import DRY_RUN_INCOMPLETE
from apm_cli.integration.cleanup import CleanupResult


class TestValidationOutcome:
    def test_all_failed(self):
        outcome = _ValidationOutcome(valid=[], invalid=[("pkg", "not found")])
        assert outcome.all_failed is True
        assert outcome.has_failures is True

    def test_partial_failure(self):
        outcome = _ValidationOutcome(
            valid=[("pkg1", False)],
            invalid=[("pkg2", "not found")],
        )
        assert outcome.all_failed is False
        assert outcome.has_failures is True

    def test_all_valid(self):
        outcome = _ValidationOutcome(
            valid=[("pkg1", False), ("pkg2", True)],
            invalid=[],
        )
        assert outcome.all_failed is False
        assert outcome.has_failures is False

    def test_new_packages(self):
        outcome = _ValidationOutcome(
            valid=[("pkg1", False), ("pkg2", True), ("pkg3", False)],
            invalid=[],
        )
        new = outcome.new_packages
        assert len(new) == 2
        assert ("pkg1", False) in new
        assert ("pkg3", False) in new

    def test_empty(self):
        outcome = _ValidationOutcome(valid=[], invalid=[])
        assert outcome.all_failed is False
        assert outcome.has_failures is False


class TestCommandLogger:
    @patch("apm_cli.core.command_logger._rich_info")
    def test_start(self, mock_info):
        logger = CommandLogger("test")
        logger.start("Starting operation...")
        mock_info.assert_called_once_with("Starting operation...", symbol="running")

    @patch("apm_cli.core.command_logger._rich_info")
    def test_targets_are_announced_once_per_command(self, mock_info):
        logger = CommandLogger("install")
        logger.announce_targets("Targets: claude, copilot  (source: apm.yml)")
        logger.announce_targets("Targets: copilot  (source: apm.yml)")
        mock_info.assert_called_once_with(
            "Targets: claude, copilot  (source: apm.yml)", symbol="info"
        )

    @patch("apm_cli.core.command_logger._rich_success")
    def test_success(self, mock_success):
        logger = CommandLogger("test")
        logger.success("Done!")
        mock_success.assert_called_once_with("Done!", symbol="sparkles")

    @patch("apm_cli.core.command_logger._rich_error")
    def test_error(self, mock_error):
        logger = CommandLogger("test")
        logger.error("Failed!")
        mock_error.assert_called_once_with("Failed!", symbol="error")

    @patch("apm_cli.core.command_logger._rich_echo")
    def test_error_detail_is_always_visible(self, mock_echo):
        logger = CommandLogger("test")
        logger.error_detail("Try: az login")
        mock_echo.assert_called_once_with("Try: az login", err=True)

    @patch("apm_cli.core.command_logger._rich_echo")
    def test_error_detail_under_an_info_lead_stays_on_stdout(self, mock_echo):
        """A detail follows its lead: info lead, stdout detail (#6986)."""
        logger = CommandLogger("test")
        logger.error_detail("  .claude/skills/x/SKILL.md", err=False)
        mock_echo.assert_called_once_with("  .claude/skills/x/SKILL.md", err=False)

    @patch("apm_cli.core.command_logger._rich_echo")
    def test_error_tip_moves_with_its_error_to_stderr(self, mock_echo):
        logger = CommandLogger("test")
        logger.error_tip("Tip: run 'apm install --no-frozen'")
        mock_echo.assert_called_once_with(
            "Tip: run 'apm install --no-frozen'", color="blue", symbol="info", err=True
        )

    @patch("apm_cli.core.command_logger._rich_echo")
    @patch("apm_cli.core.command_logger._rich_info")
    def test_kept_overwrites_header_and_list_share_stdout(self, mock_info, mock_echo):
        """The info header and its file list stay on one stream (#6986)."""
        InstallLogger().kept_overwrites(1, [".claude/skills/x/SKILL.md"])
        mock_info.assert_called_once_with(
            "This install wrote 1 file(s), recorded in apm.lock.yaml:", symbol="info"
        )
        mock_echo.assert_called_once_with("  .claude/skills/x/SKILL.md", err=False)

    @patch("apm_cli.core.command_logger._rich_echo")
    @patch("apm_cli.core.command_logger._rich_info")
    @patch("apm_cli.core.command_logger._rich_warning")
    def test_failed_install_residue_warning_and_list_share_stdout(
        self, mock_warning, mock_info, mock_echo
    ):
        """The warning header and its file list stay on one stream (#6986)."""
        from apm_cli.install.failure_residue import FailedInstallResidue

        residue = FailedInstallResidue(
            files=(".claude/skills/x/SKILL.md",), entries=(), user_scope=False
        )
        InstallLogger().failed_install_residue(residue)
        mock_warning.assert_called_once_with(
            "This failed install left 1 native target file on disk "
            "that apm.lock.yaml does not track:",
            symbol="warning",
        )
        mock_echo.assert_called_once_with("  .claude/skills/x/SKILL.md", err=False)

    @patch("apm_cli.core.command_logger._rich_info")
    @patch("apm_cli.core.command_logger._rich_error")
    def test_exception_adds_verbose_hint_when_details_are_hidden(self, mock_error, mock_info):
        logger = CommandLogger("test", verbose=False)
        logger.exception("Failed!")
        mock_error.assert_called_once_with("Failed!", symbol="error")
        mock_info.assert_called_once_with(
            "Run with --verbose for detailed diagnostics",
            symbol="info",
        )

    @patch("apm_cli.core.command_logger._rich_info")
    @patch("apm_cli.core.command_logger._rich_error")
    def test_exception_omits_verbose_hint_when_verbose(self, mock_error, mock_info):
        logger = CommandLogger("test", verbose=True)
        logger.exception("Failed!")
        mock_error.assert_called_once_with("Failed!", symbol="error")
        mock_info.assert_not_called()

    @patch("apm_cli.core.command_logger._rich_warning")
    def test_warning(self, mock_warning):
        logger = CommandLogger("test")
        logger.warning("Careful!")
        mock_warning.assert_called_once_with("Careful!", symbol="warning")

    @patch("apm_cli.core.command_logger._rich_echo")
    def test_verbose_detail_when_verbose(self, mock_echo):
        logger = CommandLogger("test", verbose=True)
        logger.verbose_detail("Some detail")
        mock_echo.assert_called_once_with("Some detail", color="dim")

    @patch("apm_cli.core.command_logger._rich_echo")
    def test_verbose_detail_when_not_verbose(self, mock_echo):
        logger = CommandLogger("test", verbose=False)
        logger.verbose_detail("Some detail")
        mock_echo.assert_not_called()

    def test_should_execute_default(self):
        logger = CommandLogger("test")
        assert logger.should_execute is True

    def test_should_execute_dry_run(self):
        logger = CommandLogger("test", dry_run=True)
        assert logger.should_execute is False

    def test_diagnostics_lazy_init(self):
        logger = CommandLogger("test")
        assert logger._diagnostics is None
        diag = logger.diagnostics
        assert diag is not None
        assert logger.diagnostics is diag  # Same instance

    def test_diagnostics_verbose_propagated(self):
        logger = CommandLogger("test", verbose=True)
        assert logger.diagnostics.verbose is True

    @patch("apm_cli.core.command_logger._rich_echo")
    def test_auth_step_verbose(self, mock_echo):
        logger = CommandLogger("test", verbose=True)
        logger.auth_step("Trying GITHUB_APM_PAT", success=True, detail="found")
        mock_echo.assert_called_once()
        call_args = mock_echo.call_args
        assert "GITHUB_APM_PAT" in call_args[0][0]
        assert call_args[1].get("symbol") == "check"

    @patch("apm_cli.core.command_logger._rich_echo")
    def test_auth_step_not_verbose(self, mock_echo):
        logger = CommandLogger("test", verbose=False)
        logger.auth_step("Trying GITHUB_APM_PAT", success=True)
        mock_echo.assert_not_called()

    @patch("apm_cli.core.command_logger._rich_echo")
    def test_auth_resolved_with_token(self, mock_echo):
        logger = CommandLogger("test", verbose=True)
        mock_ctx = MagicMock()
        mock_ctx.source = "GITHUB_APM_PAT"
        mock_ctx.token_type = "fine-grained"
        mock_ctx.token = "some-token"
        logger.auth_resolved(mock_ctx)
        mock_echo.assert_called_once()
        assert "GITHUB_APM_PAT" in mock_echo.call_args[0][0]

    @patch("apm_cli.core.command_logger._rich_echo")
    def test_auth_resolved_no_token(self, mock_echo):
        logger = CommandLogger("test", verbose=True)
        mock_ctx = MagicMock()
        mock_ctx.token = None
        logger.auth_resolved(mock_ctx)
        mock_echo.assert_called_once()
        assert "no credentials" in mock_echo.call_args[0][0]

    @patch("apm_cli.core.command_logger._rich_echo")
    def test_auth_resolved_not_verbose(self, mock_echo):
        logger = CommandLogger("test", verbose=False)
        mock_ctx = MagicMock()
        mock_ctx.token = "tok"
        logger.auth_resolved(mock_ctx)
        mock_echo.assert_not_called()

    def test_render_summary_no_diagnostics(self):
        """render_summary with no diagnostics should not crash."""
        logger = CommandLogger("test")
        logger.render_summary()  # No-op, no diagnostics

    @patch("apm_cli.core.command_logger._rich_info")
    def test_progress(self, mock_info):
        logger = CommandLogger("test")
        logger.progress("Processing 3 files...")
        mock_info.assert_called_once_with("Processing 3 files...", symbol="info")

    @pytest.mark.parametrize("verbose", [False, True])
    @pytest.mark.parametrize(
        ("deleted", "directories", "user_scope", "header", "listed"),
        [
            (["a.md"], [], False, "Cleaned 1 stale deployed file", ["a.md"]),
            (["a.md", "b.md"], [], False, "Cleaned 2 stale deployed files", ["a.md", "b.md"]),
            (
                [".claude/skills/s/SKILL.md", ".claude/skills/s", ".claude/rules/r.md"],
                [".claude/skills/s"],
                False,
                "Cleaned 2 stale deployed paths",
                [".claude/rules/r.md", ".claude/skills/s/"],
            ),
            (
                [".agents/skills/s"],
                [".agents/skills/s"],
                True,
                "Cleaned 1 stale deployed path",
                ["~/.agents/skills/s/"],
            ),
        ],
        ids=["one-file", "two-files", "directory-folds-members", "user-scope"],
    )
    @patch("apm_cli.core.command_logger._rich_info")
    def test_stale_cleanup_names_each_removed_path(
        self, mock_info, deleted, directories, user_scope, header, listed, verbose
    ):
        logger = CommandLogger("test", verbose=verbose)
        cleanup = CleanupResult(
            deleted=deleted, deleted_directories=directories, user_scope=user_scope
        )
        assert logger.stale_cleanup("/home/user/local-agent", cleanup) == len(listed)
        assert mock_info.call_args_list == [
            call(f"{header} for _local/local-agent:", symbol="info"),
            *(call(f"  - {path}", soft_wrap=True) for path in listed),
        ]

    @pytest.mark.parametrize(
        ("dep_key", "label"),
        [
            ("C:\\Users\\me\\local-agent", "_local/local-agent"),
            ("~/pkgs/local-agent", "_local/local-agent"),
            ("owner/repo", "owner/repo"),
            ("<local .apm/>", "<local .apm/>"),
        ],
    )
    @patch("apm_cli.core.command_logger._rich_info")
    def test_stale_cleanup_never_prints_machine_paths(self, mock_info, dep_key, label):
        CommandLogger("test").stale_cleanup(dep_key, CleanupResult(deleted=["a.md", "b.md"]))
        assert mock_info.call_args_list[0] == call(
            f"Cleaned 2 stale deployed files for {label}:", symbol="info"
        )

    @patch("apm_cli.core.command_logger._rich_info")
    def test_stale_cleanup_without_deletions_is_silent(self, mock_info):
        logger = CommandLogger("test")
        assert logger.stale_cleanup("/home/user/local-agent", CleanupResult()) == 0
        mock_info.assert_not_called()

    @patch("apm_cli.core.command_logger._rich_info")
    def test_dry_run_notice(self, mock_info):
        logger = CommandLogger("test", dry_run=True)
        logger.dry_run_notice("Would compile 3 files")
        mock_info.assert_called_once_with("[dry-run] Would compile 3 files", symbol="info")

    @patch("apm_cli.core.command_logger._rich_echo")
    def test_auth_step_failure(self, mock_echo):
        logger = CommandLogger("test", verbose=True)
        logger.auth_step("Trying gh CLI", success=False)
        mock_echo.assert_called_once()
        assert mock_echo.call_args[1].get("symbol") == "error"


class TestInstallLogger:
    def test_partial_flag(self):
        logger = InstallLogger(partial=True)
        assert logger.partial is True
        assert logger.command == "install"

    @patch("apm_cli.core.command_logger._rich_info")
    def test_validation_start(self, mock_info):
        logger = InstallLogger()
        logger.validation_start(3)
        mock_info.assert_called_once_with("Validating 3 packages...", symbol="gear")

    @patch("apm_cli.core.command_logger._rich_info")
    def test_validation_start_singular(self, mock_info):
        logger = InstallLogger()
        logger.validation_start(1)
        mock_info.assert_called_once_with("Validating 1 package...", symbol="gear")

    @patch("apm_cli.core.command_logger._rich_success")
    def test_validation_pass_new(self, mock_success):
        logger = InstallLogger()
        logger.validation_pass("microsoft/repo", already_present=False)
        mock_success.assert_called_once()

    @patch("apm_cli.core.command_logger._rich_echo")
    def test_validation_pass_existing(self, mock_echo):
        logger = InstallLogger()
        logger.validation_pass("microsoft/repo", already_present=True)
        assert "already in apm.yml" in mock_echo.call_args[0][0]

    @patch("apm_cli.core.command_logger._rich_echo")
    def test_validation_pass_existing_updated(self, mock_echo):
        logger = InstallLogger()
        logger.validation_pass("microsoft/repo#v1", already_present=True, updated=True)
        assert "updated ref in apm.yml" in mock_echo.call_args[0][0]

    @patch("apm_cli.core.command_logger._rich_error")
    def test_validation_fail(self, mock_error):
        logger = InstallLogger()
        logger.validation_fail("bad/pkg", "not accessible")
        assert "bad/pkg" in mock_error.call_args[0][0]

    @patch("apm_cli.core.command_logger._rich_error")
    def test_validation_summary_all_failed(self, mock_error):
        logger = InstallLogger()
        outcome = _ValidationOutcome(valid=[], invalid=[("pkg", "reason")])
        result = logger.validation_summary(outcome)
        assert result is False
        mock_error.assert_called()

    @patch("apm_cli.core.command_logger._rich_warning")
    def test_validation_summary_partial_failure(self, mock_warning):
        logger = InstallLogger()
        outcome = _ValidationOutcome(
            valid=[("pkg1", False)],
            invalid=[("pkg2", "reason")],
        )
        result = logger.validation_summary(outcome)
        assert result is True
        mock_warning.assert_called()

    def test_validation_summary_all_valid(self):
        logger = InstallLogger()
        outcome = _ValidationOutcome(valid=[("pkg", False)], invalid=[])
        result = logger.validation_summary(outcome)
        assert result is True

    @patch("apm_cli.core.command_logger._rich_info")
    def test_resolution_start_partial(self, mock_info):
        logger = InstallLogger(partial=True)
        logger.resolution_start(to_install_count=1, lockfile_count=4)
        assert "1 new package" in mock_info.call_args[0][0]

    @patch("apm_cli.core.command_logger._rich_info")
    def test_resolution_start_full(self, mock_info):
        logger = InstallLogger(partial=False)
        logger.resolution_start(to_install_count=4, lockfile_count=4)
        first_call = mock_info.call_args_list[0][0][0]
        assert "apm.yml" in first_call
        # Second call shows lockfile info
        second_call = mock_info.call_args_list[1][0][0]
        assert "4 locked dependencies" in second_call

    @patch("apm_cli.core.command_logger._rich_info")
    def test_nothing_to_install_partial(self, mock_info):
        logger = InstallLogger(partial=True)
        logger.nothing_to_install()
        assert "already installed" in mock_info.call_args[0][0]

    @patch("apm_cli.core.command_logger._rich_success")
    def test_nothing_to_install_full(self, mock_success):
        logger = InstallLogger(partial=False)
        logger.nothing_to_install()
        assert "up to date" in mock_success.call_args[0][0]

    @patch("apm_cli.core.command_logger._rich_info")
    @patch("apm_cli.core.command_logger._rich_success")
    def test_nothing_to_install_nudges_when_lockfile_present(self, mock_success, mock_info):
        """Nudge to 'apm update' fires when install is a no-op AND lockfile exists.

        Regression guard for the #1203 nudge branch: without this, users
        would believe 'apm install' checks for newer refs.
        """
        logger = InstallLogger(partial=False)
        logger.nothing_to_install(lockfile_present=True, update_mode=False)
        assert "up to date" in mock_success.call_args[0][0]
        assert mock_info.called, "nudge line was not emitted"
        nudge_msg = mock_info.call_args[0][0]
        assert "apm update" in nudge_msg
        assert "latest refs" in nudge_msg

    @patch("apm_cli.core.command_logger._rich_info")
    @patch("apm_cli.core.command_logger._rich_success")
    def test_nothing_to_install_no_nudge_in_update_mode(self, mock_success, mock_info):
        """No nudge when the user already asked for an update."""
        logger = InstallLogger(partial=False)
        logger.nothing_to_install(lockfile_present=True, update_mode=True)
        assert "up to date" in mock_success.call_args[0][0]
        assert not mock_info.called, "nudge should be suppressed in update mode"

    @patch("apm_cli.core.command_logger._rich_info")
    @patch("apm_cli.core.command_logger._rich_success")
    def test_nothing_to_install_no_nudge_without_lockfile(self, mock_success, mock_info):
        """No nudge on first install (no lockfile yet)."""
        logger = InstallLogger(partial=False)
        logger.nothing_to_install(lockfile_present=False)
        assert "up to date" in mock_success.call_args[0][0]
        assert not mock_info.called

    @patch("apm_cli.core.command_logger._rich_success")
    def test_install_summary_apm_only(self, mock_success):
        logger = InstallLogger()
        logger.install_summary(apm_count=3, mcp_count=0)
        assert "3 APM dependencies" in mock_success.call_args[0][0]

    @patch("apm_cli.core.command_logger._rich_success")
    def test_install_summary_both(self, mock_success):
        logger = InstallLogger()
        logger.install_summary(apm_count=2, mcp_count=1)
        call_msg = mock_success.call_args[0][0]
        assert "APM" in call_msg
        assert "MCP" in call_msg

    @patch("apm_cli.core.command_logger._rich_success")
    def test_install_summary_includes_lsp(self, mock_success):
        logger = InstallLogger()
        logger.install_summary(apm_count=0, mcp_count=0, lsp_count=2)
        call_msg = mock_success.call_args[0][0]
        assert "2 LSP servers" in call_msg

    @patch("apm_cli.core.command_logger._rich_info")
    def test_dry_run_summary_configures_lsp(self, mock_info):
        logger = InstallLogger()
        logger.install_summary(
            apm_count=0,
            mcp_count=0,
            lsp_count=1,
            disposition=InstallDisposition.DRY_RUN,
        )
        assert "would configure 1 LSP server" in mock_info.call_args[0][0]

    @pytest.mark.parametrize(
        "count,noun", [(0, "dependencies"), (1, "dependency"), (2, "dependencies")]
    )
    @patch("apm_cli.core.command_logger._rich_warning")
    def test_incomplete_preview_summary_does_not_claim_completion(self, mock_warning, count, noun):
        logger = InstallLogger()
        logger.record_dry_run_incomplete(True)
        logger.install_summary(apm_count=count, mcp_count=0, disposition=InstallDisposition.DRY_RUN)
        mock_warning.assert_called_once()
        assert mock_warning.call_args.args[0] == (
            f"Dry run incomplete: {count} locally known APM {noun}. {DRY_RUN_INCOMPLETE.sentence()}"
        )

    @patch("apm_cli.core.command_logger._rich_warning")
    def test_install_summary_with_errors(self, mock_warning):
        logger = InstallLogger()
        logger.install_summary(apm_count=2, mcp_count=0, errors=1)
        assert "error" in mock_warning.call_args[0][0]

    @patch("apm_cli.core.command_logger._rich_error")
    def test_install_summary_all_errors(self, mock_error):
        logger = InstallLogger()
        logger.install_summary(apm_count=0, mcp_count=0, errors=3)
        assert "3 error" in mock_error.call_args[0][0]

    @pytest.mark.parametrize("verbose", [False, True])
    @patch("apm_cli.core.command_logger._rich_info")
    def test_stale_cleanup_visible_at_default_verbosity(self, mock_info, verbose):
        logger = InstallLogger(verbose=verbose)
        logger.stale_cleanup("pkg", CleanupResult(deleted=["a.md", "b.md", "c.md"]))
        assert mock_info.call_args_list[0] == call(
            "Cleaned 3 stale deployed files for pkg:", symbol="info"
        )
        assert logger.stale_cleaned_total == 3

    @patch("apm_cli.core.command_logger._rich_info")
    def test_stale_cleanup_without_deletions_adds_nothing(self, mock_info):
        logger = InstallLogger()
        logger.stale_cleanup("pkg", CleanupResult())
        assert not mock_info.called
        assert logger.stale_cleaned_total == 0

    @patch("apm_cli.core.command_logger._rich_info")
    def test_orphan_cleanup_names_paths_of_every_orphan(self, mock_info):
        logger = InstallLogger(verbose=False)
        logger.orphan_cleanup([CleanupResult(deleted=["a.md"]), CleanupResult(deleted=["b.md"])])
        assert mock_info.call_args_list == [
            call("Cleaned 2 files from packages no longer in apm.yml:", symbol="info"),
            call("  - a.md", soft_wrap=True),
            call("  - b.md", soft_wrap=True),
        ]
        assert logger.stale_cleaned_total == 2

    @patch("apm_cli.core.command_logger._rich_info")
    def test_stale_and_orphan_totals_accumulate(self, _info):
        logger = InstallLogger()
        logger.stale_cleanup("pkg-a", CleanupResult(deleted=["a", "b"]))
        logger.orphan_cleanup([CleanupResult(deleted=["c", "d", "e"])])
        logger.stale_cleanup("pkg-b", CleanupResult(deleted=["f"]))
        assert logger.stale_cleaned_total == 6

    @patch("apm_cli.core.command_logger._rich_success")
    def test_install_summary_reports_stale_cleaned(self, mock_success):
        logger = InstallLogger()
        logger.install_summary(apm_count=3, mcp_count=0, stale_cleaned=5)
        msg = mock_success.call_args[0][0]
        assert "5 stale files cleaned" in msg
        # Period belongs at the end of the sentence.
        assert msg.endswith(".")
        assert ". (" not in msg
        # Cleanup parenthetical must appear before any timing/terminator.
        assert msg.index("(5 stale files cleaned)") < len(msg) - 2

    @patch("apm_cli.core.command_logger._rich_info")
    @patch("apm_cli.core.command_logger._rich_success")
    def test_cleanup_only_install_reports_what_it_removed(self, mock_success, mock_info) -> None:
        """A run that only cleans stale files must not claim nothing changed."""
        logger = InstallLogger()
        logger.install_summary(apm_count=0, mcp_count=0, stale_cleaned=4)
        assert mock_success.call_args[0][0] == "Cleaned 4 stale files."
        mock_info.assert_not_called()

    @patch("apm_cli.core.command_logger._rich_success")
    def test_install_summary_no_stale_no_suffix(self, mock_success):
        logger = InstallLogger()
        logger.install_summary(apm_count=3, mcp_count=0, stale_cleaned=0)
        msg = mock_success.call_args[0][0]
        assert "stale" not in msg

    @patch("apm_cli.core.command_logger._rich_error")
    def test_download_failed(self, mock_error):
        logger = InstallLogger()
        logger.download_failed("pkg/repo", "timeout")
        assert "pkg/repo" in mock_error.call_args[0][0]

    @patch("apm_cli.core.command_logger._rich_echo")
    def test_download_complete(self, mock_echo):
        logger = InstallLogger()
        logger.download_complete("pkg/repo", ref_suffix="v1.0")
        call_msg = mock_echo.call_args[0][0]
        assert "pkg/repo" in call_msg
        assert "v1.0" in call_msg

    @patch("apm_cli.core.command_logger._rich_echo")
    def test_download_complete_no_ref(self, mock_echo):
        logger = InstallLogger()
        logger.download_complete("pkg/repo")
        assert "pkg/repo" in mock_echo.call_args[0][0]

    # --- tree_item ---

    @patch("apm_cli.core.command_logger._rich_echo")
    def test_tree_item_calls_rich_echo_green_no_symbol(self, mock_echo):
        logger = CommandLogger("test")
        logger.tree_item("  └─ .github/copilot-instructions.md")
        mock_echo.assert_called_once_with("  └─ .github/copilot-instructions.md", color="green")

    @patch("apm_cli.core.command_logger._rich_echo")
    def test_tree_item_renders_regardless_of_verbose(self, mock_echo):
        """tree_item always renders — it is not gated on verbose."""
        logger_quiet = CommandLogger("test", verbose=False)
        logger_verbose = CommandLogger("test", verbose=True)

        logger_quiet.tree_item("line1")
        logger_verbose.tree_item("line2")

        assert mock_echo.call_count == 2

    # --- package_inline_warning ---

    @patch("apm_cli.core.command_logger._rich_echo")
    def test_package_inline_warning_verbose(self, mock_echo):
        logger = CommandLogger("test", verbose=True)
        logger.package_inline_warning("  ⚠ path collision on file.md")
        mock_echo.assert_called_once_with("  ⚠ path collision on file.md", color="yellow")

    @patch("apm_cli.core.command_logger._rich_echo")
    def test_package_inline_warning_not_verbose(self, mock_echo):
        logger = CommandLogger("test", verbose=False)
        logger.package_inline_warning("  ⚠ path collision on file.md")
        mock_echo.assert_not_called()

    # --- download_complete (structured ref/sha/cached) ---

    @patch("apm_cli.core.command_logger._rich_echo")
    def test_download_complete_ref_and_sha(self, mock_echo):
        logger = InstallLogger()
        logger.download_complete("owner/repo", ref="v1.0", sha="abc12345")
        msg = mock_echo.call_args[0][0]
        assert "#v1.0" in msg
        assert "@abc12345" in msg

    @patch("apm_cli.core.command_logger._rich_echo")
    def test_download_complete_cached_no_ref(self, mock_echo):
        logger = InstallLogger()
        logger.download_complete("owner/repo", ref="", sha="", cached=True)
        msg = mock_echo.call_args[0][0]
        assert "(cached)" in msg

    @patch("apm_cli.core.command_logger._rich_echo")
    def test_download_complete_ref_sha_and_cached(self, mock_echo):
        logger = InstallLogger()
        logger.download_complete("owner/repo", ref="v1.0", sha="abc12345", cached=True)
        msg = mock_echo.call_args[0][0]
        assert "#v1.0" in msg
        assert "(cached)" in msg

    @patch("apm_cli.core.command_logger._rich_echo")
    def test_download_complete_prints_ref_once(self, mock_echo):
        """A name that already spells the ref does not repeat it (#3994)."""
        logger = InstallLogger()
        logger.download_complete("host/o/r/plugins/x#main", ref="main", sha="30c0ac7f")
        msg = mock_echo.call_args[0][0]
        assert msg == "  [+] host/o/r/plugins/x #main @30c0ac7f"

    @patch("apm_cli.core.command_logger._rich_echo")
    def test_held_package_header_prints_on_release(self, mock_echo):
        """Held header lines print only when released, in order (#3994)."""
        logger = InstallLogger(verbose=True)
        with logger.held_package_header() as held:
            logger.download_complete("owner/repo", ref="v1", sha="abc12345")
            logger.package_auth("GITHUB_TOKEN", "pat")
        mock_echo.assert_not_called()
        for emit in held:
            emit()
        assert [call.args[0] for call in mock_echo.call_args_list] == [
            "  [+] owner/repo #v1 @abc12345",
            "    Auth: GITHUB_TOKEN (pat)",
        ]

    @patch("apm_cli.core.command_logger._rich_echo")
    def test_acquire_all_then_announce_keeps_each_header_above_its_tree(self, mock_echo):
        """Acquiring every package first still prints each header block in order (#3994)."""
        from types import SimpleNamespace

        from apm_cli.install.template import announce_package, prepare_integration_materialization

        logger = InstallLogger(verbose=True)

        def source(name):
            def acquire():
                logger.download_complete(name, ref="v1", sha="abc12345")
                logger.package_type_info("APM package")
                return object()

            return SimpleNamespace(
                ctx=SimpleNamespace(logger=logger), dep_ref=None, acquire=acquire
            )

        sources = [source("a/one"), source("b/two")]
        for src in sources:
            prepare_integration_materialization(src)
        assert mock_echo.call_count == 0
        for src, name in zip(sources, ("one", "two"), strict=True):
            announce_package(src)
            mock_echo(f"  |-- {name} integrated")
        assert [call.args[0] for call in mock_echo.call_args_list] == [
            "  [+] a/one #v1 @abc12345",
            "    Package type: APM package",
            "  |-- one integrated",
            "  [+] b/two #v1 @abc12345",
            "    Package type: APM package",
            "  |-- two integrated",
        ]

    @patch("apm_cli.core.command_logger._rich_echo")
    def test_download_complete_legacy_ref_suffix(self, mock_echo):
        logger = InstallLogger()
        logger.download_complete("owner/repo", ref_suffix="old-style")
        msg = mock_echo.call_args[0][0]
        assert "(old-style)" in msg

    @patch("apm_cli.core.command_logger._rich_echo")
    def test_download_complete_no_args(self, mock_echo):
        logger = InstallLogger()
        logger.download_complete("owner/repo")
        msg = mock_echo.call_args[0][0]
        assert "owner/repo" in msg
        assert "#" not in msg
        assert "@" not in msg
        assert "(cached)" not in msg

    # --- lockfile_entry ---

    @patch("apm_cli.core.command_logger._rich_echo")
    def test_lockfile_entry_sha_verbose(self, mock_echo):
        logger = InstallLogger(verbose=True)
        logger.lockfile_entry("owner/repo", sha="abc12345")
        msg = mock_echo.call_args[0][0]
        assert "locked at abc12345" in msg

    @patch("apm_cli.core.command_logger._rich_echo")
    def test_lockfile_entry_ref_verbose(self, mock_echo):
        logger = InstallLogger(verbose=True)
        logger.lockfile_entry("owner/repo", ref="main")
        msg = mock_echo.call_args[0][0]
        assert "pinned to main" in msg

    @patch("apm_cli.core.command_logger._rich_echo")
    def test_lockfile_entry_no_ref_no_sha_verbose(self, mock_echo):
        """Unpinned deps omit the line entirely."""
        logger = InstallLogger(verbose=True)
        logger.lockfile_entry("owner/repo")
        mock_echo.assert_not_called()

    @patch("apm_cli.core.command_logger._rich_echo")
    def test_lockfile_entry_not_verbose(self, mock_echo):
        """All lockfile_entry calls are suppressed when not verbose."""
        logger = InstallLogger(verbose=False)
        logger.lockfile_entry("owner/repo", sha="abc12345")
        logger.lockfile_entry("owner/repo", ref="main")
        logger.lockfile_entry("owner/repo")
        mock_echo.assert_not_called()

    # --- package_auth ---

    @patch("apm_cli.core.command_logger._rich_echo")
    def test_package_auth_verbose(self, mock_echo):
        logger = InstallLogger(verbose=True)
        logger.package_auth("GITHUB_TOKEN", token_type="fine-grained")
        msg = mock_echo.call_args[0][0]
        assert "Auth: GITHUB_TOKEN" in msg
        assert "(fine-grained)" in msg

    @patch("apm_cli.core.command_logger._rich_echo")
    def test_package_auth_not_verbose(self, mock_echo):
        logger = InstallLogger(verbose=False)
        logger.package_auth("GITHUB_TOKEN", token_type="fine-grained")
        mock_echo.assert_not_called()

    # --- package_type_info ---

    @patch("apm_cli.core.command_logger._rich_echo")
    def test_package_type_info_verbose(self, mock_echo):
        logger = InstallLogger(verbose=True)
        logger.package_type_info("GitHub repository (rules-only)")
        msg = mock_echo.call_args[0][0]
        assert "Package type: GitHub repository (rules-only)" in msg

    @patch("apm_cli.core.command_logger._rich_echo")
    def test_package_type_info_not_verbose(self, mock_echo):
        logger = InstallLogger(verbose=False)
        logger.package_type_info("GitHub repository (rules-only)")
        mock_echo.assert_not_called()


class TestVerboseFlagAcceptance:
    """Verify CLI commands accept --verbose without crashing on unknown option."""

    def test_uninstall_accepts_verbose_flag(self):
        from click.testing import CliRunner

        from apm_cli.commands.uninstall.cli import uninstall

        runner = CliRunner()
        result = runner.invoke(uninstall, ["some-package", "--verbose"])
        # exit code 2 = click UsageError (unknown option) — must not happen
        assert result.exit_code != 2


@pytest.mark.parametrize("inside", [True, False], ids=["under-home", "outside-home"])
def test_a_dropped_harness_hook_line_names_a_user_root_outside_home_absolute(
    tmp_path, inside: bool
) -> None:
    """#6973 review: `apm install -g` with a harness root outside HOME (e.g.
    CLAUDE_CONFIG_DIR=/srv/claude) names that config by its absolute path, never as
    ``~//srv/...``; one under HOME keeps its ``~/`` form."""
    home = tmp_path / "home"
    config = (home if inside else tmp_path / "srv") / ".claude" / "settings.json"
    config.parent.mkdir(parents=True)
    config.write_text("{}\n", encoding="utf-8")
    with patch("apm_cli.core.command_logger._rich_info") as info:
        CommandLogger("install").dropped_target_hooks([str(config)], home, user_scope=True)
    (line,) = [c.args[0] for c in info.call_args_list]
    expected = "~/.claude/settings.json" if inside else config.resolve().as_posix()
    assert line == f"Disabled APM's hooks in {expected}: its harness is no longer in targets"
