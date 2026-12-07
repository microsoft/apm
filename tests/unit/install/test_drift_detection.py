"""Unit tests for ``apm_cli.install.drift``.

Covers branches not hit by existing test_drift.py / test_drift_perf.py:

* ``_assert_scratch_bound`` happy path and failure path
* ``CheckLogger`` all phase markers
* ``_materialize_install_path`` all error branches
* ``_build_package_info`` with and without apm.yml
* ``_make_integrators`` smoke
* ``_filter_targets`` with and without names
* ``_read_apm_yml_target`` all branches
* ``_governed_root_dirs`` root set
* ``_walk_managed`` files and empty
* ``_collect_tracked_files`` with local_deployed_files
* ``_inline_diff_for`` size cap + both-small case
* ``diff_scratch_against_project`` read error path
* ``render_drift_text`` verbose inline_diff path
* ``render_drift_json`` shape
* ``render_drift`` format dispatch
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.install.drift import (
    CacheMissError,
    CheckLogger,
    ReplayConfig,
    _assert_scratch_bound,
    _build_package_info,
    _inline_diff_for,
    _normalize_legacy_local_plugin_for_replay,
    _read_apm_yml_target,
    _walk_managed,
    diff_scratch_against_project,
    run_replay,
)
from apm_cli.integration.hook_integrator import HookIntegrator

pytestmark = pytest.mark.component

# ---------------------------------------------------------------------------
# _assert_scratch_bound
# ---------------------------------------------------------------------------


class TestAssertScratchBound:
    def test_scratch_outside_project_does_not_raise(self, tmp_path: Path) -> None:
        project = tmp_path / "project"
        project.mkdir()
        scratch = tmp_path / "scratch"
        scratch.mkdir()
        _assert_scratch_bound(project, scratch)  # must not raise

    def test_scratch_inside_project_raises(self, tmp_path: Path) -> None:
        project = tmp_path / "project"
        project.mkdir()
        scratch = project / "scratch"
        scratch.mkdir()
        with pytest.raises(RuntimeError, match="inside project tree"):
            _assert_scratch_bound(project, scratch)

    def test_scratch_equal_to_project_raises(self, tmp_path: Path) -> None:
        project = tmp_path / "project"
        project.mkdir()
        with pytest.raises(RuntimeError, match="inside project tree"):
            _assert_scratch_bound(project, project)


# ---------------------------------------------------------------------------
# CheckLogger
# ---------------------------------------------------------------------------


class TestCheckLogger:
    def test_scratch_root_silent_when_not_verbose(self, capsys, tmp_path: Path) -> None:
        logger = CheckLogger(verbose=False)
        logger.scratch_root(tmp_path)
        captured = capsys.readouterr()
        assert captured.err == ""

    def test_scratch_root_emits_when_verbose(self, capsys, tmp_path: Path) -> None:
        logger = CheckLogger(verbose=True)
        logger.scratch_root(tmp_path)
        captured = capsys.readouterr()
        assert str(tmp_path) in captured.err


def test_run_replay_preserves_root_local_hook_marker_identity(tmp_path: Path) -> None:
    """Self package hook markers must stay stable when replay writes to scratch."""
    project = tmp_path / "apm-bugs"
    project.mkdir()
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (project / "apm.yml").write_text("name: apm-bugs\nversion: 0.0.0\n", encoding="utf-8")
    lockfile_path = project / "apm.lock.yaml"
    LockFile(local_deployed_files=[".codex/hooks.json"]).write(lockfile_path)
    captured: dict[str, object] = {}

    def fake_integrate_package_primitives(package_info, replay_root, **_kwargs):
        hook_integrator = HookIntegrator()
        package_name = hook_integrator._get_package_name(package_info, replay_root)
        captured["marker"] = hook_integrator._get_hook_source_marker(
            package_info, replay_root, package_name
        )
        captured["replay_root"] = replay_root
        return {"deployed_files": []}

    with (
        patch("apm_cli.install.drift._make_scratch_root", return_value=scratch),
        patch(
            "apm_cli.install.services.integrate_package_primitives",
            side_effect=fake_integrate_package_primitives,
        ),
    ):
        returned_scratch = run_replay(
            ReplayConfig(project_root=project, lockfile_path=lockfile_path),
            CheckLogger(verbose=False),
        )

    assert returned_scratch == scratch
    assert captured["replay_root"] == scratch
    assert captured["marker"] == "_local/apm-bugs"


# ---------------------------------------------------------------------------
# _materialize_install_path
# ---------------------------------------------------------------------------


class TestMaterializeInstallPath:
    def test_not_cache_only_without_downloader_fails_closed(self, tmp_path: Path) -> None:
        from apm_cli.install.drift import _materialize_install_path

        dep = LockedDependency(repo_url="example/pkg", resolved_commit="abc")
        with pytest.raises(CacheMissError, match="no downloader"):
            _materialize_install_path(dep, tmp_path, tmp_path, cache_only=False)

    def test_local_dep_no_local_path_raises_cache_miss(self, tmp_path: Path) -> None:
        from apm_cli.install.drift import _materialize_install_path

        dep = LockedDependency(repo_url="./foo", source="local", local_path=None)
        with pytest.raises(CacheMissError, match="no local_path"):
            _materialize_install_path(dep, tmp_path, tmp_path / "apm_modules", cache_only=True)

    def test_local_dep_missing_directory_raises_cache_miss(self, tmp_path: Path) -> None:
        from apm_cli.install.drift import _materialize_install_path

        dep = LockedDependency(
            repo_url="./does_not_exist", source="local", local_path="./does_not_exist"
        )
        with pytest.raises(CacheMissError, match="local source missing"):
            _materialize_install_path(dep, tmp_path, tmp_path / "apm_modules", cache_only=True)

    def test_local_dep_existing_directory_returns_path(self, tmp_path: Path) -> None:
        from apm_cli.install.drift import _materialize_install_path

        local_pkg = tmp_path / "local_pkg"
        local_pkg.mkdir()
        (local_pkg / "apm.yml").write_text("name: local_pkg\nversion: 1.0.0\n", encoding="ascii")
        dep = LockedDependency(repo_url="./local_pkg", source="local", local_path="./local_pkg")
        modules = tmp_path / "scratch" / "apm_modules"
        result = _materialize_install_path(
            dep, tmp_path, tmp_path / "apm_modules", cache_only=True, local_modules_dir=modules
        )
        assert result == dep.to_dependency_ref().get_install_path(modules)
        assert (result / "apm.yml").read_bytes() == (local_pkg / "apm.yml").read_bytes()
        assert not (tmp_path / "apm_modules").exists()

    def test_remote_dep_no_commit_raises_cache_miss(self, tmp_path: Path) -> None:
        from apm_cli.install.drift import _materialize_install_path

        dep = LockedDependency(repo_url="owner/repo", resolved_commit=None)
        with pytest.raises(CacheMissError, match="no resolved_commit"):
            _materialize_install_path(dep, tmp_path, tmp_path / "apm_modules", cache_only=True)

    def test_registry_dep_no_commit_uses_existing_cache(self, tmp_path: Path) -> None:
        from apm_cli.install.drift import _materialize_install_path

        apm_modules = tmp_path / "apm_modules"
        cached = apm_modules / "owner" / "repo"
        cached.mkdir(parents=True)
        dep = LockedDependency(
            repo_url="owner/repo",
            source="registry",
            resolved_commit=None,
            version="1.0.0",
        )

        result = _materialize_install_path(dep, tmp_path, apm_modules, cache_only=True)

        assert result == cached

    def test_local_dep_replays_a_scratch_copy_not_the_source(self, tmp_path: Path) -> None:
        from apm_cli.install.drift import _materialize_install_path

        local_pkg = tmp_path / "local_pkg"
        local_pkg.mkdir()
        (local_pkg / "apm.yml").write_text("name: local_pkg\n", encoding="utf-8")
        dep = LockedDependency(repo_url="./local_pkg", source="local", local_path="./local_pkg")
        modules = tmp_path / "scratch" / "apm_modules"
        result = _materialize_install_path(dep, tmp_path, modules, cache_only=True)
        assert result.is_relative_to(modules)
        assert (result / "apm.yml").read_text(encoding="utf-8") == "name: local_pkg\n"

    def test_unadmittable_local_dir_fails_like_install(self, tmp_path: Path) -> None:
        from apm_cli.install.drift import _materialize_install_path
        from apm_cli.install.phases.local_content import LocalPackageError

        (tmp_path / "local_pkg").mkdir()
        dep = LockedDependency(repo_url="./local_pkg", source="local", local_path="./local_pkg")
        with pytest.raises(LocalPackageError, match="not a valid APM package"):
            _materialize_install_path(dep, tmp_path, tmp_path / "apm_modules", cache_only=True)

    @pytest.mark.skipif(os.name == "nt", reason="creates OS symlinks")
    def test_local_dep_with_contained_link_replays_dereferenced_copy(self, tmp_path: Path) -> None:
        """#3667: replay uses install's image, where in-package links are bytes."""
        from apm_cli.install.drift import _materialize_install_path

        local_pkg = tmp_path / "local_pkg"
        (local_pkg / "shared").mkdir(parents=True)
        (local_pkg / "apm.yml").write_text("name: local_pkg\n", encoding="utf-8")
        (local_pkg / "shared" / "s.md").write_text("shared\n", encoding="utf-8")
        (local_pkg / "rules").mkdir()
        (local_pkg / "rules" / "linked.md").symlink_to("../shared/s.md")
        dep = LockedDependency(
            repo_url="_local/local_pkg", source="local", local_path="./local_pkg"
        )
        modules = tmp_path / "scratch" / "apm_modules"

        result = _materialize_install_path(dep, tmp_path, modules, cache_only=True)

        copied = result / "rules" / "linked.md"
        assert not copied.is_symlink()
        assert copied.read_text(encoding="utf-8") == "shared\n"
        assert (local_pkg / "rules" / "linked.md").is_symlink()


# ---------------------------------------------------------------------------
# _build_package_info
# ---------------------------------------------------------------------------


class TestBuildPackageInfo:
    def test_without_apm_yml_uses_install_path_name(self, tmp_path: Path) -> None:
        pkg_dir = tmp_path / "mypkg"
        pkg_dir.mkdir()
        dep = LockedDependency(
            repo_url="owner/repo",
            resolved_commit="abc1234",
            resolved_ref="main",
        )
        info = _build_package_info(dep, pkg_dir)
        assert info.install_path == pkg_dir

    def test_with_apm_yml_loads_package(self, tmp_path: Path) -> None:
        pkg_dir = tmp_path / "loaded_pkg"
        pkg_dir.mkdir()
        apm_yml = pkg_dir / "apm.yml"
        apm_yml.write_text("name: loaded_pkg\nversion: '1.0'\n", encoding="utf-8")
        dep = LockedDependency(
            repo_url="owner/loaded",
            resolved_commit="def5678",
            resolved_ref="v1.0",
        )
        info = _build_package_info(dep, pkg_dir)
        assert info.install_path == pkg_dir

    def test_with_broken_apm_yml_falls_back_gracefully(self, tmp_path: Path) -> None:
        pkg_dir = tmp_path / "broken_pkg"
        pkg_dir.mkdir()
        apm_yml = pkg_dir / "apm.yml"
        apm_yml.write_bytes(b"\xff\xfe not valid yaml: [[[")
        dep = LockedDependency(
            repo_url="owner/broken",
            resolved_commit="aaa",
            resolved_ref="main",
        )
        # Should not raise
        info = _build_package_info(dep, pkg_dir)
        assert info.install_path == pkg_dir


# ---------------------------------------------------------------------------
# _make_integrators
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# _filter_targets
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# _read_apm_yml_target
# ---------------------------------------------------------------------------


class TestReadApmYmlTarget:
    def test_no_apm_yml_returns_none(self, tmp_path: Path) -> None:
        assert _read_apm_yml_target(tmp_path) is None

    def test_apm_yml_no_target_returns_none(self, tmp_path: Path) -> None:
        (tmp_path / "apm.yml").write_text("name: pkg\n", encoding="utf-8")
        assert _read_apm_yml_target(tmp_path) is None

    def test_apm_yml_unreadable_returns_none(self, tmp_path: Path) -> None:
        p = tmp_path / "apm.yml"
        p.write_bytes(b"\xff not yaml [[[")
        # Should not raise
        result = _read_apm_yml_target(tmp_path)
        assert result is None

    def test_apm_yml_with_singular_target_returns_list(self, tmp_path: Path) -> None:
        # Singular 'target: copilot' form -- returns a one-element list.
        (tmp_path / "apm.yml").write_text("name: pkg\ntarget: copilot\n", encoding="utf-8")
        result = _read_apm_yml_target(tmp_path)
        assert result == ["copilot"]

    def test_apm_yml_with_targets_list_returns_list(self, tmp_path: Path) -> None:
        # Plural 'targets: [claude, codex]' form -- both tokens returned (#1924).
        (tmp_path / "apm.yml").write_text(
            "name: pkg\ntargets:\n  - claude\n  - codex\n", encoding="utf-8"
        )
        result = _read_apm_yml_target(tmp_path)
        assert result == ["claude", "codex"]

    def test_parse_targets_field_exception_returns_none(self, tmp_path: Path) -> None:
        (tmp_path / "apm.yml").write_text("name: pkg\ntarget: copilot\n", encoding="utf-8")
        with patch(
            "apm_cli.models.manifest_targets.parse_targets_field",
            side_effect=ValueError("bad"),
        ):
            result = _read_apm_yml_target(tmp_path)
        assert result is None


# ---------------------------------------------------------------------------
# _governed_root_dirs
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# _walk_managed
# ---------------------------------------------------------------------------


class TestWalkManaged:
    def test_returns_empty_when_root_missing(self, tmp_path: Path) -> None:
        missing = tmp_path / "no_such_dir"
        result = _walk_managed(missing, {".apm"})
        assert result == {}

    def test_finds_nested_files(self, tmp_path: Path) -> None:
        apm_dir = tmp_path / ".apm" / "skills"
        apm_dir.mkdir(parents=True)
        (apm_dir / "skill.md").write_text("content", encoding="utf-8")
        result = _walk_managed(tmp_path, {".apm"})
        assert any("skill.md" in k for k in result)

    def test_agents_md_at_top_level_included(self, tmp_path: Path) -> None:
        (tmp_path / "AGENTS.md").write_text("agents", encoding="utf-8")
        result = _walk_managed(tmp_path, {".apm"})
        assert "AGENTS.md" in result

    @pytest.mark.skipif(os.name == "nt", reason="needs an unprivileged symlink")
    def test_only_the_targets_own_config_link_is_read_through(self, tmp_path: Path) -> None:
        """QL (AUD nit): a -g audit reads a user-owned link only at the exact merged hook
        config path; a same-named link deeper in a root stays skipped, so it is drift."""
        from apm_cli.install.drift_replay_support import merged_config_paths

        dotfiles = tmp_path / "dotfiles"
        dotfiles.mkdir()
        (dotfiles / "settings.json").write_text("{}\n", encoding="utf-8")
        claude = tmp_path / ".claude"
        (claude / "skills" / "x").mkdir(parents=True)
        (claude / "settings.json").symlink_to(dotfiles / "settings.json")
        (claude / "skills" / "x" / "settings.json").symlink_to(dotfiles / "settings.json")
        target = MagicMock(root_dir=".claude")
        target.name = "claude"

        linked = merged_config_paths(tmp_path, [target])
        result = _walk_managed(tmp_path, {".claude"}, linked_configs=linked)

        assert sorted(result) == [".claude/settings.json"]
        assert sorted(_walk_managed(tmp_path, {".claude"})) == []  # project scope: no link
        assert (claude / "skills" / "x" / "settings.json").is_symlink()  # walking writes nothing
        assert (dotfiles / "settings.json").read_text(encoding="utf-8") == "{}\n"

    @pytest.mark.skipif(os.name == "nt", reason="needs an unprivileged symlink")
    def test_a_g_audit_descends_a_user_directory_link_under_its_logical_path(
        self, tmp_path: Path
    ) -> None:
        """#5598 review: -g writes skills through ~/.claude/skills -> dotfiles/skills, so its
        audit reads them there, spelled as deployed; a link back to an ancestor ends the walk."""
        dotfiles = tmp_path / "dotfiles" / "skills"
        (dotfiles / "s").mkdir(parents=True)
        (dotfiles / "s" / "SKILL.md").write_text("s\n", encoding="utf-8")
        (dotfiles / "s" / "loop").symlink_to(dotfiles, target_is_directory=True)
        claude = tmp_path / ".claude"
        claude.mkdir()
        (claude / "skills").symlink_to(dotfiles, target_is_directory=True)

        pointer = os.readlink(claude / "skills")

        result = _walk_managed(tmp_path, {".claude"}, follow=True)

        assert sorted(result) == [".claude/skills/s/SKILL.md"]
        assert result[".claude/skills/s/SKILL.md"] == claude / "skills" / "s" / "SKILL.md"
        assert _walk_managed(tmp_path, {".claude"}) == {}  # project scope: no link
        # Walking reads only: the links and the referent stay exactly as they were.
        assert os.readlink(claude / "skills") == pointer
        assert (dotfiles / "s" / "loop").is_symlink()
        assert (dotfiles / "s" / "SKILL.md").read_text(encoding="utf-8") == "s\n"

    @pytest.mark.skipif(os.name == "nt", reason="needs an unprivileged symlink")
    def test_a_sibling_alias_never_hides_the_recorded_logical_path(self, tmp_path: Path) -> None:
        """#5717 review: a user's ``.claude/z-shortcut -> skills`` alias is no cycle: the
        recorded ``.claude/skills/...`` path is still walked, beside the alias's own."""
        dotfiles = tmp_path / "dotfiles" / "skills"
        (dotfiles / "p").mkdir(parents=True)
        (dotfiles / "p" / "SKILL.md").write_text("p\n", encoding="utf-8")
        claude = tmp_path / ".claude"
        claude.mkdir()
        (claude / "skills").symlink_to(dotfiles, target_is_directory=True)
        (claude / "a-shortcut").symlink_to(dotfiles, target_is_directory=True)
        (claude / "z-shortcut").symlink_to(dotfiles, target_is_directory=True)
        pointer = os.readlink(claude / "skills")

        result = _walk_managed(tmp_path, {".claude"}, follow=True)

        assert ".claude/skills/p/SKILL.md" in result, sorted(result)
        assert {".claude/a-shortcut/p/SKILL.md", ".claude/z-shortcut/p/SKILL.md"} <= set(result)
        assert os.readlink(claude / "skills") == pointer  # walking writes nothing
        assert (dotfiles / "p" / "SKILL.md").read_text(encoding="utf-8") == "p\n"


# ---------------------------------------------------------------------------
# _collect_tracked_files
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# _inline_diff_for
# ---------------------------------------------------------------------------


class TestInlineDiffFor:
    def test_returns_empty_for_small_files(self, tmp_path: Path) -> None:
        s = tmp_path / "scratch.md"
        p = tmp_path / "project.md"
        s.write_bytes(b"small")
        p.write_bytes(b"small2")
        result = _inline_diff_for(s, p)
        assert result == ""

    def test_returns_hint_for_large_file(self, tmp_path: Path) -> None:
        s = tmp_path / "big.bin"
        p = tmp_path / "big2.bin"
        s.write_bytes(b"x" * (101 * 1024))
        p.write_bytes(b"y" * 10)
        result = _inline_diff_for(s, p)
        assert "too large" in result.lower()

    def test_returns_empty_on_oserror(self, tmp_path: Path) -> None:
        missing1 = tmp_path / "a"
        missing2 = tmp_path / "b"
        result = _inline_diff_for(missing1, missing2)
        assert result == ""


# ---------------------------------------------------------------------------
# diff_scratch_against_project: read error path
# ---------------------------------------------------------------------------


class TestDiffScratchReadError:
    def test_read_error_emits_modified_finding(self, tmp_path: Path) -> None:
        scratch = tmp_path / "scratch"
        project = tmp_path / "project"
        scratch_apm = scratch / ".apm"
        project_apm = project / ".apm"
        scratch_apm.mkdir(parents=True)
        project_apm.mkdir(parents=True)
        (scratch_apm / "f.md").write_text("content", encoding="utf-8")
        (project_apm / "f.md").write_text("content", encoding="utf-8")

        lock = LockFile()
        dep = LockedDependency(repo_url="owner/pkg", deployed_files=[".apm/f.md"])
        lock.add_dependency(dep)

        t = MagicMock()
        t.root_dir = ".apm"

        with patch.object(Path, "read_bytes", side_effect=OSError("perm denied")):
            findings = diff_scratch_against_project(scratch, project, lock, [t])

        read_err_findings = [f for f in findings if "read error" in f.inline_diff]
        assert len(read_err_findings) >= 1


# ---------------------------------------------------------------------------
# Renderers
# ---------------------------------------------------------------------------


class TestReplayConfig:
    def test_default_values(self, tmp_path: Path) -> None:
        cfg = ReplayConfig(
            project_root=tmp_path,
            lockfile_path=tmp_path / "apm.lock.yaml",
        )
        assert cfg.cache_only is True
        assert cfg.no_hooks is True
        assert cfg.parallel_downloads == 1
        assert cfg.targets is None


class TestLegacyPluginReplayNormalization:
    def test_native_agent_plugin_bypasses_legacy_normalization(self, tmp_path: Path) -> None:
        from apm_cli.agent_plugins.constants import PLUGIN_SCHEMA_ID

        plugin = tmp_path / "native"
        plugin.mkdir()
        (plugin / "plugin.json").write_text(
            json.dumps(
                {
                    "$schema": PLUGIN_SCHEMA_ID,
                    "name": "native.plugin",
                    "version": "1.0.0",
                    "extensions": {"com.microsoft.apm": {"schemaVersion": "1"}},
                }
            ),
            encoding="utf-8",
        )
        dependency = LockedDependency(
            repo_url="./native",
            source="local",
            local_path="./native",
        )

        result = _normalize_legacy_local_plugin_for_replay(dependency, plugin)

        assert result == plugin
        assert not (tmp_path / "apm_modules").exists()

    def test_apm_package_with_plugin_json_is_not_normalized(self, tmp_path: Path) -> None:
        """Replay keeps install's apm_package classification (#3604 routing)."""
        package = tmp_path / "plug"
        (package / ".apm" / "instructions").mkdir(parents=True)
        (package / "apm.yml").write_text("name: plug\nversion: 1.0.0\n", encoding="utf-8")
        (package / ".apm" / "instructions" / "plug.instructions.md").write_text(
            "---\napplyTo: '**'\n---\nRules.\n", encoding="utf-8"
        )
        (package / "plugin.json").write_text('{"name": "plug"}\n', encoding="utf-8")
        (package / "agents").mkdir()
        (package / "agents" / "helper.md").write_text("Help.\n", encoding="utf-8")
        dependency = LockedDependency(
            repo_url="_local/plug",
            source="local",
            local_path="../plug",
            package_type="apm_package",
        )

        result = _normalize_legacy_local_plugin_for_replay(dependency, package)

        assert result == package
        assert not (tmp_path / "apm_modules").exists()
        assert (package / "apm.yml").read_text(encoding="utf-8") == "name: plug\nversion: 1.0.0\n"
