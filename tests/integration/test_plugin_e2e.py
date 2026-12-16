"""E2E integration tests for plugin support.

Hero-scenario tests — no mocks for Class 1 (real filesystem), real network
for Class 2. Verifies the full plugin lifecycle from detection through
integrator deployment, orphan detection, and CLI round-trips.
"""

import json
import os
import shutil
import stat
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import frontmatter
import pytest

from apm_cli.deps.lockfile import LockFile
from apm_cli.integration.agent_integrator import AgentIntegrator
from apm_cli.integration.command_integrator import CommandIntegrator
from apm_cli.integration.prompt_integrator import PromptIntegrator
from apm_cli.integration.skill_integrator import SkillIntegrator
from apm_cli.models.apm_package import (
    APMPackage,
    GitReferenceType,
    PackageInfo,
    PackageType,
    ResolvedReference,
    validate_apm_package,
)
from apm_cli.utils.helpers import find_plugin_json

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

FIXTURE_DIR = Path(__file__).parent.parent / "fixtures" / "mock-marketplace-plugin"


def _run_apm_command(
    apm_binary_path: str, args: list[str], cwd: Path, timeout: int = 120
) -> subprocess.CompletedProcess[str]:
    """Run the real APM CLI in a project directory."""
    return subprocess.run(
        [apm_binary_path, *args],
        capture_output=True,
        text=True,
        cwd=str(cwd),
        timeout=timeout,
    )


def _locked_dependency_key(entry: dict) -> str:
    """Return the canonical dependency key used in list-format lockfiles."""
    virtual_path = entry.get("virtual_path")
    return f"{entry['repo_url']}/{virtual_path}" if virtual_path else entry["repo_url"]


def _locked_dependency(lockfile: dict, key: str) -> dict:
    """Return one dependency entry from a parsed lockfile."""
    for entry in lockfile["dependencies"]:
        if _locked_dependency_key(entry) == key:
            return entry
    raise AssertionError(f"Dependency {key!r} missing from lockfile")


def _existing_deployed_file_paths(project_root: Path, deployed_files: list[str]) -> list[Path]:
    """Return deployed file paths that exist on disk and are regular filesystem paths."""
    existing: list[Path] = []
    for rel_path in deployed_files:
        if "://" in rel_path:
            continue
        candidate = project_root / rel_path
        if candidate.exists():
            existing.append(candidate)
    return existing


def _deployed_skill_contents(project_root: Path, dependency: dict) -> dict[Path, bytes]:
    """Snapshot real skill files so retained deployment checks cannot pass vacuously."""
    paths = _existing_deployed_file_paths(project_root, dependency["deployed_files"])
    contents = {path: path.read_bytes() for path in paths if path.is_file()}
    assert any(path.name == "SKILL.md" for path in contents), "Skill must be deployed"
    return contents


def _assert_plugin_removed_skill_retained(
    project_root: Path,
    plugin_key: str,
    plugin_deployed_paths: list[Path],
    skill_dependency: dict,
    skill_contents: dict[Path, bytes],
) -> None:
    """Check filesystem cleanup and surviving lock ownership, not diagnostic wording."""
    import yaml

    assert plugin_deployed_paths, "Plugin must have deployed files before uninstall"
    remaining = [path.as_posix() for path in plugin_deployed_paths if path.exists()]
    assert not remaining, f"Plugin deployed files remained after uninstall: {remaining}"
    lockfile = yaml.safe_load((project_root / "apm.lock.yaml").read_text())
    dep_keys = {_locked_dependency_key(entry) for entry in lockfile["dependencies"]}
    skill_key = _locked_dependency_key(skill_dependency)
    assert plugin_key not in dep_keys, "Plugin ownership must be removed from the lockfile"
    assert dep_keys == {skill_key}, f"Expected only the retained skill, got {dep_keys}"
    assert _locked_dependency(lockfile, skill_key) == skill_dependency
    for path, content in skill_contents.items():
        assert path.is_file(), f"Retained skill file removed: {path}"
        assert path.read_bytes() == content, f"Retained skill file changed: {path}"


def _make_package_info(
    package: APMPackage, install_path: Path, package_type: PackageType
) -> PackageInfo:
    """Build a PackageInfo with a dummy resolved reference."""
    return PackageInfo(
        package=package,
        install_path=install_path,
        resolved_reference=ResolvedReference(
            original_ref="main",
            ref_type=GitReferenceType.BRANCH,
            resolved_commit="abcdef1234567890abcdef1234567890abcdef12",
            ref_name="main",
        ),
        installed_at=datetime.now().isoformat(),
        package_type=package_type,
    )


def _run_integrators(package_info: PackageInfo, project_root: Path):
    """Run all four integrators against a package."""
    prompt_result = PromptIntegrator().integrate_package_prompts(package_info, project_root)
    agent_result = AgentIntegrator().integrate_package_agents(package_info, project_root)
    skill_result = SkillIntegrator().integrate_package_skill(package_info, project_root)
    command_result = CommandIntegrator().integrate_package_commands(package_info, project_root)
    return prompt_result, agent_result, skill_result, command_result


def _write_local_skill_package(skill_dir: Path) -> None:
    """Create a small standalone skill package for sequential-install tests."""
    skill_dir.mkdir()
    (skill_dir / "apm.yml").write_text(
        "name: local-review-skill\nversion: 1.0.0\ndescription: local review skill\n"
    )
    skill_content = skill_dir / ".apm" / "skills" / "review-and-refactor"
    skill_content.mkdir(parents=True)
    (skill_content / "SKILL.md").write_text("# Review and Refactor\n")


# ===========================================================================
# Class 1 — LOCAL tests (no network, uses mock fixture)
# ===========================================================================


class TestPluginHeroScenarios:
    """Local hero-scenario tests using the mock-marketplace-plugin fixture."""

    # ---- Test 1: Full lifecycle -----------------------------------------

    def test_full_lifecycle_install_to_deploy(self, tmp_path):
        """Complete hero: detect → validate → normalize → integrate → deploy."""
        if not FIXTURE_DIR.exists():
            pytest.skip("mock-marketplace-plugin fixture not found")

        # 1. Copy fixture & validate
        plugin_dir = tmp_path / "mock-marketplace-plugin"
        shutil.copytree(FIXTURE_DIR, plugin_dir)

        result = validate_apm_package(plugin_dir)
        assert result.package_type == PackageType.MARKETPLACE_PLUGIN
        assert result.is_valid, f"Validation errors: {result.errors}"
        assert result.package is not None

        # 2. Verify synthesized apm.yml
        assert (plugin_dir / "apm.yml").exists(), "apm.yml should be synthesized"

        # 3. Verify .apm/ structure
        apm_dir = plugin_dir / ".apm"
        assert apm_dir.exists()
        assert (apm_dir / "agents" / "test-agent.agent.md").exists()
        assert (apm_dir / "skills" / "test-skill" / "SKILL.md").exists()
        assert (apm_dir / "prompts" / "test-command.prompt.md").exists()

        # 4. Set up a project root and run integrators
        project_root = tmp_path / "project"
        project_root.mkdir()
        (project_root / ".github").mkdir()

        pkg_info = _make_package_info(result.package, plugin_dir, result.package_type)
        prompt_r, agent_r, skill_r, command_r = _run_integrators(pkg_info, project_root)  # noqa: RUF059

        # 5. Assert scattered files
        assert (project_root / ".github" / "prompts" / "test-command.prompt.md").exists()
        assert (project_root / ".github" / "agents" / "test-agent.agent.md").exists()
        assert (project_root / ".agents" / "skills" / "test-skill" / "SKILL.md").exists()

    # ---- Test 2: No false orphans after install -------------------------

    def test_no_false_orphans_after_install(self, tmp_path):
        """Scattered sub-skills must NOT appear as independent packages."""
        if not FIXTURE_DIR.exists():
            pytest.skip("mock-marketplace-plugin fixture not found")

        project_root = tmp_path / "project"
        project_root.mkdir()
        (project_root / ".github").mkdir()

        # Create apm.yml declaring the plugin as a dependency
        apm_yml = project_root / "apm.yml"
        apm_yml.write_text(
            "name: orphan-test\n"
            "version: 1.0.0\n"
            "dependencies:\n"
            "  apm:\n"
            "    - microsoft/apm-test-plugin\n"
        )

        # Install the fixture into apm_modules
        apm_modules = project_root / "apm_modules" / "microsoft" / "apm-test-plugin"
        apm_modules.mkdir(parents=True)
        shutil.copytree(FIXTURE_DIR, apm_modules, dirs_exist_ok=True)

        # Validate and integrate
        result = validate_apm_package(apm_modules)
        assert result.is_valid
        pkg_info = _make_package_info(result.package, apm_modules, result.package_type)
        _run_integrators(pkg_info, project_root)

        # Walk apm_modules the same way deps.py list_packages() does
        modules_root = project_root / "apm_modules"
        false_orphans = []
        for candidate in modules_root.rglob("*"):
            if not candidate.is_dir() or candidate.name.startswith("."):
                continue
            has_apm = (candidate / "apm.yml").exists()
            has_skill = (candidate / "SKILL.md").exists()
            if not has_apm and not has_skill:
                continue
            rel_parts = candidate.relative_to(modules_root).parts
            if len(rel_parts) < 2:
                continue
            # Skip sub-components inside .apm/
            if ".apm" in rel_parts:
                continue
            # Skip sub-components nested inside a parent with apm.yml
            if has_skill and not has_apm:
                is_sub = False
                check = candidate.parent
                while check != modules_root and check != check.parent:  # noqa: PLR1714
                    if (check / "apm.yml").exists():
                        is_sub = True
                        break
                    check = check.parent
                if is_sub:
                    continue
            org_repo = "/".join(rel_parts)
            if org_repo != "microsoft/apm-test-plugin":
                false_orphans.append(org_repo)

        assert false_orphans == [], f"False orphan packages detected: {false_orphans}"

    # ---- Test 3: Empty dir rejected -------------------------------------

    def test_empty_dir_rejected(self, tmp_path):
        """An empty directory must not validate as a valid package."""
        empty_dir = tmp_path / "empty-plugin"
        empty_dir.mkdir()

        result = validate_apm_package(empty_dir)
        assert not result.is_valid, "Empty directory should be invalid"
        assert len(result.errors) > 0

    # ---- Test 4: Symlinks not followed ----------------------------------

    @pytest.mark.skipif(
        sys.platform == "win32", reason="Symlinks require admin privileges on Windows"
    )
    def test_symlinks_not_followed(self, tmp_path):
        """Symlinks inside plugin dirs must NOT be dereferenced during copytree."""
        plugin_dir = tmp_path / "symlink-plugin"
        plugin_dir.mkdir()

        # plugin.json so it's detected as a plugin
        (plugin_dir / "plugin.json").write_text(
            json.dumps(
                {
                    "name": "Symlink Plugin",
                    "version": "1.0.0",
                    "description": "Plugin with a symlink",
                }
            )
        )

        # agents/ with a symlink pointing at an external file
        agents_dir = plugin_dir / "agents"
        agents_dir.mkdir()
        secret_file = tmp_path / "secret.txt"
        secret_file.write_text("TOP SECRET DATA")
        os.symlink(str(secret_file), str(agents_dir / "secret-link.txt"))

        result = validate_apm_package(plugin_dir)
        assert result.package_type == PackageType.MARKETPLACE_PLUGIN

        # After normalization, .apm/agents/ should have the symlink as-is
        # (or not at all) — never the resolved target content
        apm_agents = plugin_dir / ".apm" / "agents"
        if apm_agents.exists():
            for f in apm_agents.iterdir():
                if f.name == "secret-link.txt":
                    # Either it's still a symlink or it was skipped — both OK.
                    # What is NOT OK is that it's a regular file with "TOP SECRET".
                    if f.is_file() and not f.is_symlink():
                        content = f.read_text()
                        assert "TOP SECRET" not in content, (
                            "Symlink was followed and target content leaked into .apm/"
                        )

    # ---- Test 5: find_plugin_json deterministic -------------------------

    def test_find_plugin_json_deterministic(self, tmp_path):
        """Root plugin.json wins; node_modules is never found."""
        pkg = tmp_path / "plugin-prio"
        pkg.mkdir()

        # Root plugin.json
        (pkg / "plugin.json").write_text('{"name":"root"}')

        # .github/plugin/plugin.json
        (pkg / ".github" / "plugin").mkdir(parents=True)
        (pkg / ".github" / "plugin" / "plugin.json").write_text('{"name":"github"}')

        # Deeply nested node_modules — should never be found
        nm = pkg / "node_modules" / "foo"
        nm.mkdir(parents=True)
        (nm / "plugin.json").write_text('{"name":"node_modules"}')

        found = find_plugin_json(pkg)
        assert found is not None
        assert found == pkg / "plugin.json", "Root plugin.json should win"

        # Remove root, .github/plugin/ should win next
        (pkg / "plugin.json").unlink()
        found2 = find_plugin_json(pkg)
        assert found2 == pkg / ".github" / "plugin" / "plugin.json"

        # Remove .github/plugin/ version — node_modules should NOT be found
        (pkg / ".github" / "plugin" / "plugin.json").unlink()
        found3 = find_plugin_json(pkg)
        assert found3 is None, "node_modules plugin.json must never be discovered"

    # ---- Test 6: deps info virtual subpath ------------------------------

    def test_deps_info_virtual_subpath(self, tmp_path):
        """Direct-path lookup in deps info() resolves deep sub-path packages."""
        project_root = tmp_path / "project"
        apm_modules = project_root / "apm_modules"

        # Set up a virtual subpath package (4-level deep)
        pkg_path = apm_modules / "github" / "awesome-copilot" / "plugins" / "context-engineering"
        pkg_path.mkdir(parents=True)
        (pkg_path / "apm.yml").write_text(
            "name: context-engineering\nversion: 2.0.0\ndescription: Context engineering plugin\n"
        )
        (pkg_path / "SKILL.md").write_text("---\nname: context-engineering\n---\n# Skill")

        # Exercise the same direct_match lookup that deps info() uses
        package = "github/awesome-copilot/plugins/context-engineering"
        direct_match = apm_modules / package
        assert direct_match.is_dir()
        assert (direct_match / "apm.yml").exists() or (direct_match / "SKILL.md").exists(), (
            "direct_match lookup must find deep sub-path package"
        )

        # Parse the resolved package
        pkg = APMPackage.from_apm_yml(direct_match / "apm.yml")
        assert pkg.name == "context-engineering"
        assert pkg.version == "2.0.0"

    # ---- Test 7: compile discovers plugin primitives --------------------

    def test_compile_discovers_plugin_primitives(self, tmp_path):
        """Compile primitive discovery should find .apm/ content from plugins."""
        from apm_cli.primitives.discovery import discover_primitives_with_dependencies

        if not FIXTURE_DIR.exists():
            pytest.skip("mock-marketplace-plugin fixture not found")

        project_root = tmp_path / "project"
        project_root.mkdir()
        (project_root / ".github").mkdir()

        # Set up apm_modules with the plugin
        pkg_dir = project_root / "apm_modules" / "microsoft" / "apm-test-plugin"
        pkg_dir.mkdir(parents=True)
        shutil.copytree(FIXTURE_DIR, pkg_dir, dirs_exist_ok=True)

        # Validate to trigger normalization (creates .apm/ and apm.yml)
        result = validate_apm_package(pkg_dir)
        assert result.is_valid

        # Create apm.yml declaring the dependency
        (project_root / "apm.yml").write_text(
            "name: compile-test\nversion: 1.0.0\n"
            "dependencies:\n  apm:\n    - microsoft/apm-test-plugin\n"
        )

        # Run primitive discovery (what compile uses internally)
        collection = discover_primitives_with_dependencies(str(project_root))

        # Plugin primitives should appear (agents/ and any instructions in .apm/)
        all_sources = [p.source for p in collection.all_primitives()]
        has_dep_source = any("dependency:microsoft/apm-test-plugin" in s for s in all_sources)
        assert has_dep_source, f"Plugin primitives not discovered. Sources found: {all_sources}"

    # ---- Test 8: lockfile package_type round-trip -----------------------

    def test_lockfile_package_type_roundtrip(self, tmp_path):
        """LockedDependency.package_type serializes and deserializes correctly."""
        from apm_cli.deps.lockfile import LockedDependency

        dep = LockedDependency(
            repo_url="microsoft/apm-test-plugin",
            resolved_commit="abc123",
            package_type="marketplace_plugin",
            deployed_files=[".github/agents/test.agent.md"],
        )

        serialized = dep.to_dict()
        assert serialized["package_type"] == "marketplace_plugin"

        restored = LockedDependency.from_dict(serialized)
        assert restored.package_type == "marketplace_plugin"
        assert restored.deployed_files == [".github/agents/test.agent.md"]

    # ---- Test 9: generated apm.yml always has type: hybrid --------------

    def test_generated_apm_yml_type_is_hybrid(self, tmp_path):
        """Synthesized apm.yml should always emit type: hybrid (dead metadata)."""
        import yaml as yaml_lib

        if not FIXTURE_DIR.exists():
            pytest.skip("mock-marketplace-plugin fixture not found")

        plugin_dir = tmp_path / "type-test-plugin"
        shutil.copytree(FIXTURE_DIR, plugin_dir)

        result = validate_apm_package(plugin_dir)
        assert result.is_valid

        parsed = yaml_lib.safe_load((plugin_dir / "apm.yml").read_text())
        assert parsed["type"] == "hybrid", f"Expected type 'hybrid', got '{parsed.get('type')}'"
        revalidated = validate_apm_package(plugin_dir)
        assert revalidated.is_valid, revalidated.errors
        assert revalidated.package_type is PackageType.SKILL_BUNDLE

    @pytest.mark.requires_apm_binary
    @pytest.mark.parametrize("plugin_subskill", [False, True], ids=["standalone", "plugin-skill"])
    def test_local_plugin_uninstall_after_sequential_skill_install_cleans_deployed_files(
        self, apm_binary_path: Path, tmp_path: Path, plugin_subskill: bool
    ) -> None:
        """Removing a plugin cleans its files without removing a separately installed skill."""
        import yaml as yaml_lib

        if not FIXTURE_DIR.exists():
            pytest.skip("mock-marketplace-plugin fixture not found")

        workspace = tmp_path / "workspace"
        workspace.mkdir()
        plugin_dir = workspace / "plugin-src"
        shutil.copytree(FIXTURE_DIR, plugin_dir)
        if plugin_subskill:
            skill_dir = plugin_dir / "skills" / "test-skill"
        else:
            skill_dir = workspace / "skill-src"
            _write_local_skill_package(skill_dir)

        project = workspace / "project"
        project.mkdir()
        (project / "apm.yml").write_text(
            "name: local-sequential-plugin-test\nversion: 1.0.0\ndependencies:\n  apm: []\n"
        )
        (project / ".github").mkdir()
        (project / ".github" / "copilot-instructions.md").write_text("# test\n")

        # The plugin's own sub-skill is the same skill at equal depth: the first
        # declared writes it (#6300), so the standalone skill is declared first there.
        order = (skill_dir, plugin_dir) if plugin_subskill else (plugin_dir, skill_dir)
        for source in order:
            installed = _run_apm_command(
                apm_binary_path, ["install", str(source)], project, timeout=120
            )
            assert installed.returncode == 0, (
                f"Install of {source.name} failed:\n{installed.stdout}\n{installed.stderr}"
            )

        lockfile = yaml_lib.safe_load((project / "apm.lock.yaml").read_text())
        plugin_dep = _locked_dependency(lockfile, "_local/plugin-src")
        deployed_files = plugin_dep.get("deployed_files", [])
        assert ".github/agents/test-agent.agent.md" in deployed_files

        deployed_paths = _existing_deployed_file_paths(project, deployed_files)
        assert project / ".github" / "agents" / "test-agent.agent.md" in deployed_paths
        skill_dep = _locked_dependency(lockfile, f"_local/{skill_dir.name}")
        skill_contents = _deployed_skill_contents(project, skill_dep)

        uninstall = _run_apm_command(
            apm_binary_path, ["uninstall", str(plugin_dir)], project, timeout=60
        )
        assert uninstall.returncode == 0, (
            f"Uninstall failed:\n{uninstall.stdout}\n{uninstall.stderr}"
        )
        _assert_plugin_removed_skill_retained(
            project, "_local/plugin-src", deployed_paths, skill_dep, skill_contents
        )

    @pytest.mark.requires_apm_binary
    def test_copilot_dialect_plugin_lsp_survives_install_reinstall_and_audit(
        self,
        apm_binary_path: Path,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """A plugin's Copilot-dialect LSP config reaches canonical lock and runtime state."""
        plugin_dir = tmp_path / "copilot-lsp-plugin"
        plugin_dir.mkdir()
        manifest_dir = plugin_dir / ".github" / "plugin"
        manifest_dir.mkdir(parents=True)
        (manifest_dir / "plugin.json").write_text(
            json.dumps({"name": "copilot-lsp-plugin", "version": "1.0.0"}),
            encoding="utf-8",
        )
        (plugin_dir / ".lsp.json").write_text(
            json.dumps(
                {
                    "lspServers": {
                        "csharp": {
                            "command": "dnx",
                            "args": ["roslyn-language-server", "--stdio"],
                            "cwd": "${PLUGIN_ROOT}",
                            "fileExtensions": {".cs": "csharp"},
                            "warmupTimeoutMs": 120000,
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        normalized = validate_apm_package(plugin_dir)
        assert normalized.is_valid, normalized.errors
        normalization_output = capsys.readouterr()
        warning_output = normalization_output.out + normalization_output.err
        assert warning_output.count("uses unsupported 'cwd'") == 1
        assert "consumer runtime chooses the working directory" in warning_output
        assert "[!] LSP server 'csharp'" in warning_output

        project = tmp_path / "project"
        project.mkdir()
        (project / "apm.yml").write_text(
            "name: copilot-lsp-lifecycle\nversion: 1.0.0\ndependencies:\n  apm: []\n",
            encoding="utf-8",
        )
        (project / ".github").mkdir()
        (project / ".github" / "copilot-instructions.md").write_text(
            "# Test project\n",
            encoding="utf-8",
        )

        initial_install = _run_apm_command(
            str(apm_binary_path),
            ["install", str(plugin_dir), "--target", "copilot", "--no-policy"],
            project,
        )
        assert initial_install.returncode == 0, initial_install.stdout + initial_install.stderr
        install_output = initial_install.stdout + initial_install.stderr
        # Normalization already removed cwd; installing its APM projection
        # must not emit the same warning a second time.
        assert "uses unsupported 'cwd'" not in install_output

        lock = LockFile.read(project / "apm.lock.yaml")
        assert lock is not None
        assert lock.lsp_servers == ["csharp"]
        assert lock.lsp_configs["csharp"] == {
            "args": ["roslyn-language-server", "--stdio"],
            "command": "dnx",
            "extensionToLanguage": {".cs": "csharp"},
            "name": "csharp",
            "startupTimeout": 120000,
        }

        runtime_path = project / ".github" / "lsp.json"
        runtime_config = json.loads(runtime_path.read_text(encoding="utf-8"))
        assert runtime_config["lspServers"]["csharp"] == {
            "args": ["roslyn-language-server", "--stdio"],
            "command": "dnx",
            "fileExtensions": {".cs": "csharp"},
            "warmupTimeoutMs": 120000,
        }
        initial_lock_bytes = (project / "apm.lock.yaml").read_bytes()
        initial_runtime_bytes = runtime_path.read_bytes()

        reinstall = _run_apm_command(
            str(apm_binary_path),
            ["install", "--target", "copilot", "--no-policy"],
            project,
        )
        assert reinstall.returncode == 0, reinstall.stdout + reinstall.stderr
        assert (project / "apm.lock.yaml").read_bytes() == initial_lock_bytes
        assert runtime_path.read_bytes() == initial_runtime_bytes

        audit = _run_apm_command(
            str(apm_binary_path),
            ["audit", "--ci", "--no-policy", "--format", "json"],
            project,
        )
        assert audit.returncode == 0, audit.stdout + audit.stderr
        assert json.loads(audit.stdout)["passed"] is True
        assert (project / "apm.lock.yaml").read_bytes() == initial_lock_bytes
        assert runtime_path.read_bytes() == initial_runtime_bytes

    @pytest.mark.requires_apm_binary
    def test_root_declared_skill_lifecycle_is_bounded(self, apm_binary_path, tmp_path):
        """A root-declared plugin skill installs, reinstalls, and uninstalls cleanly."""
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        plugin_dir = workspace / "root-skill-plugin"
        (plugin_dir / ".claude-plugin").mkdir(parents=True)
        (plugin_dir / "SKILL.md").write_text(
            "---\nname: root-frontmatter-skill\ndescription: Root skill.\n---\n\n# Root skill\n"
        )
        (plugin_dir / ".apm-pin").write_text("internal cache marker\n")
        (plugin_dir / ".claude-plugin" / "plugin.json").write_text(
            json.dumps(
                {
                    "name": "root-skill-plugin",
                    "version": "1.0.0",
                    "skills": ["./"],
                }
            )
        )

        project = workspace / "project"
        project.mkdir()
        # Codex keeps the loose, split route; a .claude-plugin plugin targeting
        # claude or copilot installs whole at project scope (#3921).
        (project / "apm.yml").write_text(
            "name: root-declared-skill-test\nversion: 1.0.0\ntargets: [codex]\n"
            "dependencies:\n  apm: []\n"
        )
        (project / ".github").mkdir()
        (project / ".github" / "copilot-instructions.md").write_text("# test\n")

        dry_run = _run_apm_command(
            apm_binary_path,
            ["install", "--dry-run", str(plugin_dir)],
            project,
        )
        assert dry_run.returncode == 0, f"Root skill dry run failed:\n{dry_run.stderr}"
        assert not (project / "apm.lock.yaml").exists()
        assert not (project / ".agents" / "skills").exists()
        assert not (project / ".claude" / "skills").exists()
        assert not (plugin_dir / ".apm").exists()

        first_install = _run_apm_command(apm_binary_path, ["install", str(plugin_dir)], project)
        assert first_install.returncode == 0, (
            f"Root skill install failed:\n{first_install.stdout}\n{first_install.stderr}"
        )

        deployed_skills = [
            skill
            for skills_root in (project / ".agents" / "skills", project / ".claude" / "skills")
            if skills_root.exists()
            for skill in skills_root.rglob("SKILL.md")
        ]
        assert len(deployed_skills) == 1
        deployed_skill = deployed_skills[0]
        assert "name: root-frontmatter-skill" in deployed_skill.read_text()
        assert not list(deployed_skill.parent.rglob(".apm"))
        assert not list(deployed_skill.parent.rglob(".apm-pin"))
        tree_after_install = {
            path.relative_to(deployed_skill.parent): path.read_text()
            for path in deployed_skill.parent.rglob("*")
            if path.is_file()
        }
        assert set(tree_after_install) == {
            Path("SKILL.md"),
            Path(".claude-plugin/plugin.json"),
        }

        reinstall = _run_apm_command(apm_binary_path, ["install", str(plugin_dir)], project)
        assert reinstall.returncode == 0, f"Root skill reinstall failed:\n{reinstall.stderr}"
        tree_after_reinstall = {
            path.relative_to(deployed_skill.parent): path.read_text()
            for path in deployed_skill.parent.rglob("*")
            if path.is_file()
        }
        assert tree_after_reinstall == tree_after_install

        uninstall = _run_apm_command(apm_binary_path, ["uninstall", str(plugin_dir)], project)
        assert uninstall.returncode == 0, f"Root skill uninstall failed:\n{uninstall.stderr}"
        assert not deployed_skill.exists()

    @pytest.mark.requires_apm_binary
    def test_prepositioned_command_source_deploys_through_local_install(
        self, apm_binary_path, tmp_path
    ):
        """A declared command source under .apm remains usable package input."""
        workspace = tmp_path / "workspace"
        plugin_dir = workspace / "prepositioned-commands-plugin"
        command_dir = plugin_dir / ".apm" / "custom-commands"
        command_dir.mkdir(parents=True)
        (command_dir / "run.md").write_text("# Run\n", encoding="utf-8")
        (plugin_dir / ".claude-plugin").mkdir()
        (plugin_dir / ".claude-plugin" / "plugin.json").write_text(
            json.dumps(
                {
                    "name": "prepositioned-commands-plugin",
                    "version": "1.0.0",
                    "commands": [".apm/custom-commands"],
                }
            ),
            encoding="utf-8",
        )

        project = workspace / "project"
        project.mkdir()
        # Cursor keeps the loose, split route; a .claude-plugin plugin targeting
        # claude or copilot installs whole at project scope (#3921).
        (project / "apm.yml").write_text(
            "name: prepositioned-commands-test\nversion: 1.0.0\ntargets: [cursor]\n"
            "dependencies:\n  apm: []\n",
            encoding="utf-8",
        )
        (project / ".github").mkdir()
        (project / ".github" / "copilot-instructions.md").write_text("# test\n", encoding="utf-8")

        install = _run_apm_command(apm_binary_path, ["install", str(plugin_dir)], project)

        assert install.returncode == 0, f"Command plugin install failed:\n{install.stderr}"
        deployed = frontmatter.loads(
            (project / ".cursor" / "commands" / "run.md").read_text(encoding="utf-8")
        )
        assert deployed.content == "# Run"


# ===========================================================================
# Class 1b - LOCAL user-scope bin/ permission E2E (no network, sandboxed HOME)
# ===========================================================================


def _build_plugin_with_bin(dest: Path) -> str:
    """Copy the mock plugin fixture into *dest* and add a loose bin/ executable.

    Returns the plugin package name.
    """
    shutil.copytree(FIXTURE_DIR, dest)
    (dest / ".claude-plugin").mkdir(exist_ok=True)
    (dest / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": dest.name, "version": "1.0.0"}), encoding="utf-8"
    )
    bin_dir = dest / "bin"
    bin_dir.mkdir(exist_ok=True)
    tool = bin_dir / "mytool"
    tool.write_text("#!/bin/sh\necho hello\n", encoding="utf-8")
    tool.chmod(0o4755)
    return dest.name


@pytest.mark.skipif(os.name != "posix", reason="bin/ chmod hardening is POSIX-only")
class TestPluginBinDeployPermissionsE2E:
    """User-scope CLI E2E: a plugin's bin/ executable deploys as owner-only 0o700.

    Regression guard for issue #1620 item 3: ``shutil.copy2`` preserves the
    source mode, so a shipped 0o4755 tool would otherwise land group/other
    readable with a special bit. The real ``apm install -g`` path must tighten
    it to 0o700. A Claude plugin installs intact at user scope (#3290), so its
    bin/ lands inside the native plugin root, not under ~/.claude/skills.
    """

    def test_install_global_deploys_plugin_bin_as_0700(self, tmp_path, apm_binary_path: Path):
        if not FIXTURE_DIR.exists():
            pytest.skip("mock-marketplace-plugin fixture not found")

        plugin_dir = tmp_path / "myplugin"
        _build_plugin_with_bin(plugin_dir)

        # Sandbox HOME; pre-create ~/.claude so the Claude skills target (which
        # does not auto-create) is active at user scope.
        fake_home = tmp_path / "fakehome"
        (fake_home / ".claude").mkdir(parents=True)

        env = os.environ.copy()
        env["HOME"] = str(fake_home)

        result = subprocess.run(
            [str(apm_binary_path), "install", str(plugin_dir), "-g", "--trust-bin"],
            capture_output=True,
            text=True,
            cwd=str(tmp_path),
            env=env,
            timeout=180,
        )
        assert result.returncode == 0, f"Global install failed:\n{result.stdout}\n{result.stderr}"

        assert not list((fake_home / ".claude" / "skills").glob("*/bin/mytool"))
        deployed = list((fake_home / ".agents" / "plugins").glob("*/bin/mytool"))
        assert len(deployed) == 1, (
            f"Expected exactly one deployed bin executable, found {deployed}.\n"
            f"stdout:\n{result.stdout}"
        )
        mode = deployed[0].stat().st_mode
        assert stat.S_ISREG(mode), "Deployed bin must be a regular file"
        assert mode & 0o777 == 0o700, (
            f"Deployed bin must be owner-only 0o700, got {oct(mode & 0o777)}"
        )
        assert mode & 0o077 == 0, "Group/other permission bits must be stripped"
        assert mode & 0o7000 == 0, "Special permission bits must be stripped"


# ===========================================================================
# Class 2 — NETWORK E2E tests (real CLI, requires GitHub token)
# ===========================================================================

pytestmark_network = pytest.mark.requires_github_token


@pytest.fixture
def temp_project(tmp_path):
    """Create a temporary APM project."""
    project_dir = tmp_path / "e2e-project"
    project_dir.mkdir()
    apm_yml = project_dir / "apm.yml"
    apm_yml.write_text(
        "name: e2e-test-project\n"
        "version: 1.0.0\n"
        "description: E2E test project for plugin support\n"
        "dependencies:\n"
        "  apm: []\n"
    )
    (project_dir / ".github").mkdir()
    (project_dir / ".github" / "copilot-instructions.md").write_text("# test\n")
    return project_dir


@pytestmark_network
class TestPluginNetworkE2E:
    """Network E2E tests — real CLI installs from GitHub."""

    FIXTURE_COMMIT = "f87b37a4db167fb26d62232edebf14fcca7b47fe"
    PLUGIN_REF = f"microsoft/apm/tests/fixtures/mock-marketplace-plugin#{FIXTURE_COMMIT}"
    PLUGIN_PATH = "microsoft/apm/tests/fixtures/mock-marketplace-plugin"
    SKILL_REF = (
        f"microsoft/apm/tests/fixtures/mock-marketplace-plugin/skills/test-skill#{FIXTURE_COMMIT}"
    )
    SKILL_PATH = "microsoft/apm/tests/fixtures/mock-marketplace-plugin/skills/test-skill"
    MIXED_SKILL_REF = f"microsoft/apm/.apm/skills/devx-ux#{FIXTURE_COMMIT}"
    MIXED_SKILL_PATH = "microsoft/apm/.apm/skills/devx-ux"
    NATIVE_PLUGIN_REF = (
        "github/awesome-copilot/plugins/context-engineering#"
        "71f7c9b1dc5044287b62fc700efc034da4065f87"
    )

    def _install_successfully(self, apm_binary_path, temp_project):
        result = subprocess.run(
            [apm_binary_path, "install", self.PLUGIN_REF, "--verbose"],
            capture_output=True,
            text=True,
            cwd=str(temp_project),
            timeout=300,
        )
        assert result.returncode == 0, (
            f"apm install failed (rc={result.returncode}):\n"
            f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
        )
        return result

    # ---- Test 1: install real plugin ------------------------------------

    def test_install_real_plugin(self, apm_binary_path, temp_project):
        """Install a real plugin from GitHub, verify artifacts on disk."""
        self._install_successfully(apm_binary_path, temp_project)

        # Installed directory exists
        pkg_path = temp_project / "apm_modules" / self.PLUGIN_PATH
        assert pkg_path.is_dir(), f"Expected {pkg_path} to exist"

        # apm.yml synthesized
        assert (pkg_path / "apm.yml").exists(), "apm.yml should be synthesized"

        # Lock file created
        assert (temp_project / "apm.lock.yaml").exists(), "apm.lock.yaml should be created"

        # Skills scattered to .agents/skills/ (cross-tool agent-skills standard)
        skills_dir = temp_project / ".agents" / "skills"
        if skills_dir.exists():
            skill_dirs = [d for d in skills_dir.iterdir() if d.is_dir()]
            assert len(skill_dirs) > 0, "At least one skill should be scattered"

    def test_native_agent_plugin_installs_when_target_is_copilot_regardless_of_binary(
        self, apm_binary_path, temp_project
    ):
        """A native Agent Plugin materializes for the 'copilot' target.

        Admission is a pure function of the resolved target set -- ``temp_project``
        has a ``.github/`` directory so ``copilot`` is an active target -- and
        never depends on whether a Copilot binary exists on this host or which
        version it reports. So this install must succeed even though the test
        runner has no Copilot CLI installed.
        """
        result = subprocess.run(
            [apm_binary_path, "install", self.NATIVE_PLUGIN_REF, "--verbose"],
            capture_output=True,
            text=True,
            cwd=str(temp_project),
            timeout=300,
        )
        assert result.returncode == 0, (
            f"apm install failed (rc={result.returncode}):\n"
            f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
        )
        combined = result.stdout + result.stderr
        assert "no native harness is binary-qualified" not in combined
        assert "does not include 'copilot'" not in combined
        # At project scope the plugin deploys whole under .agents/plugins and is
        # declared in the committed Copilot settings, not settings.local.json (#3921).
        root = temp_project / ".agents" / "plugins"
        assert (root / "context-engineering" / "plugin.json").read_bytes() == (
            temp_project / "apm_modules" / self.NATIVE_PLUGIN_REF.split("#")[0] / "plugin.json"
        ).read_bytes()
        catalog = json.loads((root / ".claude-plugin" / "marketplace.json").read_text())
        settings_path = temp_project / ".github" / "copilot" / "settings.json"
        assert settings_path.exists(), (
            f"Expected native Copilot marketplace registration at {settings_path}"
        )
        declared = json.loads(settings_path.read_text(encoding="utf-8"))
        assert declared["extraKnownMarketplaces"] == {
            catalog["name"]: {"source": {"source": "directory", "path": "./.agents/plugins"}}
        }
        assert declared["enabledPlugins"] == {f"context-engineering@{catalog['name']}": True}
        assert not (temp_project / ".github" / "copilot" / "settings.local.json").exists()

    # ---- Test 2: deps list — no false orphans ---------------------------

    def test_deps_list_no_false_orphans(self, apm_binary_path, temp_project):
        """After install, deps list should show the plugin without orphan warnings."""
        # Install first
        self._install_successfully(apm_binary_path, temp_project)

        result = subprocess.run(
            [apm_binary_path, "deps", "list"],
            capture_output=True,
            text=True,
            cwd=str(temp_project),
            timeout=60,
        )
        assert result.returncode == 0, (
            f"deps list failed (rc={result.returncode}):\n{result.stderr}"
        )

        combined = result.stdout + result.stderr
        assert "orphan" not in combined.lower(), (
            f"False orphan detected in deps list output:\n{combined}"
        )

    # ---- Test 3: deps tree shows plugin ---------------------------------

    def test_deps_tree_shows_plugin(self, apm_binary_path, temp_project):
        """deps tree output should contain the plugin reference."""
        self._install_successfully(apm_binary_path, temp_project)

        result = subprocess.run(
            [apm_binary_path, "deps", "tree"],
            capture_output=True,
            text=True,
            cwd=str(temp_project),
            timeout=60,
        )
        assert result.returncode == 0, (
            f"deps tree failed (rc={result.returncode}):\n{result.stderr}"
        )

        combined = result.stdout + result.stderr
        assert "mock-marketplace-plugin" in combined, (
            f"Plugin not found in deps tree output:\n{combined}"
        )

    # ---- Test 4: mixed dependencies (plugin + skill) --------------------

    def test_install_mixed_dependencies(self, apm_binary_path, temp_project):
        """Install a plugin AND a regular skill together."""
        apm_yml = temp_project / "apm.yml"
        apm_yml.write_text(
            "name: e2e-test-project\n"
            "version: 1.0.0\n"
            "dependencies:\n"
            "  apm:\n"
            f"    - {self.PLUGIN_REF}\n"
            f"    - {self.MIXED_SKILL_REF}\n"
        )

        result = subprocess.run(
            [apm_binary_path, "install", "--verbose"],
            capture_output=True,
            text=True,
            cwd=str(temp_project),
            timeout=300,
        )
        assert result.returncode == 0, (
            f"mixed install failed (rc={result.returncode}):\n"
            f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
        )

        # Both packages installed
        assert (temp_project / "apm_modules" / self.PLUGIN_PATH).is_dir()
        skill_path = temp_project / "apm_modules" / self.MIXED_SKILL_PATH
        # The skill may be installed as a virtual subdir or flattened - check either.
        skill_installed = skill_path.is_dir() or any(
            (temp_project / "apm_modules" / "microsoft").rglob("devx-ux")
        )
        assert skill_installed, "devx-ux should be installed"

        # deps list — no orphans
        list_result = subprocess.run(
            [apm_binary_path, "deps", "list"],
            capture_output=True,
            text=True,
            cwd=str(temp_project),
            timeout=60,
        )
        combined = list_result.stdout + list_result.stderr
        assert "orphan" not in combined.lower(), f"False orphan in mixed install:\n{combined}"

    # ---- Test 5: uninstall plugin ---------------------------------------

    def test_uninstall_plugin(self, apm_binary_path, temp_project):
        """Uninstall a plugin — directory and scattered files cleaned up."""
        # Install first
        self._install_successfully(apm_binary_path, temp_project)
        pkg_path = temp_project / "apm_modules" / self.PLUGIN_PATH
        assert pkg_path.is_dir(), "Plugin must be installed before uninstall test"

        # Uninstall
        result = subprocess.run(
            [apm_binary_path, "uninstall", self.PLUGIN_REF],
            capture_output=True,
            text=True,
            cwd=str(temp_project),
            timeout=60,
        )
        assert result.returncode == 0, (
            f"uninstall failed (rc={result.returncode}):\n"
            f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
        )

        # Package directory should be gone
        assert not pkg_path.exists(), "Plugin directory should be removed after uninstall"

    # ---- Test 6: lockfile preserved on sequential installs ---------------

    def test_lockfile_preserved_on_sequential_install(
        self, apm_binary_path: Path, temp_project: Path
    ) -> None:
        """Sequential installs preserve ownership through scoped plugin removal.

        The plugin's own sub-skill nests inside the plugin's package directory,
        so declaring both is rejected (#3699) without touching the lockfile; an
        independent skill is the sequential second install instead.
        """
        import yaml

        lockfile_path = temp_project / "apm.lock.yaml"

        # Install plugin
        r1 = subprocess.run(
            [apm_binary_path, "install", self.PLUGIN_REF],
            capture_output=True,
            text=True,
            cwd=str(temp_project),
            timeout=300,
        )
        assert r1.returncode == 0, f"First install failed:\n{r1.stderr}"
        lockfile_after_plugin = lockfile_path.read_bytes()

        # The plugin's own sub-skill would be installed inside the plugin.
        nested = subprocess.run(
            [apm_binary_path, "install", self.SKILL_REF],
            capture_output=True,
            text=True,
            cwd=str(temp_project),
            timeout=300,
            env={**os.environ, "COLUMNS": "400"},
        )
        nested_output = " ".join((nested.stdout + nested.stderr).split())
        assert nested.returncode != 0, f"Nested sub-skill install must fail:\n{nested_output}"
        assert (
            f"{self.PLUGIN_PATH} and its subdirectory package {self.SKILL_PATH} "
            "cannot both be declared in apm.yml"
        ) in nested_output
        assert lockfile_path.read_bytes() == lockfile_after_plugin, (
            "A rejected install must leave the lockfile untouched"
        )

        # Install an independent skill separately
        r2 = subprocess.run(
            [apm_binary_path, "install", self.MIXED_SKILL_REF],
            capture_output=True,
            text=True,
            cwd=str(temp_project),
            timeout=300,
        )
        assert r2.returncode == 0, f"Second install failed:\n{r2.stderr}"

        # Lockfile should contain BOTH entries
        lockfile = yaml.safe_load(lockfile_path.read_text())
        dep_keys = {_locked_dependency_key(d) for d in lockfile["dependencies"]}
        plugin_key = self.PLUGIN_PATH
        assert plugin_key in dep_keys, (
            f"Plugin missing from lockfile after sequential install. Keys: {dep_keys}"
        )
        assert self.MIXED_SKILL_PATH in dep_keys, (
            f"Skill missing from lockfile after sequential install. Keys: {dep_keys}"
        )
        plugin_dep = _locked_dependency(lockfile, plugin_key)
        plugin_deployed_files = plugin_dep.get("deployed_files", [])
        plugin_deployed_paths = _existing_deployed_file_paths(temp_project, plugin_deployed_files)
        skill_dep = _locked_dependency(lockfile, self.MIXED_SKILL_PATH)
        skill_contents = _deployed_skill_contents(temp_project, skill_dep)

        # deps tree should show both
        tree = subprocess.run(
            [apm_binary_path, "deps", "tree"],
            capture_output=True,
            text=True,
            cwd=str(temp_project),
            timeout=60,
        )
        assert tree.returncode == 0, f"Deps tree failed:\n{tree.stdout}\n{tree.stderr}"
        combined = tree.stdout + tree.stderr
        assert "mock-marketplace-plugin" in combined, "Plugin missing from deps tree"
        assert "devx-ux" in combined, "Skill missing from deps tree"

        # Verify cleanup for the files that were actually deployed.
        r3 = subprocess.run(
            [apm_binary_path, "uninstall", self.PLUGIN_REF],
            capture_output=True,
            text=True,
            cwd=str(temp_project),
            timeout=60,
        )
        assert r3.returncode == 0, f"Uninstall failed:\n{r3.stderr}"
        _assert_plugin_removed_skill_retained(
            temp_project, plugin_key, plugin_deployed_paths, skill_dep, skill_contents
        )

    # ---- Test 7: compile includes plugin primitives ---------------------

    def test_compile_includes_plugin_primitives(self, apm_binary_path, temp_project):
        """apm compile should include primitives from a normalized plugin."""
        # Install the plugin
        self._install_successfully(apm_binary_path, temp_project)

        # Compile
        result = subprocess.run(
            [apm_binary_path, "compile"],
            capture_output=True,
            text=True,
            cwd=str(temp_project),
            timeout=60,
        )
        assert result.returncode == 0, f"Compile failed (rc={result.returncode}):\n{result.stderr}"

        # AGENTS.md should exist (even if minimal — plugin primitives are in .apm/)
        agents_md = temp_project / "AGENTS.md"
        if agents_md.exists():
            content = agents_md.read_text()
            # Should reference the plugin as a source
            assert (
                "mock marketplace plugin" in content.lower() or "microsoft/apm" in content.lower()
            ), f"AGENTS.md should reference the plugin source:\n{content[:500]}"

    # ---- Test 8: prune removes orphaned plugin --------------------------

    def test_prune_removes_orphaned_plugin(self, apm_binary_path, temp_project):
        """apm prune should remove a plugin no longer in apm.yml."""
        # Install the plugin
        self._install_successfully(apm_binary_path, temp_project)

        pkg_path = temp_project / "apm_modules" / self.PLUGIN_PATH
        assert pkg_path.is_dir(), "Plugin must be installed before prune test"

        # Remove the plugin from apm.yml (simulate user edit)
        apm_yml = temp_project / "apm.yml"
        apm_yml.write_text(
            "name: e2e-test-project\n"
            "version: 1.0.0\n"
            "description: E2E test project\n"
            "dependencies:\n"
            "  apm: []\n"
        )

        # Prune should detect and remove the orphan
        result = subprocess.run(
            [apm_binary_path, "prune"],
            capture_output=True,
            text=True,
            cwd=str(temp_project),
            timeout=60,
        )
        assert result.returncode == 0, f"Prune failed (rc={result.returncode}):\n{result.stderr}"

        combined = result.stdout + result.stderr
        assert "orphan" in combined.lower() or "removed" in combined.lower(), (
            f"Prune should report orphan removal:\n{combined}"
        )

    # ---- Test 9: install counter reports plugin -------------------------

    def test_install_counter_includes_plugin(self, apm_binary_path, temp_project):
        """apm install output should count plugin as an installed dependency."""
        result = subprocess.run(
            [apm_binary_path, "install", self.PLUGIN_REF],
            capture_output=True,
            text=True,
            cwd=str(temp_project),
            timeout=300,
        )
        assert result.returncode == 0, f"Install failed:\n{result.stderr}"

        combined = result.stdout + result.stderr
        # Should NOT say "Installed 0"
        assert "installed 0" not in combined.lower(), (
            f"Install counter should not be 0 after plugin install:\n{combined}"
        )

    # ---- Test 10: lockfile records package_type -------------------------

    def test_lockfile_records_package_type(self, apm_binary_path, temp_project):
        """Lockfile should record package_type for plugin dependencies."""
        result = subprocess.run(
            [apm_binary_path, "install", self.PLUGIN_REF],
            capture_output=True,
            text=True,
            cwd=str(temp_project),
            timeout=300,
        )
        assert result.returncode == 0, f"Install failed:\n{result.stderr}"

        import yaml

        lockfile = yaml.safe_load((temp_project / "apm.lock.yaml").read_text())
        assert "dependencies" in lockfile, "Lockfile missing dependencies"

        plugin_entry = None
        for dep in lockfile["dependencies"]:
            key = dep.get("repo_url", "")
            vpath = dep.get("virtual_path", "")
            full = f"{key}/{vpath}" if vpath else key
            if "mock-marketplace-plugin" in full:
                plugin_entry = dep
                break

        assert plugin_entry is not None, (
            f"Plugin not found in lockfile. Deps: {lockfile['dependencies']}"
        )
        # reference/package-types.md (layout table; "Plugin collection"): a
        # plugin.json without $schema is a Claude plugin collection (#4270).
        assert plugin_entry.get("package_type") == "marketplace_plugin", (
            f"Expected package_type 'marketplace_plugin', got: {plugin_entry.get('package_type')}"
        )

    # ---- Test 11: idempotent reinstall ----------------------------------

    def test_idempotent_reinstall(self, apm_binary_path, temp_project):
        """Running apm install twice should be safe and produce identical results."""
        # First install
        r1 = subprocess.run(
            [apm_binary_path, "install", self.PLUGIN_REF],
            capture_output=True,
            text=True,
            cwd=str(temp_project),
            timeout=300,
        )
        assert r1.returncode == 0, f"First install failed:\n{r1.stderr}"

        # Capture lockfile state
        import yaml

        lock1 = yaml.safe_load((temp_project / "apm.lock.yaml").read_text())

        # Second install (should use cache)
        r2 = subprocess.run(
            [apm_binary_path, "install", self.PLUGIN_REF],
            capture_output=True,
            text=True,
            cwd=str(temp_project),
            timeout=300,
        )
        assert r2.returncode == 0, f"Second install failed:\n{r2.stderr}"

        # Lockfile should be identical
        lock2 = yaml.safe_load((temp_project / "apm.lock.yaml").read_text())
        assert len(lock1["dependencies"]) == len(lock2["dependencies"]), (
            "Reinstall changed lockfile dependency count"
        )

        # Package should still be on disk
        pkg_path = temp_project / "apm_modules" / self.PLUGIN_PATH
        assert pkg_path.is_dir(), "Plugin should still be present after reinstall"
