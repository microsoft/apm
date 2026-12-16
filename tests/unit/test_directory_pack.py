"""Directory output preserves source files and refuses unrelated collisions."""

import json
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import pytest

from apm_cli.bundle.packer import pack_bundle

pytestmark = [pytest.mark.component, pytest.mark.promise("P-LAW-ownership.preserve_unowned")]


def _project(tmp_path: Path) -> Path:
    """Create a local-only package with one skill and no dependency fetches."""
    project = tmp_path / "project"
    project.mkdir()
    (project / "apm.yml").write_text(
        "name: review-tools\nversion: 1.0.0\ndescription: Review tools.\n"
        "license: MIT\ndependencies: {}\n",
        encoding="utf-8",
    )
    skill = project / ".apm/skills/review/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: review\ndescription: Review.\n---\nReview.\n", encoding="utf-8")
    return project


def _files(root: Path) -> dict[str, bytes]:
    """Capture file contents so refusal checks observe every durable write."""
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_directory_output_matches_plugin_contents(tmp_path: Path) -> None:
    project = _project(tmp_path)
    (project / ".mcp.json").write_text(
        json.dumps({"mcpServers": {"local": {"command": "local-server"}}}), encoding="utf-8"
    )
    # Freeze only the pack timestamp: all emitted bytes must otherwise agree.
    with patch("apm_cli.bundle.lockfile_enrichment.datetime") as clock:
        clock.now.return_value = datetime(2026, 1, 1, tzinfo=UTC)
        plugin = pack_bundle(project, tmp_path / "plugin", fmt="plugin")
        direct = pack_bundle(project, tmp_path / "direct", fmt="directory")
    assert direct.bundle_path == tmp_path / "direct"
    assert _files(direct.bundle_path) == _files(plugin.bundle_path)
    assert (direct.bundle_path / "plugin.json").is_file()
    assert (direct.bundle_path / "apm.lock.yaml").is_file()
    assert (
        json.loads((direct.bundle_path / ".mcp.json").read_text())["mcpServers"]["local"]["command"]
        == "local-server"
    )


def test_directory_output_preserves_in_place_sources(tmp_path: Path) -> None:
    project = _project(tmp_path)
    before = _files(project)
    result = pack_bundle(project, project, fmt="directory")
    assert result.bundle_path == project
    for relative, content in before.items():
        assert (project / relative).read_bytes() == content
    assert (project / "plugin.json").is_file()
    assert (project / "skills/review/SKILL.md").is_file()


@pytest.mark.parametrize("relative", ["plugin.json", "skills/review/SKILL.md", "apm.lock.yaml"])
def test_directory_output_refuses_unrelated_files_before_writing(
    tmp_path: Path, relative: str
) -> None:
    project = _project(tmp_path)
    output = tmp_path / "output"
    collision = output / relative
    collision.parent.mkdir(parents=True)
    collision.write_text("User-owned content.\n", encoding="utf-8")
    before = _files(output)
    with pytest.raises(ValueError, match="overwrite"):
        pack_bundle(project, output, fmt="directory", force=True)
    assert _files(output) == before


def test_directory_output_replaces_unchanged_generated_files(tmp_path: Path) -> None:
    project = _project(tmp_path)
    output = tmp_path / "output"
    pack_bundle(project, output, fmt="directory")
    (output / "notes.txt").write_text("Keep me.\n", encoding="utf-8")
    skill = project / ".apm/skills/review/SKILL.md"
    skill.write_text("---\nname: review\ndescription: Review.\n---\nUpdated.\n", encoding="utf-8")
    pack_bundle(project, output, fmt="directory")
    assert (output / "skills/review/SKILL.md").read_bytes() == skill.read_bytes()
    assert (output / "notes.txt").read_text(encoding="utf-8") == "Keep me.\n"


def test_directory_dry_run_does_not_create_output(tmp_path: Path) -> None:
    project = _project(tmp_path)
    output = tmp_path / "output"
    result = pack_bundle(project, output, fmt="directory", dry_run=True)
    assert result.bundle_path == output
    assert not output.exists()


def test_directory_output_refuses_edited_generated_files(tmp_path: Path) -> None:
    project = _project(tmp_path)
    output = tmp_path / "output"
    pack_bundle(project, output, fmt="directory")
    (output / "skills/review/SKILL.md").write_text("Edited by user.\n", encoding="utf-8")
    before = _files(output)
    with pytest.raises(ValueError, match="modified generated"):
        pack_bundle(project, output, fmt="directory")
    assert _files(output) == before


def test_directory_output_does_not_delete_stale_files(tmp_path: Path) -> None:
    project = _project(tmp_path)
    output = tmp_path / "output"
    pack_bundle(project, output, fmt="directory")
    (output / "notes.txt").write_text("Keep me.\n", encoding="utf-8")
    (project / ".apm/skills/review/SKILL.md").unlink()
    pack_bundle(project, output, fmt="directory")
    assert (output / "skills/review/SKILL.md").exists()
    assert (output / "notes.txt").read_text(encoding="utf-8") == "Keep me.\n"


def test_directory_output_rejects_archive_without_writing(tmp_path: Path) -> None:
    project = _project(tmp_path)
    output = tmp_path / "output"
    with pytest.raises(ValueError, match="cannot be combined"):
        pack_bundle(project, output, fmt="directory", archive=True)
    assert not output.exists()


def test_directory_output_does_not_adopt_an_identical_unowned_file(tmp_path: Path) -> None:
    project = _project(tmp_path)
    output = tmp_path / "output"
    collision = output / "skills/review/SKILL.md"
    collision.parent.mkdir(parents=True)
    collision.write_bytes((project / ".apm/skills/review/SKILL.md").read_bytes())
    before = _files(output)
    with pytest.raises(ValueError, match="unrelated file"):
        pack_bundle(project, output, fmt="directory")
    assert _files(output) == before


def test_directory_output_preserves_native_source_primitives(tmp_path: Path) -> None:
    project = _project(tmp_path)
    (project / ".apm/skills").rename(project / "skills")
    (project / ".apm").rmdir()
    skill = project / "skills/review/SKILL.md"
    before = skill.read_bytes()
    pack_bundle(project, project, fmt="directory")
    assert skill.read_bytes() == before
    skill.write_bytes(before + b"Updated source.\n")
    pack_bundle(project, project, fmt="directory")
    assert skill.read_bytes() == before + b"Updated source.\n"
    skill.unlink()
    pack_bundle(project, project, fmt="directory")
    assert not skill.exists()


@pytest.mark.parametrize("remove_preflight", [False, True])
def test_directory_publication_architecture_guard(remove_preflight: bool) -> None:
    from scripts.architecture_linter.runner import run_selected_rules

    root = Path(__file__).resolve().parents[2]
    path = "src/apm_cli/bundle/directory_exporter.py"
    source = (root / path).read_text(encoding="utf-8")
    if remove_preflight:
        source = source.replace("    _publish(\n", "    bypass_publish(\n")
    report = run_selected_rules(
        root, ("marketplace-integrations-pack-directory",), source_overrides={path: source}
    )
    assert report.failures == ()
    assert bool(report.violations) is remove_preflight


def test_directory_dry_run_preserves_legacy_lockfile(tmp_path: Path) -> None:
    from apm_cli.deps.lockfile import LockFile

    project = _project(tmp_path)
    (project / "apm.lock").write_text(LockFile().to_yaml(), encoding="utf-8")
    before = _files(project)
    pack_bundle(project, project, fmt="directory", dry_run=True)
    assert _files(project) == before


def test_directory_repack_refreshes_generated_metadata(tmp_path: Path) -> None:
    project = _project(tmp_path)
    pack_bundle(project, project, fmt="directory")
    manifest = project / "apm.yml"
    manifest.write_text(
        manifest.read_text()
        .replace("review-tools", "updated-tools")
        .replace("Review tools.", "Updated."),
        encoding="utf-8",
    )
    pack_bundle(project, project, fmt="directory")
    generated = json.loads((project / "plugin.json").read_text())
    assert generated["name"] == "updated-tools"
    assert generated["description"] == "Updated."


def test_directory_in_place_keeps_install_provenance(tmp_path: Path) -> None:
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.utils.yaml_io import load_yaml

    project = _project(tmp_path)
    lock = LockFile(
        mcp_servers=["local"],
        mcp_configs={"local": {"command": "local-server"}},
        mcp_target_servers={"claude": ["local"]},
        lsp_servers=["typescript"],
        lsp_configs={"typescript": {"command": "typescript-language-server"}},
        local_deployed_files=[".claude/skills/review/SKILL.md"],
        local_deployed_file_hashes={".claude/skills/review/SKILL.md": "sha256:" + "a" * 64},
    )
    path = project / "apm.lock.yaml"
    path.write_text(lock.to_yaml(), encoding="utf-8")
    before = load_yaml(path)
    pack_bundle(project, project, fmt="directory")
    after = load_yaml(path)
    assert after.pop("pack")["bundle_files"]
    assert after == before


def test_directory_inventory_carries_verified_file_identity(tmp_path: Path) -> None:
    from apm_cli.bundle.directory_exporter import _previous_files
    from apm_cli.utils.atomic_io import lstat_identity

    project = _project(tmp_path)
    output = tmp_path / "output"
    pack_bundle(project, output, fmt="directory")
    identities = _previous_files(output, set())
    assert identities["skills/review/SKILL.md"] == lstat_identity(output / "skills/review/SKILL.md")


@pytest.mark.parametrize("operator", ["or", "and"])
def test_directory_source_read_only_keeps_dry_run_guard(operator: str) -> None:
    from scripts.architecture_linter.runner import run_selected_rules

    root = Path(__file__).resolve().parents[2]
    path = "src/apm_cli/bundle/plugin_exporter.py"
    original = (root / path).read_text(encoding="utf-8")
    changed = original.replace(
        "dry_run or source_read_only", f"dry_run {operator} source_read_only"
    )
    result = run_selected_rules(
        root, ("contracts-tooling-lockfile-read",), source_overrides={path: changed}
    )
    assert result.failures == ()
    assert bool(result.violations) is (operator == "and")
