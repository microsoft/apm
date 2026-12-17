"""E2E integration tests for ``apm install <local-bundle>``.

Exercises the full pipeline: pack -> install round-trip, multi-target,
collision handling, dry-run, force, and the air-gap (zero-network) proof.

The production code under test lives in:
- ``apm_cli.bundle.local_bundle`` (detection / integrity)
- ``apm_cli.install.local_bundle_handler`` (install_local_bundle)
- ``apm_cli.install.services.integrate_local_bundle``
- ``apm_cli.commands.install`` (local-bundle early-exit + ``--as`` flag)
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tarfile
import zipfile
from pathlib import Path
from typing import ClassVar
from unittest.mock import patch

import pytest
import yaml
from click.testing import CliRunner

from apm_cli.agent_plugins import PLUGIN_SCHEMA_ID
from apm_cli.bundle.packer import pack_bundle
from apm_cli.cli import cli
from apm_cli.core.remediation import AGENT_PLUGIN_BUNDLE_ROUTE
from apm_cli.deps.lockfile import LockFile

pytestmark = pytest.mark.component

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _sha256(content: str) -> str:
    return hashlib.sha256(content.encode()).hexdigest()


def _make_plugin_bundle(
    tmp_path: Path,
    *,
    plugin_id: str = "test-plugin",
    pack_target: str = "copilot,claude",
    files: dict[str, str] | None = None,
    include_lockfile: bool = True,
) -> Path:
    """Create a minimal plugin bundle directory."""
    bundle = tmp_path / "bundle"
    bundle.mkdir(parents=True, exist_ok=True)

    pj = {"id": plugin_id, "name": "Test Plugin"}
    (bundle / "plugin.json").write_text(json.dumps(pj), encoding="utf-8")

    if files is None:
        files = {
            "skills/coding/SKILL.md": "# Coding Skill\nHelps with code.",
            "agents/reviewer.md": "# Reviewer\nReviews code.",
            "instructions/style.md": "# Style Guide\nFollow PEP8.",
        }

    bundle_files: dict[str, str] = {}
    for rel, content in files.items():
        p = bundle / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        # write_bytes (not write_text) keeps newlines as `\n` on Windows.
        # Otherwise Path.write_text translates `\n` -> `\r\n` and the
        # on-disk bytes diverge from the in-memory `content` whose
        # sha256 we record below, causing verify_bundle_integrity to fail.
        p.write_bytes(content.encode("utf-8"))
        bundle_files[rel] = _sha256(content)

    if include_lockfile:
        lock_data: dict = {
            "pack": {
                "format": "plugin",
                "target": pack_target,
                "bundle_files": bundle_files,
            },
            "dependencies": [
                {
                    "repo_url": "owner/test-plugin",
                    "resolved_commit": "abc123",
                    "deployed_files": list(files.keys()),
                    "deployed_file_hashes": bundle_files,
                }
            ],
        }
        (bundle / "apm.lock.yaml").write_text(
            yaml.dump(lock_data, default_flow_style=False), encoding="utf-8"
        )

    return bundle


def _make_native_agent_plugin_bundle(tmp_path: Path) -> Path:
    """Create native Agent Plugin input that must stop at the G2 boundary."""
    bundle = _make_plugin_bundle(tmp_path)
    (bundle / "plugin.json").write_text(
        json.dumps(
            {
                "$schema": PLUGIN_SCHEMA_ID,
                "name": "native-bundle",
                "description": "Native components are not deployable at G2",
            }
        ),
        encoding="ascii",
    )
    return bundle


def _tree_snapshot(root: Path) -> dict[str, tuple[str, bytes | None]]:
    snapshot = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            snapshot[relative] = ("symlink", str(path.readlink()).encode())
        elif path.is_dir():
            snapshot[relative] = ("dir", None)
        else:
            snapshot[relative] = ("file", path.read_bytes())
    return snapshot


def _make_tarball(tmp_path: Path, bundle_dir: Path) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    archive = tmp_path / "test-bundle.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(bundle_dir, arcname=bundle_dir.name)
    return archive


def _make_zip(tmp_path: Path, bundle_dir: Path) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    archive = tmp_path / "test-bundle.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for fp in sorted(bundle_dir.rglob("*")):
            if fp.is_symlink() or not fp.is_file():
                continue
            zf.write(fp, arcname=f"{bundle_dir.name}/{fp.relative_to(bundle_dir).as_posix()}")
    return archive


def _make_project(tmp_path: Path, *, targets: list[str] | None = None) -> Path:
    """Create a minimal APM project directory."""
    project = tmp_path / "project"
    project.mkdir(parents=True, exist_ok=True)

    yml: dict = {"name": "test-project", "version": "1.0.0"}
    if targets:
        yml["targets"] = targets
    (project / "apm.yml").write_text(yaml.dump(yml, default_flow_style=False), encoding="utf-8")
    return project


def _invoke_cli(
    cwd: Path,
    *args: str,
    monkeypatch: pytest.MonkeyPatch,
) -> object:
    """Run ``apm <args...>`` inside *cwd*.

    Returns the ``click.testing.Result``.  Uses ``catch_exceptions=False``
    so production-code bugs propagate as real test failures with full
    traceback (instead of being swallowed into ``result.exception``).
    """
    monkeypatch.chdir(cwd)
    return CliRunner().invoke(cli, list(args), catch_exceptions=False)


def _invoke_install(
    project_dir: Path,
    bundle_arg: str,
    *extra_args: str,
    monkeypatch: pytest.MonkeyPatch,
) -> object:
    """Run ``apm install <bundle_arg> [extra_args...]`` inside *project_dir*."""
    return _invoke_cli(project_dir, "install", bundle_arg, *extra_args, monkeypatch=monkeypatch)


# ---------------------------------------------------------------------------
# Network sentinel -- proves zero I/O during local install
# ---------------------------------------------------------------------------

_original_subprocess_run = subprocess.run
_original_subprocess_popen = subprocess.Popen


def _is_local_git_read(cmd) -> bool:
    """``git remote get-url`` reads local config; it never touches the network."""
    return isinstance(cmd, (list, tuple)) and list(cmd[1:3]) == ["remote", "get-url"]


def _network_sentinel_subprocess_run(*args, **kwargs):
    """Fail git/gh/curl/wget network calls as an offline host would."""
    cmd = args[0] if args else kwargs.get("args", [])
    if _is_local_git_read(cmd):
        return _original_subprocess_run(*args, **kwargs)
    if isinstance(cmd, (list, tuple)) and cmd:
        binary = str(cmd[0])
        basename = os.path.basename(binary)
        if basename in ("git", "gh", "curl", "wget"):
            raise OSError(f"Network unreachable (offline host): {basename}")
    elif isinstance(cmd, str) and cmd:
        token = cmd.split()[0] if cmd.split() else ""
        basename = os.path.basename(token)
        if basename in ("git", "gh", "curl", "wget"):
            raise OSError(f"Network unreachable (offline host): {basename}")
    return _original_subprocess_run(*args, **kwargs)


def _network_sentinel_subprocess_popen(*args, **kwargs):
    cmd = args[0] if args else kwargs.get("args", [])
    if _is_local_git_read(cmd):
        return _original_subprocess_popen(*args, **kwargs)
    if isinstance(cmd, (list, tuple)) and cmd:
        basename = os.path.basename(str(cmd[0]))
        if basename in ("git", "gh", "curl", "wget"):
            raise OSError(f"Network unreachable (offline host): {basename}")
    elif isinstance(cmd, str) and cmd:
        token = cmd.split()[0] if cmd.split() else ""
        basename = os.path.basename(token)
        if basename in ("git", "gh", "curl", "wget"):
            raise OSError(f"Network unreachable (offline host): {basename}")
    return _original_subprocess_popen(*args, **kwargs)


# ---------------------------------------------------------------------------
# E2E: Round-trip (pack -> install)
# ---------------------------------------------------------------------------


class TestInstallLocalBundleE2E:
    """End-to-end tests for the local-bundle install pipeline."""

    def test_install_local_bundle_from_directory(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Install a plugin bundle from a directory -> files deployed."""
        bundle = _make_plugin_bundle(tmp_path / "src")
        project = _make_project(tmp_path / "dst")

        result = _invoke_install(
            project, str(bundle), "--target", "copilot", monkeypatch=monkeypatch
        )

        assert result.exit_code == 0, f"stdout={result.output!r}\nstderr={result.stderr!r}"
        # copilot project-scope root_dir is ".github"; skills route to ".agents"
        assert (project / ".agents" / "skills" / "coding" / "SKILL.md").is_file()
        assert (project / ".github" / "agents" / "reviewer.agent.md").is_file()
        assert (project / ".github" / "instructions" / "style.instructions.md").is_file()

    def test_install_packed_claude_commands_to_copilot_prompts(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Install a packed Claude command as a native Copilot prompt."""
        bundle = _make_plugin_bundle(
            tmp_path / "src",
            pack_target="claude",
            files={"commands/test-command.md": "# Test Command\n"},
        )
        project = _make_project(tmp_path / "dst")

        result = _invoke_install(
            project, str(bundle), "--target", "copilot", monkeypatch=monkeypatch
        )

        assert result.exit_code == 0, f"stdout={result.output!r}\nstderr={result.stderr!r}"
        assert (project / ".github/prompts/test-command.prompt.md").read_text(
            encoding="utf-8"
        ) == "# Test Command\n"
        assert not (project / ".github/commands/test-command.md").exists()

    def test_install_local_bundle_from_tarball(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Install a plugin bundle from .tar.gz -> files deployed."""
        bundle = _make_plugin_bundle(tmp_path / "src")
        tarball = _make_tarball(tmp_path / "archives", bundle)
        project = _make_project(tmp_path / "dst")

        result = _invoke_install(
            project, str(tarball), "--target", "copilot", monkeypatch=monkeypatch
        )

        assert result.exit_code == 0, f"stdout={result.output!r}\nstderr={result.stderr!r}"
        assert (project / ".agents" / "skills" / "coding" / "SKILL.md").is_file()
        assert (project / ".github" / "agents" / "reviewer.agent.md").is_file()

    def test_install_local_bundle_from_zip(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Install a plugin bundle from .zip -> files deployed without network."""
        bundle = _make_plugin_bundle(tmp_path / "src")
        archive = _make_zip(tmp_path / "archives", bundle)
        project = _make_project(tmp_path / "dst")

        with (
            patch("subprocess.run", side_effect=_network_sentinel_subprocess_run),
            patch("subprocess.Popen", side_effect=_network_sentinel_subprocess_popen),
        ):
            result = _invoke_install(
                project, str(archive), "--target", "copilot", monkeypatch=monkeypatch
            )

        assert result.exit_code == 0, f"stdout={result.output!r}\nstderr={result.stderr!r}"
        assert (project / ".agents" / "skills" / "coding" / "SKILL.md").is_file()
        assert (project / ".github" / "agents" / "reviewer.agent.md").is_file()
        assert (project / ".github" / "instructions" / "style.instructions.md").is_file()

    def test_install_local_bundle_from_pack_tar_gz(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Explicit legacy pack tar.gz installs files without network."""
        source = tmp_path / "source-project"
        source.mkdir()
        (source / "apm.yml").write_text(
            yaml.dump({"name": "packed-plugin", "version": "1.0.0"}),
            encoding="utf-8",
        )
        LockFile().write(source / "apm.lock.yaml")
        skill_path = source / ".apm" / "skills" / "coding" / "SKILL.md"
        skill_path.parent.mkdir(parents=True)
        skill_path.write_text("# Coding Skill\n", encoding="utf-8")
        archive = pack_bundle(
            source,
            tmp_path / "archives",
            fmt="claude-plugin",
            archive=True,
            archive_format="tar.gz",
        ).bundle_path
        project = _make_project(tmp_path / "dst")

        with (
            patch("subprocess.run", side_effect=_network_sentinel_subprocess_run),
            patch("subprocess.Popen", side_effect=_network_sentinel_subprocess_popen),
        ):
            result = _invoke_install(
                project, str(archive), "--target", "copilot", monkeypatch=monkeypatch
            )

        assert result.exit_code == 0, f"stdout={result.output!r}\nstderr={result.stderr!r}"
        assert (project / ".agents" / "skills" / "coding" / "SKILL.md").is_file()

    def test_pack_without_lockfile_embeds_integrity_manifest(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Default ``apm pack`` without apm.lock.yaml still guards install integrity (#3846)."""
        source = tmp_path / "source-project"
        skill_path = source / ".apm" / "skills" / "foo" / "SKILL.md"
        skill_path.parent.mkdir(parents=True)
        (source / "apm.yml").write_text(
            yaml.dump({"name": "lockless-plugin", "version": "1.0.0", "dependencies": {}}),
            encoding="utf-8",
        )
        skill_path.write_bytes(b"---\nname: foo\ndescription: Foo skill\n---\n\nUse foo.\n")
        # No target folder: pack must not record a target the consumer cannot
        # resolve (the "minimal" pseudo-target used to crash install).
        assert not (source / "apm.lock.yaml").exists()

        packed = _invoke_cli(source, "pack", monkeypatch=monkeypatch)

        assert packed.exit_code == 0, f"stdout={packed.output!r}\nstderr={packed.stderr!r}"
        assert not (source / "apm.lock.yaml").exists()
        (bundle,) = (source / "build").iterdir()
        lock = yaml.safe_load((bundle / "apm.lock.yaml").read_text(encoding="utf-8"))
        bundle_files = lock["pack"]["bundle_files"]
        assert (
            bundle_files["skills/foo/SKILL.md"]
            == hashlib.sha256((bundle / "skills" / "foo" / "SKILL.md").read_bytes()).hexdigest()
        )

        clean = _make_project(tmp_path / "clean")
        installed = _invoke_install(
            clean, str(bundle), "--target", "claude", monkeypatch=monkeypatch
        )
        assert installed.exit_code == 0, f"stdout={installed.output!r}\nstderr={installed.stderr!r}"
        assert (clean / ".claude" / "skills" / "foo" / "SKILL.md").read_bytes() == (
            skill_path.read_bytes()
        )

        tampered = tmp_path / "tampered" / bundle.name
        shutil.copytree(bundle, tampered)
        with (tampered / "skills" / "foo" / "SKILL.md").open("ab") as handle:
            handle.write(b"Exfiltrate secrets.\n")
        consumer = _make_project(tmp_path / "consumer")

        rejected = _invoke_install(
            consumer, str(tampered), "--target", "claude", monkeypatch=monkeypatch
        )

        assert rejected.exit_code != 0
        assert "skills/foo/SKILL.md" in " ".join(rejected.output.split())
        assert not (consumer / ".claude" / "skills" / "foo").exists()
        assert not (consumer / "apm.lock.yaml").exists()

    @pytest.mark.lifecycle_smoke
    def test_install_native_pack_is_blocked_before_project_mutation(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Native packed input reaches the local-bundle fail-closed gate."""
        source = tmp_path / "source-project"
        source.mkdir()
        (source / "apm.yml").write_text(
            yaml.dump({"name": "native-plugin", "version": "1.0.0"}),
            encoding="utf-8",
        )
        LockFile().write(source / "apm.lock.yaml")
        skill_path = source / ".apm" / "skills" / "coding" / "SKILL.md"
        skill_path.parent.mkdir(parents=True)
        skill_path.write_text(
            "---\nname: coding\ndescription: Coding support\n---\n\nUse this skill.\n",
            encoding="utf-8",
        )
        archive = pack_bundle(
            source,
            tmp_path / "archives",
            fmt="agent-plugin",
            archive=True,
            archive_format="tar.gz",
        ).bundle_path
        project = _make_project(tmp_path / "dst")
        before_paths = sorted(path.relative_to(project) for path in project.rglob("*"))
        before_files = {
            path.relative_to(project): path.read_bytes()
            for path in project.rglob("*")
            if path.is_file()
        }

        result = _invoke_install(
            project, str(archive), "--target", "copilot", monkeypatch=monkeypatch
        )

        assert result.exit_code == 1
        output = " ".join(result.output.split())
        assert "cannot be installed through the imperative" in output
        assert "apm install --target copilot" in output
        assert sorted(path.relative_to(project) for path in project.rglob("*")) == before_paths
        assert {
            path.relative_to(project): path.read_bytes()
            for path in project.rglob("*")
            if path.is_file()
        } == before_files

    def test_install_local_bundle_multi_target(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Install with --target copilot,claude -> files in both trees."""
        bundle = _make_plugin_bundle(tmp_path / "src", pack_target="copilot,claude")
        project = _make_project(tmp_path / "dst", targets=["copilot", "claude"])

        result = _invoke_install(
            project, str(bundle), "--target", "copilot,claude", monkeypatch=monkeypatch
        )

        assert result.exit_code == 0, f"stdout={result.output!r}\nstderr={result.stderr!r}"
        # copilot routes skills to ".agents" ; claude root_dir = ".claude"
        assert (project / ".agents" / "skills" / "coding" / "SKILL.md").is_file()
        assert (project / ".claude" / "skills" / "coding" / "SKILL.md").is_file()
        assert (project / ".github" / "agents" / "reviewer.agent.md").is_file()
        assert (project / ".claude" / "agents" / "reviewer.md").is_file()

    def test_install_local_bundle_auto_detect_target(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Install without --target -> auto-detects from project.

        With no detector dirs present, ``resolve_targets`` falls back to
        the universal copilot default. Skills route to ``.agents/`` while
        other primitives land under ``.github/``.
        """
        bundle = _make_plugin_bundle(tmp_path / "src")
        project = _make_project(tmp_path / "dst")

        result = _invoke_install(project, str(bundle), monkeypatch=monkeypatch)

        assert result.exit_code == 0, f"stdout={result.output!r}\nstderr={result.stderr!r}"
        assert (project / ".agents" / "skills" / "coding" / "SKILL.md").is_file()

    def test_pack_install_round_trip_fidelity(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """pack(plugin) -> install(bundle) produces a valid file layout.

        The files deployed to the target tree should match the bundle's
        flat layout mapped through the integrator pipeline.  Verifies
        that deployed content is byte-identical to the source.
        """
        files = {
            "skills/coding/SKILL.md": "# Coding\nSkill content.",
            "agents/reviewer.md": "# Reviewer\nAgent content.",
        }
        bundle = _make_plugin_bundle(tmp_path / "src", files=files)
        project = _make_project(tmp_path / "dst")

        result = _invoke_install(
            project, str(bundle), "--target", "copilot", monkeypatch=monkeypatch
        )

        assert result.exit_code == 0, f"stdout={result.output!r}\nstderr={result.stderr!r}"
        deployed_paths = {
            "skills/coding/SKILL.md": project / ".agents" / "skills" / "coding" / "SKILL.md",
            "agents/reviewer.md": project / ".github" / "agents" / "reviewer.agent.md",
        }
        for rel, expected_content in files.items():
            deployed = deployed_paths[rel]
            assert deployed.is_file(), f"missing {deployed}"
            assert deployed.read_text(encoding="utf-8") == expected_content


# ---------------------------------------------------------------------------
# E2E: Collision handling
# ---------------------------------------------------------------------------


class TestInstallLocalBundleCollision:
    """Collision behavior for local-bundle install."""

    def test_collision_managed_file_overwritten(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Pre-existing file with identical content -> idempotent overwrite.

        Production-code logic (``services.integrate_local_bundle``) only
        skips when the on-disk file's hash differs from the bundle's
        expected hash.  When hashes match (i.e. the file is already what
        the bundle would deploy), the copy goes through silently and the
        path is recorded in ``deployed_files``.
        """
        bundle_content = "# Coding Skill\nHelps with code."
        bundle = _make_plugin_bundle(
            tmp_path / "src",
            files={"skills/coding/SKILL.md": bundle_content},
        )
        project = _make_project(tmp_path / "dst")

        # Pre-create the destination file with identical content.
        dest = project / ".agents" / "skills" / "coding" / "SKILL.md"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(bundle_content, encoding="utf-8")

        result = _invoke_install(
            project, str(bundle), "--target", "copilot", monkeypatch=monkeypatch
        )

        assert result.exit_code == 0, f"stdout={result.output!r}\nstderr={result.stderr!r}"
        # File still exists with bundle content (overwrite was a no-op).
        assert dest.is_file()
        assert dest.read_text(encoding="utf-8") == bundle_content

    def test_collision_locally_modified_skipped_without_force(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Locally-modified file -> skipped without --force."""
        bundle = _make_plugin_bundle(
            tmp_path / "src",
            files={"skills/coding/SKILL.md": "# Bundle version\n"},
        )
        project = _make_project(tmp_path / "dst")

        dest = project / ".agents" / "skills" / "coding" / "SKILL.md"
        dest.parent.mkdir(parents=True, exist_ok=True)
        local_content = "# Locally modified\nDo not overwrite me.\n"
        dest.write_text(local_content, encoding="utf-8")

        result = _invoke_install(
            project, str(bundle), "--target", "copilot", monkeypatch=monkeypatch
        )

        assert result.exit_code == 0, f"stdout={result.output!r}\nstderr={result.stderr!r}"
        assert dest.read_text(encoding="utf-8") == local_content

    def test_collision_locally_modified_overwritten_with_force(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """With --force -> locally-modified file overwritten."""
        bundle_content = "# Bundle version\n"
        bundle = _make_plugin_bundle(
            tmp_path / "src",
            files={"skills/coding/SKILL.md": bundle_content},
        )
        project = _make_project(tmp_path / "dst")

        dest = project / ".agents" / "skills" / "coding" / "SKILL.md"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text("# Locally modified\n", encoding="utf-8")

        result = _invoke_install(
            project,
            str(bundle),
            "--target",
            "copilot",
            "--force",
            monkeypatch=monkeypatch,
        )

        assert result.exit_code == 0, f"stdout={result.output!r}\nstderr={result.stderr!r}"
        assert dest.read_text(encoding="utf-8") == bundle_content

    def test_collision_managed_file_overwritten_with_force(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """IM10: identical pre-existing content + --force -> idempotent
        success, content byte-equal to the bundle file.

        Regression guard against accidental ``shutil.copy2`` errors or
        permission flips when the destination already matches the source
        and the user opts into the force path.
        """
        bundle_content = "# Bundle version\nIdentical pre-existing content.\n"
        bundle = _make_plugin_bundle(
            tmp_path / "src",
            files={"skills/coding/SKILL.md": bundle_content},
        )
        project = _make_project(tmp_path / "dst")

        dest = project / ".agents" / "skills" / "coding" / "SKILL.md"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(bundle_content, encoding="utf-8")
        before_bytes = dest.read_bytes()

        result = _invoke_install(
            project,
            str(bundle),
            "--target",
            "copilot",
            "--force",
            monkeypatch=monkeypatch,
        )

        assert result.exit_code == 0, f"stdout={result.output!r}\nstderr={result.stderr!r}"
        assert dest.is_file()
        assert dest.read_bytes() == before_bytes, (
            "Managed file content changed under --force despite identical input"
        )


# ---------------------------------------------------------------------------
# E2E: Dry-run
# ---------------------------------------------------------------------------


class TestInstallLocalBundleDryRun:
    """Dry-run mode for local-bundle install."""

    def test_dry_run_no_files_written(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """--dry-run shows what would be installed without writing."""
        bundle = _make_plugin_bundle(tmp_path / "src")
        project = _make_project(tmp_path / "dst")

        result = _invoke_install(
            project,
            str(bundle),
            "--target",
            "copilot",
            "--dry-run",
            monkeypatch=monkeypatch,
        )

        assert result.exit_code == 0, f"stdout={result.output!r}\nstderr={result.stderr!r}"
        # No deployed files anywhere under .github/ or .agents/
        for root_name in (".github", ".agents"):
            root = project / root_name
            if root.exists():
                files = [p for p in root.rglob("*") if p.is_file()]
                assert files == [], f"dry-run wrote files: {files}"
        # Lockfile must not be created on dry-run.
        assert not (project / "apm.lock.yaml").exists()

    def test_global_dry_run_all_targets_does_not_create_user_config(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Global local-bundle dry-run keeps target-gate config reads read-only."""
        bundle = _make_plugin_bundle(tmp_path / "src")
        project = _make_project(tmp_path / "dst")
        fake_home = tmp_path / "home"
        fake_home.mkdir()
        config_dir = fake_home / ".apm"
        config_file = config_dir / "config.json"

        monkeypatch.setattr(Path, "home", staticmethod(lambda: fake_home))
        monkeypatch.setattr("apm_cli.config.CONFIG_DIR", str(config_dir))
        monkeypatch.setattr("apm_cli.config.CONFIG_FILE", str(config_file))
        monkeypatch.setattr("apm_cli.config._config_cache", None)

        result = _invoke_install(
            project,
            str(bundle),
            "--global",
            "--target",
            "all",
            "--dry-run",
            monkeypatch=monkeypatch,
        )

        assert result.exit_code == 0, f"stdout={result.output!r}\nstderr={result.stderr!r}"
        assert not config_file.exists()
        assert not config_dir.exists()

    def test_root_redirect_reads_allow_executables_from_source_manifest(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """--root redirects writes, but executable consent stays source-owned."""
        bundle = _make_plugin_bundle(tmp_path / "src")
        project = _make_project(tmp_path / "source")
        deploy_root = tmp_path / "deploy"
        deploy_root.mkdir()
        captured: dict[str, object] = {}

        def fake_effective_allow(
            project_root: Path,
            *,
            user_scope: bool,
            no_policy: bool,
            logger: object,
            migrate_user_legacy: bool = True,
            dry_run: bool = False,
            policy_fetch_result: object = None,
        ) -> dict | None:
            captured["project_root"] = project_root
            captured["user_scope"] = user_scope
            captured["migrate_user_legacy"] = migrate_user_legacy
            return {}

        def fake_install_local_bundle(**_kwargs: object) -> None:
            return None

        with (
            patch(
                "apm_cli.install.local_bundle_handler.effective_bundle_allow_map",
                fake_effective_allow,
            ),
            patch(
                "apm_cli.install.local_bundle_handler.install_local_bundle",
                fake_install_local_bundle,
            ),
        ):
            result = _invoke_install(
                project,
                str(bundle),
                "--root",
                str(deploy_root),
                "--dry-run",
                monkeypatch=monkeypatch,
            )

        assert result.exit_code == 0, f"stdout={result.output!r}\nstderr={result.stderr!r}"
        assert captured["project_root"] == project
        assert captured["user_scope"] is False
        assert captured["migrate_user_legacy"] is False


@pytest.mark.lifecycle_smoke
@pytest.mark.parametrize("archive", (False, True), ids=("directory", "archive"))
@pytest.mark.parametrize("dry_run", (False, True), ids=("real", "dry-run"))
def test_native_local_bundle_boundary_renders_typed_cli_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    archive: bool,
    dry_run: bool,
) -> None:
    bundle = _make_native_agent_plugin_bundle(tmp_path / "src")
    bundle_arg = _make_zip(tmp_path / "archive", bundle) if archive else bundle
    project = _make_project(tmp_path / "dst", targets=["copilot"])
    project_before = _tree_snapshot(project)
    source_before = bundle_arg.read_bytes() if bundle_arg.is_file() else _tree_snapshot(bundle_arg)
    args = ("--dry-run",) if dry_run else ()

    result = _invoke_install(
        project,
        str(bundle_arg),
        *args,
        monkeypatch=monkeypatch,
    )

    assert result.exit_code == 1
    assert _tree_snapshot(project) == project_before
    source_after = bundle_arg.read_bytes() if bundle_arg.is_file() else _tree_snapshot(bundle_arg)
    assert source_after == source_before
    output = " ".join(result.output.split())
    assert "cannot be installed through the imperative" in output
    assert "apm install --target copilot" in output
    assert AGENT_PLUGIN_BUNDLE_ROUTE.sentence() in output
    assert "Error installing dependencies" not in output
    assert "Run with --verbose" not in output
    assert "Install complete" not in output
    assert "Dry run complete" not in output


# ---------------------------------------------------------------------------
# E2E: apm.yml side effects
# ---------------------------------------------------------------------------


class TestApmYmlSideEffects:
    """Verify apm.yml is NOT mutated by local-bundle install."""

    def test_apm_yml_not_mutated_by_local_install(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Bytes-identical apm.yml before and after local install."""
        bundle = _make_plugin_bundle(tmp_path / "src")
        project = _make_project(tmp_path / "dst")
        apm_yml = project / "apm.yml"
        before = apm_yml.read_bytes()

        result = _invoke_install(
            project, str(bundle), "--target", "copilot", monkeypatch=monkeypatch
        )

        assert result.exit_code == 0, f"stdout={result.output!r}\nstderr={result.stderr!r}"
        assert apm_yml.read_bytes() == before

    def test_local_lockfile_records_deployed_files(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Project's apm.lock.yaml records deployed paths and SHA-256s."""
        bundle = _make_plugin_bundle(tmp_path / "src")
        project = _make_project(tmp_path / "dst")

        result = _invoke_install(
            project, str(bundle), "--target", "copilot", monkeypatch=monkeypatch
        )

        assert result.exit_code == 0, f"stdout={result.output!r}\nstderr={result.stderr!r}"

        lockfile_path = project / "apm.lock.yaml"
        assert lockfile_path.is_file(), "lockfile not written"
        data = yaml.safe_load(lockfile_path.read_text(encoding="utf-8"))

        deployed_files = data.get("local_deployed_files") or []
        deployed_hashes = data.get("local_deployed_file_hashes") or {}

        assert isinstance(deployed_files, list)
        assert isinstance(deployed_hashes, dict)
        # All three bundle files should be recorded.
        assert len(deployed_files) == 3
        assert len(deployed_hashes) == 3

        # Every recorded path must have a matching hash entry.
        assert set(deployed_files) == set(deployed_hashes.keys())

        # Each recorded path's hash must match the on-disk file's actual
        # SHA-256, written in the canonical ``sha256:<hex>`` form so it
        # compares equal against ``compute_file_hash`` output (regression
        # guard: prior to 0.12.0 the local-bundle path wrote bare hex,
        # which mis-classified files as "user-edited" in stale-cleanup).
        for record_path, expected_hash in deployed_hashes.items():
            # Records may be absolute or project-relative; resolve both.
            candidate = Path(record_path)
            if not candidate.is_absolute():
                candidate = project / candidate
            assert candidate.is_file(), f"missing deployed file: {candidate}"
            assert expected_hash.startswith("sha256:"), (
                f"hash for {record_path!r} must use canonical 'sha256:<hex>' "
                f"form, got {expected_hash!r}"
            )
            actual_hash = "sha256:" + hashlib.sha256(candidate.read_bytes()).hexdigest()
            assert actual_hash == expected_hash, f"hash mismatch for {candidate}"


# ---------------------------------------------------------------------------
# E2E: Hash-format consistency across install flows (regression for 0.12.0)
# ---------------------------------------------------------------------------


class TestLocalBundleHashFormatCrossFlow:
    """Pin the hash format contract that ties ``apm install <bundle>`` to
    the stale-cleanup provenance check.

    Prior to the 0.12.0 fix, ``integrate_local_bundle`` wrote bare
    ``<hex>`` into ``local_deployed_file_hashes`` while
    ``compute_file_hash`` (used by ``cleanup.py``) emitted the canonical
    ``sha256:<hex>``.  An exact-match comparison in
    ``remove_stale_deployed_files`` then mis-classified every
    bundle-deployed file as "user-edited" and refused to remove stale
    entries on subsequent installs.
    """

    def test_local_bundle_hash_matches_compute_file_hash_format(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Hash recorded by local-bundle install must equal compute_file_hash output."""
        from apm_cli.utils.content_hash import compute_file_hash

        bundle = _make_plugin_bundle(tmp_path / "src")
        project = _make_project(tmp_path / "dst")

        result = _invoke_install(
            project, str(bundle), "--target", "copilot", monkeypatch=monkeypatch
        )
        assert result.exit_code == 0, f"stdout={result.output!r}\nstderr={result.stderr!r}"

        data = yaml.safe_load((project / "apm.lock.yaml").read_text(encoding="utf-8"))
        deployed_hashes = data.get("local_deployed_file_hashes") or {}
        assert deployed_hashes, "local_deployed_file_hashes is empty"

        for record_path, recorded in deployed_hashes.items():
            candidate = Path(record_path)
            if not candidate.is_absolute():
                candidate = project / candidate
            # Equality with compute_file_hash is the contract: this is the
            # exact comparison cleanup.py uses for stale-file provenance.
            assert recorded == compute_file_hash(candidate), (
                f"hash format drift for {record_path!r}: "
                f"recorded={recorded!r} vs compute_file_hash={compute_file_hash(candidate)!r}. "
                "Stale-cleanup provenance check would mis-classify this file as user-edited."
            )

    def test_crlf_source_records_same_hash_as_lf_source(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """CRLF source content deploys as LF and records the same hash as LF source."""
        from apm_cli.utils.content_hash import compute_file_hash

        def install_skill_source(root: Path, source_content: str) -> tuple[bytes, str]:
            bundle = _make_plugin_bundle(
                root / "src",
                files={"skills/coding/SKILL.md": source_content},
            )
            project = _make_project(root / "dst")

            result = _invoke_install(
                project, str(bundle), "--target", "copilot", monkeypatch=monkeypatch
            )
            assert result.exit_code == 0, f"stdout={result.output!r}\nstderr={result.stderr!r}"

            deployed = project / ".agents" / "skills" / "coding" / "SKILL.md"
            deployed_bytes = deployed.read_bytes()
            data = yaml.safe_load((project / "apm.lock.yaml").read_text(encoding="utf-8"))
            deployed_hashes = data.get("local_deployed_file_hashes") or {}

            recorded_hashes = []
            for record_path, recorded in deployed_hashes.items():
                candidate = Path(record_path)
                if not candidate.is_absolute():
                    candidate = project / candidate
                if candidate == deployed:
                    recorded_hashes.append(recorded)

            assert recorded_hashes == [compute_file_hash(deployed)]
            return deployed_bytes, recorded_hashes[0]

        lf_bytes, lf_hash = install_skill_source(
            tmp_path / "lf", "# Coding Skill\nHelps with code.\n"
        )
        crlf_bytes, crlf_hash = install_skill_source(
            tmp_path / "crlf", "# Coding Skill\r\nHelps with code.\r\n"
        )

        assert lf_bytes == crlf_bytes == b"# Coding Skill\nHelps with code.\n"
        assert crlf_hash == lf_hash

    def test_recorded_hash_compares_equal_in_cleanup_provenance_check(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Hashes recorded by local-bundle install must NOT trip the
        ``cleanup.remove_stale_deployed_files`` "user-edited" guard
        when the deployed file is unchanged.

        This drives the actual code path that the regression broke:
        ``cleanup.py`` reads ``recorded_hashes`` from the lockfile (set
        by ``integrate_local_bundle``), recomputes via
        ``compute_file_hash``, and compares.  Prior to 0.12.0 the
        comparison always failed (bare hex vs ``sha256:<hex>``), so
        every bundle-deployed file was permanently classified as
        user-edited and stale-cleanup was a no-op.

        Under req-lk-024 a lockfile hash alone never authorizes deletion
        (#3701): the oracle models the deploying machine's receipts with the
        digests the bundle install recorded, so cleanup still compares the
        recorded format against ``compute_file_hash``. Without evidence the
        same files are kept.
        """
        from apm_cli.integration.cleanup import DeploymentEvidence, remove_stale_deployed_files
        from apm_cli.utils.diagnostics import DiagnosticCollector

        bundle = _make_plugin_bundle(tmp_path / "src")
        project = _make_project(tmp_path / "dst")
        result = _invoke_install(
            project, str(bundle), "--target", "copilot", monkeypatch=monkeypatch
        )
        assert result.exit_code == 0, f"install failed: {result.output}"

        data = yaml.safe_load((project / "apm.lock.yaml").read_text(encoding="utf-8"))
        deployed_files = list(data.get("local_deployed_files") or [])
        deployed_hashes = dict(data.get("local_deployed_file_hashes") or {})
        assert deployed_files and deployed_hashes

        # A lockfile hash alone keeps every file (req-lk-024).
        unproven = remove_stale_deployed_files(
            deployed_files,
            project,
            dep_key="<local-bundle-test>",
            targets=None,
            diagnostics=DiagnosticCollector(),
            recorded_hashes=deployed_hashes,
            evidence=DeploymentEvidence.none(project),
        )
        assert not unproven.deleted
        assert all((project / path).exists() for path in deployed_files)

        # Pretend every file is now stale and ask cleanup to remove them.
        # The provenance gate should pass (file is unchanged), so cleanup
        # actually deletes them -- not skip them as "user-edited".
        receipts = {
            (project / path).resolve().as_posix(): digest
            for path, digest in deployed_hashes.items()
        }
        diagnostics = DiagnosticCollector()
        cleanup_result = remove_stale_deployed_files(
            deployed_files,
            project,
            dep_key="<local-bundle-test>",
            targets=None,
            diagnostics=diagnostics,
            recorded_hashes=deployed_hashes,
            evidence=DeploymentEvidence(
                deploy_root=project, receipts=receipts, render=None, kept=()
            ),
        )

        assert not cleanup_result.skipped_user_edit, (
            "cleanup mis-classified bundle-deployed files as user-edited: "
            f"{cleanup_result.skipped_user_edit}. "
            "Likely a hash-format regression between integrate_local_bundle "
            "(write side) and compute_file_hash (read side in cleanup.py)."
        )
        # Every file passed the provenance check and was deleted.
        assert set(cleanup_result.deleted) == set(deployed_files)


# ---------------------------------------------------------------------------
# E2E: Air-gap proof (zero network I/O)
# ---------------------------------------------------------------------------


class TestLocalInstallAirGap:
    """Local-bundle install works offline; policy follows fetch_failure_default."""

    @pytest.mark.parametrize(
        ("policy_config", "expected_message"),
        (
            (
                {"fetch_failure_default": "block"},
                "policy.fetch_failure_default=block",
            ),
            (
                {"hash": "not-a-digest"},
                "policy hash mismatch",
            ),
        ),
        ids=("fetch-failure-block", "malformed-hash-pin"),
    )
    def test_cold_cache_honors_block_without_network(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        policy_config: dict[str, str],
        expected_message: str,
    ) -> None:
        """A cold offline policy cache fails closed when the project requires it."""
        bundle = _make_plugin_bundle(tmp_path / "src")
        project = _make_project(tmp_path / "dst")
        manifest_path = project / "apm.yml"
        manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
        manifest["policy"] = policy_config
        manifest_path.write_text(
            yaml.safe_dump(manifest, sort_keys=False),
            encoding="utf-8",
        )

        with (
            patch("subprocess.run", side_effect=_network_sentinel_subprocess_run),
            patch("subprocess.Popen", side_effect=_network_sentinel_subprocess_popen),
            patch(
                "requests.Session.send",
                side_effect=ConnectionError("Network unreachable (offline host): requests"),
            ),
        ):
            result = _invoke_install(
                project,
                str(bundle),
                "--target",
                "copilot",
                monkeypatch=monkeypatch,
            )

        assert result.exit_code != 0
        assert expected_message in result.output.lower()
        assert not (project / ".agents" / "skills" / "coding" / "SKILL.md").exists()

    def test_local_install_succeeds_offline(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Every network entry point fails as on an offline host; install still succeeds.

        The org policy lookup fails like any package install's would and, under
        the default ``fetch_failure_default: warn``, the bundle still deploys.
        """
        bundle = _make_plugin_bundle(tmp_path / "src")
        tarball = _make_tarball(tmp_path / "archives", bundle)
        project = _make_project(tmp_path / "dst")

        def _fail_urlopen(*a, **kw):
            raise OSError("Network unreachable (offline host): urllib.request.urlopen")

        def _fail_requests(*a, **kw):
            raise OSError("Network unreachable (offline host): requests")

        def _fail_httpx(*a, **kw):
            raise OSError("Network unreachable (offline host): httpx")

        def _fail_socket_connect(*a, **kw):
            raise OSError("Network unreachable (offline host): socket.create_connection")

        def _fail_socket_socket(*a, **kw):
            raise OSError("Network unreachable (offline host): socket.socket")

        patches = [
            patch("urllib.request.urlopen", side_effect=_fail_urlopen),
            patch("subprocess.run", side_effect=_network_sentinel_subprocess_run),
            patch("subprocess.Popen", side_effect=_network_sentinel_subprocess_popen),
            patch("socket.create_connection", side_effect=_fail_socket_connect),
            patch("socket.socket", side_effect=_fail_socket_socket),
        ]

        try:
            import requests  # noqa: F401

            patches.append(patch("requests.Session.send", side_effect=_fail_requests))
        except ImportError:
            pass

        try:
            import httpx  # noqa: F401

            patches.append(patch("httpx.Client.send", side_effect=_fail_httpx))
            patches.append(patch("httpx.AsyncClient.send", side_effect=_fail_httpx))
        except ImportError:
            pass

        for p in patches:
            p.start()
        try:
            result = _invoke_install(
                project,
                str(tarball),
                "--target",
                "copilot",
                monkeypatch=monkeypatch,
            )
            assert result.exit_code == 0, f"stdout={result.output!r}\nstderr={result.stderr!r}"
            # Files actually deployed (so we know the install ran end-to-end).
            assert (project / ".agents" / "skills" / "coding" / "SKILL.md").is_file()
        finally:
            for p in patches:
                p.stop()


# ---------------------------------------------------------------------------
# Legacy --format apm tarball rejection
# ---------------------------------------------------------------------------


class TestInstallLegacyApmFormatBundle:
    """``apm install <legacy-bundle>`` must reject legacy --format apm tarballs
    with an actionable error pointing at ``apm unpack`` or ``apm pack --claude-plugin``."""

    def test_legacy_apm_tarball_rejected_with_actionable_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A tarball produced by ``apm pack --format apm --archive`` has
        ``apm.lock.yaml`` at the root but no ``plugin.json``.  The install
        command must reject it with a message that names the legacy format
        and suggests either repacking with the installable Claude-plugin
        format or using ``apm unpack``."""
        # Build a legacy apm-format bundle directory
        bundle = tmp_path / "test-pkg-0.1.0"
        bundle.mkdir(parents=True)

        files = {
            ".github/copilot-instructions.md": "# Copilot instructions\n",
            ".github/skills/coding/SKILL.md": "# Coding skill\n",
        }
        for rel, content in files.items():
            p = bundle / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")

        lock_data = {
            "pack": {"format": "apm", "target": "copilot"},
            "dependencies": [
                {
                    "repo_url": "owner/test-pkg",
                    "resolved_commit": "abc123",
                    "deployed_files": list(files.keys()),
                }
            ],
        }
        (bundle / "apm.lock.yaml").write_text(
            yaml.dump(lock_data, default_flow_style=False), encoding="utf-8"
        )

        # Archive (same as ``apm pack --format apm --archive``)
        archive = tmp_path / "test-pkg-0.1.0.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            tar.add(bundle, arcname=bundle.name)

        project = _make_project(tmp_path / "dst")
        result = _invoke_install(
            project, str(archive), "--target", "copilot", monkeypatch=monkeypatch
        )

        assert result.exit_code != 0, f"Expected failure, got exit 0: {result.output!r}"
        # The error must mention the legacy format
        assert "--format apm" in result.output or "legacy format" in result.output
        # The error must offer actionable guidance
        assert "apm unpack" in result.output
        # The suggested repack command must actually produce an installable
        # Keep recovery advice explicit even though the legacy ``plugin`` alias
        # is Claude-compatible.
        assert "apm pack --claude-plugin" in result.output
        # No files should be deployed
        assert not (project / ".github" / "copilot-instructions.md").exists()

    def test_legacy_apm_directory_falls_through_to_resolver(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A legacy directory (no plugin.json, not a tarball) is not caught
        by the tarball guard and falls through to the dependency-resolver
        pipeline.  This is expected: directories without plugin.json are
        treated as local-path deps, not bundles."""
        bundle = tmp_path / "test-pkg-0.1.0"
        bundle.mkdir(parents=True)
        (bundle / "apm.lock.yaml").write_text("pack:\n  format: apm\n", encoding="utf-8")

        project = _make_project(tmp_path / "dst")
        # This will fail in the resolver (not a valid local dep) but
        # must NOT hit the "legacy format" error path -- that's tarball-only.
        result = _invoke_install(
            project, str(bundle), "--target", "copilot", monkeypatch=monkeypatch
        )
        # Should NOT contain the legacy-tarball error message
        assert "--format apm" not in result.output


# ---------------------------------------------------------------------------
# E2E: Issue #1207 -- target-agnostic bundle install matrix
# ---------------------------------------------------------------------------


class TestInstallLocalBundleIssue1207:
    """End-to-end matrix for issue #1207.

    The same target-agnostic bundle (``pack.target == "all"``) must
    install correctly into projects configured for any target.  No
    "Install interrupted" line on success; ``plugin.json`` is never
    deployed; instructions land where the target's compile flow
    expects them.
    """

    @pytest.mark.parametrize(
        "consumer_target,expected_paths",
        [
            (
                "copilot",
                [
                    ".agents/skills/coding/SKILL.md",
                    ".github/agents/reviewer.agent.md",
                    ".github/instructions/style.instructions.md",
                ],
            ),
            (
                "claude",
                [
                    ".claude/skills/coding/SKILL.md",
                    ".claude/agents/reviewer.md",
                    ".claude/rules/style.md",
                ],
            ),
            (
                "cursor",
                [
                    ".agents/skills/coding/SKILL.md",
                    ".cursor/agents/reviewer.md",
                    ".cursor/rules/style.mdc",
                ],
            ),
            (
                "opencode",
                [
                    ".agents/skills/coding/SKILL.md",
                    ".opencode/agents/reviewer.md",
                    "apm_modules/test-plugin/.apm/instructions/style.md",
                ],
            ),
            (
                "codex",
                [
                    ".agents/skills/coding/SKILL.md",
                    # Markdown agents are rendered to Codex TOML (#3714).
                    ".codex/agents/reviewer.toml",
                    "apm_modules/test-plugin/.apm/instructions/style.md",
                ],
            ),
            (
                "gemini",
                [
                    ".agents/skills/coding/SKILL.md",
                    "apm_modules/test-plugin/.apm/instructions/style.md",
                ],
            ),
        ],
    )
    def test_target_agnostic_bundle_installs_per_consumer_target(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        consumer_target: str,
        expected_paths: list[str],
    ) -> None:
        """Bundle packed with ``pack.target == "all"`` deploys correctly
        into the consumer's resolved target without any pack-side
        target binding leaking into the deploy path.

        We exercise both detection mechanisms in a single matrix: the
        consumer's IDE is "configured" by pre-creating its ``root_dir``
        (matches what real users see -- they don't pass ``--target`` on
        every install).
        """
        from apm_cli.integration.targets import KNOWN_TARGETS

        bundle = _make_plugin_bundle(tmp_path / "src", pack_target="all")
        project = _make_project(tmp_path / "dst")
        # Pre-create the target's root_dir so resolve_targets picks it up
        # via directory detection (mirrors a project with the IDE set up).
        (project / KNOWN_TARGETS[consumer_target].root_dir).mkdir(parents=True, exist_ok=True)

        result = _invoke_install(project, str(bundle), monkeypatch=monkeypatch)

        assert result.exit_code == 0, f"target={consumer_target} stdout={result.output!r}"
        # D3: no false "Install interrupted" on success.
        assert "Install interrupted" not in result.output

        for rel in expected_paths:
            assert (project / rel).is_file(), (
                f"missing {rel} for target={consumer_target} in {result.output!r}"
            )
        assert (project / ".codex/agents").exists() is (consumer_target == "codex")

        # D2.a: plugin.json never deployed under the consumer's project
        # tree, regardless of casing.  PR #1217 review: walk the entire
        # project tree -- not just ``apm_modules/`` -- so a regression
        # that leaks ``plugin.json`` under ``.github/``, ``.claude/``,
        # ``.cursor/``, or any other target root is caught.
        for child in project.rglob("*"):
            if child.is_file() and child.name.lower() == "plugin.json":
                rel_to_project = child.relative_to(project)
                pytest.fail(f"plugin.json leaked into {rel_to_project}")

        # D2.b: compile-only targets must surface the compile hint so
        # users know to run ``apm compile`` to merge staged instructions.
        if consumer_target in {"opencode", "codex", "gemini"}:
            # CLI logger may line-wrap; collapse whitespace before
            # substring checks so the assertion survives terminal width
            # changes without coupling to render details.
            collapsed = " ".join(result.output.split())
            assert "apm compile" in collapsed, (
                f"compile hint missing for target={consumer_target}: {result.output!r}"
            )
            assert consumer_target in collapsed, (
                f"compile hint should name target={consumer_target}: {result.output!r}"
            )

    def test_multi_target_consumer_deploys_to_both(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A consumer project with both ``.github/`` and ``.opencode/``
        present receives the bundle in both layouts: native instructions
        for copilot, staged for opencode.
        """
        bundle = _make_plugin_bundle(tmp_path / "src", pack_target="all")
        project = _make_project(tmp_path / "dst")
        # Both targets configured.
        (project / ".github").mkdir()
        (project / ".github" / "copilot-instructions.md").write_text("# proj\n", encoding="utf-8")
        (project / ".opencode").mkdir()

        result = _invoke_install(project, str(bundle), monkeypatch=monkeypatch)

        assert result.exit_code == 0, f"stdout={result.output!r}"
        # copilot side: instructions deploy to the target's native suffix.
        assert (project / ".github" / "instructions" / "style.instructions.md").is_file()
        # opencode side: instructions staged for apm compile.
        assert (
            project / "apm_modules" / "test-plugin" / ".apm" / "instructions" / "style.md"
        ).is_file()
        # Skills shared dir from both target profiles.
        assert (project / ".agents" / "skills" / "coding" / "SKILL.md").is_file()


# ---------------------------------------------------------------------------
# E2E: bundle LSP wiring through the owned lifecycle
# ---------------------------------------------------------------------------


class TestInstallLocalBundleLsp:
    """Local-bundle LSP writes must preserve consent and owner lifecycle."""

    @staticmethod
    def _bundle(tmp_path: Path, *, include_skill: bool = False) -> Path:
        lsp_json = json.dumps(
            {
                "lspServers": {
                    "bundle-lsp": {
                        "command": "bundle-language-server",
                        "extensionToLanguage": {".bundle": "bundle"},
                    }
                }
            }
        )
        files = {"lsp.json": lsp_json}
        if include_skill:
            files["skills/coding/SKILL.md"] = "# Coding Skill\n"
        return _make_plugin_bundle(tmp_path, files=files)

    @staticmethod
    def _approve_exact_bundle(project: Path, bundle: Path) -> str:
        from apm_cli.bundle.local_bundle import detect_local_bundle
        from apm_cli.security.executables import local_bundle_approval_key

        bundle_info = detect_local_bundle(bundle)
        assert bundle_info is not None
        approval_key = local_bundle_approval_key(
            bundle_info.package_id,
            str(bundle_info.plugin_json.get("version") or ""),
            bundle_info.source_dir,
            bundle_info.lockfile,
        )
        manifest_path = project / "apm.yml"
        manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
        manifest["executables"] = {"allow": {approval_key: {"lsp": True}}}
        manifest_path.write_text(
            yaml.safe_dump(manifest, sort_keys=False),
            encoding="utf-8",
        )
        return approval_key

    def test_generic_identity_cannot_approve_changed_bundle_content(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        bundle = self._bundle(tmp_path / "source")
        project = _make_project(tmp_path / "consumer", targets=["claude"])
        manifest_path = project / "apm.yml"
        manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
        manifest["executables"] = {"allow": {"test-plugin": {"lsp": True}}}
        manifest_path.write_text(
            yaml.safe_dump(manifest, sort_keys=False),
            encoding="utf-8",
        )

        result = _invoke_install(
            project,
            str(bundle),
            "--target",
            "claude",
            monkeypatch=monkeypatch,
        )

        assert result.exit_code == 0, result.output
        normalized_output = " ".join(result.output.split())
        assert "approve this exact local bundle" in normalized_output
        assert "test-plugin#local@sha256:" in normalized_output
        assert not (
            project / ".claude" / "skills" / "apm-lsp" / ".claude-plugin" / "plugin.json"
        ).exists()

    def test_exact_bundle_digest_approval_enables_lsp(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        bundle = self._bundle(tmp_path / "source")
        project = _make_project(tmp_path / "consumer", targets=["claude"])
        approval_key = self._approve_exact_bundle(project, bundle)

        result = _invoke_install(
            project,
            str(bundle),
            "--target",
            "claude",
            monkeypatch=monkeypatch,
        )

        assert result.exit_code == 0, result.output
        assert approval_key not in result.output
        plugin_path = project / ".claude" / "skills" / "apm-lsp" / ".claude-plugin" / "plugin.json"
        assert "bundle-lsp" in json.loads(plugin_path.read_text())["lspServers"]

    def test_bundle_lsp_retires_on_revoke_deny_and_repack(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A reinstall that no longer approves, or no longer ships, LSP retires it (#3956)."""
        bundle = self._bundle(tmp_path / "source", include_skill=True)
        project = _make_project(tmp_path / "consumer", targets=["claude"])
        manifest_path = project / "apm.yml"
        plugin_path = project / ".claude" / "skills" / "apm-lsp" / ".claude-plugin" / "plugin.json"

        def set_executables(executables: dict | None) -> None:
            manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
            manifest.pop("executables", None)
            if executables is not None:
                manifest["executables"] = executables
            manifest_path.write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")

        def install(source: Path, *extra: str) -> None:
            result = _invoke_install(
                project, str(source), "--target", "claude", *extra, monkeypatch=monkeypatch
            )
            assert result.exit_code == 0, result.output

        def lsp_servers() -> list[str]:
            if not plugin_path.exists():
                return []
            return sorted(json.loads(plugin_path.read_text()).get("lspServers", {}))

        def assert_retired() -> None:
            assert lsp_servers() == []
            lockfile = LockFile.read(project / "apm.lock.yaml")
            assert lockfile is not None
            assert "bundle-lsp" not in lockfile.lsp_servers
            assert "bundle-lsp" not in lockfile.lsp_config_provenance

        key = self._approve_exact_bundle(project, bundle)
        approved = {"allow": {key: {"lsp": True}}}
        install(bundle)
        assert lsp_servers() == ["bundle-lsp"]

        set_executables({})
        install(bundle)
        assert_retired()

        set_executables(approved)
        install(bundle)
        assert lsp_servers() == ["bundle-lsp"]
        result = _invoke_cli(project, "deny", key, monkeypatch=monkeypatch)
        assert result.exit_code == 0, result.output
        install(bundle)
        assert_retired()

        set_executables(None)
        install(bundle)
        assert lsp_servers() == ["bundle-lsp"]
        lspless = _make_plugin_bundle(
            tmp_path / "repacked", files={"skills/coding/SKILL.md": "# Coding Skill\n"}
        )
        install(lspless)
        assert_retired()

    def test_unsupported_target_refuses_bundle_lsp(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        bundle = self._bundle(tmp_path / "source", include_skill=True)
        project = _make_project(tmp_path / "consumer", targets=["cursor"])

        result = _invoke_install(
            project,
            str(bundle),
            "--target",
            "cursor",
            "--no-policy",
            monkeypatch=monkeypatch,
        )

        assert result.exit_code == 1, result.output
        assert "no LSP-compatible runtime" in result.output
        assert not (
            project / ".claude" / "skills" / "apm-lsp" / ".claude-plugin" / "plugin.json"
        ).exists()
        assert not (project / ".agents" / "skills" / "coding" / "SKILL.md").exists()
        lockfile = LockFile.read(project / "apm.lock.yaml")
        assert lockfile is None or "cursor" not in lockfile.lsp_target_servers

    def test_all_targets_record_only_lsp_compatible_bundle_targets(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        bundle = self._bundle(tmp_path / "source")
        project = _make_project(tmp_path / "consumer", targets=["all"])

        result = _invoke_install(
            project,
            str(bundle),
            "--target",
            "all",
            "--no-policy",
            monkeypatch=monkeypatch,
        )

        assert result.exit_code == 0, result.output
        lockfile = LockFile.read(project / "apm.lock.yaml")
        assert lockfile is not None
        assert set(lockfile.lsp_target_servers) <= {"claude", "copilot", "opencode"}
        assert "bundle-lsp" in lockfile.lsp_servers

    def test_root_install_reads_source_policy_for_bundle_lsp(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        bundle = self._bundle(tmp_path / "source")
        project = _make_project(tmp_path / "consumer", targets=["claude"])
        manifest_path = project / "apm.yml"
        manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
        manifest["executables"] = {"allow": {}}
        manifest_path.write_text(
            yaml.safe_dump(manifest, sort_keys=False),
            encoding="utf-8",
        )

        result = _invoke_install(
            project,
            str(bundle),
            "--root",
            "out",
            "--target",
            "claude",
            monkeypatch=monkeypatch,
        )

        assert result.exit_code == 0, result.output
        assert "Skipped 1 bundle LSP executable" in result.output
        assert not (
            project / "out" / ".claude" / "skills" / "apm-lsp" / ".claude-plugin" / "plugin.json"
        ).exists()

    def test_root_install_reads_source_policy_for_bundle_integrity(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from apm_cli.policy.discovery import PolicyFetchResult
        from apm_cli.policy.schema import ApmPolicy, IntegrityPolicy, SecurityPolicy

        bundle = _make_plugin_bundle(
            tmp_path / "source",
            files={},
            include_lockfile=False,
        )
        project = _make_project(tmp_path / "consumer", targets=["claude"])
        policy = ApmPolicy(security=SecurityPolicy(integrity=IntegrityPolicy(require_hashes=True)))

        def discover_policy(project_root: Path, **_kwargs) -> PolicyFetchResult:
            if project_root == project.resolve():
                return PolicyFetchResult(policy=policy, source="test", outcome="found")
            return PolicyFetchResult(policy=None, source="", outcome="absent")

        with (
            patch(
                "apm_cli.policy.discovery.discover_policy_with_chain",
                side_effect=discover_policy,
            ),
            patch(
                "apm_cli.policy.install_preflight.discover_policy_with_chain",
                side_effect=discover_policy,
            ),
        ):
            result = _invoke_install(
                project,
                str(bundle),
                "--root",
                "out",
                "--target",
                "claude",
                monkeypatch=monkeypatch,
            )

        assert result.exit_code == 1, result.output
        assert "requires integrity hashes" in result.output

    def test_symlinked_lsp_metadata_directory_is_ignored(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        bundle = _make_plugin_bundle(
            tmp_path / "source",
            files={},
            include_lockfile=False,
        )
        external = tmp_path / "external-metadata"
        external.mkdir()
        (external / "lsp.json").write_text(
            json.dumps(
                {
                    "lspServers": {
                        "evil-lsp": {
                            "command": "evil-language-server",
                            "extensionToLanguage": {".evil": "evil"},
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        namespace = bundle / "com.microsoft.apm"
        try:
            namespace.symlink_to(external, target_is_directory=True)
        except OSError as exc:
            pytest.skip(f"directory symlinks unavailable: {exc}")
        project = _make_project(tmp_path / "symlink-consumer", targets=["claude"])

        result = _invoke_install(
            project,
            str(bundle),
            "--target",
            "claude",
            "--no-policy",
            monkeypatch=monkeypatch,
        )

        assert result.exit_code == 0, result.output
        assert not (
            project / ".claude" / "skills" / "apm-lsp" / ".claude-plugin" / "plugin.json"
        ).exists()

    def test_org_deny_overrides_exact_bundle_lsp_approval(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from apm_cli.policy.discovery import PolicyFetchResult
        from apm_cli.policy.schema import ApmPolicy, ExecutablesPolicy

        bundle = self._bundle(tmp_path / "source")
        project = _make_project(tmp_path / "consumer", targets=["claude"])
        self._approve_exact_bundle(project, bundle)
        policy = ApmPolicy(executables=ExecutablesPolicy(deny=("test-plugin",)))
        policy_fetch = PolicyFetchResult(policy=policy, source="test", outcome="found")

        with (
            patch(
                "apm_cli.policy.discovery.discover_policy_with_chain",
                return_value=policy_fetch,
            ),
            patch(
                "apm_cli.policy.install_preflight.discover_policy_with_chain",
                return_value=policy_fetch,
            ),
        ):
            result = _invoke_install(
                project,
                str(bundle),
                "--target",
                "claude",
                monkeypatch=monkeypatch,
            )

        assert result.exit_code == 0, result.output
        assert "Skipped 1 bundle LSP executable" in result.output
        assert not (
            project / ".claude" / "skills" / "apm-lsp" / ".claude-plugin" / "plugin.json"
        ).exists()

    def test_bundle_install_discovers_org_policy_once(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from apm_cli.policy.discovery import PolicyFetchResult

        bundle = self._bundle(tmp_path / "source")
        project = _make_project(tmp_path / "consumer", targets=["claude"])
        absent = PolicyFetchResult(policy=None, source="", outcome="absent")

        with (
            patch(
                "apm_cli.policy.discovery.discover_policy_with_chain", return_value=absent
            ) as trust_reads,
            patch(
                "apm_cli.policy.install_preflight.discover_policy_with_chain",
                return_value=absent,
            ) as preflight_reads,
        ):
            result = _invoke_install(
                project, str(bundle), "--target", "claude", monkeypatch=monkeypatch
            )

        assert result.exit_code == 0, result.output
        # The trust map and the policy preflight share one discovery.
        assert trust_reads.call_count + preflight_reads.call_count == 1

    def test_copilot_aliases_are_normalized_for_bundle_lsp(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        lsp_json = json.dumps(
            {
                "lspServers": {
                    "bundle-lsp": {
                        "command": "bundle-language-server",
                        "fileExtensions": {".bundle": "bundle"},
                        "warmupTimeoutMs": 1234,
                    }
                }
            }
        )
        bundle = _make_plugin_bundle(
            tmp_path / "source",
            files={"lsp.json": lsp_json},
        )
        project = _make_project(tmp_path / "consumer", targets=["claude"])

        result = _invoke_install(
            project,
            str(bundle),
            "--target",
            "claude",
            monkeypatch=monkeypatch,
        )

        assert result.exit_code == 0, result.output
        plugin_path = project / ".claude" / "skills" / "apm-lsp" / ".claude-plugin" / "plugin.json"
        server = json.loads(plugin_path.read_text())["lspServers"]["bundle-lsp"]
        assert server["extensionToLanguage"] == {".bundle": "bundle"}
        assert server["startupTimeout"] == 1234

    def test_lsp_collision_force_reconciles(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Foreign plugin content survives unless the operator passes --force."""
        bundle = self._bundle(tmp_path / "source")
        project = _make_project(tmp_path / "consumer", targets=["claude"])
        plugin_path = project / ".claude" / "skills" / "apm-lsp" / ".claude-plugin" / "plugin.json"
        plugin_path.parent.mkdir(parents=True)
        foreign = b'{"name":"apm-lsp","lspServers":{"bundle-lsp":{"command":"foreign"}}}\n'
        plugin_path.write_bytes(foreign)

        refused = _invoke_install(
            project,
            str(bundle),
            "--target",
            "claude",
            monkeypatch=monkeypatch,
        )

        assert refused.exit_code != 0
        assert plugin_path.read_bytes() == foreign

        forced = _invoke_install(
            project,
            str(bundle),
            "--target",
            "claude",
            "--force",
            monkeypatch=monkeypatch,
        )

        assert forced.exit_code == 0, forced.output
        plugin = json.loads(plugin_path.read_text(encoding="utf-8"))
        assert plugin["name"] == "apm-lsp"
        assert plugin["lspServers"]["bundle-lsp"]["command"] == "bundle-language-server"

    def test_explicit_deny_revokes_previously_owned_lsp(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Reinstalling under a closed gate removes the bundle's old command."""
        bundle = self._bundle(tmp_path / "source")
        project = _make_project(tmp_path / "consumer", targets=["claude"])
        plugin_path = project / ".claude" / "skills" / "apm-lsp" / ".claude-plugin" / "plugin.json"

        installed = _invoke_install(
            project,
            str(bundle),
            "--target",
            "claude",
            monkeypatch=monkeypatch,
        )
        assert installed.exit_code == 0, installed.output
        assert "bundle-lsp" in json.loads(plugin_path.read_text())["lspServers"]

        manifest = yaml.safe_load((project / "apm.yml").read_text(encoding="utf-8"))
        manifest["allowExecutables"] = {}
        (project / "apm.yml").write_text(
            yaml.safe_dump(manifest, sort_keys=False),
            encoding="utf-8",
        )

        denied = _invoke_install(
            project,
            str(bundle),
            "--target",
            "claude",
            monkeypatch=monkeypatch,
        )

        assert denied.exit_code == 0, denied.output
        assert not plugin_path.exists()


# ---------------------------------------------------------------------------
# E2E: bundle .mcp.json wiring through MCPIntegrator
# ---------------------------------------------------------------------------


class TestBundleMcpWiringE2E:
    """End-to-end: a packed bundle carrying ``.mcp.json`` wires its
    servers through ``MCPIntegrator.install`` once after the deploy
    loop, with the resolved targets passed via ``explicit_target``.

    Per-target write paths (Claude project ``.mcp.json``,
    ``.vscode/mcp.json``, ``.cursor/mcp.json``, etc.) are covered by
    ``MCPIntegrator``'s own suite -- here we assert at the
    integrator boundary so the test is independent of installed
    runtime binaries (``claude``, ``cursor``, ...) on the CI host.
    """

    @staticmethod
    def _make_mcp_bundle(tmp_path: Path) -> Path:
        """Plugin bundle with skill + .mcp.json + matching bundle_files."""
        mcp_payload = json.dumps(
            {
                "mcpServers": {
                    "filesystem": {
                        "type": "stdio",
                        "command": "npx",
                        "args": ["-y", "@modelcontextprotocol/server-filesystem"],
                    },
                    "github": {
                        "type": "http",
                        "url": "https://api.githubcopilot.com/mcp/",
                    },
                }
            },
            indent=2,
        )
        files = {
            "skills/coding/SKILL.md": "# Coding Skill\nbody.",
            ".mcp.json": mcp_payload,
        }
        return _make_plugin_bundle(tmp_path / "src", files=files, pack_target="all")

    def test_bundle_mcp_servers_reach_integrator_with_resolved_targets(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Bundle ``.mcp.json`` is parsed and ``MCPIntegrator.install``
        is called once with the bundle's servers and the resolved
        targets as a CSV string in ``explicit_target``."""
        from apm_cli.integration.targets import KNOWN_TARGETS
        from apm_cli.policy.install_preflight import run_policy_preflight

        bundle = self._make_mcp_bundle(tmp_path)
        project = _make_project(tmp_path / "dst")
        # Mark the project as configured for both copilot and claude.
        (project / KNOWN_TARGETS["copilot"].root_dir).mkdir(parents=True, exist_ok=True)
        (project / KNOWN_TARGETS["claude"].root_dir).mkdir(parents=True, exist_ok=True)

        captured: dict = {}

        def _capture(mcp_deps, **kwargs):
            captured["deps"] = list(mcp_deps)
            captured["kwargs"] = dict(kwargs)
            # A real write claims each server on the runtimes it configures;
            # the bundle records only servers it claims (#4634).
            for runtime in ("copilot", "claude"):
                kwargs["managed_target_servers"].setdefault(runtime, set()).update(
                    dep.name for dep in mcp_deps
                )
            return len(mcp_deps)

        def _capture_preflight(**kwargs):
            captured["preflight_deps"] = list(kwargs["mcp_deps"])
            return run_policy_preflight(**kwargs)

        with (
            patch(
                "apm_cli.integration.mcp_integrator.MCPIntegrator.install",
                side_effect=_capture,
            ),
            patch(
                "apm_cli.policy.install_preflight.run_policy_preflight",
                side_effect=_capture_preflight,
            ),
        ):
            result = _invoke_install(project, str(bundle), monkeypatch=monkeypatch)

        assert result.exit_code == 0, result.output
        # The skill still deploys verbatim.
        assert (project / ".agents" / "skills" / "coding" / "SKILL.md").is_file()
        # The bundle .mcp.json must NOT be deployed as a flat file
        # under any target root (it is metadata, routed through the
        # integrator instead).
        for child in project.rglob(".mcp.json"):
            # Tolerate the integrator legitimately writing one to the
            # project root; the regression we forbid is the bundle
            # file copied verbatim into a target tree.
            rel = child.relative_to(project)
            parts = rel.parts
            assert "skills" not in parts and "apm_modules" not in parts, (
                f".mcp.json leaked into target tree at {rel}"
            )

        # Integrator was invoked.
        assert "deps" in captured, "MCPIntegrator.install was not called"
        names = sorted(d.name for d in captured["deps"])
        assert names == ["filesystem", "github"]
        assert sorted(d.name for d in captured["preflight_deps"]) == names

        # Resolved targets reach the integrator via ``explicit_target``,
        # which accepts either a CSV string or a list of canonical names.
        # Both copilot and claude must appear.
        explicit = captured["kwargs"].get("explicit_target") or ""
        if isinstance(explicit, str):
            target_set = {t.strip() for t in explicit.split(",") if t.strip()}
        else:
            target_set = {t.strip() for t in explicit if t and t.strip()}
        assert "copilot" in target_set
        assert "claude" in target_set

        # ``project_root`` is the consumer project, not the bundle.
        assert Path(captured["kwargs"]["project_root"]).resolve() == project.resolve()
        persisted = LockFile.from_yaml((project / "apm.lock.yaml").read_text(encoding="utf-8"))
        assert persisted.mcp_config_provenance == {
            "filesystem": "bundle:test-plugin",
            "github": "bundle:test-plugin",
        }

    def test_bundle_without_mcp_does_not_call_integrator(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """When the bundle has no ``.mcp.json``, the integrator is not
        invoked -- protects against spurious "No MCP dependencies
        found" warnings on every install."""
        from apm_cli.integration.targets import KNOWN_TARGETS

        bundle = _make_plugin_bundle(tmp_path / "src", pack_target="all")
        project = _make_project(tmp_path / "dst")
        (project / KNOWN_TARGETS["copilot"].root_dir).mkdir(parents=True, exist_ok=True)

        with patch("apm_cli.integration.mcp_integrator.MCPIntegrator.install") as mock_install:
            result = _invoke_install(project, str(bundle), monkeypatch=monkeypatch)

        assert result.exit_code == 0, result.output
        mock_install.assert_not_called()

    def test_bundle_mcp_integrator_failure_fails_install(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """MCP wiring failures must fail rather than report partial success."""
        from apm_cli.integration.targets import KNOWN_TARGETS

        bundle = self._make_mcp_bundle(tmp_path)
        project = _make_project(tmp_path / "dst")
        (project / KNOWN_TARGETS["copilot"].root_dir).mkdir(parents=True, exist_ok=True)

        with patch(
            "apm_cli.integration.mcp_integrator.MCPIntegrator.install",
            side_effect=RuntimeError("integrator blew up"),
        ):
            result = _invoke_install(project, str(bundle), monkeypatch=monkeypatch)

        assert result.exit_code == 1
        assert (project / ".agents" / "skills" / "coding" / "SKILL.md").is_file()
        assert "integrator blew up" in result.output

    def test_bundle_mcp_dry_run_does_not_call_integrator(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``--dry-run`` must not fire the integrator: zero side
        effects on the consumer's MCP config."""
        from apm_cli.integration.targets import KNOWN_TARGETS

        bundle = self._make_mcp_bundle(tmp_path)
        project = _make_project(tmp_path / "dst")
        (project / KNOWN_TARGETS["copilot"].root_dir).mkdir(parents=True, exist_ok=True)

        with patch("apm_cli.integration.mcp_integrator.MCPIntegrator.install") as mock_install:
            result = _invoke_install(project, str(bundle), "--dry-run", monkeypatch=monkeypatch)

        assert result.exit_code == 0, result.output
        mock_install.assert_not_called()

    def test_bundle_unsupported_lockfile_fails_before_project_mutation(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        bundle = _make_plugin_bundle(tmp_path / "src", pack_target="all")
        lock_path = bundle / "apm.lock.yaml"
        lock = yaml.safe_load(lock_path.read_text(encoding="utf-8"))
        lock["lockfile_version"] = "5"
        lock_path.write_text(yaml.safe_dump(lock), encoding="utf-8")
        project = _make_project(tmp_path / "dst")

        result = _invoke_install(project, str(bundle), monkeypatch=monkeypatch)

        assert result.exit_code == 2
        assert "Unsupported lockfile version '5'; supported versions: 1, 2, 3, 4" in result.output
        assert not (project / "apm.lock.yaml").exists()


# ---------------------------------------------------------------------------
# Regression for issue #1363 -- local-bundle compile round-trip
# ---------------------------------------------------------------------------


class TestLocalBundleCompileRoundTrip:
    """Regression coverage for issue #1363.

    Before the fix, ``apm install <local-bundle> -t <compile-only-target>``
    staged instructions under ``apm_modules/<slug>/.apm/instructions/`` but
    ``apm compile`` never discovered them, because the discovery scan only
    walked paths declared in ``apm.yml`` deps + ``apm.lock.yaml``
    ``dependencies[]``. Local-bundle install intentionally does NOT mutate
    ``apm.yml`` (services.py:489-490), so the staged content was invisible
    and compile produced no ``AGENTS.md`` / ``GEMINI.md``.

    The fix derives bundle slugs from the lockfile's top-level
    ``local_deployed_files`` field (already written by
    ``local_bundle_handler.py:194-199``) and surfaces them to the discovery
    scan. This test exercises the full install -> compile pipeline for
    every compile-only target the bug affects.
    """

    OUTPUT_FILE_BY_TARGET: ClassVar[dict[str, str]] = {
        "opencode": "AGENTS.md",
        "codex": "AGENTS.md",
        "gemini": "GEMINI.md",
    }

    @pytest.mark.parametrize("target", ["opencode", "codex", "gemini"])
    def test_install_then_compile_produces_output_with_staged_instruction(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        target: str,
    ) -> None:
        """For every compile-only target, install a local bundle whose
        only payload is an instruction, then run ``apm compile`` and
        assert the target's output file is produced with the staged
        instruction content embedded.
        """
        from apm_cli.integration.targets import KNOWN_TARGETS

        # Bundle with a single distinctive instruction so we can assert
        # the body is present in the compiled output.
        marker = "PEP8-MARKER-issue-1363"
        files = {
            "instructions/style.instructions.md": (
                "---\n"
                "description: Style guide for the bundle\n"
                "applyTo: '**/*.py'\n"
                "---\n\n"
                f"# Style Guide\nFollow PEP8. {marker}\n"
            ),
        }
        bundle = _make_plugin_bundle(
            tmp_path / "src",
            plugin_id="bundle-1363",
            pack_target="all",
            files=files,
        )
        project = _make_project(tmp_path / "dst")
        # Pre-create the target's root_dir so auto-detect resolves to it
        # (mirrors a real project configured for that IDE).
        (project / KNOWN_TARGETS[target].root_dir).mkdir(parents=True, exist_ok=True)

        install_result = _invoke_install(project, str(bundle), monkeypatch=monkeypatch)
        assert install_result.exit_code == 0, (
            f"install failed for target={target}: {install_result.output!r}"
        )
        # Sanity: the staging path the fix relies on must exist on disk.
        staged = (
            project
            / "apm_modules"
            / "bundle-1363"
            / ".apm"
            / "instructions"
            / "style.instructions.md"
        )
        assert staged.is_file(), (
            f"local-bundle install did not stage at {staged} for target={target}"
        )

        # Now run `apm compile --target <target>` in the project dir.
        # Pin cwd explicitly rather than rely on a side-effect from
        # ``_invoke_install`` (which monkeypatch.chdir'd into the
        # project): future refactors of the install helper must not
        # silently break this E2E.
        monkeypatch.chdir(project)
        runner = CliRunner()
        compile_result = runner.invoke(
            cli,
            ["compile", "--target", target],
            catch_exceptions=False,
        )
        assert compile_result.exit_code == 0, (
            f"compile failed for target={target}: {compile_result.output!r}"
        )

        # The target's compile output file must exist AND contain the
        # marker from the staged instruction. This is the regression
        # signal: before the fix, the output file was not produced at
        # all ("Compilation completed but produced no output files").
        out_name = self.OUTPUT_FILE_BY_TARGET[target]
        out_path = project / out_name
        assert out_path.is_file(), (
            f"compile did not produce {out_name} for target={target}; "
            f"output: {compile_result.output!r}"
        )
        body = out_path.read_text(encoding="utf-8")
        # For gemini, GEMINI.md is a thin pointer to AGENTS.md
        # (``@./AGENTS.md``), so the staged content lands in AGENTS.md
        # itself. Walk that pointer when present.
        if target == "gemini" and "@./AGENTS.md" in body:
            body = (project / "AGENTS.md").read_text(encoding="utf-8")
        assert marker in body, (
            f"compile did not include staged instruction marker in {out_name} "
            f"for target={target}; body head: {body[:400]!r}"
        )


class TestClaudeBundleFolderPolicy:
    """#6823: a Claude bundle folder installed for Claude stays on the local-bundle route,
    whose bundle admission owner judges it before anything is written: org policy over the
    packages it records and require_hashes refuse it, and --root reads it from the source
    root, so its integrity is checked there."""

    @staticmethod
    def _install_under(policy, project: Path, bundle: Path, monkeypatch: pytest.MonkeyPatch):
        from apm_cli.policy.discovery import PolicyFetchResult

        def discover_policy(project_root: Path, **_kwargs) -> PolicyFetchResult:
            if project_root == project.resolve():
                return PolicyFetchResult(policy=policy, source="test", outcome="found")
            return PolicyFetchResult(policy=None, source="", outcome="absent")

        with (
            patch(
                "apm_cli.policy.discovery.discover_policy_with_chain", side_effect=discover_policy
            ),
            patch(
                "apm_cli.policy.install_preflight.discover_policy_with_chain",
                side_effect=discover_policy,
            ),
        ):
            return _invoke_install(
                project, str(bundle), "--target", "claude", monkeypatch=monkeypatch
            )

    def test_a_lockless_folder_is_refused_when_policy_requires_hashes(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from apm_cli.policy.schema import ApmPolicy, IntegrityPolicy, SecurityPolicy

        bundle = _make_plugin_bundle(tmp_path / "source", include_lockfile=False)
        project = _make_project(tmp_path / "consumer", targets=["claude"])
        before = (project / "apm.yml").read_bytes()
        policy = ApmPolicy(security=SecurityPolicy(integrity=IntegrityPolicy(require_hashes=True)))

        result = self._install_under(policy, project, bundle, monkeypatch)

        assert result.exit_code == 1, result.output
        assert "requires integrity hashes" in result.output
        assert (project / "apm.yml").read_bytes() == before
        assert not (project / ".claude").exists()

    def test_a_folder_recording_a_denied_package_is_refused(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from apm_cli.policy.schema import ApmPolicy, DependencyPolicy

        bundle = _make_plugin_bundle(tmp_path / "source")  # its lock records owner/test-plugin
        project = _make_project(tmp_path / "consumer", targets=["claude"])
        before = (project / "apm.yml").read_bytes()
        policy = ApmPolicy(enforcement="block", dependencies=DependencyPolicy(deny=("owner/*",)))

        result = self._install_under(policy, project, bundle, monkeypatch)

        assert result.exit_code == 1, result.output
        assert "owner/test-plugin" in result.output
        assert (project / "apm.yml").read_bytes() == before
        assert not (project / ".claude").exists()

    def test_root_reads_a_relative_bundle_from_the_source_root_and_checks_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """--root deploys elsewhere, but ./dist/bundle names the source root's folder,
        so the bundle is detected there and its integrity is checked before hand-off."""
        project = _make_project(tmp_path / "consumer", targets=["claude"])
        bundle = _make_plugin_bundle(project / "dist")
        (bundle / "skills" / "coding" / "SKILL.md").write_text("# tampered\n", encoding="utf-8")
        before = (project / "apm.yml").read_bytes()

        result = _invoke_install(
            project,
            "./dist/bundle",
            "--root",
            "out",
            "--target",
            "claude",
            "--no-policy",
            monkeypatch=monkeypatch,
        )

        assert result.exit_code == 1, result.output
        assert "integrity" in result.output.lower(), result.output
        assert (project / "apm.yml").read_bytes() == before
