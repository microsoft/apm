"""Tests for the apm init command."""

import contextlib
import json  # noqa: F401
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml
from click.testing import CliRunner

from apm_cli.cli import cli


class TestInitCommand:
    """Test cases for apm init command."""

    def setup_method(self):
        """Set up test fixtures."""
        self.runner = CliRunner()
        # Use a safe fallback directory if current directory is not accessible
        try:
            self.original_dir = os.getcwd()
        except FileNotFoundError:
            # If current directory doesn't exist, use the repo root
            self.original_dir = str(Path(__file__).parent.parent.parent)
            os.chdir(self.original_dir)

    def teardown_method(self):
        """Clean up after tests."""
        try:
            os.chdir(self.original_dir)
        except (FileNotFoundError, OSError):
            # If original directory doesn't exist anymore, go to repo root
            repo_root = Path(__file__).parent.parent.parent
            os.chdir(str(repo_root))

    def test_init_current_directory(self):
        """Test initialization in current directory."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            os.chdir(tmp_dir)
            try:
                result = self.runner.invoke(cli, ["init", "--yes"])

                assert result.exit_code == 0
                assert "APM project initialized successfully!" in result.output
                assert Path("apm.yml").exists()
                assert not Path("start.prompt.md").exists()
                # No extra template files created
                assert not Path("hello-world.prompt.md").exists()
                assert not Path("README.md").exists()
                assert not Path(".apm").exists()
            finally:
                os.chdir(self.original_dir)  # restore CWD before TemporaryDirectory cleanup

    def test_init_preserves_plugin_native_layout(self):
        """Init explains that native root sources remain packable."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            os.chdir(tmp_dir)
            try:
                Path("skills").mkdir()

                result = self.runner.invoke(cli, ["init", "--yes"])

                assert result.exit_code == 0
                output = " ".join(result.output.split())
                assert "Found plugin-native sources" in output
                assert "skills/" in output
                assert "remain included by apm pack" in output
                assert not Path(".apm").exists()
            finally:
                os.chdir(self.original_dir)

    def test_init_explicit_current_directory(self):
        """Test initialization with explicit '.' argument."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            os.chdir(tmp_dir)
            try:
                result = self.runner.invoke(cli, ["init", ".", "--yes"])

                assert result.exit_code == 0
                assert "APM project initialized successfully!" in result.output
                assert Path("apm.yml").exists()
                assert not Path("start.prompt.md").exists()
                # No extra template files created
                assert not Path("hello-world.prompt.md").exists()
            finally:
                os.chdir(self.original_dir)  # restore CWD before TemporaryDirectory cleanup

    def test_init_new_directory(self):
        """Test initialization in new directory."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            os.chdir(tmp_dir)
            try:
                result = self.runner.invoke(cli, ["init", "my-project", "--yes"])

                assert result.exit_code == 0
                assert "Created project directory: my-project" in result.output
                # Use absolute path to check files
                project_path = Path(tmp_dir) / "my-project"
                assert project_path.exists()
                assert project_path.is_dir()
                assert (project_path / "apm.yml").exists()
                assert not (project_path / "start.prompt.md").exists()
                # No extra template files created
                assert not (project_path / "hello-world.prompt.md").exists()
                assert not (project_path / "README.md").exists()
                assert not (project_path / ".apm").exists()
            finally:
                os.chdir(self.original_dir)  # restore CWD before TemporaryDirectory cleanup

    def test_init_existing_project_without_force(self):
        """Test initialization over existing apm.yml without --force (removed flag)."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            os.chdir(tmp_dir)
            try:
                # Create existing apm.yml
                Path("apm.yml").write_text("name: existing-project\nversion: 0.1.0\n")

                # Try to init without interactive confirmation (should prompt)
                result = self.runner.invoke(cli, ["init", "--yes"])

                assert result.exit_code == 0
                assert "apm.yml already exists" in result.output
                assert "--yes specified, overwriting: apm.yml" in result.output
            finally:
                os.chdir(self.original_dir)  # restore CWD before TemporaryDirectory cleanup

    def test_init_existing_project_with_force(self):
        """Test initialization over existing apm.yml (--force flag removed, behavior same as --yes)."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            os.chdir(tmp_dir)
            try:
                # Create existing apm.yml
                Path("apm.yml").write_text("name: existing-project\nversion: 0.1.0\n")

                result = self.runner.invoke(cli, ["init", "--yes"])

                assert result.exit_code == 0
                assert "APM project initialized successfully!" in result.output
                # Should overwrite the file with minimal structure
                with open("apm.yml", encoding="utf-8") as f:
                    config = yaml.safe_load(f)
                    # Minimal structure
                    assert "dependencies" in config
                    assert config["dependencies"] == {"apm": [], "mcp": []}
                    assert "scripts" in config
                    assert config["scripts"] == {}
            finally:
                os.chdir(self.original_dir)  # restore CWD before TemporaryDirectory cleanup

    def test_init_preserves_existing_config(self):
        """Test that init with --yes overwrites existing apm.yml (no merge in minimal mode)."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            os.chdir(tmp_dir)
            try:
                # Create existing apm.yml with custom values
                existing_config = {
                    "name": "my-custom-project",
                    "version": "2.0.0",
                    "description": "Custom description",
                    "author": "Custom Author",
                }
                with open("apm.yml", "w", encoding="utf-8") as f:
                    yaml.dump(existing_config, f)

                result = self.runner.invoke(cli, ["init", "--yes"])

                assert result.exit_code == 0
                # Minimal mode: overwrites with auto-detected values
                assert "apm.yml already exists" in result.output
            finally:
                os.chdir(self.original_dir)  # restore CWD before TemporaryDirectory cleanup

    def test_init_interactive_mode(self):
        """Test interactive mode with user input."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            os.chdir(tmp_dir)
            try:
                # Simulate user input (includes target prompt: done + confirm empty)
                user_input = (
                    "my-test-project\n1.5.0\nTest description\nTest Author\ny\ndone\ny\ny\n"
                )

                with patch("apm_cli.commands.init._stdin_is_tty", return_value=True):
                    result = self.runner.invoke(cli, ["init"], input=user_input)

                assert result.exit_code == 0
                assert "Setting up your APM project" in result.output
                assert "Project name" in result.output
                assert "Version" in result.output
                assert "Description" in result.output
                assert "Author" in result.output

                # Verify the interactive values were applied to apm.yml
                with open("apm.yml", encoding="utf-8") as f:
                    config = yaml.safe_load(f)
                    assert config["name"] == "my-test-project"
                    assert config["version"] == "1.5.0"
                    assert config["description"] == "Test description"
                    assert config["author"] == "Test Author"
            finally:
                os.chdir(self.original_dir)  # restore CWD before TemporaryDirectory cleanup

    def test_init_interactive_mode_abort(self):
        """Test aborting interactive mode."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            os.chdir(tmp_dir)
            try:
                # Simulate user input with 'no' to confirmation
                user_input = "my-test-project\n1.5.0\nTest description\nTest Author\nn\n\ny\nn\n"

                with patch("apm_cli.commands.init._stdin_is_tty", return_value=True):
                    result = self.runner.invoke(cli, ["init"], input=user_input)

                assert result.exit_code == 0
                assert "Aborted" in result.output
                assert not Path("apm.yml").exists()
            finally:
                os.chdir(self.original_dir)  # restore CWD before TemporaryDirectory cleanup

    def test_init_existing_project_interactive_cancel(self):
        """Test cancelling when existing apm.yml detected in interactive mode."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            os.chdir(tmp_dir)
            try:
                # Create existing apm.yml
                Path("apm.yml").write_text("name: existing-project\nversion: 0.1.0\n")

                # Simulate user saying 'no' to overwrite
                with patch("apm_cli.commands.init._stdin_is_tty", return_value=True):
                    result = self.runner.invoke(cli, ["init"], input="n\n")

                assert result.exit_code == 0
                assert "apm.yml already exists" in result.output
                assert "Initialization cancelled" in result.output
            finally:
                os.chdir(self.original_dir)  # restore CWD before TemporaryDirectory cleanup

    @pytest.mark.promise("P-LAW-outcome.unattended_commands_never_prompt")
    def test_init_existing_project_with_no_terminal_refuses_instead_of_prompting(self):
        """No terminal and no --yes: an existing apm.yml is never overwritten on a
        piped answer; init refuses with the way forward and exits 1."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            os.chdir(tmp_dir)
            try:
                Path("apm.yml").write_text("name: existing-project\nversion: 0.1.0\n")

                result = self.runner.invoke(cli, ["init"], input="y\n")

                assert result.exit_code == 1, result.output
                assert "Continue and overwrite?" not in result.output
                assert (
                    "apm.yml not overwritten; rerun with --yes to overwrite, or pass a new "
                    "project name to scaffold into its own directory."
                ) in " ".join(result.output.split())
                assert Path("apm.yml").read_text() == "name: existing-project\nversion: 0.1.0\n"
            finally:
                os.chdir(self.original_dir)  # restore CWD before TemporaryDirectory cleanup

    def test_init_existing_project_confirm_prompt_shown_once(self):
        """Test that overwrite confirmation prompt appears exactly once (#602).

        On Windows CP950 terminals, Rich Confirm.ask() could fail on encoding,
        retry internally, then fall back to click.confirm(), showing the prompt
        three times. After the fix, only click.confirm() is used.
        """
        with tempfile.TemporaryDirectory() as tmp_dir:
            os.chdir(tmp_dir)
            try:
                # Create existing apm.yml
                Path("apm.yml").write_text("name: existing-project\nversion: 0.1.0\n")

                # Say yes to overwrite, then provide interactive setup input + target prompt
                user_input = "y\nmy-project\n1.0.0\nA description\nAuthor\ny\ndone\ny\ny\n"
                with patch("apm_cli.commands.init._stdin_is_tty", return_value=True):
                    result = self.runner.invoke(cli, ["init"], input=user_input)

                assert result.exit_code == 0
                # The overwrite prompt must appear exactly once
                assert result.output.count("Continue and overwrite?") == 1
            finally:
                os.chdir(self.original_dir)  # restore CWD before TemporaryDirectory cleanup

    def test_init_existing_project_confirm_uses_click(self):
        """Test that overwrite confirmation uses click.confirm, not Rich (#602)."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            os.chdir(tmp_dir)
            try:
                # Create existing apm.yml
                Path("apm.yml").write_text("name: existing-project\nversion: 0.1.0\n")

                with patch(
                    "apm_cli.commands.init.click.confirm", return_value=True
                ) as mock_confirm:
                    result = self.runner.invoke(cli, ["init", "--yes"])
                    # --yes skips the prompt entirely, so confirm should NOT be called
                    mock_confirm.assert_not_called()

                with (
                    patch("apm_cli.commands.init._stdin_is_tty", return_value=True),
                    patch(
                        "apm_cli.commands.init.click.confirm", return_value=False
                    ) as mock_confirm,
                ):
                    result = self.runner.invoke(cli, ["init"])
                    mock_confirm.assert_called_once_with("Continue and overwrite?")
                    assert "Initialization cancelled" in result.output
            finally:
                os.chdir(self.original_dir)  # restore CWD before TemporaryDirectory cleanup

    def test_init_validates_project_structure(self):
        """Test that init creates expected project structure."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            os.chdir(tmp_dir)
            try:
                result = self.runner.invoke(cli, ["init", "test-project", "--yes"])

                assert result.exit_code == 0

                # Use absolute path for checking files
                project_path = Path(tmp_dir) / "test-project"

                # Verify apm.yml minimal structure
                with open(project_path / "apm.yml", encoding="utf-8") as f:
                    config = yaml.safe_load(f)
                    assert config["name"] == "test-project"
                    assert "version" in config
                    assert "dependencies" in config
                    assert config["dependencies"] == {"apm": [], "mcp": []}
                    assert "scripts" in config
                    assert config["scripts"] == {}

                # start.prompt.md NOT created (apm init creates only apm.yml)
                assert not (project_path / "start.prompt.md").exists()
                # No extra template files created
                assert not (project_path / "hello-world.prompt.md").exists()
                assert not (project_path / "README.md").exists()
                assert not (project_path / ".apm").exists()
            finally:
                os.chdir(self.original_dir)  # restore CWD before TemporaryDirectory cleanup

    def test_init_auto_detection(self):
        """Test auto-detection of project metadata."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            os.chdir(tmp_dir)
            try:
                # Initialize git repo and set author
                import subprocess

                git_init = subprocess.run(["git", "init"], capture_output=True)
                assert git_init.returncode == 0, f"git init failed: {git_init.stderr}"

                git_config = subprocess.run(
                    ["git", "config", "user.name", "Test User"], capture_output=True
                )
                assert git_config.returncode == 0, f"git config failed: {git_config.stderr}"

                result = self.runner.invoke(cli, ["init", "--yes"])

                assert result.exit_code == 0

                with open("apm.yml", encoding="utf-8") as f:
                    config = yaml.safe_load(f)
                    # Should auto-detect author from git
                    assert config["author"] == "Test User"
                    # Should auto-detect description
                    assert "APM project" in config["description"]
            finally:
                os.chdir(self.original_dir)  # restore CWD before TemporaryDirectory cleanup

    def test_init_does_not_create_skill_md(self):
        """Test that init does not create SKILL.md (only apm.yml)."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            os.chdir(tmp_dir)
            try:
                result = self.runner.invoke(cli, ["init", "--yes"])

                assert result.exit_code == 0
                assert Path("apm.yml").exists()
                assert not Path("SKILL.md").exists()
            finally:
                os.chdir(self.original_dir)  # restore CWD before TemporaryDirectory cleanup

    def test_init_next_steps_panel_content(self):
        """Test that next steps show consumer + namespace discovery hints."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            os.chdir(tmp_dir)
            try:
                result = self.runner.invoke(cli, ["init", "--yes"])

                assert result.exit_code == 0
                # Consumer next-steps surface (Wave 3 v3 noun-verb teach)
                assert "apm install" in result.output
                # No experimental step, and ASCII-only chrome (#3994).
                assert "apm run" not in result.output
                assert result.output.isascii()
                assert "apm plugin init" in result.output
                assert "apm marketplace init" in result.output
                assert "https://microsoft.github.io/apm" in result.output
                # Old dead-end content must be gone
                assert "apm compile" not in result.output
                assert "apm run start" not in result.output
                assert "start.prompt.md" not in result.output
            finally:
                os.chdir(self.original_dir)

    def test_init_created_files_table_no_start_prompt(self):
        """Test that Created Files table does NOT list start.prompt.md."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            os.chdir(tmp_dir)
            try:
                result = self.runner.invoke(cli, ["init", "--yes"])

                assert result.exit_code == 0
                assert "apm.yml" in result.output
                assert "start.prompt.md" not in result.output
            finally:
                os.chdir(self.original_dir)


class TestPluginNameValidation:
    """Unit tests for _validate_plugin_name helper."""

    def test_valid_names(self):
        from apm_cli.commands._helpers import _validate_plugin_name

        assert _validate_plugin_name("a") is True
        assert _validate_plugin_name("my-plugin") is True
        assert _validate_plugin_name("plugin2") is True
        assert _validate_plugin_name("a" * 64) is True

    def test_invalid_names(self):
        from apm_cli.commands._helpers import _validate_plugin_name

        assert _validate_plugin_name("") is False
        assert _validate_plugin_name("A") is False
        assert _validate_plugin_name("my_plugin") is False
        # Agent Plugins canonical rules allow a leading digit; validate via agent_plugins
        assert _validate_plugin_name("1plugin") is True
        assert _validate_plugin_name("-plugin") is False
        assert _validate_plugin_name("a" * 65) is False
        assert _validate_plugin_name("My-Plugin") is False


class TestProjectNameValidation:
    """Unit tests for _validate_project_name helper."""

    def test_valid_names(self):
        from apm_cli.commands._helpers import _validate_project_name

        assert _validate_project_name("myproject") is True
        assert _validate_project_name("my-project") is True
        assert _validate_project_name("my_project") is True
        assert _validate_project_name("Project123") is True
        assert _validate_project_name("4") is True
        assert _validate_project_name(".") is True

    def test_invalid_forward_slash(self):
        from apm_cli.commands._helpers import _validate_project_name

        assert _validate_project_name("4/15") is False
        assert _validate_project_name("a/b") is False
        assert _validate_project_name("/leading") is False
        assert _validate_project_name("trailing/") is False

    def test_invalid_backslash(self):
        from apm_cli.commands._helpers import _validate_project_name

        bs = chr(92)  # one backslash character
        assert _validate_project_name("a" + bs + "b") is False
        assert _validate_project_name(bs + "leading") is False
        assert _validate_project_name("trailing" + bs) is False

    def test_invalid_dotdot(self):
        from apm_cli.commands._helpers import _validate_project_name

        assert _validate_project_name("..") is False

    def test_dotdot_in_slash_path_caught_by_slash_check(self):
        """Names like a/../b are caught by the slash check, not the dotdot check."""
        from apm_cli.commands._helpers import _validate_project_name

        assert _validate_project_name("a/../b") is False  # slash catches it

    def test_invalid_empty_or_whitespace(self):
        """Empty/whitespace names must be rejected (#2155 regression).

        An empty ``name`` passes through undetected into apm.yml, then
        every later `from_apm_yml` call (install/lock/compile) fails with
        "Invalid apm.yml identity: 'name' must be a non-empty string".
        """
        from apm_cli.commands._helpers import _validate_project_name

        assert _validate_project_name("") is False
        assert _validate_project_name(" ") is False
        assert _validate_project_name("\t\n") is False


class TestResolveBootstrapProjectName:
    """Unit tests for _resolve_bootstrap_project_name (install auto-bootstrap)."""

    def test_passes_through_valid_name(self):
        from apm_cli.commands._helpers import _resolve_bootstrap_project_name

        assert _resolve_bootstrap_project_name("my-project") == "my-project"

    def test_falls_back_when_empty(self):
        """Path.cwd().name is '' at a filesystem/drive root (#2155 regression)."""
        from apm_cli.commands._helpers import _resolve_bootstrap_project_name

        assert _resolve_bootstrap_project_name("") == "my-project"

    def test_falls_back_when_whitespace(self):
        from apm_cli.commands._helpers import _resolve_bootstrap_project_name

        assert _resolve_bootstrap_project_name("   ") == "my-project"


class TestInitProjectNameValidation:
    """Integration tests for invalid explicit project names."""

    def setup_method(self):
        self.runner = CliRunner()

    def test_init_rejects_forward_slash_in_name(self):
        """apm init 4/15 must fail with a clear error, not a WinError."""
        with self.runner.isolated_filesystem():
            result = self.runner.invoke(cli, ["init", "4/15", "--yes"])
            assert result.exit_code != 0
            assert "Invalid project name" in result.output
            assert "4/15" in result.output
            assert not Path("4").exists()

    def test_init_rejects_backslash_in_name(self):
        """apm init with a backslash in the name must fail with a clear error."""
        bs = chr(92)
        with self.runner.isolated_filesystem():
            result = self.runner.invoke(cli, ["init", "a" + bs + "b", "--yes"])
            assert result.exit_code != 0
            assert "Invalid project name" in result.output
            assert bs in result.output

    def test_init_rejects_dotdot(self):
        """apm init .. must fail -- '..' would create a project in the parent directory."""
        with self.runner.isolated_filesystem():
            result = self.runner.invoke(cli, ["init", "..", "--yes"])
            assert result.exit_code != 0
            assert "Invalid project name" in result.output
            assert ".." in result.output

    def test_init_rejects_empty_explicit_name(self):
        """An explicit empty argument must not be treated as omission."""
        with self.runner.isolated_filesystem():
            result = self.runner.invoke(cli, ["init", "", "--yes"])
            assert result.exit_code != 0
            assert "Invalid project name" in result.output
            assert not Path("apm.yml").exists()

    def test_init_accepts_plain_name(self):
        """apm init with a simple name still works normally."""
        with self.runner.isolated_filesystem() as tmp_dir:
            result = self.runner.invoke(cli, ["init", "my-project", "--yes"])
            assert result.exit_code == 0
            assert (Path(tmp_dir) / "my-project" / "apm.yml").exists()

    def test_init_no_arg_yes_validates_cwd_derived_name(self):
        """apm init --yes (no project_name) must run the cwd-derived name
        through _resolve_bootstrap_project_name, not _get_default_config
        directly.

        Regression test for the PR #2200 review finding: when no
        project_name arg is given, the early `_validate_project_name`
        check (guarded by `if project_name and ...`) is skipped entirely,
        so with --yes the cwd-derived name flowed straight into
        _get_default_config unvalidated. At a filesystem/drive root
        (Path.cwd().name == '') this silently wrote apm.yml with
        'name: ""'.
        """
        with self.runner.isolated_filesystem():
            with patch(
                "apm_cli.commands.init._resolve_bootstrap_project_name",
                return_value="resolved-name",
            ) as mock_resolve:
                result = self.runner.invoke(cli, ["init", "--yes"], catch_exceptions=False)

            assert result.exit_code == 0
            mock_resolve.assert_called_once()
            with open("apm.yml", encoding="utf-8") as f:
                data = yaml.safe_load(f)
                assert data["name"] == "resolved-name"

    def test_init_interactive_reprompts_on_invalid_name_click(self):
        """In interactive mode, an invalid name triggers a re-prompt."""
        with self.runner.isolated_filesystem() as tmp_dir:
            # First input is invalid (contains '/'), second is valid.
            # In no-argument interactive mode, the prompted name goes into apm.yml
            # but does not create a subdirectory; apm.yml lands in the CWD.
            with patch("apm_cli.commands.init._stdin_is_tty", return_value=True):
                result = self.runner.invoke(
                    cli,
                    ["init"],
                    input="bad/name\nmy-project\n1.0.0\n\n\ny\ndone\ny\ny\n",
                    catch_exceptions=False,
                )
            assert "Invalid project name" in result.output
            assert (Path(tmp_dir) / "apm.yml").exists()

    def test_init_interactive_reprompts_on_dotdot_click(self):
        """In interactive mode, '..' triggers re-prompt."""
        with self.runner.isolated_filesystem() as tmp_dir:
            with patch("apm_cli.commands.init._stdin_is_tty", return_value=True):
                result = self.runner.invoke(
                    cli,
                    ["init"],
                    input="..\nmy-project\n1.0.0\n\n\ny\ndone\ny\ny\n",
                    catch_exceptions=False,
                )
            assert "Invalid project name" in result.output
            assert (Path(tmp_dir) / "apm.yml").exists()

    def test_init_interactive_reprompts_on_blank_name_click(self):
        """A blank/whitespace name must re-prompt instead of writing name: ''.

        Regression test for #2155: an empty name silently accepted here used
        to write an apm.yml that every later `apm install`/`lock`/`compile`
        rejected with "Invalid apm.yml identity: 'name' must be a non-empty
        string", since APMPackage.from_apm_yml enforces a non-empty name.
        """
        with self.runner.isolated_filesystem() as tmp_dir:
            with patch("apm_cli.commands.init._stdin_is_tty", return_value=True):
                result = self.runner.invoke(
                    cli,
                    ["init"],
                    input=" \nmy-project\n1.0.0\n\n\ny\ndone\ny\ny\n",
                    catch_exceptions=False,
                )
            assert "Invalid project name" in result.output
            apm_yml_path = Path(tmp_dir) / "apm.yml"
            assert apm_yml_path.exists()
            data = yaml.safe_load(apm_yml_path.read_text(encoding="utf-8"))
            assert data["name"] == "my-project"


class TestInitTargetPrompt:
    """Test cases for the target selection prompt in apm init (S1-S7)."""

    def setup_method(self):
        """Set up test fixtures."""
        self.runner = CliRunner()
        try:
            self.original_dir = os.getcwd()
        except FileNotFoundError:
            self.original_dir = str(Path(__file__).parent.parent.parent)
            os.chdir(self.original_dir)
        # Force TTY=True for interactive-prompt scenarios. The CliRunner's
        # piped stdin reports isatty=False which would otherwise short-circuit
        # the new prompt into the non-interactive auto-detect branch.
        self._isatty_patch = patch("apm_cli.commands.init._stdin_is_tty", return_value=True)
        self._isatty_patch.start()

    def teardown_method(self):
        """Clean up after tests."""
        self._isatty_patch.stop()
        try:
            os.chdir(self.original_dir)
        except (FileNotFoundError, OSError):
            repo_root = Path(__file__).parent.parent.parent
            os.chdir(str(repo_root))

    def test_init_target_prompt_no_signals(self):
        """S1: Empty dir, user toggles targets via numbered input, verify targets: in apm.yml."""
        with self.runner.isolated_filesystem():
            # New flow: name, version, desc, author, toggle 1, toggle 2, '' (done), confirm(y)
            result = self.runner.invoke(
                cli,
                ["init"],
                input="my-project\n1.0.0\n\n\n1\n2\n\ny\n",
                catch_exceptions=False,
            )
            assert result.exit_code == 0
            content = Path("apm.yml").read_text(encoding="utf-8")
            data = yaml.safe_load(content)
            assert "targets" in data
            assert isinstance(data["targets"], list)
            assert "copilot" in data["targets"]
            assert "claude" in data["targets"]

    def test_init_target_prompt_precheck(self):
        """S2: .claude/ is listed as found, never pre-checked; Enter records no key (T11)."""
        with self.runner.isolated_filesystem():
            Path(".claude").mkdir()
            result = self.runner.invoke(
                cli,
                ["init"],
                input="my-project\n1.0.0\n\n\n\ny\ny\n",
                catch_exceptions=False,
            )
            assert result.exit_code == 0
            assert "[ ] claude  (found .claude/, not tracked)" in result.output
            assert "[x]" not in result.output
            assert "Continue without pinning targets?" in result.output
            content = Path("apm.yml").read_text(encoding="utf-8")
            data = yaml.safe_load(content)
            assert "targets" not in data

    def test_init_target_prompt_multi_sig(self):
        """S3: .claude/ + .cursor/ + copilot-instructions are all listed as found,
        none pre-checked; Enter records no key (T11)."""
        with self.runner.isolated_filesystem():
            Path(".github").mkdir()
            Path(".github/copilot-instructions.md").touch()
            Path(".claude").mkdir()
            Path(".cursor").mkdir()
            result = self.runner.invoke(
                cli,
                ["init"],
                input="my-project\n1.0.0\n\n\n\ny\ny\n",
                catch_exceptions=False,
            )
            assert result.exit_code == 0
            assert "[ ] copilot  (found .github/copilot-instructions.md, not tracked)" in (
                result.output
            )
            assert "[ ] claude  (found .claude/, not tracked)" in result.output
            assert "[ ] cursor  (found .cursor/, not tracked)" in result.output
            assert "[x]" not in result.output
            content = Path("apm.yml").read_text(encoding="utf-8")
            data = yaml.safe_load(content)
            assert "targets" not in data

    def test_init_yes_autodetect(self):
        """S4: --yes with a copilot signal records no targets and names the found file (T11)."""
        with self.runner.isolated_filesystem():
            Path(".github").mkdir()
            Path(".github/copilot-instructions.md").touch()
            result = self.runner.invoke(
                cli,
                ["init", "--yes"],
                catch_exceptions=False,
            )
            assert result.exit_code == 0
            assert (
                "[i] Found harness folders: .github/copilot-instructions.md (not tracked). "
                "No team targets recorded; declare them under 'targets:' in apm.yml"
            ) in " ".join(result.output.split())
            content = Path("apm.yml").read_text(encoding="utf-8")
            data = yaml.safe_load(content)
            assert "targets" not in data

    def test_init_yes_no_signals(self):
        """S4b: --yes with no signals, verify NO targets key in apm.yml."""
        with self.runner.isolated_filesystem():
            result = self.runner.invoke(
                cli,
                ["init", "--yes"],
                catch_exceptions=False,
            )
            assert result.exit_code == 0
            content = Path("apm.yml").read_text(encoding="utf-8")
            data = yaml.safe_load(content)
            assert "targets" not in data
            assert "target" not in data

    def test_init_target_flag(self):
        """S5: --target claude,cursor, verify exact value in apm.yml."""
        with self.runner.isolated_filesystem():
            result = self.runner.invoke(
                cli,
                ["init", "--yes", "--target", "claude,cursor"],
                catch_exceptions=False,
            )
            assert result.exit_code == 0
            content = Path("apm.yml").read_text(encoding="utf-8")
            data = yaml.safe_load(content)
            assert "targets" in data
            assert "claude" in data["targets"]
            assert "cursor" in data["targets"]

    def test_init_target_flag_persists_canonical_alias(self):
        """--target agy persists the canonical antigravity name (#3842)."""
        with self.runner.isolated_filesystem():
            result = self.runner.invoke(
                cli,
                ["init", "--yes", "--target", "agy"],
                catch_exceptions=False,
            )
            assert result.exit_code == 0
            data = yaml.safe_load(Path("apm.yml").read_text(encoding="utf-8"))
            assert data["targets"] == ["antigravity"]

    def test_init_target_flag_invalid(self):
        """S5b: --target invalid, exit code non-zero, error message."""
        with self.runner.isolated_filesystem():
            result = self.runner.invoke(
                cli,
                ["init", "--target", "invalid_target"],
            )
            assert result.exit_code != 0

    def test_init_empty_selection(self):
        """S6: User selects nothing, confirms empty, no targets key."""
        with self.runner.isolated_filesystem():
            # Flow: name, version, desc, author, '' (done with nothing toggled),
            # confirm empty(y), confirm setup(y)
            result = self.runner.invoke(
                cli,
                ["init"],
                input="my-project\n1.0.0\n\n\n\ny\ny\n",
                catch_exceptions=False,
            )
            assert result.exit_code == 0
            content = Path("apm.yml").read_text(encoding="utf-8")
            data = yaml.safe_load(content)
            assert "targets" not in data
            assert "target" not in data

    def test_init_reinit_preserves_targets_plural(self):
        """S7: Re-init with existing apm.yml `targets:` list, verify pre-check + plural roundtrip."""
        with self.runner.isolated_filesystem():
            Path("apm.yml").write_text(
                "name: test\nversion: 1.0.0\ndescription: test\n"
                "author: test\ntargets:\n  - claude\n"
                "dependencies:\n  apm: []\n  mcp: []\n",
                encoding="utf-8",
            )
            # Flow: confirm overwrite(y), name, version, desc, author,
            # '' (done, accept claude precheck), confirm setup(y)
            result = self.runner.invoke(
                cli,
                ["init"],
                input="y\nmy-project\n1.0.0\n\n\n\ny\n",
                catch_exceptions=False,
            )
            assert result.exit_code == 0
            content = Path("apm.yml").read_text(encoding="utf-8")
            data = yaml.safe_load(content)
            assert "targets" in data
            assert "claude" in data["targets"]

    def test_init_reinit_legacy_singular_target(self):
        """Backwards compat: existing legacy `target:` CSV is read on re-init and
        rewritten as canonical plural `targets:` list."""
        with self.runner.isolated_filesystem():
            Path("apm.yml").write_text(
                "name: test\nversion: 1.0.0\ndescription: test\n"
                "author: test\ntarget: claude, cursor\n"
                "dependencies:\n  apm: []\n  mcp: []\n",
                encoding="utf-8",
            )
            result = self.runner.invoke(
                cli,
                ["init"],
                input="y\nmy-project\n1.0.0\n\n\n\ny\n",
                catch_exceptions=False,
            )
            assert result.exit_code == 0
            content = Path("apm.yml").read_text(encoding="utf-8")
            data = yaml.safe_load(content)
            assert "targets" in data
            assert "target" not in data
            assert "claude" in data["targets"]
            assert "cursor" in data["targets"]

    @pytest.mark.parametrize(
        ("declared", "expected", "unpinned"),
        [
            ("[copilot, x-acme-agent]", ["copilot", "x-acme-agent"], ""),
            ("[copilot, claude]", ["claude", "copilot"], ""),  # negative control: handled only
            # No handled target is pre-checked, so the prompt asks once more.
            ("x-acme-agent", ["x-acme-agent"], "y\n"),
        ],
        ids=["vendor", "handled-only", "vendor-only"],
    )
    def test_init_reinit_of_a_singular_target_keeps_every_declared_target(
        self, declared, expected, unpinned
    ):
        """#6588: re-init rewrites target: to targets: without dropping an x- vendor entry."""
        with self.runner.isolated_filesystem():
            Path("apm.yml").write_text(
                "name: test\nversion: 1.0.0\ndescription: test\n"
                f"author: test\ntarget: {declared}\n"
                "dependencies:\n  apm: []\n  mcp: []\n",
                encoding="utf-8",
            )
            result = self.runner.invoke(
                cli,
                ["init"],
                input=f"y\nmy-project\n1.0.0\n\n\n\n{unpinned}y\n",
                catch_exceptions=False,
            )
            assert result.exit_code == 0, result.output
            data = yaml.safe_load(Path("apm.yml").read_text(encoding="utf-8"))
            assert "target" not in data
            assert data["targets"] == expected

    def test_init_non_tty_skips_prompt(self):
        """--yes shows no prompt, records no targets and names the found folder (T11)."""
        with self.runner.isolated_filesystem():
            Path(".claude").mkdir()
            # With --yes, no interactive prompt is shown
            result = self.runner.invoke(
                cli,
                ["init", "--yes"],
                catch_exceptions=False,
            )
            assert result.exit_code == 0
            assert "Select targets" not in result.output
            assert (
                "[i] Found harness folders: .claude/ (not tracked). No team targets "
                "recorded; declare them under 'targets:' in apm.yml"
            ) in " ".join(result.output.split())
            content = Path("apm.yml").read_text(encoding="utf-8")
            data = yaml.safe_load(content)
            assert "targets" not in data

    def test_init_non_tty_without_yes_auto_detects(self):
        """Non-TTY: skip the prompt, record no targets, name the found folder (T11).

        Real-world scenario: piped stdin in CI / container.
        Must NOT block on prompt; must not guess the team set, and must say so.
        """
        # Override the class-level isatty=True patch with isatty=False for
        # this test to simulate genuine non-interactive stdin (e.g. piped CI).
        self._isatty_patch.stop()
        try:
            with patch("apm_cli.commands.init._stdin_is_tty", return_value=False):
                with self.runner.isolated_filesystem():
                    Path(".claude").mkdir()
                    # Provide --yes so _interactive_project_setup is skipped too;
                    # the target prompt's non-TTY guard is the unit under test.
                    result = self.runner.invoke(
                        cli,
                        ["init", "--yes"],
                        catch_exceptions=False,
                    )
                    assert result.exit_code == 0
                    assert "Select targets" not in result.output
                    assert (
                        "[i] Found harness folders: .claude/ (not tracked). No team targets "
                        "recorded; declare them under 'targets:' in apm.yml"
                    ) in " ".join(result.output.split())
                    content = Path("apm.yml").read_text(encoding="utf-8")
                    data = yaml.safe_load(content)
                    assert "targets" not in data
        finally:
            # Restore the class-level patch for any subsequent test in the same
            # session (setup_method re-starts it next test, but be defensive).
            self._isatty_patch.start()


class TestToggleInputParser:
    """Unit tests for the _parse_toggle_input helper."""

    def test_single_number(self):
        from apm_cli.commands.init import _parse_toggle_input

        idx, err = _parse_toggle_input("3", 7)
        assert err is None
        assert idx == [2]

    def test_csv(self):
        from apm_cli.commands.init import _parse_toggle_input

        idx, err = _parse_toggle_input("1,3,5", 7)
        assert err is None
        assert idx == [0, 2, 4]

    def test_range(self):
        from apm_cli.commands.init import _parse_toggle_input

        idx, err = _parse_toggle_input("1-3", 7)
        assert err is None
        assert idx == [0, 1, 2]

    def test_mixed(self):
        from apm_cli.commands.init import _parse_toggle_input

        idx, err = _parse_toggle_input("1,3-5,7", 7)
        assert err is None
        assert idx == [0, 2, 3, 4, 6]

    def test_all(self):
        from apm_cli.commands.init import _parse_toggle_input

        idx, err = _parse_toggle_input("all", 7)
        assert err is None
        assert idx == [0, 1, 2, 3, 4, 5, 6]

    def test_whitespace_tolerant(self):
        from apm_cli.commands.init import _parse_toggle_input

        idx, err = _parse_toggle_input(" 1 - 3 , 5 ", 7)
        assert err is None
        assert idx == [0, 1, 2, 4]

    def test_out_of_bounds(self):
        from apm_cli.commands.init import _parse_toggle_input

        _, err = _parse_toggle_input("9", 7)
        assert err is not None
        assert "out of bounds" in err

    def test_invalid_range(self):
        from apm_cli.commands.init import _parse_toggle_input

        _, err = _parse_toggle_input("3-1", 7)
        assert err is not None

    def test_garbage_input(self):
        from apm_cli.commands.init import _parse_toggle_input

        _, err = _parse_toggle_input("abc", 7)
        assert err is not None


@contextlib.contextmanager
def _agentrc_on_path(path):
    """Put an ``agentrc`` stub on PATH outside the project, or hide any installed one.

    A real PATH change exercises the helper owner itself, so git resolution
    keeps finding the real git and its process-wide cache stays clean.
    """
    entries = os.environ.get("PATH", "").split(os.pathsep)
    with tempfile.TemporaryDirectory() as bin_dir:
        if path is None:
            entries = [
                entry
                for entry in entries
                if not any((Path(entry) / f"agentrc{ext}").exists() for ext in ("", ".exe", ".cmd"))
            ]
        else:
            stub = Path(bin_dir) / ("agentrc.exe" if sys.platform == "win32" else "agentrc")
            stub.write_bytes(b"stub\n")
            stub.chmod(0o755)
            entries = [bin_dir, *entries]
        with patch.dict(os.environ, {"PATH": os.pathsep.join(entries)}):
            yield


def test_agentrc_probe_never_poisons_the_git_executable_cache(tmp_path, monkeypatch):
    """Simulating agentrc on PATH must not leak into git resolution (release-gate pollution)."""
    from click.testing import CliRunner

    from apm_cli.cli import cli
    from apm_cli.utils import git_env

    git_env.reset_git_cache()
    monkeypatch.chdir(tmp_path)
    with _agentrc_on_path("/usr/bin/agentrc"):
        result = CliRunner().invoke(cli, ["init", "--yes", "demo"])
    assert result.exit_code == 0, result.output
    # init swallows a failed git call, so assert on the cache itself; compare
    # resolved paths because Windows drive-qualifies the cached value.
    assert git_env._git_executable is not None
    assert Path(git_env._git_executable).resolve() != Path("/usr/bin/agentrc").resolve()


class TestInitAgentrcSuggestion:
    """Tests for #518: apm init suggests agentrc in Next Steps panel."""

    def setup_method(self):
        self.runner = CliRunner()
        try:
            self.original_dir = os.getcwd()
        except FileNotFoundError:
            self.original_dir = str(Path(__file__).parent.parent.parent)
            os.chdir(self.original_dir)

    def teardown_method(self):
        try:
            os.chdir(self.original_dir)
        except (FileNotFoundError, OSError):
            os.chdir(str(Path(__file__).parent.parent.parent))

    def test_agentrc_in_path_no_instructions_shows_next_step(self):
        """When agentrc is in PATH and no instructions exist, prepend step."""
        with self.runner.isolated_filesystem():
            with _agentrc_on_path("/usr/bin/agentrc"):
                result = self.runner.invoke(cli, ["init", "--yes"])
            assert result.exit_code == 0
            assert "agentrc init" in result.output

    def test_agentrc_not_in_path_prints_no_tip(self):
        """When agentrc is NOT in PATH, the default init path names no third-party tool (#4089)."""
        with self.runner.isolated_filesystem():
            with _agentrc_on_path(None):
                result = self.runner.invoke(cli, ["init", "--yes"])
            assert result.exit_code == 0
            assert "agentrc" not in result.output

    def test_agentrc_suppressed_when_copilot_instructions_exist(self):
        """When .github/copilot-instructions.md exists, no agentrc mention."""
        with self.runner.isolated_filesystem():
            Path(".github").mkdir()
            Path(".github/copilot-instructions.md").write_text("# My instructions\n")
            with _agentrc_on_path("/usr/bin/agentrc"):
                result = self.runner.invoke(cli, ["init", "--yes"])
            assert result.exit_code == 0
            assert "agentrc" not in result.output

    def test_agentrc_suppressed_when_agents_md_exists(self):
        """When AGENTS.md exists, no agentrc mention."""
        with self.runner.isolated_filesystem():
            Path("AGENTS.md").write_text("# Agents\n")
            with _agentrc_on_path(None):
                result = self.runner.invoke(cli, ["init", "--yes"])
            assert result.exit_code == 0
            assert "agentrc" not in result.output

    def test_agentrc_suppressed_when_instructions_dir_exists(self):
        """When .github/instructions/ dir exists, no agentrc mention."""
        with self.runner.isolated_filesystem():
            Path(".github").mkdir()
            Path(".github/instructions").mkdir()
            with _agentrc_on_path("/usr/bin/agentrc"):
                result = self.runner.invoke(cli, ["init", "--yes"])
            assert result.exit_code == 0
            assert "agentrc" not in result.output

    def test_agentrc_in_path_step_is_after_install(self):
        """agentrc init step appears after 'apm install' but before other steps."""
        with self.runner.isolated_filesystem():
            with _agentrc_on_path("/usr/bin/agentrc"):
                result = self.runner.invoke(cli, ["init", "--yes"])
            assert result.exit_code == 0
            agentrc_pos = result.output.find("agentrc init")
            install_pos = result.output.find("apm install")
            assert agentrc_pos != -1
            assert install_pos != -1
            assert agentrc_pos > install_pos

    def test_agentrc_suppressed_in_plugin_mode(self):
        """When invoked via 'apm plugin init', no agentrc mention."""
        with self.runner.isolated_filesystem():
            with _agentrc_on_path("/usr/bin/agentrc"):
                result = self.runner.invoke(cli, ["plugin", "init", "--yes", "my-plugin"])
            assert result.exit_code == 0
            assert "agentrc" not in result.output


class TestInitMetadataFlags:
    """Non-interactive metadata flags for `apm init` (issue #2146)."""

    def setup_method(self):
        self.runner = CliRunner()
        try:
            self.original_dir = os.getcwd()
        except FileNotFoundError:
            self.original_dir = str(Path(__file__).parent.parent.parent)
            os.chdir(self.original_dir)

    def teardown_method(self):
        try:
            os.chdir(self.original_dir)
        except (FileNotFoundError, OSError):
            os.chdir(str(Path(__file__).parent.parent.parent))

    def _read_yaml(self, path="apm.yml"):
        with open(path, encoding="utf-8") as f:
            return yaml.safe_load(f)

    def test_description_flag_overrides_boilerplate(self):
        """--description wins over the auto-detected boilerplate."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            os.chdir(tmp_dir)
            try:
                result = self.runner.invoke(
                    cli, ["init", "myproj", "--yes", "--description", "My cool project"]
                )

                assert result.exit_code == 0
                config = self._read_yaml(Path(tmp_dir) / "myproj" / "apm.yml")
                assert config["description"] == "My cool project"
            finally:
                os.chdir(self.original_dir)

    def test_version_flag_overrides_default(self):
        """--version replaces the hardcoded 1.0.0."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            os.chdir(tmp_dir)
            try:
                result = self.runner.invoke(cli, ["init", "myproj", "--yes", "--version", "0.1.0"])

                assert result.exit_code == 0
                config = self._read_yaml(Path(tmp_dir) / "myproj" / "apm.yml")
                assert config["version"] == "0.1.0"
            finally:
                os.chdir(self.original_dir)

    def test_author_flag_overrides_git_detection(self):
        """--author wins over git config user.name auto-detection."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            os.chdir(tmp_dir)
            try:
                result = self.runner.invoke(
                    cli, ["init", "myproj", "--yes", "--author", "Jane Dev"]
                )

                assert result.exit_code == 0
                config = self._read_yaml(Path(tmp_dir) / "myproj" / "apm.yml")
                assert config["author"] == "Jane Dev"
            finally:
                os.chdir(self.original_dir)

    def test_all_metadata_flags_together(self):
        """The full scripted-init invocation from the issue writes exact values."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            os.chdir(tmp_dir)
            try:
                result = self.runner.invoke(
                    cli,
                    [
                        "init",
                        "myproj",
                        "--yes",
                        "--description",
                        "My cool project",
                        "--version",
                        "0.1.0",
                        "--author",
                        "Jane Dev",
                    ],
                )

                assert result.exit_code == 0
                config = self._read_yaml(Path(tmp_dir) / "myproj" / "apm.yml")
                assert config["name"] == "myproj"
                assert config["version"] == "0.1.0"
                assert config["description"] == "My cool project"
                assert config["author"] == "Jane Dev"
            finally:
                os.chdir(self.original_dir)

    def test_name_flag_names_project_in_place(self):
        """--name sets the manifest name without creating a subdirectory."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            os.chdir(tmp_dir)
            try:
                result = self.runner.invoke(cli, ["init", "--yes", "--name", "custom-name"])

                assert result.exit_code == 0
                assert Path("apm.yml").exists(), "apm.yml must be written in place"
                assert not Path("custom-name").exists(), "--name must not mkdir"
                assert self._read_yaml()["name"] == "custom-name"
            finally:
                os.chdir(self.original_dir)

    def test_name_flag_applies_with_explicit_dot(self):
        """`apm init . --name x` is still the in-place case."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            os.chdir(tmp_dir)
            try:
                result = self.runner.invoke(cli, ["init", ".", "--yes", "--name", "dot-name"])

                assert result.exit_code == 0
                assert self._read_yaml()["name"] == "dot-name"
            finally:
                os.chdir(self.original_dir)

    def test_positional_arg_wins_over_name_flag_with_warning(self):
        """Positional arg keeps its mkdir contract; --name is reported, not dropped."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            os.chdir(tmp_dir)
            try:
                result = self.runner.invoke(
                    cli, ["init", "myproj", "--yes", "--name", "ignored-name"]
                )

                assert result.exit_code == 0
                config = self._read_yaml(Path(tmp_dir) / "myproj" / "apm.yml")
                assert config["name"] == "myproj"
                output = " ".join(result.output.split())
                assert "--name" in output and "ignored" in output.lower()
            finally:
                os.chdir(self.original_dir)

    def test_name_flag_rejects_path_separators(self):
        """--name gets the same validation the interactive prompt enforces."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            os.chdir(tmp_dir)
            try:
                result = self.runner.invoke(cli, ["init", "--yes", "--name", "../evil"])

                assert result.exit_code == 1
                assert not Path("apm.yml").exists()
            finally:
                os.chdir(self.original_dir)

    def test_flags_seed_interactive_prompts(self):
        """Outside --yes the flags seed prompt defaults instead of being dropped."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            os.chdir(tmp_dir)
            try:
                # Accept every default, then: target prompt (y/done) + confirm.
                result = self.runner.invoke(
                    cli,
                    [
                        "init",
                        "--name",
                        "seeded-name",
                        "--version",
                        "9.9.9",
                        "--description",
                        "Seeded description",
                        "--author",
                        "Seeded Author",
                    ],
                    input="\n\n\n\ny\ndone\ny\n",
                )

                assert result.exit_code == 0
                config = self._read_yaml()
                assert config["name"] == "seeded-name"
                assert config["version"] == "9.9.9"
                assert config["description"] == "Seeded description"
                assert config["author"] == "Seeded Author"
            finally:
                os.chdir(self.original_dir)

    def test_plugin_init_unaffected_by_new_params(self):
        """`apm plugin init` does not pass metadata flags; it must still work."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            os.chdir(tmp_dir)
            try:
                result = self.runner.invoke(cli, ["plugin", "init", "my-plugin", "--yes"])

                assert result.exit_code == 0
                config = self._read_yaml(Path(tmp_dir) / "my-plugin" / "apm.yml")
                assert config["name"] == "my-plugin"
                # Plugin mode keeps its own 0.1.0 default.
                assert config["version"] == "0.1.0"
            finally:
                os.chdir(self.original_dir)

    def test_explicit_version_survives_plugin_default(self):
        """--version must not be clobbered by the plugin-mode 0.1.0 default."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            os.chdir(tmp_dir)
            try:
                result = self.runner.invoke(
                    cli, ["plugin", "init", "my-plugin", "--yes", "--version", "2.0.0"]
                )

                assert result.exit_code == 0
                config = self._read_yaml(Path(tmp_dir) / "my-plugin" / "apm.yml")
                assert config["version"] == "2.0.0"
            finally:
                os.chdir(self.original_dir)

    @pytest.mark.parametrize(
        ("flag", "field", "value"),
        [
            ("--name", "name", "flag-name"),
            ("--description", "description", "Flag description"),
            ("--version", "version", "3.2.1"),
            ("--author", "author", "Flag Author"),
        ],
    )
    def test_each_flag_with_yes(self, flag, field, value):
        """Each metadata flag alone sets its apm.yml field under --yes."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            os.chdir(tmp_dir)
            try:
                result = self.runner.invoke(cli, ["init", "--yes", flag, value])

                assert result.exit_code == 0, result.output
                assert self._read_yaml()[field] == value
            finally:
                os.chdir(self.original_dir)

    @pytest.mark.parametrize(
        ("flag", "field", "value"),
        [
            ("--name", "name", "piped-name"),
            ("--description", "description", "Piped description"),
            ("--version", "version", "4.5.6"),
            ("--author", "author", "Piped Author"),
        ],
    )
    def test_each_flag_with_non_tty_input(self, flag, field, value):
        """Without --yes, piped (non-TTY) input that accepts defaults keeps each flag."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            os.chdir(tmp_dir)
            try:
                # Four metadata prompts accept their seeded defaults, then confirm.
                result = self.runner.invoke(
                    cli,
                    ["init", "--target", "copilot", flag, value],
                    input="\n\n\n\ny\n",
                )

                assert result.exit_code == 0, result.output
                assert self._read_yaml()[field] == value
            finally:
                os.chdir(self.original_dir)

    def test_defaults_unchanged_without_flags(self):
        """Without metadata flags, --yes keeps the existing auto-detected defaults."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            project_dir = Path(tmp_dir) / "plain-project"
            project_dir.mkdir()
            os.chdir(project_dir)
            try:
                with patch(
                    "apm_cli.commands._helpers._auto_detect_author", return_value="Git User"
                ):
                    result = self.runner.invoke(cli, ["init", "--yes"])

                assert result.exit_code == 0, result.output
                config = self._read_yaml()
                assert config["name"] == "plain-project"
                assert config["version"] == "1.0.0"
                assert config["description"] == "APM project for plain-project"
                assert config["author"] == "Git User"
            finally:
                os.chdir(self.original_dir)

    @pytest.mark.parametrize("bad_name", ["", "   ", "a/b", "a\\b", ".."])
    def test_name_flag_rejects_names_the_prompt_rejects(self, bad_name):
        """--name applies the interactive project-name rule, including empty input."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            os.chdir(tmp_dir)
            try:
                result = self.runner.invoke(cli, ["init", "--yes", "--name", bad_name])

                assert result.exit_code == 1
                assert "Invalid project name" in result.output
                assert "empty or whitespace-only" in " ".join(result.output.split())
                assert not Path("apm.yml").exists()
            finally:
                os.chdir(self.original_dir)

    @pytest.mark.parametrize("bad_version", ["", "   "])
    def test_version_flag_rejects_empty_version(self, bad_version):
        """--version must be non-empty, as apm.yml requires."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            os.chdir(tmp_dir)
            try:
                result = self.runner.invoke(cli, ["init", "--yes", "--version", bad_version])

                assert result.exit_code == 1
                assert "Invalid project version" in result.output
                assert "omit --version" in " ".join(result.output.split())
                assert not Path("apm.yml").exists()
            finally:
                os.chdir(self.original_dir)

    def test_flag_values_are_trimmed_like_prompt_answers(self):
        """Flag values get the same whitespace trimming as prompt answers."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            os.chdir(tmp_dir)
            try:
                result = self.runner.invoke(
                    cli,
                    ["init", "--yes", "--name", "  trimmed  ", "--version", " 2.0.0 "],
                )

                assert result.exit_code == 0, result.output
                config = self._read_yaml()
                assert config["name"] == "trimmed"
                assert config["version"] == "2.0.0"
            finally:
                os.chdir(self.original_dir)

    def test_explicit_empty_author_seeds_prompt_instead_of_git(self):
        """An explicit empty --author is a value, not a request for git detection."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            os.chdir(tmp_dir)
            try:
                with patch(
                    "apm_cli.commands._helpers._auto_detect_author", return_value="Git User"
                ):
                    result = self.runner.invoke(
                        cli,
                        ["init", "--target", "copilot", "--author", ""],
                        input="\n\n\n\ny\n",
                    )

                assert result.exit_code == 0, result.output
                assert self._read_yaml()["author"] == ""
            finally:
                os.chdir(self.original_dir)

    def test_apply_implies_discover(self):
        """`init --apply` runs discovery instead of demanding --discover (#3994)."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            os.chdir(tmp_dir)
            try:
                with patch("apm_cli.commands.init.run_discover") as run_discover:
                    result = self.runner.invoke(cli, ["init", "--apply", "--yes"])

                assert result.exit_code == 0, result.output
                assert run_discover.call_args.kwargs["write"] is True
                assert not Path("apm.yml").exists()
            finally:
                os.chdir(self.original_dir)

    @pytest.mark.parametrize("flag", ["--name", "--description", "--version", "--author"])
    def test_discover_rejects_metadata_flags(self, flag):
        """--discover never writes a manifest, so metadata flags are refused, not dropped."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            os.chdir(tmp_dir)
            try:
                result = self.runner.invoke(cli, ["init", "--discover", flag, "value"])

                assert result.exit_code == 2
                assert "--discover cannot" in result.output
            finally:
                os.chdir(self.original_dir)
