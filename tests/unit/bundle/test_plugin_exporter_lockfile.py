"""Unit tests asserting lockfile + pack metadata in plugin export output.

Tests that ``plugin_exporter.export_plugin_bundle()`` produces bundles with:
- ``apm.lock.yaml`` present at bundle root
- ``pack.target`` populated with the effective target(s)
- ``pack.bundle_files`` populated with SHA-256 hashes matching actual files

These tests will FAIL until the production changes to ``plugin_exporter.py``
(Change 1 from the design doc) are implemented.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
import yaml

from apm_cli.bundle.plugin_exporter import export_plugin_bundle
from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.utils.content_hash import compute_file_hash

pytestmark = pytest.mark.component

# ---------------------------------------------------------------------------
# Helpers (reuse patterns from test_plugin_exporter.py)
# ---------------------------------------------------------------------------


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    h.update(path.read_bytes())
    return h.hexdigest()


def _write_apm_yml(
    project: Path,
    *,
    name: str = "test-pkg",
    version: str = "1.0.0",
    deps: dict | None = None,
) -> Path:
    data: dict = {"name": name, "version": version}
    if deps:
        data["dependencies"] = deps
    path = project / "apm.yml"
    path.write_text(yaml.dump(data), encoding="utf-8")
    return path


def _write_lockfile(
    project: Path,
    deps: list[LockedDependency] | None = None,
) -> Path:
    lockfile = LockFile()
    for d in deps or []:
        lockfile.add_dependency(d)
    lockfile.write(project / "apm.lock.yaml")
    return project / "apm.lock.yaml"


def _setup_project_with_skill(tmp_path: Path, *, target: str = "copilot") -> Path:
    """Create a minimal project with one skill for packing."""
    project = tmp_path / "project"
    project.mkdir()

    _write_apm_yml(
        project,
        deps={"owner/test-skill": "main"},
    )

    # Simulate installed skill
    skill_dir = project / ".apm" / "skills" / "coding"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("# Coding\nA skill.", encoding="utf-8")

    # Agent
    agent_dir = project / ".apm" / "agents"
    agent_dir.mkdir(parents=True)
    (agent_dir / "reviewer.md").write_text("# Reviewer", encoding="utf-8")

    # Create deployed files in target tree for lockfile
    gh_skill = project / ".github" / "skills" / "coding"
    gh_skill.mkdir(parents=True)
    (gh_skill / "SKILL.md").write_text("# Coding\nA skill.", encoding="utf-8")

    dep = LockedDependency(
        repo_url="owner/test-skill",
        resolved_commit="abc123",
        deployed_files=[
            ".github/skills/coding/SKILL.md",
        ],
        deployed_file_hashes={
            # Mirror how `apm install` records hashes (compute_file_hash ->
            # "sha256:<hex>"), so attested-hash verification at pack time
            # accepts the untouched deployed file.
            ".github/skills/coding/SKILL.md": compute_file_hash(gh_skill / "SKILL.md"),
        },
    )
    _write_lockfile(project, [dep])

    return project


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestPluginExportIncludesLockfile:
    """Assert that plugin bundles include apm.lock.yaml after Change 1."""

    def test_plugin_export_includes_lockfile(self, tmp_path: Path) -> None:
        """apm.lock.yaml MUST be present at bundle root."""
        project = _setup_project_with_skill(tmp_path)
        output = tmp_path / "output"
        output.mkdir()

        result = export_plugin_bundle(
            project_root=project,
            output_dir=output,
            target="copilot",
        )

        bundle_root = result.bundle_path
        lockfile_path = bundle_root / "apm.lock.yaml"

        # This assertion will FAIL until plugin_exporter.py is changed
        # to include apm.lock.yaml in plugin bundles.
        assert lockfile_path.exists(), (
            "apm.lock.yaml not found in plugin bundle output. "
            "Change 1 (include lockfile in plugin bundles) not yet implemented."
        )

    def test_plugin_export_lockfile_has_pack_target(self, tmp_path: Path) -> None:
        """pack.target must be populated with the effective target."""
        project = _setup_project_with_skill(tmp_path)
        output = tmp_path / "output"
        output.mkdir()

        result = export_plugin_bundle(
            project_root=project,
            output_dir=output,
            target="copilot",
        )

        bundle_root = result.bundle_path
        lockfile_path = bundle_root / "apm.lock.yaml"

        if not lockfile_path.exists():
            pytest.skip("apm.lock.yaml not in bundle -- Change 1 not implemented")

        lock_data = yaml.safe_load(lockfile_path.read_text(encoding="utf-8"))
        assert "pack" in lock_data, "pack: section missing from bundle lockfile"
        assert "target" in lock_data["pack"], "pack.target missing"
        assert lock_data["pack"]["target"] == "copilot"

    def test_plugin_export_lockfile_multi_target(self, tmp_path: Path) -> None:
        """IM11: when packing for multiple targets, ``pack.target`` must
        be a comma-joined STRING (per ``lockfile_enrichment.py:175``).
        Regression guard: any change to dict/list serialisation here would
        break ``check_target_mismatch`` and the bundle-format contract."""
        project = _setup_project_with_skill(tmp_path)
        # Make sure both target trees exist with deployed files so the
        # exporter can include them in either output mode.
        for tgt_root in (".github", ".claude"):
            d = project / tgt_root / "skills" / "coding"
            d.mkdir(parents=True, exist_ok=True)
            (d / "SKILL.md").write_text("# Coding\nA skill.", encoding="utf-8")

        output = tmp_path / "output"
        output.mkdir()

        result = export_plugin_bundle(
            project_root=project,
            output_dir=output,
            target="copilot,claude",
        )
        lockfile_path = result.bundle_path / "apm.lock.yaml"
        if not lockfile_path.exists():
            pytest.skip("apm.lock.yaml not in bundle")

        lock_data = yaml.safe_load(lockfile_path.read_text(encoding="utf-8"))
        target = lock_data.get("pack", {}).get("target")
        assert isinstance(target, str), (
            f"pack.target must be a string (comma-joined), got {type(target).__name__}: {target!r}"
        )
        # Order is canonical via lockfile_enrichment.py:175 (input order
        # preserved when caller supplies a comma-joined string).
        parts = [p.strip() for p in target.split(",")]
        assert "copilot" in parts and "claude" in parts, (
            f"Multi-target string missing expected parts: {target!r}"
        )

    def test_plugin_export_lockfile_has_bundle_files(self, tmp_path: Path) -> None:
        """pack.bundle_files must map bundle-relative paths to SHA-256 hashes
        matching the actual file contents in the bundle."""
        project = _setup_project_with_skill(tmp_path)
        output = tmp_path / "output"
        output.mkdir()

        result = export_plugin_bundle(
            project_root=project,
            output_dir=output,
            target="copilot",
        )

        bundle_root = result.bundle_path
        lockfile_path = bundle_root / "apm.lock.yaml"

        if not lockfile_path.exists():
            pytest.skip("apm.lock.yaml not in bundle -- Change 1 not implemented")

        lock_data = yaml.safe_load(lockfile_path.read_text(encoding="utf-8"))
        pack = lock_data.get("pack", {})

        # bundle_files section must exist
        assert "bundle_files" in pack, (
            "pack.bundle_files missing from bundle lockfile. "
            "Bundle file manifest not yet implemented."
        )

        bundle_files = pack["bundle_files"]
        assert len(bundle_files) > 0, "bundle_files is empty"

        # Every listed file must exist and hash must match
        for rel_path, expected_hash in bundle_files.items():
            file_path = bundle_root / rel_path
            assert file_path.exists(), f"Bundle file listed but missing: {rel_path}"
            actual_hash = _sha256_file(file_path)
            assert actual_hash == expected_hash, (
                f"Hash mismatch for {rel_path}: "
                f"expected {expected_hash[:12]}..., got {actual_hash[:12]}..."
            )


class TestPluginExportWithoutProjectLockfile:
    """Issue #3846: no project apm.lock.yaml must still yield an integrity manifest."""

    def _setup_local_only_project(self, tmp_path: Path) -> Path:
        project = tmp_path / "project"
        project.mkdir()
        (project / "apm.yml").write_text(
            "name: local-only\nversion: 1.0.0\ndependencies: {}\n", encoding="utf-8"
        )
        skill_dir = project / ".apm" / "skills" / "foo"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text(
            "---\nname: foo\ndescription: Foo.\n---\n# Foo\n", encoding="utf-8"
        )
        return project

    def test_bundle_embeds_lockfile_with_bundle_files(self, tmp_path: Path) -> None:
        from apm_cli.bundle.local_bundle import verify_bundle_integrity

        project = self._setup_local_only_project(tmp_path)

        result = export_plugin_bundle(project_root=project, output_dir=tmp_path / "build")

        bundle_lock = result.bundle_path / "apm.lock.yaml"
        assert bundle_lock.is_file()
        lock_data = yaml.safe_load(bundle_lock.read_text(encoding="utf-8"))
        assert lock_data["dependencies"] == []
        bundle_files = lock_data["pack"]["bundle_files"]
        assert set(bundle_files) == {"plugin.json", "skills/foo/SKILL.md"}
        assert verify_bundle_integrity(result.bundle_path, lock_data) == []
        # The synthesized lockfile lives only in the bundle.
        assert not (project / "apm.lock.yaml").exists()

        (result.bundle_path / "skills" / "foo" / "SKILL.md").write_text(
            "tampered", encoding="utf-8"
        )
        errors = verify_bundle_integrity(result.bundle_path, lock_data)
        assert any("skills/foo/SKILL.md" in err for err in errors)


def test_plugin_pack_carries_lsp_servers_in_bundle_lsp_json(tmp_path: Path, capsys) -> None:
    """RA-034: the Claude plugin bundle's .lsp.json carries every complete LSP server.

    Sources are apm.yml dependencies.lsp, the lockfile and a root .lsp.json
    (which wins a name collision). The bundle file passes the checks plugin
    admission and bundle install apply; only incomplete servers are named.
    """
    import json

    from apm_cli.claude_plugins.admission import _unsupported_capability
    from apm_cli.deps.plugin_parser import _extract_lsp_servers, lsp_servers_to_apm_deps
    from apm_cli.install.local_bundle_handler import _parse_bundle_lsp_servers
    from apm_cli.models.dependency.lsp import LSPDependency

    project = _setup_project_with_skill(tmp_path)
    _write_apm_yml(
        project,
        deps={
            "lsp": [
                {
                    "name": "pyright",
                    "command": "pyright-langserver",
                    "extensionToLanguage": {".py": "python"},
                }
            ]
        },
    )
    lock = LockFile.read(project / "apm.lock.yaml") or LockFile()
    lock.lsp_servers = ["gopls", "orphan"]
    lock.lsp_configs = {
        "gopls": {
            "name": "gopls",
            "command": "gopls",
            "args": ["serve"],
            "extensionToLanguage": {".go": "go"},
        }
    }
    lock.write(project / "apm.lock.yaml")
    (project / ".lsp.json").write_text(
        json.dumps(
            {
                "lspServers": {
                    "pyright": {
                        "command": "pyright-langserver",
                        "args": ["--stdio"],
                        "extensionToLanguage": {".py": "python"},
                    },
                    "rust-analyzer": {
                        "command": "rust-analyzer",
                        "fileExtensions": {".rs": "rust"},
                    },
                    "broken": {"command": "broken-ls"},
                }
            }
        ),
        encoding="utf-8",
    )

    result = export_plugin_bundle(project, tmp_path / "out")

    output = " ".join(capsys.readouterr().out.split())
    assert (
        "LSP servers without a complete config (command and extensionToLanguage) are not "
        "packed: broken, orphan. Add both fields to each one in apm.yml dependencies.lsp "
        "or .lsp.json, then pack again."
    ) in output
    assert ".lsp.json" in result.files
    bundle_lsp = json.loads((result.bundle_path / ".lsp.json").read_text(encoding="utf-8"))
    assert bundle_lsp == {
        "gopls": {"command": "gopls", "args": ["serve"], "extensionToLanguage": {".go": "go"}},
        "pyright": {
            "command": "pyright-langserver",
            "args": ["--stdio"],
            "extensionToLanguage": {".py": "python"},
        },
        "rust-analyzer": {"command": "rust-analyzer", "extensionToLanguage": {".rs": "rust"}},
    }

    manifest = json.loads((result.bundle_path / "plugin.json").read_text(encoding="utf-8"))
    assert _unsupported_capability(result.bundle_path, manifest) is None
    discovered = _extract_lsp_servers(result.bundle_path, manifest)
    admitted = [
        LSPDependency.from_dict(spec)
        for spec in lsp_servers_to_apm_deps(discovered, result.bundle_path)
    ]
    assert {dep.name: dep.to_lsp_json_entry() for dep in admitted} == bundle_lsp
    installed = _parse_bundle_lsp_servers(result.bundle_path)
    assert {dep.name: dep.to_lsp_json_entry() for dep in installed} == bundle_lsp


def test_plugin_pack_without_lsp_warns_nothing_about_lsp(tmp_path: Path, capsys) -> None:
    project = _setup_project_with_skill(tmp_path)

    result = export_plugin_bundle(project, tmp_path / "out")

    assert "LSP" not in capsys.readouterr().out
    assert ".lsp.json" not in result.files
    assert not (result.bundle_path / ".lsp.json").exists()


@pytest.mark.parametrize(
    ("deployed", "native", "gap", "named"),
    [
        # A plugin deployed whole is attested by its native_plugin record (#5253).
        ((), True, False, True),
        # Loose files recorded beside the record pack through deployed_files, so the
        # cache is never consulted and the root is not named as left out.
        ((".claude/skills/demo/SKILL.md",), True, True, False),
        # No record and no deployed files: a stale or partial install, refused.
        ((), False, True, False),
    ],
)
def test_a_whole_native_plugin_is_named_not_a_provenance_gap(
    tmp_path: Path, capsys, deployed, native, gap, named
) -> None:
    from apm_cli.bundle.plugin_exporter import (
        _cache_would_contribute_primitives,
        _warn_unpacked_dependency_config,
    )
    from apm_cli.native_plugins.record import NativePluginRecord

    cache = tmp_path / "cache"
    (cache / ".apm" / "skills" / "demo").mkdir(parents=True)
    (cache / ".apm" / "skills" / "demo" / "SKILL.md").write_text("# demo\n")
    record = NativePluginRecord("demo", "sha256:" + "0" * 64, "apm-p-0", "./.agents/plugins")
    dep = LockedDependency(
        repo_url="org/demo", deployed_files=list(deployed), native_plugin=record if native else None
    )

    assert _cache_would_contribute_primitives(cache, dep) is gap
    _warn_unpacked_dependency_config(dep, cache, [])
    printed = " ".join(capsys.readouterr().out.split())

    line = "[!] dependency org/demo: the native plugin deployed whole under .agents/plugins/demo"
    assert (line in printed) is named, printed


@pytest.mark.parametrize(
    ("read_only", "migrated"),
    [(False, True), (True, False)],
    ids=["default-migrates", "read-only-keeps"],
)
def test_read_only_lockfile_only_suppresses_the_legacy_rename(
    tmp_path: Path, read_only: bool, migrated: bool
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    _write_apm_yml(project)
    legacy = project / "apm.lock"
    legacy.write_text('lockfile_version: "1"\ndependencies: []\n', encoding="utf-8")

    export_plugin_bundle(project, tmp_path / "out", read_only_lockfile=read_only)

    assert (project / "apm.lock.yaml").exists() is migrated
    assert legacy.exists() is not migrated
