"""Unit tests for content scanning during bundle unpack."""

import os  # noqa: F401
import shutil
import sys
from pathlib import Path
from typing import Union  # noqa: F401

import pytest

from apm_cli.bundle.unpacker import UnpackResult  # noqa: F401
from apm_cli.deps.lockfile import LockedDependency, LockFile
from tests.utils.unpack_admission import unpack_bundle


def _build_bundle_dir(tmp_path: Path, deployed_files: dict[str, str | bytes]) -> Path:
    """Create a bundle directory with a lockfile and file contents.

    Args:
        tmp_path: pytest tmp_path fixture.
        deployed_files: Mapping of relative path → file content.
    """
    bundle = tmp_path / "bundle" / "test-pkg-1.0.0"
    bundle.mkdir(parents=True)

    file_paths: list[str] = []
    for fpath, content in deployed_files.items():
        full = bundle / fpath
        full.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            full.write_bytes(content)
        else:
            full.write_text(content, encoding="utf-8")
        file_paths.append(fpath)

    lockfile = LockFile()
    dep = LockedDependency(
        repo_url="owner/repo",
        resolved_commit="abc123",
        deployed_files=file_paths,
    )
    lockfile.add_dependency(dep)
    lockfile.write(bundle / "apm.lock.yaml")
    return bundle


class TestUnpackSecurity:
    """Content scanning gate for apm unpack."""

    def test_unpack_clean_bundle(self, tmp_path):
        """Bundle with no findings unpacks normally."""
        bundle = _build_bundle_dir(
            tmp_path,
            {
                ".github/prompts/hello.md": "# Hello\nClean ASCII content.\n",
                ".github/instructions/guide.md": "Follow these steps.\n",
            },
        )
        output = tmp_path / "target"
        output.mkdir()

        result = unpack_bundle(bundle, output_dir=output)

        assert len(result.files) == 2
        assert result.security_warnings == 0
        assert result.security_critical == 0
        assert (output / ".github/prompts/hello.md").exists()

    def test_unpack_critical_blocks(self, tmp_path):
        """Bundle with critical hidden characters raises ValueError."""
        # U+E0001 is a Unicode tag character (critical)
        malicious = "Innocent text \U000e0001 hidden tag"
        bundle = _build_bundle_dir(
            tmp_path,
            {
                ".github/prompts/bad.md": malicious,
            },
        )
        output = tmp_path / "target"
        output.mkdir()

        with pytest.raises(ValueError, match="Blocked.*critical hidden characters"):  # noqa: RUF043
            unpack_bundle(bundle, output_dir=output)

        # File must NOT have been deployed
        assert not (output / ".github/prompts/bad.md").exists()

    def test_unpack_critical_force_allows(self, tmp_path):
        """Bundle with critical findings + force=True still deploys."""
        malicious = "Text with \U000e0001 tag character"
        bundle = _build_bundle_dir(
            tmp_path,
            {
                ".github/prompts/bad.md": malicious,
            },
        )
        output = tmp_path / "target"
        output.mkdir()

        result = unpack_bundle(bundle, output_dir=output, force=True)

        assert len(result.files) == 1
        assert result.security_critical > 0
        assert (output / ".github/prompts/bad.md").exists()

    def test_unpack_warning_allows(self, tmp_path):
        """Bundle with warning-level findings deploys with count in result."""
        # U+200B is a zero-width space (warning)
        content = "Text with \u200b zero-width space"
        bundle = _build_bundle_dir(
            tmp_path,
            {
                ".github/prompts/warn.md": content,
            },
        )
        output = tmp_path / "target"
        output.mkdir()

        result = unpack_bundle(bundle, output_dir=output)

        assert len(result.files) == 1
        assert result.security_warnings > 0
        assert result.security_critical == 0
        assert (output / ".github/prompts/warn.md").exists()

    def test_unpack_skips_symlinks(self, tmp_path):
        """Symlinked files in the bundle are not scanned."""
        bundle = _build_bundle_dir(
            tmp_path,
            {
                ".github/prompts/real.md": "Clean content\n",
            },
        )
        # Create a symlink inside the bundle pointing to a file with critical content
        malicious_target = tmp_path / "outside.md"
        malicious_target.write_text("Text with \U000e0001 tag", encoding="utf-8")
        link = bundle / ".github/prompts/linked.md"
        try:
            link.symlink_to(malicious_target)
        except OSError:
            pytest.skip("Platform does not support symlinks")

        # Add the symlink to the lockfile so unpacker tries to process it
        lockfile = LockFile.read(bundle / "apm.lock.yaml")
        dep = lockfile.get_all_dependencies()[0]
        dep.deployed_files.append(".github/prompts/linked.md")
        lockfile.write(bundle / "apm.lock.yaml")

        output = tmp_path / "target"
        output.mkdir()

        # Should not raise — symlinks are skipped during scanning
        result = unpack_bundle(bundle, output_dir=output)
        assert result.security_critical == 0
        # Symlinked file must NOT be deployed
        assert not (output / ".github/prompts/linked.md").exists()

    def test_unpack_binary_files_skip(self, tmp_path):
        """Binary files don't cause scan errors."""
        # Random bytes that will fail UTF-8 decode
        binary_data = bytes(range(256))
        bundle = _build_bundle_dir(
            tmp_path,
            {
                ".github/prompts/clean.md": "Normal text\n",
                ".github/data/image.bin": binary_data,
            },
        )
        output = tmp_path / "target"
        output.mkdir()

        result = unpack_bundle(bundle, output_dir=output)

        assert len(result.files) == 2
        assert result.security_warnings == 0
        assert result.security_critical == 0


class TestUnpackDestinationContainment:
    """Bundle files land only under managed integration directories."""

    def test_unmanaged_destination_refused_before_any_write(self, tmp_path):
        bundle = _build_bundle_dir(
            tmp_path,
            {".github/prompts/p.prompt.md": "body\n", ".git/config.d": "[core]\n"},
        )
        output = tmp_path / "project"
        output.mkdir()

        with pytest.raises(ValueError, match="outside managed integration directories"):
            unpack_bundle(bundle, output)

        assert not any(output.rglob("*"))

    def test_listed_vcs_metadata_is_never_unpacked(self, tmp_path):
        """A bundle listing .git files under a managed directory unpacks only the skill (#6016)."""
        bundle = _build_bundle_dir(
            tmp_path,
            {
                ".claude/skills/s/SKILL.md": "---\nname: s\n---\n",
                ".claude/skills/s/.git/config": "[remote]\n",
                ".claude/skills/s/.GIT/HEAD": "ref\n",
            },
        )
        output = tmp_path / "fresh"
        output.mkdir()

        unpack_bundle(bundle, output)

        written = sorted(p.relative_to(output).as_posix() for p in output.rglob("*") if p.is_file())
        assert written == [".claude/skills/s/SKILL.md"]

    @pytest.mark.parametrize(
        "unportable",
        [
            ".github/instructions/a. /x.md",
            ".github/instructions/x.md:y",
            ".github/instructions/aux.md",
        ],
        ids=["trailing-space-segment", "colon", "device-name"],
    )
    def test_unportable_lockfile_names_refused_before_any_write(self, tmp_path, unportable):
        bundle = _build_bundle_dir(tmp_path, {".github/instructions/ok.md": "ok\n"})
        lockfile = LockFile()
        lockfile.add_dependency(
            LockedDependency(
                repo_url="owner/repo",
                resolved_commit="abc123",
                deployed_files=[".github/instructions/ok.md", unportable],
            )
        )
        lockfile.write(bundle / "apm.lock.yaml")
        output = tmp_path / "project"
        (output / ".github" / "instructions").mkdir(parents=True)
        (output / ".github" / "instructions" / "mine.md").write_bytes(b"mine\n")
        tree = sorted(output.rglob("*"))
        before = {p: p.read_bytes() for p in tree if p.is_file()}

        with pytest.raises(ValueError, match="unsafe path"):
            unpack_bundle(bundle, output, skip_verify=True)

        assert sorted(output.rglob("*")) == tree
        assert {p: p.read_bytes() for p in tree if p.is_file()} == before

    @pytest.mark.skipif(sys.platform == "win32", reason="Windows cannot hold such a name")
    def test_unportable_name_inside_a_directory_entry_is_refused(self, tmp_path):
        bundle = _build_bundle_dir(
            tmp_path,
            {".agents/skills/review/SKILL.md": "x\n", ".agents/skills/review/aux.md": "x\n"},
        )
        lockfile = LockFile()
        lockfile.add_dependency(
            LockedDependency(
                repo_url="owner/repo",
                resolved_commit="abc123",
                deployed_files=[".agents/skills/review"],
            )
        )
        lockfile.write(bundle / "apm.lock.yaml")
        output = tmp_path / "project"
        output.mkdir()

        with pytest.raises(ValueError, match="unsafe path"):
            unpack_bundle(bundle, output)

        assert not any(output.rglob("*"))

    def test_linked_bundle_directory_is_not_read(self, tmp_path):
        bundle = _build_bundle_dir(
            tmp_path,
            {".github/prompts/p.prompt.md": "body\n", ".claude/notes.md": "inside\n"},
        )
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "notes.md").write_text("outside\n", encoding="utf-8")
        shutil.rmtree(bundle / ".claude")
        try:
            (bundle / ".claude").symlink_to(outside, target_is_directory=True)
        except OSError:
            pytest.skip("directory symlinks are unavailable")
        output = tmp_path / "project"
        output.mkdir()

        result = unpack_bundle(bundle, output)

        assert result.skipped_count == 1
        assert (output / ".github/prompts/p.prompt.md").is_file()
        assert not (output / ".claude/notes.md").exists()

    def test_directory_entry_does_not_merge_through_linked_destination(self, tmp_path):
        bundle = _build_bundle_dir(tmp_path, {".agents/skills/review/refs/a.md": "body\n"})
        lockfile = LockFile.read(bundle / "apm.lock.yaml")
        lockfile.dependencies.clear()
        lockfile.add_dependency(
            LockedDependency(
                repo_url="owner/repo",
                resolved_commit="abc123",
                deployed_files=[".agents/skills/review"],
            )
        )
        lockfile.write(bundle / "apm.lock.yaml")
        outside = tmp_path / "outside"
        outside.mkdir()
        output = tmp_path / "project"
        (output / ".agents/skills/review").mkdir(parents=True)
        try:
            (output / ".agents/skills/review/refs").symlink_to(outside, target_is_directory=True)
        except OSError:
            pytest.skip("directory symlinks are unavailable")

        with pytest.raises(ValueError, match="symlinked path in the output directory"):
            unpack_bundle(bundle, output)

        assert not any(outside.iterdir())

    def test_empty_directory_entry_does_not_merge_through_linked_destination(self, tmp_path):
        bundle = _build_bundle_dir(tmp_path, {".agents/skills/review/SKILL.md": "body\n"})
        (bundle / ".agents/skills/review/refs").mkdir()
        lockfile = LockFile.read(bundle / "apm.lock.yaml")
        lockfile.dependencies.clear()
        lockfile.add_dependency(
            LockedDependency(
                repo_url="owner/repo",
                resolved_commit="abc123",
                deployed_files=[".agents/skills/review"],
            )
        )
        lockfile.write(bundle / "apm.lock.yaml")
        outside = tmp_path / "outside"
        outside.mkdir()
        output = tmp_path / "project"
        (output / ".agents/skills/review").mkdir(parents=True)
        try:
            (output / ".agents/skills/review/refs").symlink_to(outside, target_is_directory=True)
        except OSError:
            pytest.skip("directory symlinks are unavailable")
        before = outside.stat().st_mode

        with pytest.raises(ValueError, match="symlinked path in the output directory"):
            unpack_bundle(bundle, output)

        assert outside.stat().st_mode == before
        assert not (output / ".agents/skills/review/SKILL.md").exists()
