"""Tests for apm deps list, tree, and info subcommands."""

import contextlib
import os
import sys
import tempfile
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from apm_cli.cli import cli
from apm_cli.deps.lockfile import LockedDependency, LockFile

pytestmark = pytest.mark.component


def _force_rich_fallback():
    """Context-manager that forces the text-only code path.

    Rich imports inside function bodies are resolved from ``sys.modules`` at
    call time, so we replace each rich sub-module with a proper
    ``types.ModuleType`` stub whose ``__getattr__`` raises ``ImportError``.
    Using real ``ModuleType`` objects avoids the brittle behaviour that arises
    when non-module objects are placed in ``sys.modules``.
    """

    @contextlib.contextmanager
    def _ctx():
        keys = ["rich", "rich.console", "rich.table", "rich.tree", "rich.panel", "rich.text"]
        originals = {k: sys.modules.get(k) for k in keys}

        for k in keys:
            stub = types.ModuleType(k)
            stub.__path__ = []  # mark as a package so sub-imports resolve here

            def _raise(name, _k=k):
                raise ImportError(f"rich not available in test: {_k}")

            stub.__getattr__ = _raise
            sys.modules[k] = stub

        try:
            yield
        finally:
            for k, v in originals.items():
                if v is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = v

    return _ctx()


class _DepsCmdBase:
    """Shared CWD-management helpers for deps subcommand test classes."""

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
            repo_root = Path(__file__).parent.parent.parent
            os.chdir(str(repo_root))

    @contextlib.contextmanager
    def _chdir_tmp(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            try:
                os.chdir(tmp_dir)
                yield Path(tmp_dir)
            finally:
                os.chdir(self.original_dir)


class TestDepsListCommand(_DepsCmdBase):
    """Tests for apm deps list."""

    def _make_package(self, root: Path, org: str, repo: str, version: str = "1.0.0") -> Path:
        """Create a minimal installed package under apm_modules/."""
        pkg_dir = root / "apm_modules" / org / repo
        pkg_dir.mkdir(parents=True)
        (pkg_dir / "apm.yml").write_text(
            f"name: {repo}\nversion: {version}\ndescription: Test pkg\n"
        )
        return pkg_dir

    def test_list_no_apm_modules(self):
        """Without apm_modules/, list reports no deps installed."""
        with self._chdir_tmp() as tmp:
            with patch("apm_cli.core.scope.get_apm_dir", return_value=tmp):
                result = self.runner.invoke(cli, ["deps", "list"])
        assert result.exit_code == 0
        assert "No APM dependencies installed" in result.output

    def test_list_project_scope_shows_package(self):
        """list (project scope) shows installed package in fallback text mode."""
        with self._chdir_tmp() as tmp:
            self._make_package(tmp, "myorg", "myrepo")
            with patch("apm_cli.core.scope.get_apm_dir", return_value=tmp), _force_rich_fallback():
                result = self.runner.invoke(cli, ["deps", "list"])
        assert result.exit_code == 0
        assert "myorg/myrepo" in result.output

    def test_list_with_project_self_entry_in_lock(self):
        """The lock's virtual self-entry (own .apm/ content) never breaks list (#3994)."""
        with self._chdir_tmp() as tmp:
            self._make_package(tmp, "myorg", "myrepo")
            (tmp / "apm.lock.yaml").write_text(
                "lockfile_version: '1'\ndependencies: []\n"
                "local_deployed_files:\n- .claude/rules/a.md\n",
                encoding="utf-8",
            )
            with patch("apm_cli.core.scope.get_apm_dir", return_value=tmp), _force_rich_fallback():
                result = self.runner.invoke(cli, ["deps", "list"])
        assert result.exit_code == 0, result.output
        assert "myorg/myrepo" in result.output

    def test_list_global_flag(self):
        """--global flag targets user scope directory."""
        from apm_cli.core.scope import InstallScope

        with self._chdir_tmp() as tmp:
            user_dir = tmp / "user"
            user_dir.mkdir()
            self._make_package(user_dir, "globalorg", "globalrepo")
            called_scopes = []

            def fake_get_apm_dir(scope):
                called_scopes.append(scope)
                return user_dir if scope == InstallScope.USER else tmp

            with patch("apm_cli.core.scope.get_apm_dir", side_effect=fake_get_apm_dir):
                result = self.runner.invoke(cli, ["deps", "list", "--global"])

        assert InstallScope.USER in called_scopes
        assert result.exit_code == 0

    def test_list_all_flag_calls_both_scopes(self):
        """--all flag calls _show_scope_deps for both project and user scopes."""
        from apm_cli.core.scope import InstallScope

        with self._chdir_tmp() as tmp:
            proj_dir = tmp / "proj"
            user_dir = tmp / "user"
            proj_dir.mkdir()
            user_dir.mkdir()
            self._make_package(proj_dir, "porg", "prepo")
            self._make_package(user_dir, "uorg", "urepo")
            scopes_seen = []

            def fake_get_apm_dir(scope):
                scopes_seen.append(scope)
                return user_dir if scope == InstallScope.USER else proj_dir

            with patch("apm_cli.core.scope.get_apm_dir", side_effect=fake_get_apm_dir):
                result = self.runner.invoke(cli, ["deps", "list", "--all"])

        assert result.exit_code == 0
        assert InstallScope.PROJECT in scopes_seen
        assert InstallScope.USER in scopes_seen

    def test_list_empty_apm_modules_dir(self):
        """apm_modules/ exists but has no valid packages."""
        with self._chdir_tmp() as tmp:
            (tmp / "apm_modules").mkdir()
            with patch("apm_cli.core.scope.get_apm_dir", return_value=tmp):
                result = self.runner.invoke(cli, ["deps", "list"])
        assert result.exit_code == 0
        assert "no valid packages" in result.output

    def test_list_shows_orphaned_warning(self):
        """Packages not in apm.yml should be flagged as orphaned."""
        with self._chdir_tmp() as tmp:
            self._make_package(tmp, "orphanorg", "orphanrepo")
            # No apm.yml at project root -> package is orphaned
            with patch("apm_cli.core.scope.get_apm_dir", return_value=tmp), _force_rich_fallback():
                result = self.runner.invoke(cli, ["deps", "list"])
        assert result.exit_code == 0
        # Match the specific orphan-warning header (avoids false-positive
        # match against unrelated 'orphan' substrings in future output).
        assert "orphaned package(s) found" in result.output

    def test_list_does_not_orphan_local_transitive_dependency(self):
        """A locked local transitive dep is keyed by its canonical install path."""
        with self._chdir_tmp() as tmp:
            self._make_package(tmp, "_local", "sub-package")
            (tmp / "apm.lock.yaml").write_text(
                'lockfile_version: "1"\n'
                "generated_at: '2026-01-01T00:00:00+00:00'\n"
                "dependencies:\n"
                "  - repo_url: _local/sub-package\n"
                "    name: sub-package\n"
                "    source: local\n"
                "    local_path: ../sub-package\n"
                "    depth: 2\n"
                "    resolved_by: _local/package\n",
                encoding="utf-8",
            )

            with patch("apm_cli.core.scope.get_apm_dir", return_value=tmp), _force_rich_fallback():
                result = self.runner.invoke(cli, ["deps", "list"])

        assert result.exit_code == 0, result.output
        assert "_local/sub-package" in result.output
        assert "local" in result.output
        assert "orphaned package(s) found" not in result.output

    def test_list_version_shown(self):
        """Version from apm.yml should appear in fallback text output."""
        with self._chdir_tmp() as tmp:
            self._make_package(tmp, "verorg", "verrepo", version="2.3.1")
            with patch("apm_cli.core.scope.get_apm_dir", return_value=tmp), _force_rich_fallback():
                result = self.runner.invoke(cli, ["deps", "list"])
        assert result.exit_code == 0
        assert "2.3.1" in result.output

    def test_list_insecure_filters_to_http_locked_deps(self):
        """--insecure only shows installed packages locked to HTTP sources."""
        with self._chdir_tmp() as tmp:
            self._make_package(tmp, "safeorg", "saferepo")
            self._make_package(tmp, "insecureorg", "insecurerepo")

            secure_dep = LockedDependency(
                is_insecure=False, resolved_by=None, repo_url="safeorg/saferepo"
            )

            insecure_dep = LockedDependency(
                is_insecure=True, resolved_by=None, repo_url="insecureorg/insecurerepo"
            )

            mock_lockfile = MagicMock()
            mock_lockfile.dependencies = {
                "safeorg/saferepo": secure_dep,
                "insecureorg/insecurerepo": insecure_dep,
            }
            mock_lockfile.get_package_dependencies.return_value = list(
                mock_lockfile.dependencies.values()
            )

            mock_lf_path = MagicMock()
            mock_lf_path.exists.return_value = True

            with (
                patch("apm_cli.core.scope.get_apm_dir", return_value=tmp),
                patch("apm_cli.deps.lockfile.LockFile.read", return_value=mock_lockfile),
                patch("apm_cli.deps.lockfile.get_lockfile_path", return_value=mock_lf_path),
                _force_rich_fallback(),
            ):
                result = self.runner.invoke(cli, ["deps", "list", "--insecure"])

        assert result.exit_code == 0
        assert "insecureorg/insecurerepo" in result.output
        assert "safeorg/saferepo" not in result.output
        assert "Origin" in result.output
        assert "direct" in result.output

    def test_list_insecure_shows_transitive_provenance(self):
        """--insecure shows which parent introduced a transitive HTTP dep."""
        with self._chdir_tmp() as tmp:
            self._make_package(tmp, "childorg", "childrepo")

            insecure_dep = LockedDependency(
                is_insecure=True, resolved_by="parentorg/parentrepo", repo_url="childorg/childrepo"
            )

            mock_lockfile = MagicMock()
            mock_lockfile.dependencies = {
                "childorg/childrepo": insecure_dep,
            }
            mock_lockfile.get_package_dependencies.return_value = list(
                mock_lockfile.dependencies.values()
            )

            mock_lf_path = MagicMock()
            mock_lf_path.exists.return_value = True

            with (
                patch("apm_cli.core.scope.get_apm_dir", return_value=tmp),
                patch("apm_cli.deps.lockfile.LockFile.read", return_value=mock_lockfile),
                patch("apm_cli.deps.lockfile.get_lockfile_path", return_value=mock_lf_path),
                _force_rich_fallback(),
            ):
                result = self.runner.invoke(cli, ["deps", "list", "--insecure"])

        assert result.exit_code == 0
        assert "childorg/childrepo" in result.output
        assert "Origin" in result.output
        assert "via parentorg/pa" in result.output

    def test_list_insecure_reports_clean_when_no_http_locked_deps(self):
        """--insecure reports a clean result when no installed dep is insecure."""
        with self._chdir_tmp() as tmp:
            self._make_package(tmp, "safeorg", "saferepo")

            secure_dep = LockedDependency(
                is_insecure=False, resolved_by=None, repo_url="safeorg/saferepo"
            )

            mock_lockfile = MagicMock()
            mock_lockfile.dependencies = {
                "safeorg/saferepo": secure_dep,
            }
            mock_lockfile.get_package_dependencies.return_value = list(
                mock_lockfile.dependencies.values()
            )

            mock_lf_path = MagicMock()
            mock_lf_path.exists.return_value = True

            with (
                patch("apm_cli.core.scope.get_apm_dir", return_value=tmp),
                patch("apm_cli.deps.lockfile.LockFile.read", return_value=mock_lockfile),
                patch("apm_cli.deps.lockfile.get_lockfile_path", return_value=mock_lf_path),
                _force_rich_fallback(),
            ):
                result = self.runner.invoke(cli, ["deps", "list", "--insecure"])

        assert result.exit_code == 0
        assert "No insecure APM dependencies installed" in result.output

    def test_list_subdirectory_parent_not_orphaned(self):
        """Parent dir of a subdirectory virtual package is not flagged orphaned.

        Per panel feedback (test fixture nit): the simpler -- and more
        accurate -- representation of the subdir-dep bug uses NO
        ``apm.yml`` at the ``owner/repo`` parent (only the ``.apm/``
        marker created by the clone). With ``apm.yml`` present at
        ``owner/repo`` the directory is a real standalone package and
        the new ``standalone_installed`` guard correctly flags it as
        orphaned (it is not declared anywhere). Drop the conflated
        ``apm.yml`` to test the intended scenario.
        """
        with self._chdir_tmp() as tmp:
            # Declare a dict-form dependency with path: pointing into .apm/skills/
            (tmp / "apm.yml").write_text(
                "name: test-project\n"
                "version: 1.0.0\n"
                "dependencies:\n"
                "  apm:\n"
                "    - git: github.example.com/owner/repo\n"
                "      path: .apm/skills/my-skill\n",
                encoding="utf-8",
            )

            # Simulate installed layout: owner/repo/ with NO apm.yml --
            # only the cloned .apm/ subtree. ``owner/repo`` is a pure
            # filesystem intermediary, not a standalone package.
            repo_dir = tmp / "apm_modules" / "owner" / "repo"
            repo_dir.mkdir(parents=True)
            skill_dir = repo_dir / ".apm" / "skills" / "my-skill"
            skill_dir.mkdir(parents=True)
            (skill_dir / "SKILL.md").write_text("# Skill", encoding="utf-8")

            with patch("apm_cli.core.scope.get_apm_dir", return_value=tmp), _force_rich_fallback():
                result = self.runner.invoke(cli, ["deps", "list"])

            assert result.exit_code == 0
            # Assertion targets the deps-specific orphan header
            # (deps says "orphaned package(s) found", prune says
            # "Found N orphaned package(s)").
            assert "orphaned package(s) found" not in result.output

    def test_list_shows_gitlab_source_for_gitlab_dependency(self):
        """GitLab-class host from apm.yml shows Source column ``gitlab``."""
        with self._chdir_tmp() as tmp:
            self._make_package(tmp, "acme", "coding-standards", version="1.0.0")
            (tmp / "apm.yml").write_text(
                "name: proj\nversion: 1.0.0\n"
                "dependencies:\n  apm:\n"
                "    - git: https://gitlab.com/acme/coding-standards.git\n",
                encoding="utf-8",
            )
            with patch("apm_cli.core.scope.get_apm_dir", return_value=tmp), _force_rich_fallback():
                result = self.runner.invoke(cli, ["deps", "list"])
        assert result.exit_code == 0, result.output
        out = result.output.lower()
        assert "acme/coding-standards" in out
        assert "gitlab" in out
        assert "orphaned" not in out.lower()

    def test_list_labels_unrecognized_host_source_git_not_github(self, monkeypatch):
        """RA-019: a package from a non-GitHub host shows Source ``git`` on stdout."""
        monkeypatch.delenv("GITHUB_HOST", raising=False)
        with self._chdir_tmp() as tmp:
            self._make_package(tmp, "acme", "tools", version="1.0.0")
            (tmp / "apm.yml").write_text(
                "name: proj\nversion: 1.0.0\n"
                "dependencies:\n  apm:\n"
                "    - git: https://git.example.invalid/acme/tools.git\n",
                encoding="utf-8",
            )
            # Project scope reads the cwd, which _chdir_tmp already points at tmp.
            with _force_rich_fallback():
                result = self.runner.invoke(cli, ["deps", "list"])
        assert result.exit_code == 0, result.output
        lines = result.stdout.splitlines()
        rows = [line for line in lines if line.startswith("acme/tools")]
        assert len(rows) == 1, result.stdout
        assert rows[0].split()[2] == "git", rows[0]
        assert "github" not in rows[0], rows[0]
        # No deployment is recorded for the package: its row says why (#7418).
        assert (
            "Targets for acme/tools are unknown: apm.lock.yaml records no deployment for it."
            in lines
        ), result.stdout

    def test_list_shows_gitlab_source_from_lockfile_host(self):
        """Lockfile-only dep with ``host: gitlab.com`` maps Source to ``gitlab``."""
        with self._chdir_tmp() as tmp:
            self._make_package(tmp, "lkorg", "lkrepo", version="2.0.0")
            (tmp / "apm.lock.yaml").write_text(
                'lockfile_version: "1"\n'
                "generated_at: '2026-01-01T00:00:00+00:00'\n"
                "dependencies:\n"
                "  - repo_url: lkorg/lkrepo\n"
                "    host: gitlab.com\n"
                "    version: '2.0.0'\n",
                encoding="utf-8",
            )
            with patch("apm_cli.core.scope.get_apm_dir", return_value=tmp), _force_rich_fallback():
                result = self.runner.invoke(cli, ["deps", "list"])
        assert result.exit_code == 0, result.output
        out = result.output.lower()
        assert "lkorg/lkrepo" in out
        assert "gitlab" in out
        assert "orphaned" not in out.lower()


class TestDepsTreeCommand(_DepsCmdBase):
    """Tests for apm deps tree."""

    def _make_package(self, root: Path, org: str, repo: str) -> Path:
        pkg_dir = root / "apm_modules" / org / repo
        pkg_dir.mkdir(parents=True)
        (pkg_dir / "apm.yml").write_text(f"name: {repo}\nversion: 1.0.0\n")
        return pkg_dir

    def test_tree_no_apm_modules_fallback(self):
        """Without apm_modules/ and no Rich, tree shows 'No dependencies installed'."""
        with self._chdir_tmp() as tmp:
            (tmp / "apm.yml").write_text("name: myproject\nversion: 1.0.0\n")
            with patch("apm_cli.core.scope.get_apm_dir", return_value=tmp), _force_rich_fallback():
                result = self.runner.invoke(cli, ["deps", "tree"])
        assert result.exit_code == 0
        # Fallback text: project name shown, then no deps line
        assert "No dependencies installed" in result.output

    def test_tree_with_package_no_lockfile(self):
        """tree command succeeds with installed packages and no lockfile."""
        with self._chdir_tmp() as tmp:
            self._make_package(tmp, "treeorg", "treerepo")
            (tmp / "apm.yml").write_text("name: testproject\nversion: 1.0.0\n")
            with patch("apm_cli.core.scope.get_apm_dir", return_value=tmp), _force_rich_fallback():
                result = self.runner.invoke(cli, ["deps", "tree"])
        assert result.exit_code == 0
        # Project name is read from apm.yml
        assert "testproject" in result.output

    def test_tree_global_flag(self):
        """--global flag targets user scope for tree."""
        from apm_cli.core.scope import InstallScope

        with self._chdir_tmp() as tmp:
            user_dir = tmp / "user"
            user_dir.mkdir()
            scopes_seen = []

            def fake_get_apm_dir(scope):
                scopes_seen.append(scope)
                return user_dir if scope == InstallScope.USER else tmp

            with patch("apm_cli.core.scope.get_apm_dir", side_effect=fake_get_apm_dir):
                result = self.runner.invoke(cli, ["deps", "tree", "--global"])

        assert InstallScope.USER in scopes_seen
        assert result.exit_code == 0

    def test_tree_with_lockfile_shows_dep(self):
        """tree uses lockfile data and displays dep key + version."""
        with self._chdir_tmp() as tmp:
            self._make_package(tmp, "lkorg", "lkrepo")
            (tmp / "apm.yml").write_text("name: myproj\n")

            mock_dep = LockedDependency(
                depth=1,
                resolved_by=None,
                repo_url="lkorg/lkrepo",
                version="1.2.3",
                resolved_commit=None,
                resolved_ref=None,
            )

            mock_lockfile = LockFile(dependencies={mock_dep.get_unique_key(): mock_dep})

            mock_lf_path = MagicMock()
            mock_lf_path.exists.return_value = True

            with (
                patch("apm_cli.core.scope.get_apm_dir", return_value=tmp),
                _force_rich_fallback(),
                patch("apm_cli.deps.lockfile.LockFile.read", return_value=mock_lockfile),
                patch("apm_cli.deps.lockfile.get_lockfile_path", return_value=mock_lf_path),
            ):
                result = self.runner.invoke(cli, ["deps", "tree"])

        assert result.exit_code == 0
        assert "lkorg/lkrepo" in result.output
        assert "1.2.3" in result.output

    def test_tree_project_name_from_apm_yml(self):
        """tree uses project name from apm.yml as root node."""
        with self._chdir_tmp() as tmp:
            (tmp / "apm.yml").write_text("name: awesomeproject\nversion: 1.0.0\n")
            with patch("apm_cli.core.scope.get_apm_dir", return_value=tmp), _force_rich_fallback():
                result = self.runner.invoke(cli, ["deps", "tree"])
        assert result.exit_code == 0
        assert "awesomeproject" in result.output

    def test_tree_does_not_show_self_entry(self):
        """Lockfile self-entry must not surface as a dependency in the tree.

        Regression for #887: the synthesized '.' entry (repo_url='<self>') is
        an internal representation of the project's own local content, not a
        dependency. apm deps tree must skip it.
        """
        from apm_cli.deps.lockfile import LockedDependency, LockFile

        with self._chdir_tmp() as tmp:
            self._make_package(tmp, "realorg", "realrepo")
            (tmp / "apm.yml").write_text("name: myproj\n")

            lock = LockFile(
                lockfile_version="1",
                generated_at="2025-01-01T00:00:00+00:00",
                apm_version="0.0.0",
            )
            lock.add_dependency(
                LockedDependency(
                    repo_url="realorg/realrepo",
                    resolved_commit="b" * 40,
                    depth=1,
                    version="1.0.0",
                )
            )
            lock.local_deployed_files = [".github/skills/local/SKILL.md"]
            lock.local_deployed_file_hashes = {
                ".github/skills/local/SKILL.md": "abc",
            }
            lockfile_path = tmp / "apm.lock.yaml"
            lockfile_path.write_text(lock.to_yaml())

            with patch("apm_cli.core.scope.get_apm_dir", return_value=tmp), _force_rich_fallback():
                result = self.runner.invoke(cli, ["deps", "tree"])

        assert result.exit_code == 0
        assert "realorg/realrepo" in result.output
        # The self-entry must not appear under any of its representations.
        assert "<self>" not in result.output

    def test_tree_does_not_self_nest_same_repo_virtual_dependencies(self):
        """Same-repo virtual dependencies appear once in their depth hierarchy."""
        from apm_cli.deps.lockfile import LockedDependency, LockFile

        repo_url = "example/monorepo"
        with self._chdir_tmp() as tmp:
            (tmp / "apm.yml").write_text("name: consumer\n")
            lock = LockFile(
                lockfile_version="1",
                generated_at="2025-01-01T00:00:00+00:00",
                apm_version="0.0.0",
            )
            for dependency in (
                LockedDependency(repo_url=repo_url, depth=1, version="1.0.0"),
                LockedDependency(
                    repo_url=repo_url,
                    virtual_path="packages/inner",
                    is_virtual=True,
                    depth=2,
                    resolved_by=repo_url,
                    version="1.0.0",
                ),
                LockedDependency(
                    repo_url=repo_url,
                    virtual_path="packages/leaf",
                    is_virtual=True,
                    depth=3,
                    resolved_by=repo_url,
                    version="1.0.0",
                ),
            ):
                lock.add_dependency(dependency)
            (tmp / "apm.lock.yaml").write_text(lock.to_yaml())

            with patch("apm_cli.core.scope.get_apm_dir", return_value=tmp):
                result = self.runner.invoke(cli, ["deps", "tree"])

        assert result.exit_code == 0, result.output
        assert result.output.count("example/monorepo@1.0.0") == 1
        assert result.output.count("example/monorepo/packages/inner@1.0.0") == 1
        assert result.output.count("example/monorepo/packages/leaf@1.0.0") == 1


class TestDepsInfoCommand(_DepsCmdBase):
    """Tests for apm deps info."""

    def _make_package(self, root: Path, org: str, repo: str, **kwargs) -> Path:
        pkg_dir = root / "apm_modules" / org / repo
        pkg_dir.mkdir(parents=True)
        version = kwargs.get("version", "1.0.0")
        description = kwargs.get("description", "A test package")
        author = kwargs.get("author", "TestAuthor")
        content = (
            f"name: {repo}\nversion: {version}\ndescription: {description}\nauthor: {author}\n"
        )
        (pkg_dir / "apm.yml").write_text(content)
        return pkg_dir

    def test_info_no_apm_modules(self):
        """info exits with error when apm_modules/ is missing."""
        with self._chdir_tmp():
            result = self.runner.invoke(cli, ["deps", "info", "myorg/myrepo"])
        assert result.exit_code == 1

    def test_info_package_not_found(self):
        """info exits with error when the package is not in apm_modules/."""
        with self._chdir_tmp() as tmp:
            (tmp / "apm_modules").mkdir()
            os.chdir(tmp)
            result = self.runner.invoke(cli, ["deps", "info", "noorg/norepo"])
        assert result.exit_code == 1
        assert "not found" in result.output.lower() or "error" in result.output.lower()

    def test_info_shows_package_details_fallback(self):
        """info displays name, version, description in fallback (no-Rich) mode."""
        with self._chdir_tmp() as tmp:
            self._make_package(
                tmp,
                "infoorg",
                "inforepo",
                version="3.1.4",
                description="Detailed test package",
                author="InfoAuthor",
            )
            os.chdir(tmp)
            with _force_rich_fallback():
                result = self.runner.invoke(cli, ["deps", "info", "infoorg/inforepo"])
        assert result.exit_code == 0
        assert "3.1.4" in result.output
        assert "Detailed test package" in result.output
        assert "InfoAuthor" in result.output

    def test_info_short_package_name_fallback(self):
        """info resolves package by short repo name (no org/ prefix)."""
        with self._chdir_tmp() as tmp:
            self._make_package(tmp, "shortorg", "shortrepo")
            os.chdir(tmp)
            with _force_rich_fallback():
                result = self.runner.invoke(cli, ["deps", "info", "shortrepo"])
        assert result.exit_code == 0
        assert "shortrepo" in result.output

    def test_info_lists_available_packages_on_not_found(self):
        """When package not found, info lists available packages."""
        with self._chdir_tmp() as tmp:
            self._make_package(tmp, "availorg", "availrepo")
            os.chdir(tmp)
            result = self.runner.invoke(cli, ["deps", "info", "doesnotexist"])
        assert result.exit_code == 1
        assert "availorg/availrepo" in result.output

    def test_info_without_apm_yml(self):
        """info handles packages that have no apm.yml (skill-only packages)."""
        with self._chdir_tmp() as tmp:
            pkg_dir = tmp / "apm_modules" / "skillorg" / "skillrepo"
            pkg_dir.mkdir(parents=True)
            (pkg_dir / "SKILL.md").write_text("# My Skill\n")
            os.chdir(tmp)
            with _force_rich_fallback():
                result = self.runner.invoke(cli, ["deps", "info", "skillorg/skillrepo"])
        assert result.exit_code == 0
        assert "skillrepo" in result.output

    def test_info_shows_no_context_files_for_bare_package(self):
        """info reports 'No context files found' for a package with no context dirs."""
        with self._chdir_tmp() as tmp:
            self._make_package(tmp, "bareorg", "barerepo")
            os.chdir(tmp)
            with _force_rich_fallback():
                result = self.runner.invoke(cli, ["deps", "info", "bareorg/barerepo"])
        assert result.exit_code == 0
        assert "No context files found" in result.output

    def test_info_shows_no_workflows_for_bare_package(self):
        """info reports 'No agent workflows found' for a package without .prompt.md."""
        with self._chdir_tmp() as tmp:
            self._make_package(tmp, "wforg", "wfrepo")
            os.chdir(tmp)
            with _force_rich_fallback():
                result = self.runner.invoke(cli, ["deps", "info", "wforg/wfrepo"])
        assert result.exit_code == 0
        assert "No agent workflows found" in result.output

    def test_deps_info_is_identical_to_apm_info(self):
        """``apm deps info <pkg>`` and ``apm info <pkg>`` produce the same output.

        This is the explicit backward-compatibility contract: the ``deps info``
        alias must not diverge from the top-level ``info`` command.
        """
        with self._chdir_tmp() as tmp:
            self._make_package(
                tmp,
                "compatorg",
                "compatrepo",
                version="3.0.0",
                description="Compat test package",
                author="BackCompatAuthor",
            )
            os.chdir(tmp)
            with _force_rich_fallback():
                result_deps = self.runner.invoke(cli, ["deps", "info", "compatorg/compatrepo"])
            with _force_rich_fallback():
                result_info = self.runner.invoke(cli, ["info", "compatorg/compatrepo"])

        assert result_deps.exit_code == 0
        assert result_info.exit_code == 0
        # The output must be identical (same handler, same display logic)
        assert result_deps.output == result_info.output
