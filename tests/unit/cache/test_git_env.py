"""Tests for git subprocess environment sanitization."""

import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from urllib.parse import urlsplit

import pytest

from apm_cli.utils import git_env
from apm_cli.utils.git_env import (
    _STRIP_GIT_VARS,
    GitConfigEntry,
    GitUrlRewriteError,
    GitUrlRewriteProbeError,
    _GitConfigSnapshot,
    _resolve_trusted_executable,
    checkout_git_worktree,
    clone_git_worktree,
    get_gh_executable,
    get_git_executable,
    git_line_ending_pin_args,
    git_network_env,
    git_remote_refs,
    git_subprocess_env,
    git_subprocess_error_text,
    git_url_has_authorization,
    redact_git_diagnostic,
    reset_git_cache,
    set_git_authorization_header,
)

# Entire module: this is the canonical owner of resolved,
# PATH-independent git executable lookup (microsoft/apm#2233's bare
# ["git", ...] argv WinError 2 class). Selected by the PR-time Windows
# Compatibility Gate via `pytest -m windows_compat`; also runs on
# every other OS.
pytestmark = [pytest.mark.component, pytest.mark.windows_compat]
_REAL_SUBPROCESS_RUN = subprocess.run


class _FakeGitConfigChild:
    """Stand in for the ``git config`` child process started through ``subprocess.Popen``.

    Every start is recorded; the first *time_out* bounded waits expire.
    """

    def __init__(
        self,
        returncode: int = 0,
        *,
        stdout: bytes = b"",
        stderr: bytes = b"",
        time_out: int = 0,
    ) -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr
        self.time_out = time_out
        self.commands: list[list[str]] = []
        self.timeouts: list[float] = []

    def __call__(self, command, **_kwargs) -> "_FakeGitConfigChild":
        self.commands.append(list(command))
        return self

    def communicate(self, timeout: float | None = None) -> tuple[bytes, bytes]:
        if timeout is not None:
            self.timeouts.append(timeout)
            if len(self.timeouts) <= self.time_out:
                raise subprocess.TimeoutExpired(self.commands[-1], timeout)
        return self.stdout, self.stderr

    def kill(self) -> None:
        return None


def _tool(directory: Path, name: str) -> Path:
    """Place a stand-in executable named *name* in *directory*; it is never run."""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (f"{name}.exe" if os.name == "nt" else name)
    path.write_bytes(b"")
    path.chmod(0o755)
    return path


def _run_real_git_config_and_fake_clone(args, **kwargs):
    """Use real local config parsing while preventing any clone network I/O."""
    if len(args) > 1 and args[1] == "config":
        return _REAL_SUBPROCESS_RUN(args, **kwargs)
    return subprocess.CompletedProcess(args, 0, stdout="", stderr="")


@pytest.mark.skipif(sys.version_info < (3, 12), reason="Modern qualified PATHEXT lookup")
@pytest.mark.parametrize("name", ["git", "gh"])
def test_modern_windows_missing_lookup_scales_linearly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """Count real stdlib candidate probes without repeating modern PATHEXT scans."""
    project = tmp_path / "project"
    trusted_bin = tmp_path / "tools"
    project.mkdir()
    trusted_bin.mkdir()
    monkeypatch.chdir(project)
    monkeypatch.setattr(shutil, "sys", SimpleNamespace(platform="win32"))
    counts = []
    for size in (20, 200):
        extensions = [f".EXT{index}" for index in range(size)]
        monkeypatch.setenv("PATHEXT", os.pathsep.join(extensions))
        monkeypatch.setattr(
            git_env,
            "os",
            SimpleNamespace(
                name="nt",
                path=os.path,
                pathsep=";",
                environ={"PATHEXT": ";".join(extensions)},
                get_exec_path=lambda: [str(trusted_bin)],
            ),
        )
        with patch("shutil._access_check", return_value=False) as access:
            with pytest.raises(FileNotFoundError, match="trusted PATH"):
                _resolve_trusted_executable(name)
            counts.append(access.call_count)

    assert counts == [20, 200]


@pytest.mark.trusted_executable
class TestGetGitExecutable:
    """Test cached git binary lookup."""

    def setup_method(self) -> None:
        reset_git_cache()

    def teardown_method(self) -> None:
        reset_git_cache()

    def test_returns_git_path(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        git = _tool(tmp_path / "bin", "git")
        monkeypatch.setenv("PATH", str(tmp_path / "bin"))
        assert get_git_executable() == str(git.resolve())

    def test_cached_after_first_call(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """Resolution runs only once: a later PATH change does not move it."""
        first = _tool(tmp_path / "first", "git")
        monkeypatch.setenv("PATH", str(tmp_path / "first"))
        assert get_git_executable() == str(first.resolve())
        _tool(tmp_path / "second", "git")
        monkeypatch.setenv("PATH", str(tmp_path / "second"))
        assert get_git_executable() == str(first.resolve())

    def test_raises_if_git_not_found(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        (tmp_path / "empty").mkdir()
        monkeypatch.setenv("PATH", str(tmp_path / "empty"))
        with pytest.raises(FileNotFoundError, match=r"git executable not found"):
            get_git_executable()

    def test_transient_failure_does_not_poison_later_resolution(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A transient PATH miss raises but remains retryable."""
        (tmp_path / "bin").mkdir()
        monkeypatch.setenv("PATH", str(tmp_path / "bin"))
        with pytest.raises(FileNotFoundError):
            get_git_executable()

        git = _tool(tmp_path / "bin", "git")
        assert get_git_executable() == str(git.resolve())


@pytest.mark.trusted_executable
class TestGetGhExecutable:
    """Test cached GitHub CLI binary lookup."""

    def setup_method(self) -> None:
        reset_git_cache()

    def teardown_method(self) -> None:
        reset_git_cache()

    def test_missing_gh_has_actionable_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        (tmp_path / "empty").mkdir()
        monkeypatch.setenv("PATH", str(tmp_path / "empty"))
        with pytest.raises(FileNotFoundError, match=r"Please install it"):
            get_gh_executable()


@pytest.mark.trusted_executable
class TestResolveTrustedExecutable:
    """Test exclusion of executable candidates controlled by the project."""

    def test_skips_path_directories_inside_worktree(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        project = tmp_path / "project"
        project_bin = project / "bin"
        nested_cwd = project / "packages" / "example"
        trusted_bin = tmp_path / "tools"
        (project / ".git").mkdir(parents=True)
        project_bin.mkdir(parents=True)
        nested_cwd.mkdir(parents=True)
        trusted_bin.mkdir()
        monkeypatch.chdir(nested_cwd)

        with (
            patch("os.get_exec_path", return_value=[str(project_bin), str(trusted_bin)]),
            patch("shutil.which", return_value=str(trusted_bin / "git")) as mock_which,
        ):
            result = _resolve_trusted_executable("git")

        assert result == str((trusted_bin / "git").resolve())
        mock_which.assert_called_once_with(str(trusted_bin / "git"))

    @pytest.mark.parametrize("name", ["git", "gh"])
    @pytest.mark.parametrize("extension", [".EXE", ".CMD"])
    def test_real_lookup_expands_extensions_without_searching_project_cwd(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, extension: str
    ) -> None:
        """Real filesystem lookup honors PATH even with a project-local shadow."""
        project = tmp_path / "project"
        trusted_bin = tmp_path / "trusted tools"
        (project / ".git").mkdir(parents=True)
        trusted_bin.mkdir()
        filename = f"{name}{extension}" if sys.platform == "win32" else name
        trusted_executable = trusted_bin / filename
        trusted_executable.touch()
        trusted_executable.chmod(0o700)
        shadow = project / filename
        shadow.touch()
        shadow.chmod(0o700)
        monkeypatch.chdir(project)
        monkeypatch.setenv("PATH", os.pathsep.join([str(project), str(trusted_bin)]))
        monkeypatch.setenv("PATHEXT", ".EXE;.CMD")
        monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)

        assert _resolve_trusted_executable(name) == str(trusted_executable.resolve())

    @pytest.mark.parametrize("name", ["git", "gh"])
    @pytest.mark.parametrize("marker", [".git", "apm.yml"])
    def test_real_lookup_excludes_nested_project_path(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, marker: str
    ) -> None:
        """Both repository and manifest roots exclude executable descendants."""
        project = tmp_path / "project"
        nested = project / "nested"
        nested.mkdir(parents=True)
        (project / marker).touch()
        filename = f"{name}.exe" if sys.platform == "win32" else name
        executable = project / filename
        executable.touch()
        executable.chmod(0o700)
        monkeypatch.chdir(nested)
        monkeypatch.setenv("PATH", str(project))
        monkeypatch.setenv("PATHEXT", ".EXE")

        with pytest.raises(FileNotFoundError, match="is inside the project"):
            _resolve_trusted_executable(name)

    @pytest.mark.parametrize("name", ["git", "gh"])
    def test_real_lookup_preserves_path_order(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
    ) -> None:
        """An earlier trusted PATH directory wins without recursive discovery."""
        project = tmp_path / "project"
        project.mkdir()
        directories = [tmp_path / "first", tmp_path / "second"]
        filename = f"{name}.exe" if sys.platform == "win32" else name
        for directory in directories:
            directory.mkdir()
            executable = directory / filename
            executable.touch()
            executable.chmod(0o700)
        monkeypatch.chdir(project)
        monkeypatch.setenv("PATH", os.pathsep.join(map(str, directories)))
        monkeypatch.setenv("PATHEXT", ".EXE")

        assert _resolve_trusted_executable(name) == str((directories[0] / filename).resolve())

    @pytest.mark.parametrize("name", ["git", "gh"])
    def test_real_lookup_rejects_symlink_into_project(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
    ) -> None:
        """A trusted directory cannot redirect execution into the excluded project."""
        project = tmp_path / "project"
        trusted_bin = tmp_path / "tools"
        (project / ".git").mkdir(parents=True)
        trusted_bin.mkdir()
        filename = f"{name}.exe" if sys.platform == "win32" else name
        target = project / filename
        target.touch()
        target.chmod(0o700)
        (trusted_bin / filename).symlink_to(target)
        monkeypatch.chdir(project)
        monkeypatch.setenv("PATH", str(trusted_bin))
        monkeypatch.setenv("PATHEXT", ".EXE")

        with pytest.raises(FileNotFoundError, match="is inside the project"):
            _resolve_trusted_executable(name)

    def test_rejects_candidate_resolving_inside_worktree(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        project = tmp_path / "project"
        trusted_bin = tmp_path / "tools"
        (project / ".git").mkdir(parents=True)
        trusted_bin.mkdir()
        monkeypatch.chdir(project)

        with (
            patch("os.get_exec_path", return_value=[str(trusted_bin)]),
            patch("shutil.which", return_value=str(project / "git")),
            pytest.raises(FileNotFoundError),
        ):
            _resolve_trusted_executable("git")


def _assert_resolves_to(result: str, tool: Path) -> None:
    """The lookup returned the stand-in *tool*, which exists on disk."""
    assert result == str(tool.resolve())
    assert Path(result).is_file()


_USER_TOOL_DIRS = [
    pytest.param(Path(".local") / "bin", id="posix"),
    pytest.param(Path("AppData") / "Local" / "Programs" / "Git" / "cmd", id="windows"),
]


@pytest.mark.trusted_executable
class TestTrustedExecutableUnderHome:
    """Helper tools under HOME resolve unless a project below HOME encloses them (#5006)."""

    @staticmethod
    def _layout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        home = (tmp_path / "Users" / "dev user").resolve()
        home.mkdir(parents=True)
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
        return home

    @pytest.mark.parametrize("tool_dir", _USER_TOOL_DIRS)
    def test_cwd_is_home_without_marker_resolves(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool_dir: Path
    ) -> None:
        home = self._layout(tmp_path, monkeypatch)
        git = _tool(home / tool_dir, "git")
        monkeypatch.chdir(home)

        with patch("os.get_exec_path", return_value=[str(home / tool_dir)]):
            _assert_resolves_to(_resolve_trusted_executable("git"), git)

    @pytest.mark.parametrize("tool_dir", _USER_TOOL_DIRS)
    def test_unmarked_cwd_below_home_still_resolves_home_tool(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool_dir: Path
    ) -> None:
        home = self._layout(tmp_path, monkeypatch)
        git = _tool(home / tool_dir, "git")
        downloads = home / "Downloads"
        downloads.mkdir()
        monkeypatch.chdir(downloads)

        with patch("os.get_exec_path", return_value=[str(home / tool_dir)]):
            _assert_resolves_to(_resolve_trusted_executable("git"), git)

    @pytest.mark.parametrize("tool_dir", _USER_TOOL_DIRS)
    def test_dotfiles_git_at_home_is_not_the_project(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool_dir: Path
    ) -> None:
        home = self._layout(tmp_path, monkeypatch)
        (home / ".git").mkdir()
        git = _tool(home / tool_dir, "git")
        cwd = home / "work" / "x"
        cwd.mkdir(parents=True)
        monkeypatch.chdir(cwd)

        with patch("os.get_exec_path", return_value=[str(home / tool_dir)]):
            _assert_resolves_to(_resolve_trusted_executable("git"), git)

    @pytest.mark.parametrize("tool_dir", _USER_TOOL_DIRS)
    def test_dotfiles_git_keeps_cwd_guard_for_unmarked_dir_below_home(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool_dir: Path
    ) -> None:
        home = self._layout(tmp_path, monkeypatch)
        (home / ".git").mkdir()
        git = _tool(home / tool_dir, "git")
        cwd = home / "Downloads" / "x"
        _tool(cwd / "bin", "git")
        monkeypatch.chdir(cwd)

        with patch("os.get_exec_path", return_value=[str(cwd / "bin"), str(home / tool_dir)]):
            _assert_resolves_to(_resolve_trusted_executable("git"), git)

    @pytest.mark.parametrize("tool_dir", _USER_TOOL_DIRS)
    def test_monorepo_git_root_still_excludes_its_bin_from_nested_manifest_dir(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool_dir: Path
    ) -> None:
        home = self._layout(tmp_path, monkeypatch)
        repo = home / "code" / "repo"
        (repo / ".git").mkdir(parents=True)
        cwd = repo / "packages" / "p"
        cwd.mkdir(parents=True)
        (cwd / "apm.yml").write_text("name: p\n", encoding="utf-8")
        _tool(repo / "bin", "git")
        outside = _tool(home / tool_dir, "git")
        monkeypatch.chdir(cwd)

        with patch("os.get_exec_path", return_value=[str(repo / "bin"), str(home / tool_dir)]):
            _assert_resolves_to(_resolve_trusted_executable("git"), outside)

    @pytest.mark.parametrize("tool_dir", _USER_TOOL_DIRS)
    def test_nearest_marker_wins_over_dotfiles_git(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool_dir: Path
    ) -> None:
        home = self._layout(tmp_path, monkeypatch)
        (home / ".git").mkdir()
        project = home / "code" / "p"
        project.mkdir(parents=True)
        (project / "apm.yml").write_text("name: p\n", encoding="utf-8")
        git = _tool(home / tool_dir, "git")
        monkeypatch.chdir(project)

        with patch("os.get_exec_path", return_value=[str(home / tool_dir)]):
            _assert_resolves_to(_resolve_trusted_executable("git"), git)

    def test_marker_above_home_excludes_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home = self._layout(tmp_path, monkeypatch)
        (home.parent / ".git").mkdir()
        git = _tool(home / ".local" / "bin", "git")
        cwd = home / "work"
        cwd.mkdir()
        monkeypatch.chdir(cwd)

        with patch("os.get_exec_path", return_value=[str(home / ".local" / "bin")]):
            _assert_resolves_to(_resolve_trusted_executable("git"), git)

    @pytest.mark.parametrize("name", ["git", "gh"])
    def test_tool_only_inside_project_names_path_and_root(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
    ) -> None:
        home = self._layout(tmp_path, monkeypatch)
        project = home / "code" / "p"
        (project / ".git").mkdir(parents=True)
        shadow = _tool(project / "bin", name)
        monkeypatch.chdir(project)

        with (
            patch("os.get_exec_path", return_value=[str(project / "bin")]),
            pytest.raises(FileNotFoundError) as excinfo,
        ):
            _resolve_trusted_executable(name)

        message = str(excinfo.value)
        expected = f"{name} at {shadow.resolve()} is inside the project {project.resolve()}"
        assert expected in message
        assert "Install" in message
        assert message.isascii()

    def test_get_git_executable_surfaces_project_message(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home = self._layout(tmp_path, monkeypatch)
        project = home / "code" / "p"
        (project / ".git").mkdir(parents=True)
        _tool(project / "bin", "git")
        monkeypatch.chdir(project)
        reset_git_cache()

        with (
            patch("os.get_exec_path", return_value=[str(project / "bin")]),
            pytest.raises(FileNotFoundError) as excinfo,
        ):
            get_git_executable()

        assert "is inside the project" in str(excinfo.value)
        assert "Please install git" not in str(excinfo.value)

    def test_tool_inside_and_outside_project_resolves_outside(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home = self._layout(tmp_path, monkeypatch)
        project = home / "code" / "p"
        project.mkdir(parents=True)
        (project / "apm.yml").write_text("name: p\n", encoding="utf-8")
        _tool(project / "bin", "git")
        outside = _tool(home / ".local" / "bin", "git")
        monkeypatch.chdir(project)

        with patch(
            "os.get_exec_path",
            return_value=[str(project / "bin"), str(home / ".local" / "bin")],
        ):
            _assert_resolves_to(_resolve_trusted_executable("git"), outside)

    def test_trusted_path_environment_keeps_home_entries(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from apm_cli.utils.git_env import trusted_path_environment

        home = self._layout(tmp_path, monkeypatch)
        (home / ".git").mkdir()
        bin_dir = home / ".local" / "bin"
        bin_dir.mkdir(parents=True)
        cwd = home / "work"
        cwd.mkdir()
        monkeypatch.chdir(cwd)

        env = trusted_path_environment({"PATH": str(bin_dir)})

        assert env["PATH"] == str(bin_dir.resolve())
        assert (bin_dir / "x").parent.is_dir()


class TestGitSubprocessEnv:
    """Test environment sanitization."""

    def test_strips_git_dir(self) -> None:
        with patch.dict(os.environ, {"GIT_DIR": "/some/path/.git"}):
            env = git_subprocess_env()
            assert "GIT_DIR" not in env

    def test_strips_git_work_tree(self) -> None:
        with patch.dict(os.environ, {"GIT_WORK_TREE": "/some/path"}):
            env = git_subprocess_env()
            assert "GIT_WORK_TREE" not in env

    def test_strips_git_index_file(self) -> None:
        with patch.dict(os.environ, {"GIT_INDEX_FILE": "/tmp/index"}):
            env = git_subprocess_env()
            assert "GIT_INDEX_FILE" not in env

    def test_strips_all_ambient_vars(self) -> None:
        env_override = {var: "value" for var in _STRIP_GIT_VARS}
        with patch.dict(os.environ, env_override):
            env = git_subprocess_env()
            for var in _STRIP_GIT_VARS:
                assert var not in env

    def test_strips_repository_local_behavior_vars(self) -> None:
        local_state = {
            "GIT_GRAFT_FILE": "/repo/info/grafts",
            "GIT_IMPLICIT_WORK_TREE": "0",
            "GIT_NO_REPLACE_OBJECTS": "1",
            "GIT_PREFIX": "nested/",
        }
        with patch.dict(os.environ, local_state):
            env = git_subprocess_env()
        assert not local_state.keys() & env.keys()

    def test_preserves_git_ssh_command(self) -> None:
        with patch.dict(os.environ, {"GIT_SSH_COMMAND": "ssh -i ~/.ssh/id_rsa"}):
            env = git_subprocess_env()
            assert env["GIT_SSH_COMMAND"] == "ssh -i ~/.ssh/id_rsa"

    def test_preserves_git_config_global(self) -> None:
        with patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": "/etc/gitconfig"}):
            env = git_subprocess_env()
            assert env["GIT_CONFIG_GLOBAL"] == "/etc/gitconfig"

    def test_replaces_an_inherited_ssh_askpass(self) -> None:
        """An inherited askpass could answer a prompt: the non-answering one replaces it."""
        from apm_cli.utils.git_env import non_answering_askpass

        with patch.dict(os.environ, {"SSH_ASKPASS": "/usr/lib/ssh/ssh-askpass"}):
            env = git_subprocess_env()
            assert env["SSH_ASKPASS"] == non_answering_askpass()

    def test_preserves_git_terminal_prompt(self) -> None:
        with patch.dict(os.environ, {"GIT_TERMINAL_PROMPT": "0"}):
            env = git_subprocess_env()
            assert env["GIT_TERMINAL_PROMPT"] == "0"

    def test_preserves_regular_env_vars(self) -> None:
        with patch.dict(os.environ, {"HOME": "/home/user", "PATH": "/usr/bin"}):
            env = git_subprocess_env()
            assert env["HOME"] == "/home/user"
            assert env["PATH"] == "/usr/bin"

    def test_strips_pyinstaller_ld_library_path_when_frozen(self) -> None:
        with (
            patch.object(sys, "frozen", True, create=True),
            patch.dict(os.environ, {"LD_LIBRARY_PATH": "/bundle/internal"}, clear=True),
        ):
            env = git_subprocess_env()
            assert "LD_LIBRARY_PATH" not in env

    def test_restores_original_ld_library_path_when_frozen(self) -> None:
        with (
            patch.object(sys, "frozen", True, create=True),
            patch.dict(
                os.environ,
                {
                    "LD_LIBRARY_PATH": "/bundle/internal",
                    "LD_LIBRARY_PATH_ORIG": "/custom/lib",
                },
                clear=True,
            ),
        ):
            env = git_subprocess_env()
            assert env["LD_LIBRARY_PATH"] == "/custom/lib"
            assert "LD_LIBRARY_PATH_ORIG" not in env

    def test_preserves_ld_library_path_when_not_frozen(self) -> None:
        with patch.dict(os.environ, {"LD_LIBRARY_PATH": "/custom/lib"}, clear=True):
            env = git_subprocess_env()
            assert env["LD_LIBRARY_PATH"] == "/custom/lib"

    def test_subprocess_error_text_prefers_captured_stderr(self) -> None:
        exc = subprocess.CalledProcessError(
            128,
            ["git", "fetch"],
            output=b"fallback output",
            stderr=b"fatal: missing ref\n",
        )
        assert git_subprocess_error_text(exc) == "fatal: missing ref"

    def test_subprocess_environment_forces_trace_redaction(self) -> None:
        with patch.dict(os.environ, {"GIT_TRACE_REDACT": "0"}, clear=True):
            env = git_subprocess_env()

        assert env["GIT_TRACE_REDACT"] == "1"

    def test_subprocess_error_text_redacts_authorization_header(self) -> None:
        exc = subprocess.CalledProcessError(
            128,
            ["git", "fetch"],
            stderr="trace: Authorization: Basic secret-value\nfatal: denied",
        )

        message = git_subprocess_error_text(exc)

        assert "Authorization: ******" in message
        assert "secret-value" not in message

    @pytest.mark.parametrize(
        "secret",
        (
            "github_pat_" + "A" * 30,
            "ghp_" + "B" * 36,
            "glpat-" + "C" * 24,
            "glrt-" + "R" * 24,
            "eyJ" + "A" * 20 + "." + "B" * 20 + "." + "C" * 20,
            "D" * 75 + "AZDO" + "E" * 5,
            "F" * 52,
        ),
        ids=(
            "github-fine-grained",
            "github-classic",
            "gitlab-pat",
            "gitlab-runner",
            "aad-jwt",
            "ado-new",
            "ado-legacy",
        ),
    )
    def test_subprocess_error_text_redacts_bare_platform_tokens(self, secret: str) -> None:
        exc = subprocess.CalledProcessError(
            128,
            ["git", "fetch"],
            stderr=f"remote: rejected credential {secret}\nfatal: denied",
        )

        message = git_subprocess_error_text(exc)

        assert secret not in message
        assert "***" in message

    @pytest.mark.parametrize(
        ("text", "secrets", "kept"),
        (
            (
                "fatal: could not read from user:hunter2@example.com:owner/repo.git",
                ("hunter2",),
                "***@example.com:owner/repo.git",
            ),
            (
                "fatal: unable to access 'https://user:s3cr3t w0rd@example.com/owner/repo.git/': 401",
                ("s3cr3t", "w0rd"),
                "https://***@example.com/owner/repo.git/",
            ),
        ),
        ids=("scp-like-user-password", "https-userinfo-with-space"),
    )
    def test_diagnostic_redacts_scp_and_spaced_userinfo(
        self, text: str, secrets: tuple[str, ...], kept: str
    ) -> None:
        message = redact_git_diagnostic(text)

        assert not [secret for secret in secrets if secret in message]
        assert kept in message

    @pytest.mark.parametrize(
        ("text", "expected"),
        (
            ("fatal: git@github.com:owner/repo.git not found", None),
            (
                "fatal: https://user:pw@example.com:8443/owner/repo.git denied",
                "fatal: https://***@example.com:8443/owner/repo.git denied",
            ),
        ),
        ids=("scp-like-without-password", "https-with-port"),
    )
    def test_diagnostic_keeps_remotes_without_secrets_readable(
        self, text: str, expected: str | None
    ) -> None:
        assert redact_git_diagnostic(text) == (expected or text)

    def test_subprocess_error_text_redacts_private_key_path_but_keeps_ssh_cause(self) -> None:
        exc = subprocess.CalledProcessError(
            128,
            ["git", "clone"],
            stderr=(
                "Enter passphrase for key '/Users/alice/.ssh/id_private':\n"
                "Host key verification failed.\n"
            ),
        )

        message = git_subprocess_error_text(exc)

        assert "/Users/alice/.ssh/id_private" not in message
        assert "Host key verification failed." in message

    def test_rewrite_probe_failure_shows_first_redacted_stderr_line(self) -> None:
        token = "ghp_" + "Q7xR2mK9pL4vN8wT3yZ6bC1dF5gH0jS2aE4u"
        child = _FakeGitConfigChild(
            128,
            stderr=(
                f"error: invalid key: https://x-access-token:{token}@github.com/\n"
                "fatal: unable to parse command-line config\n"
            ).encode(),
        )
        with (
            patch("subprocess.Popen", child),
            pytest.raises(GitUrlRewriteProbeError) as raised,
        ):
            git_network_env("https://git.example.com/acme/repo")

        message = str(raised.value)
        assert message == (
            "Unable to verify Git URL rewrite safety (Git config probe failed: "
            "invalid key: https://***@github.com/); check Git configuration with "
            "'git config --show-origin --list' and retry"
        )
        assert token not in message
        assert "x-access-token" not in message
        assert "unable to parse" not in message

    def test_rewrite_probe_retries_once_after_timeout(self) -> None:
        child = _FakeGitConfigChild(time_out=1)
        with patch("subprocess.Popen", child):
            env = git_network_env("https://git.example.com/acme/repo")

        assert env["GIT_TRACE_REDACT"] == "1"
        assert child.timeouts == [10, 30]
        assert len(child.commands) == 2

    def test_rewrite_probe_still_fails_closed_after_retry_timeouts(self) -> None:
        child = _FakeGitConfigChild(time_out=2)
        with (
            patch("subprocess.Popen", child),
            pytest.raises(GitUrlRewriteProbeError) as raised,
        ):
            git_network_env("https://git.example.com/acme/repo")

        message = str(raised.value)
        assert "Git config probe timed out" in message
        assert "check Git configuration and retry" in message
        assert "'git config --show-origin --list'" in message
        assert child.timeouts == [10, 30]

    def test_clone_retains_url_rewrite_without_restoring_parent_auth(self, tmp_path) -> None:
        config = tmp_path / "gitconfig"
        config.write_text("", encoding="ascii")
        parent = {
            "PATH": os.environ["PATH"],
            "GITHUB_TOKEN": "ambient-token",
            "GIT_CONFIG_GLOBAL": str(config),
            "GIT_HTTP_EXTRAHEADER": "Authorization: Basic stale",
            "GIT_CONFIG_PARAMETERS": "'http.extraheader=Authorization: Basic stale'",
            "GIT_CONFIG_COUNT": "2",
            "GIT_CONFIG_KEY_0": "http.extraheader",
            "GIT_CONFIG_VALUE_0": "Authorization: Basic stale",
            "GIT_CONFIG_KEY_1": "url.file:///fixture/.insteadOf",
            "GIT_CONFIG_VALUE_1": "https://git.example.com/acme/repo",
        }
        resolved = {
            "PATH": os.environ["PATH"],
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "credential.helper",
            "GIT_CONFIG_VALUE_0": "",
        }
        with (
            patch.dict(os.environ, parent, clear=True),
            patch(
                "subprocess.run",
                side_effect=_run_real_git_config_and_fake_clone,
            ) as run,
        ):
            clone_git_worktree(
                "https://git.example.com/acme/repo",
                tmp_path / "clone",
                env=resolved,
            )

        child = run.call_args_list[-1].kwargs["env"]
        assert "GITHUB_TOKEN" not in child
        assert "GIT_HTTP_EXTRAHEADER" not in child
        assert "GIT_CONFIG_PARAMETERS" not in child
        assert child["GIT_CONFIG_GLOBAL"] == os.devnull
        entries = {
            (
                child.get(f"GIT_CONFIG_KEY_{index}", ""),
                child.get(f"GIT_CONFIG_VALUE_{index}", ""),
            )
            for index in range(int(child["GIT_CONFIG_COUNT"]))
        }
        assert (
            "url.file:///fixture/.insteadof",
            "https://git.example.com/acme/repo",
        ) in entries
        assert all(not value.lower().startswith("authorization:") for _, value in entries)

    @pytest.mark.parametrize(
        ("replacement", "message"),
        (
            ("https://token@example.com/repo", "must not contain credentials"),
            ("http://example.com/repo", "must not rewrite to insecure HTTP"),
        ),
    )
    def test_clone_rejects_unsafe_parent_url_rewrites(
        self, tmp_path, replacement: str, message: str
    ) -> None:
        parent = {
            "PATH": os.environ["PATH"],
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": f"url.{replacement}.insteadOf",
            "GIT_CONFIG_VALUE_0": "https://git.example.com/acme/repo",
        }
        with (
            patch.dict(os.environ, parent, clear=True),
            patch(
                "subprocess.run",
                side_effect=_run_real_git_config_and_fake_clone,
            ) as run,
            pytest.raises(ValueError, match=message),
        ):
            clone_git_worktree(
                "https://git.example.com/acme/repo",
                tmp_path / "clone",
                env={"PATH": os.environ.get("PATH", "")},
            )
        run.assert_not_called()

    @pytest.mark.parametrize("source", ("inherited", "existing"))
    @pytest.mark.parametrize(
        ("replacement", "message"),
        (
            ("https://token@example.com/repo", "must not contain credentials"),
            ("http://example.com/repo", "must not rewrite to insecure HTTP"),
        ),
    )
    def test_clone_rejects_unsafe_effective_url_rewrites(
        self,
        tmp_path,
        source: str,
        replacement: str,
        message: str,
    ) -> None:
        rewrite_env = {
            "PATH": os.environ["PATH"],
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": f"url.{replacement}.insteadOf",
            "GIT_CONFIG_VALUE_0": "https://git.example.com/acme/repo",
        }
        parent = rewrite_env if source == "inherited" else {"PATH": os.environ["PATH"]}
        supplied = None if source == "inherited" else rewrite_env
        with (
            patch.dict(os.environ, parent, clear=True),
            patch(
                "subprocess.run",
                side_effect=_run_real_git_config_and_fake_clone,
            ) as run,
            pytest.raises(ValueError, match=message),
        ):
            clone_git_worktree(
                "https://git.example.com/acme/repo",
                tmp_path / "clone",
                env=supplied,
            )

        run.assert_not_called()

    @pytest.mark.parametrize(
        ("replacement", "message"),
        (
            ("https://token@example.com/repo", "must not contain credentials"),
            ("http://example.com/repo", "must not rewrite to insecure HTTP"),
        ),
    )
    def test_clone_rejects_unsafe_url_rewrite_after_safe_index(
        self,
        tmp_path,
        replacement: str,
        message: str,
    ) -> None:
        env = {
            "PATH": os.environ["PATH"],
            "GIT_CONFIG_COUNT": "2",
            "GIT_CONFIG_KEY_0": "url.file:///safe/.insteadOf",
            "GIT_CONFIG_VALUE_0": "https://unrelated.example/repo",
            "GIT_CONFIG_KEY_1": f"url.{replacement}.insteadOf",
            "GIT_CONFIG_VALUE_1": "https://git.example.com/acme/repo",
        }
        with (
            patch.dict(os.environ, {"PATH": os.environ["PATH"]}, clear=True),
            patch(
                "subprocess.run",
                side_effect=_run_real_git_config_and_fake_clone,
            ) as run,
            pytest.raises(GitUrlRewriteError, match=message),
        ):
            clone_git_worktree(
                "https://git.example.com/acme/repo",
                tmp_path / "clone",
                env=env,
            )

        run.assert_not_called()

    def test_clone_rejects_authenticated_cross_origin_https_rewrite(self, tmp_path) -> None:
        env = {
            "PATH": os.environ["PATH"],
            "GIT_CONFIG_COUNT": "2",
            "GIT_CONFIG_KEY_0": "http.extraheader",
            "GIT_CONFIG_VALUE_0": "Authorization: Basic sentinel",
            "GIT_CONFIG_KEY_1": "url.https://mirror.example/repo.insteadOf",
            "GIT_CONFIG_VALUE_1": "https://git.example.com/acme/repo",
        }
        with (
            patch.dict(os.environ, {"PATH": os.environ["PATH"]}, clear=True),
            patch(
                "subprocess.run",
                side_effect=_run_real_git_config_and_fake_clone,
            ),
            pytest.raises(GitUrlRewriteError, match="different HTTPS origin"),
        ):
            clone_git_worktree(
                "https://git.example.com/acme/repo",
                tmp_path / "clone",
                env=env,
            )

    def test_clone_rejects_cross_origin_rewrite_with_config_credential_header(
        self,
        tmp_path,
    ) -> None:
        config = tmp_path / "gitconfig"
        config.write_text(
            '[url "https://mirror.example/"]\n'
            "\tinsteadOf = https://git.example.com/\n"
            "[http]\n"
            "\textraHeader = Cookie: session=sentinel\n",
            encoding="ascii",
        )
        env = {
            "PATH": os.environ["PATH"],
            "GIT_CONFIG_GLOBAL": str(config),
            "GIT_CONFIG_NOSYSTEM": "1",
        }

        with (
            patch.dict(os.environ, {"PATH": os.environ["PATH"]}, clear=True),
            patch(
                "subprocess.run",
                side_effect=_run_real_git_config_and_fake_clone,
            ),
            pytest.raises(GitUrlRewriteError, match="different HTTPS origin"),
        ):
            clone_git_worktree(
                "https://git.example.com/acme/repo",
                tmp_path / "clone",
                env=env,
            )

    def test_clone_allows_port_rewrite_with_unrelated_scoped_header(
        self,
        tmp_path,
    ) -> None:
        config = tmp_path / "gitconfig"
        config.write_text(
            '[url "https://git.example.com:8443/"]\n'
            "\tinsteadOf = https://git.example.com/\n"
            '[http "https://unrelated.example/"]\n'
            "\textraHeader = Authorization: Basic unrelated\n",
            encoding="ascii",
        )
        env = {
            "PATH": os.environ["PATH"],
            "GIT_CONFIG_GLOBAL": str(config),
            "GIT_CONFIG_NOSYSTEM": "1",
        }

        with (
            patch.dict(os.environ, {"PATH": os.environ["PATH"]}, clear=True),
            patch(
                "subprocess.run",
                side_effect=_run_real_git_config_and_fake_clone,
            ) as run,
        ):
            clone_git_worktree(
                "https://git.example.com/acme/repo",
                tmp_path / "clone",
                env=env,
            )

        assert "clone" in run.call_args_list[-1].args[0]

    @pytest.mark.parametrize("specific_first", (True, False))
    def test_specific_empty_header_overrides_global_authorization(
        self,
        tmp_path,
        specific_first: bool,
    ) -> None:
        specific = '[http "https://git.example.com:8443/"]\n\textraHeader =\n'
        global_header = "[http]\n\textraHeader = Authorization: Basic sentinel\n"
        config = tmp_path / "gitconfig"
        config.write_text(
            '[url "https://git.example.com:8443/"]\n'
            "\tinsteadOf = https://git.example.com/\n"
            f"{specific if specific_first else global_header}"
            f"{global_header if specific_first else specific}",
            encoding="ascii",
        )
        env = {
            "PATH": os.environ["PATH"],
            "GIT_CONFIG_GLOBAL": str(config),
            "GIT_CONFIG_NOSYSTEM": "1",
        }

        with (
            patch.dict(os.environ, {"PATH": os.environ["PATH"]}, clear=True),
            patch(
                "subprocess.run",
                side_effect=_run_real_git_config_and_fake_clone,
            ) as run,
        ):
            clone_git_worktree(
                "https://git.example.com/acme/repo",
                tmp_path / "clone",
                env=env,
            )

        assert "clone" in run.call_args_list[-1].args[0]

    def test_managed_auth_rejects_port_rewrite_masked_by_empty_target_header(
        self,
        tmp_path,
    ) -> None:
        config = tmp_path / "gitconfig"
        config.write_text(
            '[url "https://git.example.com:8443/"]\n'
            "\tinsteadOf = https://git.example.com/\n"
            '[http "https://git.example.com:8443/"]\n'
            "\textraHeader =\n",
            encoding="ascii",
        )
        env = {
            "PATH": os.environ["PATH"],
            "GIT_CONFIG_GLOBAL": str(config),
            "GIT_CONFIG_NOSYSTEM": "1",
        }
        set_git_authorization_header(env, "Basic", "managed-sentinel")

        with (
            patch.dict(os.environ, {"PATH": os.environ["PATH"]}, clear=True),
            patch(
                "subprocess.run",
                side_effect=_run_real_git_config_and_fake_clone,
            ),
            pytest.raises(GitUrlRewriteError, match="different HTTPS origin"),
        ):
            clone_git_worktree(
                "https://git.example.com/acme/repo",
                tmp_path / "clone",
                env=env,
            )

    @pytest.mark.parametrize(
        ("key", "value"),
        (
            (
                "GIT_HTTP_EXTRAHEADER",
                "X-Apm-Safe: value\r\nAuthorization: Basic injected-secret",
            ),
            (
                "GIT_CONFIG_VALUE_0",
                "X-Apm-Safe: value\nAuthorization: Basic injected-secret",
            ),
        ),
        ids=("direct-header-env", "indexed-config"),
    )
    def test_network_env_drops_header_delimiter_injection(
        self,
        key: str,
        value: str,
    ) -> None:
        env = {"PATH": os.environ["PATH"], key: value}
        if key == "GIT_CONFIG_VALUE_0":
            env.update(
                {
                    "GIT_CONFIG_COUNT": "1",
                    "GIT_CONFIG_KEY_0": "http.extraheader",
                }
            )

        child = git_network_env("https://git.example.com/acme/repo", env)

        assert child.get("GIT_HTTP_EXTRAHEADER") is None
        assert all(
            "injected-secret" not in config_value
            for config_key, config_value in child.items()
            if config_key.startswith("GIT_CONFIG_VALUE_")
        )

    @pytest.mark.parametrize("specific_first", (True, False))
    def test_specific_authorization_overrides_empty_global_header(
        self,
        tmp_path,
        specific_first: bool,
    ) -> None:
        specific = '[http "https://git.example.com:8443/"]\n\textraHeader = Authorization: Basic sentinel\n'
        global_reset = "[http]\n\textraHeader =\n"
        config = tmp_path / "gitconfig"
        config.write_text(
            '[url "https://git.example.com:8443/"]\n'
            "\tinsteadOf = https://git.example.com/\n"
            f"{specific if specific_first else global_reset}"
            f"{global_reset if specific_first else specific}",
            encoding="ascii",
        )
        env = {
            "PATH": os.environ["PATH"],
            "GIT_CONFIG_GLOBAL": str(config),
            "GIT_CONFIG_NOSYSTEM": "1",
        }

        with (
            patch.dict(os.environ, {"PATH": os.environ["PATH"]}, clear=True),
            patch(
                "subprocess.run",
                side_effect=_run_real_git_config_and_fake_clone,
            ),
            pytest.raises(GitUrlRewriteError, match="different HTTPS origin"),
        ):
            clone_git_worktree(
                "https://git.example.com/acme/repo",
                tmp_path / "clone",
                env=env,
            )

    def test_clone_rejects_rewrite_of_credential_bearing_remote(self, tmp_path) -> None:
        token = "source-token-sentinel"
        env = {
            "PATH": os.environ["PATH"],
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "url.ssh://git@mirror.example/.insteadOf",
            "GIT_CONFIG_VALUE_0": "https://",
        }
        with (
            patch.dict(os.environ, {"PATH": os.environ["PATH"]}, clear=True),
            patch(
                "subprocess.run",
                side_effect=_run_real_git_config_and_fake_clone,
            ),
            pytest.raises(GitUrlRewriteError) as raised,
        ):
            clone_git_worktree(
                f"https://{token}@git.example.com/acme/repo",
                tmp_path / "clone",
                env=env,
            )

        assert token not in str(raised.value)

    def test_clone_allows_ssh_username_rewritten_to_file(self, tmp_path) -> None:
        env = {
            "PATH": os.environ["PATH"],
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "url.file:///fixture/.insteadOf",
            "GIT_CONFIG_VALUE_0": "ssh://git@git.example.com/",
        }
        with (
            patch.dict(os.environ, {"PATH": os.environ["PATH"]}, clear=True),
            patch(
                "subprocess.run",
                side_effect=_run_real_git_config_and_fake_clone,
            ) as run,
        ):
            clone_git_worktree(
                "ssh://git@git.example.com/acme/repo",
                tmp_path / "clone",
                env=env,
            )

        assert "clone" in run.call_args_list[-1].args[0]

    def test_clone_rejects_ssh_password_in_rewritten_remote(self, tmp_path) -> None:
        secret = "ssh-password-sentinel"
        env = {
            "PATH": os.environ["PATH"],
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "url.file:///fixture/.insteadOf",
            "GIT_CONFIG_VALUE_0": "ssh://",
        }
        with (
            patch.dict(os.environ, {"PATH": os.environ["PATH"]}, clear=True),
            patch(
                "subprocess.run",
                side_effect=_run_real_git_config_and_fake_clone,
            ),
            pytest.raises(GitUrlRewriteError) as raised,
        ):
            clone_git_worktree(
                f"ssh://git:{secret}@git.example.com/acme/repo",
                tmp_path / "clone",
                env=env,
            )

        assert secret not in str(raised.value)

    @pytest.mark.parametrize(
        "replacement",
        (
            "https://mirror.example/",
            "ssh://git@mirror.example/",
            "git@mirror.example:",
        ),
    )
    def test_clone_rejects_cross_host_network_rewrite(
        self,
        tmp_path,
        replacement: str,
    ) -> None:
        env = {
            "PATH": os.environ["PATH"],
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": f"url.{replacement}.insteadOf",
            "GIT_CONFIG_VALUE_0": "https://git.example.com/",
        }

        with (
            patch.dict(os.environ, {"PATH": os.environ["PATH"]}, clear=True),
            patch(
                "subprocess.run",
                side_effect=_run_real_git_config_and_fake_clone,
            ) as run,
            pytest.raises(GitUrlRewriteError, match="different network host"),
        ):
            clone_git_worktree(
                "https://git.example.com/acme/repo",
                tmp_path / "clone",
                env=env,
            )

        run.assert_not_called()

    def test_clone_rejects_authorized_ssh_to_https_rewrite(self, tmp_path) -> None:
        env = {
            "PATH": os.environ["PATH"],
            "GIT_CONFIG_COUNT": "2",
            "GIT_CONFIG_KEY_0": "http.extraheader",
            "GIT_CONFIG_VALUE_0": "Authorization: Basic sentinel",
            "GIT_CONFIG_KEY_1": "url.https://mirror.example/.insteadOf",
            "GIT_CONFIG_VALUE_1": "ssh://git@git.example.com/",
        }
        with (
            patch.dict(os.environ, {"PATH": os.environ["PATH"]}, clear=True),
            patch(
                "subprocess.run",
                side_effect=_run_real_git_config_and_fake_clone,
            ),
            pytest.raises(GitUrlRewriteError, match="different HTTPS origin"),
        ):
            clone_git_worktree(
                "ssh://git@git.example.com/acme/repo",
                tmp_path / "clone",
                env=env,
            )

    def test_clone_rejects_ssh_remote_rewritten_to_http(self, tmp_path) -> None:
        env = {
            "PATH": os.environ["PATH"],
            "GIT_CONFIG_COUNT": "2",
            "GIT_CONFIG_KEY_0": "http.extraheader",
            "GIT_CONFIG_VALUE_0": "Authorization: Basic sentinel",
            "GIT_CONFIG_KEY_1": "url.http://mirror.example/.insteadOf",
            "GIT_CONFIG_VALUE_1": "git@git.example.com:",
        }
        with (
            patch.dict(os.environ, {"PATH": os.environ["PATH"]}, clear=True),
            patch(
                "subprocess.run",
                side_effect=_run_real_git_config_and_fake_clone,
            ),
            pytest.raises(GitUrlRewriteError, match="insecure HTTP"),
        ):
            clone_git_worktree(
                "git@git.example.com:acme/repo",
                tmp_path / "clone",
                env=env,
            )

    def test_clone_allows_scp_ssh_rewrite_while_a_header_is_injected(self, tmp_path) -> None:
        env = {
            "PATH": os.environ["PATH"],
            "GIT_CONFIG_COUNT": "2",
            "GIT_CONFIG_KEY_0": "http.extraheader",
            "GIT_CONFIG_VALUE_0": "Authorization: Basic sentinel",
            "GIT_CONFIG_KEY_1": "url.git@git.example.com:.insteadOf",
            "GIT_CONFIG_VALUE_1": "https://git.example.com/",
        }
        with (
            patch.dict(os.environ, {"PATH": os.environ["PATH"]}, clear=True),
            patch(
                "subprocess.run",
                side_effect=_run_real_git_config_and_fake_clone,
            ) as run,
        ):
            clone_git_worktree(
                "https://git.example.com/acme/repo",
                tmp_path / "clone",
                env=env,
            )

        argv = run.call_args_list[-1].args[0]
        assert "clone" in argv
        assert [urlsplit(arg).hostname for arg in argv if urlsplit(arg).scheme == "https"] == [
            "git.example.com"
        ]

    def test_scp_ssh_url_reports_no_http_authorization_without_probing_git(self) -> None:
        headers = (GitConfigEntry("command", "http.extraheader", "Authorization: Basic sentinel"),)
        child = _FakeGitConfigChild()
        with patch("subprocess.Popen", child):
            authorized = git_url_has_authorization("git@git.example.com:acme/repo", headers)

        assert authorized is False
        assert child.commands == []

    def test_http_urlmatch_failure_reports_status_without_raw_config(self) -> None:
        # A wildcard key defers to Git (utils/git_config_once answers only plain keys).
        key = "http.https://*.example.com.extraheader"
        headers = (GitConfigEntry("command", key, "Authorization: Basic sentinel"),)
        child = _FakeGitConfigChild(128, stderr=b"private config detail")
        with (
            patch("subprocess.Popen", child),
            pytest.raises(GitUrlRewriteProbeError) as raised,
        ):
            git_url_has_authorization("https://git.example.com/acme/repo", headers)

        message = str(raised.value)
        assert "Git URL-match probe exited with status 128" in message
        assert "check Git configuration and retry" in message
        assert "remove the unsafe rule" not in message
        assert "private config detail" not in message

    def test_malformed_rewrite_target_keeps_the_wrapped_safety_error(self, tmp_path) -> None:
        env = {
            "PATH": os.environ["PATH"],
            "GIT_CONFIG_COUNT": "2",
            "GIT_CONFIG_KEY_0": "http.extraheader",
            "GIT_CONFIG_VALUE_0": "Authorization: Basic sentinel",
            "GIT_CONFIG_KEY_1": "url.https://[::1/.insteadOf",
            "GIT_CONFIG_VALUE_1": "https://git.example.com/",
        }
        with (
            patch.dict(os.environ, {"PATH": os.environ["PATH"]}, clear=True),
            patch(
                "subprocess.run",
                side_effect=_run_real_git_config_and_fake_clone,
            ),
            pytest.raises(ValueError, match="Unable to verify Git URL rewrite safety"),
        ):
            clone_git_worktree(
                "https://git.example.com/acme/repo",
                tmp_path / "clone",
                env=env,
            )

    @pytest.mark.parametrize(
        ("replacement", "message"),
        (
            ("git", "insecure transport"),
            ("ext::helper", "remote-helper syntax"),
            ("https::http://127.0.0.1/", "remote-helper syntax"),
            ("ssh::helper", "remote-helper syntax"),
            ("file::helper", "remote-helper syntax"),
        ),
    )
    @pytest.mark.parametrize("source_scheme", ("https", "http"))
    def test_clone_rejects_effective_insecure_transport_rewrite(
        self,
        tmp_path,
        replacement: str,
        message: str,
        source_scheme: str,
    ) -> None:
        env = {
            "PATH": os.environ["PATH"],
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": f"url.{replacement}.insteadOf",
            "GIT_CONFIG_VALUE_0": source_scheme,
        }
        with (
            patch.dict(os.environ, {"PATH": os.environ["PATH"]}, clear=True),
            patch(
                "subprocess.run",
                side_effect=_run_real_git_config_and_fake_clone,
            ),
            pytest.raises(GitUrlRewriteError, match=message),
        ):
            clone_git_worktree(
                f"{source_scheme}://git.example.com/acme/repo",
                tmp_path / "clone",
                env=env,
            )

    def test_clone_uses_longest_matching_url_rewrite(self, tmp_path) -> None:
        env = {
            "PATH": os.environ["PATH"],
            "GIT_CONFIG_COUNT": "2",
            "GIT_CONFIG_KEY_0": "url.http://bad.example/.insteadOf",
            "GIT_CONFIG_VALUE_0": "https://git.example.com/",
            "GIT_CONFIG_KEY_1": "url.file:///fixture/.insteadOf",
            "GIT_CONFIG_VALUE_1": "https://git.example.com/acme/",
        }
        with (
            patch.dict(os.environ, {"PATH": os.environ["PATH"]}, clear=True),
            patch(
                "subprocess.run",
                side_effect=_run_real_git_config_and_fake_clone,
            ) as run,
        ):
            clone_git_worktree(
                "https://git.example.com/acme/repo",
                tmp_path / "clone",
                env=env,
            )

        clone_args = run.call_args_list[-1].args[0]
        assert "clone" in clone_args
        assert "core.hooksPath=/dev/null" in clone_args

    def test_clone_ignores_invoking_repository_local_url_rewrite(
        self,
        tmp_path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        invoking = tmp_path / "invoking"
        invoking.mkdir()
        _REAL_SUBPROCESS_RUN(
            ["git", "-C", str(invoking), "init"],
            check=True,
            capture_output=True,
        )
        _REAL_SUBPROCESS_RUN(
            [
                "git",
                "-C",
                str(invoking),
                "config",
                "url.http://example.com/.insteadOf",
                "https://git.example.com/",
            ],
            check=True,
            capture_output=True,
        )
        config = tmp_path / "global-gitconfig"
        config.write_text("", encoding="ascii")
        monkeypatch.chdir(invoking)

        with (
            patch.dict(
                os.environ,
                {
                    "PATH": os.environ["PATH"],
                    "GIT_CONFIG_GLOBAL": str(config),
                    "GIT_CONFIG_NOSYSTEM": "1",
                },
                clear=True,
            ),
            patch(
                "subprocess.run",
                side_effect=_run_real_git_config_and_fake_clone,
            ) as run,
        ):
            clone_git_worktree(
                "https://git.example.com/acme/repo",
                tmp_path / "clone",
            )

        clone_args = run.call_args_list[-1].args[0]
        assert "clone" in clone_args
        assert "core.hooksPath=/dev/null" in clone_args

    def test_clone_rejects_target_activated_include_rewrite(
        self,
        tmp_path,
    ) -> None:
        target = tmp_path / "clone"
        included = tmp_path / "target-gitconfig"
        included.write_text(
            '[url "http://mirror.example/"]\n\tinsteadOf = https://git.example.com/\n',
            encoding="ascii",
        )
        global_config = tmp_path / "global-gitconfig"
        global_config.write_text(
            f'[includeIf "gitdir:**/clone/.git"]\n\tpath = {included.as_posix()}\n',
            encoding="ascii",
        )
        env = {
            "PATH": os.environ["PATH"],
            "GIT_CONFIG_GLOBAL": str(global_config),
            "GIT_CONFIG_NOSYSTEM": "1",
        }

        with (
            patch.dict(os.environ, env, clear=True),
            patch("subprocess.run") as run,
            pytest.raises(GitUrlRewriteError, match="insecure HTTP"),
        ):
            clone_git_worktree(
                "https://git.example.com/acme/repo",
                target,
                env=env,
            )

        run.assert_not_called()

    def test_clone_rejects_remote_activated_include_rewrite(self, tmp_path) -> None:
        target = tmp_path / "clone"
        included = tmp_path / "remote-gitconfig"
        included.write_text(
            '[url "http://mirror.example/"]\n\tinsteadOf = https://git.example.com/\n',
            encoding="ascii",
        )
        global_config = tmp_path / "global-gitconfig"
        global_config.write_text(
            '[includeIf "hasconfig:remote.*.url:https://git.example.com/**"]\n'
            f"\tpath = {included.as_posix()}\n",
            encoding="ascii",
        )
        env = {
            "PATH": os.environ["PATH"],
            "GIT_CONFIG_GLOBAL": str(global_config),
            "GIT_CONFIG_NOSYSTEM": "1",
        }

        with (
            patch.dict(os.environ, env, clear=True),
            patch("subprocess.run") as run,
            pytest.raises(GitUrlRewriteError, match="insecure HTTP"),
        ):
            clone_git_worktree(
                "https://git.example.com/acme/repo",
                target,
                env=env,
            )

        run.assert_not_called()

    def test_network_env_freezes_global_rewrite_config(self, tmp_path) -> None:
        config = tmp_path / "gitconfig"
        config.write_text(
            '[url "file:///safe/"]\n\tinsteadOf = https://git.example.com/\n',
            encoding="ascii",
        )
        env = {
            "PATH": os.environ["PATH"],
            "GIT_CONFIG_GLOBAL": str(config),
            "GIT_CONFIG_NOSYSTEM": "1",
        }
        with patch.dict(os.environ, {"PATH": os.environ["PATH"]}, clear=True):
            child = git_network_env("https://git.example.com/acme/repo", env)

        config.write_text(
            '[url "http://unsafe.example/"]\n\tinsteadOf = https://git.example.com/\n',
            encoding="ascii",
        )
        result = _REAL_SUBPROCESS_RUN(
            [
                get_git_executable(),
                "config",
                "--null",
                "--get-regexp",
                r"^url\..*\.insteadOf$",
            ],
            capture_output=True,
            check=True,
            cwd=tmp_path,
            env=child,
        )

        replacements = []
        for entry in result.stdout.split(b"\0"):
            if not entry:
                continue
            key, _prefix = entry.decode("utf-8").split("\n", 1)
            replacements.append(urlsplit(key[4 : -len(".insteadof")]))
        assert [(item.scheme, item.hostname, item.path) for item in replacements] == [
            ("file", None, "/safe/")
        ]

    def test_remote_refs_replaces_ambient_repository_environment(self) -> None:
        network_result = subprocess.CompletedProcess(
            ["git", "ls-remote"],
            0,
            stdout="",
            stderr="",
        )
        with (
            patch.dict(
                os.environ,
                {
                    "PATH": os.environ["PATH"],
                    "GIT_DIR": "/invoking/.git",
                    "GIT_WORK_TREE": "/invoking",
                },
                clear=True,
            ),
            patch("subprocess.Popen", _FakeGitConfigChild()),
            patch("subprocess.run", return_value=network_result) as run,
        ):
            git_remote_refs("https://git.example.com/acme/repo")

        child = run.call_args.kwargs["env"]
        assert "GIT_DIR" not in child
        assert "GIT_WORK_TREE" not in child
        assert run.call_args.kwargs["cwd"] == str(Path(get_git_executable()).resolve().parent)

    def test_remote_refs_timeout_does_not_expose_authenticated_url(self) -> None:
        token = "remote-ref-timeout-token"
        with (
            patch("subprocess.Popen", _FakeGitConfigChild()),
            patch(
                "subprocess.run",
                side_effect=subprocess.TimeoutExpired(
                    ["git", "ls-remote", f"https://{token}@git.example.com/repo"],
                    30,
                ),
            ),
            pytest.raises(subprocess.TimeoutExpired) as raised,
        ):
            git_remote_refs(f"https://{token}@git.example.com/repo")

        assert token not in str(raised.value)

    def test_remote_refs_redacts_authorization_trace_output(self) -> None:
        secret = "trace-secret"
        network_result = subprocess.CompletedProcess(
            ["git", "ls-remote"],
            1,
            stdout="",
            stderr=f"trace: Authorization: Basic {secret}\nfatal: denied",
        )
        with (
            patch("subprocess.Popen", _FakeGitConfigChild()),
            patch("subprocess.run", return_value=network_result),
        ):
            result = git_remote_refs("https://git.example.com/acme/repo")

        assert "Authorization: ******" in result.stderr
        assert secret not in result.stderr

    def test_clone_preserves_safe_existing_url_rewrite(self, tmp_path) -> None:
        env = {
            "PATH": os.environ["PATH"],
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "url.file:///fixture/.insteadOf",
            "GIT_CONFIG_VALUE_0": "https://git.example.com/acme/repo",
        }
        with (
            patch.dict(os.environ, {"PATH": os.environ["PATH"]}, clear=True),
            patch(
                "subprocess.run",
                side_effect=_run_real_git_config_and_fake_clone,
            ) as run,
        ):
            clone_git_worktree(
                "https://git.example.com/acme/repo",
                tmp_path / "clone",
                env=env,
            )

        child = run.call_args_list[-1].kwargs["env"]
        rewrite_entries = [
            (
                child[f"GIT_CONFIG_KEY_{index}"],
                child[f"GIT_CONFIG_VALUE_{index}"],
            )
            for index in range(int(child["GIT_CONFIG_COUNT"]))
            if child[f"GIT_CONFIG_KEY_{index}"].startswith("url.")
        ]
        assert len(rewrite_entries) == 1
        key, value = rewrite_entries[0]
        replacement = key[4 : -len(".insteadof")]
        assert urlsplit(replacement).scheme == "file"
        assert urlsplit(value).hostname == "git.example.com"

    def test_clone_materializes_parameter_rewrite_when_clearing_http_auth(
        self,
        tmp_path,
    ) -> None:
        env = {
            "PATH": os.environ["PATH"],
            "GIT_CONFIG_PARAMETERS": (
                "'url.file:///fixture/.insteadOf=https://git.example.com/' "
                "'http.extraheader=Authorization: Basic sentinel'"
            ),
        }
        with (
            patch.dict(os.environ, {"PATH": os.environ["PATH"]}, clear=True),
            patch(
                "subprocess.run",
                side_effect=_run_real_git_config_and_fake_clone,
            ) as run,
        ):
            clone_git_worktree(
                "https://git.example.com/acme/repo",
                tmp_path / "clone",
                env=env,
            )

        child = run.call_args_list[-1].kwargs["env"]
        assert "GIT_CONFIG_PARAMETERS" not in child
        entries = {
            (
                child.get(f"GIT_CONFIG_KEY_{index}", ""),
                child.get(f"GIT_CONFIG_VALUE_{index}", ""),
            )
            for index in range(int(child["GIT_CONFIG_COUNT"]))
        }
        assert ("url.file:///fixture/.insteadof", "https://git.example.com/") in entries
        assert all(not value.lower().startswith("authorization:") for _, value in entries)

    def test_network_env_reuses_single_validated_rewrite_snapshot(self) -> None:
        remote_url = "https://git.example.com/acme/repo"
        real_popen = subprocess.Popen
        snapshots: list[list[str]] = []

        def count_config_snapshots(command, **kwargs):
            if "--show-scope" in command:
                snapshots.append(list(command))
            return real_popen(command, **kwargs)

        with (
            patch.dict(
                os.environ,
                {
                    "PATH": os.environ["PATH"],
                    "GIT_CONFIG_NOSYSTEM": "1",
                    "GIT_CONFIG_GLOBAL": os.devnull,
                    "GIT_CONFIG_COUNT": "2",
                    "GIT_CONFIG_KEY_0": "url.file:///fixture/.insteadOf",
                    "GIT_CONFIG_VALUE_0": "https://git.example.com/",
                    "GIT_CONFIG_KEY_1": "http.extraheader",
                    "GIT_CONFIG_VALUE_1": "Authorization: Basic sentinel",
                    "GIT_HTTP_EXTRAHEADER": "Authorization: Basic sentinel",
                },
                clear=True,
            ),
            patch("subprocess.Popen", side_effect=count_config_snapshots),
        ):
            child = git_network_env(remote_url)

        assert len(snapshots) == 1
        assert "GIT_HTTP_EXTRAHEADER" not in child
        entries = {
            (
                child.get(f"GIT_CONFIG_KEY_{index}", ""),
                child.get(f"GIT_CONFIG_VALUE_{index}", ""),
            )
            for index in range(int(child["GIT_CONFIG_COUNT"]))
        }
        assert ("url.file:///fixture/.insteadof", "https://git.example.com/") in {
            (key.lower(), value) for key, value in entries
        }
        assert all("sentinel" not in value for _, value in entries)
        assert all("sentinel" not in value for value in child.values())

    def test_clone_streams_git_progress_to_reporter(self, tmp_path) -> None:
        reporter = MagicMock()
        handler = MagicMock()
        reporter.new_message_handler.return_value = handler
        process = MagicMock(returncode=0)

        def stream(_process, _stdout_handler, stderr_handler, **_kwargs) -> None:
            stderr_handler("Receiving objects: 50% (1/2)\n")

        # Import GitPython before Popen is patched: its import-time refresh()
        # runs ``git version`` and fails against the mock when this test runs
        # first in a worker (#5673).
        import git.cmd  # noqa: F401

        with (
            patch("apm_cli.utils.git_env.get_git_executable", return_value="git"),
            patch(
                "apm_cli.utils.git_env._validated_git_url_rewrite_policy",
                return_value=(None, _GitConfigSnapshot((), (), ())),
            ),
            patch(
                "apm_cli.utils.git_env._read_effective_git_config",
                return_value=_GitConfigSnapshot((), (), ()),
            ),
            patch(
                "apm_cli.utils.git_env._git_init_run",
                return_value=subprocess.CompletedProcess(["git", "init"], 0),
            ),
            patch("subprocess.Popen", return_value=process) as popen,
            patch("git.cmd.handle_process_output", side_effect=stream),
        ):
            clone_git_worktree(
                "https://git.example.com/acme/repo",
                tmp_path / "clone",
                env={"PATH": os.environ.get("PATH", "")},
                progress=reporter,
            )

        handler.assert_called_once_with("Receiving objects: 50% (1/2)\n")
        assert "--progress" in popen.call_args.args[0]

    def test_clone_timeout_does_not_expose_authenticated_url(self, tmp_path) -> None:
        token = "secret-timeout-token"
        with (
            patch(
                "apm_cli.utils.git_env._validated_git_url_rewrite_policy",
                return_value=(None, _GitConfigSnapshot((), (), ())),
            ),
            patch(
                "subprocess.run",
                side_effect=subprocess.TimeoutExpired(
                    ["git", "clone", f"https://{token}@git.example.com/repo"],
                    300,
                ),
            ),
            pytest.raises(subprocess.TimeoutExpired) as raised,
        ):
            clone_git_worktree(
                f"https://{token}@git.example.com/repo",
                tmp_path / "clone",
                env={"PATH": os.environ.get("PATH", "")},
            )

        assert token not in str(raised.value)


class TestUncachedFallbackLineEndings:
    """The uncached fallback clone and its checkout must agree on line endings.

    A host ``core.autocrlf=true`` is frozen into the clone's environment
    (apm#2971), which rewrote LF-committed blobs as CRLF; the follow-up
    ``git checkout <locked sha>`` then saw every file as modified and refused
    (apm#3368).
    """

    def test_clone_and_checkout_pin_line_endings(self, tmp_path) -> None:
        assert git_line_ending_pin_args() == (
            "-c",
            "core.autocrlf=false",
            "-c",
            "core.eol=lf",
        )

        with patch(
            "subprocess.run",
            side_effect=_run_real_git_config_and_fake_clone,
        ) as run:
            clone_git_worktree(
                "https://git.example.com/acme/repo",
                tmp_path / "clone",
                env={"PATH": os.environ.get("PATH", "")},
            )

        clone_argv = run.call_args_list[-1].args[0]
        for pin in ("core.autocrlf=false", "core.eol=lf"):
            clone_pin = clone_argv.index(pin)
            assert clone_argv[clone_pin - 1] == "-c"
            assert clone_pin < clone_argv.index("clone")

        with patch("subprocess.run") as checkout_run:
            checkout_git_worktree(
                tmp_path / "clone",
                "0123456789abcdef0123456789abcdef01234567",
                env={"PATH": os.environ.get("PATH", "")},
            )

        checkout_argv = checkout_run.call_args.args[0]
        for pin in ("core.autocrlf=false", "core.eol=lf"):
            checkout_pin = checkout_argv.index(pin)
            assert checkout_argv[checkout_pin - 1] == "-c"
            assert checkout_pin < checkout_argv.index("checkout")

    def test_locked_sha_checks_out_from_a_crlf_host(self, tmp_path, monkeypatch) -> None:
        """End-to-end reproduction: clone under a CRLF host, then check out an older SHA."""
        git = get_git_executable()
        host_config = tmp_path / "host.gitconfig"
        host_config.write_text("[core]\n\tautocrlf = true\n", encoding="utf-8")
        empty_config = tmp_path / "empty.gitconfig"
        empty_config.write_text("", encoding="utf-8")

        src = tmp_path / "src"
        src.mkdir()
        subprocess.run([git, "init", "-q", "-b", "main", str(src)], check=True)
        tracked = src / "f.txt"
        tracked.write_bytes(b"a\nb\n")

        def _commit(message: str) -> None:
            subprocess.run(
                [git, "-C", str(src), "-c", "user.name=t", "-c", "user.email=t@t", "add", "f.txt"],
                check=True,
            )
            subprocess.run(
                [
                    git,
                    "-C",
                    str(src),
                    "-c",
                    "user.name=t",
                    "-c",
                    "user.email=t@t",
                    "commit",
                    "-qm",
                    message,
                ],
                check=True,
            )

        _commit("one")
        old_sha = subprocess.run(
            [git, "-C", str(src), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        tracked.write_bytes(b"a\nb\nc\n")
        _commit("two")

        # Host-level config that the clone snapshot freezes into the child env.
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(host_config))
        monkeypatch.delenv("GIT_CONFIG_NOSYSTEM", raising=False)
        reset_git_cache()
        isolated = {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": str(empty_config)}

        target = tmp_path / "wt"
        clone_git_worktree(src.resolve().as_uri(), target, env=isolated)

        assert tracked.read_bytes().replace(b"\r\n", b"\n") == b"a\nb\nc\n"
        assert (target / "f.txt").read_bytes() == b"a\nb\nc\n", (
            "clone must write the committed LF bytes"
        )

        checkout_git_worktree(target, old_sha, env=isolated)

        head = subprocess.run(
            [git, "-C", str(target), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        assert head == old_sha
        assert (target / "f.txt").read_bytes() == b"a\nb\n"


def test_project_path_keys_agree_across_unicode_case_and_composition(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A case variant whose folding undoes composition is still treated as the project."""
    from apm_cli.utils.git_env import trusted_path_environment

    project = tmp_path / "project-\u0390"
    project.mkdir()
    (project / "apm.yml").write_text("name: consumer\nversion: 1.0.0\n", encoding="utf-8")
    variant = tmp_path / "PROJECT-\u03aa\u0301"
    variant.mkdir(exist_ok=True)

    def _unverifiable(*_args: object) -> bool:
        raise PermissionError("cannot stat")

    monkeypatch.setattr(os.path, "samefile", _unverifiable)
    monkeypatch.chdir(project)

    with pytest.raises(FileNotFoundError, match="No PATH directory outside the project"):
        trusted_path_environment({"PATH": str(variant)})
