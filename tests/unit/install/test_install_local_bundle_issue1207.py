"""Regression tests for issue #1207 -- local-bundle install routing.

Covers:

* D1: ``pack.target`` no longer hardcoded to ``"copilot"``; new bundles
  emit ``"all"`` (target-agnostic) when no ``--target`` is provided and
  no project target can be detected, while ``check_target_mismatch``
  treats ``"all"`` as universal coverage.
* D2.a: ``plugin.json`` (case-insensitive) is never deployed to consumer
  projects, regardless of which casing it appears under in the bundle
  manifest or filesystem.
* D2.b: ``instructions/*.md`` for compile-only targets (opencode, codex,
  gemini -- profiles without an ``instructions`` primitive) are staged
  under ``apm_modules/<slug>/.apm/instructions/`` so ``apm compile``
  picks them up, instead of being copied verbatim into ``<root>/
  instructions/`` where they would be invisible to those clients.
* D3: the local-bundle install path no longer prints
  ``"Install interrupted"`` on the success path.
"""

from __future__ import annotations

import hashlib
import json
import tarfile
import types
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from apm_cli.agent_plugins import AgentPluginDeploymentBoundaryError
from apm_cli.bundle.formats import BundleFormat
from apm_cli.install.services import integrate_local_bundle
from apm_cli.integration.targets import KNOWN_TARGETS

pytestmark = pytest.mark.component

# ---------------------------------------------------------------------------
# Minimal fixtures -- intentionally lighter than the air-gap E2E suite.
# ---------------------------------------------------------------------------


def _sha256(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _build_bundle(
    base: Path,
    *,
    plugin_id: str = "ai",
    pack_target: str | None = "all",
    files: dict[str, str] | None = None,
    plugin_json_name: str = "plugin.json",
) -> Path:
    bundle = base / "bundle"
    bundle.mkdir(parents=True, exist_ok=True)
    (bundle / plugin_json_name).write_text(
        json.dumps({"id": plugin_id, "name": plugin_id}), encoding="utf-8"
    )
    files = files or {}
    bundle_files: dict[str, str] = {}
    for rel, content in files.items():
        p = bundle / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content.encode("utf-8"))
        bundle_files[rel] = _sha256(content)
    # plugin.json is bundle metadata -- include in manifest so the install
    # primary loop exercises the case-insensitive skip branch.
    pj_path = bundle / plugin_json_name
    bundle_files[plugin_json_name] = hashlib.sha256(pj_path.read_bytes()).hexdigest()

    pack_meta: dict = {"format": "plugin", "bundle_files": bundle_files}
    if pack_target is not None:
        pack_meta["target"] = pack_target
    lock_data = {
        "pack": pack_meta,
        "dependencies": [
            {
                "repo_url": f"owner/{plugin_id}",
                "resolved_commit": "abc123",
                "deployed_files": list(files.keys()),
                "deployed_file_hashes": {k: bundle_files[k] for k in files},
            }
        ],
    }
    (bundle / "apm.lock.yaml").write_text(
        yaml.dump(lock_data, default_flow_style=False), encoding="utf-8"
    )
    return bundle


def _make_tarball(base: Path, bundle_dir: Path) -> Path:
    archive = base / f"{bundle_dir.name}.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(bundle_dir, arcname=bundle_dir.name)
    return archive


def _bundle_info(bundle_dir: Path, *, bundle_format: str = "claude-plugin"):
    """Synthetic ``LocalBundleInfo`` mirroring what the CLI seam produces."""
    lock = yaml.safe_load((bundle_dir / "apm.lock.yaml").read_text(encoding="utf-8"))
    return types.SimpleNamespace(
        source_dir=bundle_dir,
        lockfile=lock,
        package_id="ai",
        pack_targets=[lock.get("pack", {}).get("target", "all")],
        format=bundle_format,
        temp_dir=None,
    )


# ---------------------------------------------------------------------------
# D1: pack.target "all" -> no mismatch warning
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# D2.a: plugin.json never deployed (case-insensitive)
# ---------------------------------------------------------------------------


class TestPluginJsonNeverDeployed:
    @pytest.mark.parametrize("name", ["plugin.json", "Plugin.json", "PLUGIN.JSON"])
    def test_plugin_json_skipped_regardless_of_case(self, tmp_path: Path, name: str) -> None:
        bundle = _build_bundle(
            tmp_path,
            files={"agents/coder.md": "# Coder\n"},
            plugin_json_name=name,
        )
        project = tmp_path / "project"
        project.mkdir()
        bi = _bundle_info(bundle)
        target = KNOWN_TARGETS["copilot"]

        result = integrate_local_bundle(
            bi,
            project,
            targets=[target],
            force=False,
            dry_run=False,
            diagnostics=None,
            logger=None,
            scope=None,
            alias=None,
        )

        # plugin.json must never appear under the target's deploy root.
        for f in result["deployed_files"]:
            assert "plugin.json" not in Path(f).name.lower(), f"plugin.json deployed to {f}"
        # And the file must not exist on disk under any casing.
        for child in (project / target.root_dir).rglob("*"):
            assert child.name.lower() != "plugin.json", f"plugin.json materialised at {child}"


# ---------------------------------------------------------------------------
# D2: .mcp.json never deployed as a flat file
# ---------------------------------------------------------------------------


class TestMcpJsonNeverDeployed:
    @pytest.mark.parametrize("name", [".mcp.json", ".MCP.json", ".Mcp.Json"])
    def test_mcp_json_skipped_regardless_of_case(self, tmp_path: Path, name: str) -> None:
        # ``.mcp.json`` is wired via ``MCPIntegrator`` after the deploy
        # loop; it must never land as a flat file under the consumer's
        # target root.  Case-folding filesystems (HFS+, NTFS) make a
        # case-sensitive skip exploitable.
        bundle = _build_bundle(
            tmp_path,
            files={"agents/coder.md": "# Coder\n", name: '{"mcpServers": {}}'},
        )
        project = tmp_path / "project"
        project.mkdir()
        bi = _bundle_info(bundle)
        target = KNOWN_TARGETS["copilot"]

        result = integrate_local_bundle(
            bi,
            project,
            targets=[target],
            force=False,
            dry_run=False,
            diagnostics=None,
            logger=None,
            scope=None,
            alias=None,
        )

        for f in result["deployed_files"]:
            assert Path(f).name.lower() != ".mcp.json", f".mcp.json deployed as flat file to {f}"
        for child in (project / target.root_dir).rglob("*"):
            assert child.name.lower() != ".mcp.json", f".mcp.json materialised at {child}"


class TestAgentPluginDeploymentBoundary:
    def test_agent_plugin_bundle_dry_run_is_blocked_without_retained_roots(
        self, tmp_path: Path
    ) -> None:
        bundle = _build_bundle(
            tmp_path,
            files={"com.microsoft.apm/agents/coder.md": "# Coder\n"},
        )
        project = tmp_path / "project"
        project.mkdir()
        bi = _bundle_info(bundle, bundle_format="agent-plugin")

        with pytest.raises(AgentPluginDeploymentBoundaryError):
            integrate_local_bundle(
                bi,
                project,
                targets=[KNOWN_TARGETS["copilot"]],
                force=False,
                dry_run=True,
                diagnostics=None,
                logger=None,
                scope=None,
                alias=None,
            )

        assert not (project / "apm_modules" / ".agent-plugins").exists()
        assert not (project / "apm_modules" / ".plugin-data").exists()


# ---------------------------------------------------------------------------
# D2.b: instructions staged for compile-only targets
# ---------------------------------------------------------------------------


_COMPILE_ONLY_TARGETS = ["opencode", "codex", "gemini"]
_NATIVE_INSTRUCTION_TARGETS = ["copilot", "claude", "cursor"]


class TestInstructionStaging:
    @pytest.mark.parametrize("target_name", _COMPILE_ONLY_TARGETS)
    def test_instructions_staged_under_apm_modules_for_compile_only(
        self, tmp_path: Path, target_name: str
    ) -> None:
        bundle = _build_bundle(
            tmp_path,
            files={"instructions/style.md": "# Style guide\n"},
        )
        project = tmp_path / "project"
        project.mkdir()
        bi = _bundle_info(bundle)
        target = KNOWN_TARGETS[target_name]
        # Sanity check: profile must lack ``instructions`` for this branch
        # to fire.
        assert "instructions" not in (target.primitives or {})

        result = integrate_local_bundle(
            bi,
            project,
            targets=[target],
            force=False,
            dry_run=False,
            diagnostics=None,
            logger=None,
            scope=None,
            alias=None,
        )

        # Staged compile input is reported apart from deployment claims (#3705).
        assert result["deployed_files"] == []
        assert result["deployed_file_hashes"] == {}
        assert [f.replace("\\", "/") for f in result["staged_files"]] == [
            "apm_modules/ai/.apm/instructions/style.md"
        ]
        assert (project / "apm_modules" / "ai" / ".apm" / "instructions" / "style.md").is_file()
        # And it must NOT have been copied verbatim under the target's root.
        assert not (project / target.root_dir / "instructions" / "style.md").exists()

    @pytest.mark.parametrize("target_name", _NATIVE_INSTRUCTION_TARGETS)
    def test_instructions_NOT_staged_for_native_instruction_targets(
        self, tmp_path: Path, target_name: str
    ) -> None:
        """When the target HAS an ``instructions`` primitive, the bundle's
        ``instructions/*.md`` keeps the verbatim copy path so the existing
        downstream behaviour (or a future primitive-aware deploy) still
        runs.  This test pins that the staging branch does NOT fire for
        targets with native instructions support, preventing accidental
        regression of compile flow for clients that don't need it.
        """
        bundle = _build_bundle(
            tmp_path,
            files={"instructions/style.md": "# Style guide\n"},
        )
        project = tmp_path / "project"
        project.mkdir()
        bi = _bundle_info(bundle)
        target = KNOWN_TARGETS[target_name]
        assert "instructions" in (target.primitives or {})

        result = integrate_local_bundle(
            bi,
            project,
            targets=[target],
            force=False,
            dry_run=False,
            diagnostics=None,
            logger=None,
            scope=None,
            alias=None,
        )

        deployed = result["deployed_files"]
        # Must not have been staged under apm_modules/.
        for f in deployed:
            assert "apm_modules/" not in f.replace("\\", "/"), (
                f"Instruction wrongly staged for {target_name}: {f}"
            )

    def test_unsafe_slug_skips_staging(self, tmp_path: Path) -> None:
        """A bundle whose ``package_id`` contains traversal segments must
        NOT escape ``apm_modules/``.  ``validate_path_segments`` on the
        slug guards the destination construction.
        """
        bundle = _build_bundle(
            tmp_path,
            files={"instructions/x.md": "# x\n"},
        )
        project = tmp_path / "project"
        project.mkdir()
        bi = _bundle_info(bundle)
        bi.package_id = "../escape"

        result = integrate_local_bundle(
            bi,
            project,
            targets=[KNOWN_TARGETS["opencode"]],
            force=False,
            dry_run=False,
            diagnostics=None,
            logger=None,
            scope=None,
            alias=None,
        )
        # Skipped, not deployed.
        assert result["skipped"] >= 1
        # And nothing materialised outside the project root.
        for f in result["deployed_files"]:
            assert ".." not in f

    @pytest.mark.parametrize(
        "bad_slug,reason",
        [
            ("foo/bar", "forward slash creates nested dirs"),
            ("a\x00b", "null byte must be rejected before path resolution"),
            (".hidden", "leading dot is forbidden"),
            ("trailing.", "trailing dot is forbidden"),
            ("a@b", "@ is outside the [A-Za-z0-9._-] whitelist"),
            ("a b", "whitespace is outside the whitelist"),
        ],
    )
    def test_adversarial_slug_skips_staging(
        self, tmp_path: Path, bad_slug: str, reason: str
    ) -> None:
        """Slugs that fail the documented [A-Za-z0-9._-] whitelist must
        be skipped cleanly, not crash the install with a bare ValueError
        from path resolution (sec-2) or smuggle a forward slash past the
        slug guard (sec-1).
        """
        bundle = _build_bundle(
            tmp_path,
            files={"instructions/x.md": "# x\n"},
        )
        project = tmp_path / "project"
        project.mkdir()
        bi = _bundle_info(bundle)
        bi.package_id = bad_slug

        result = integrate_local_bundle(
            bi,
            project,
            targets=[KNOWN_TARGETS["opencode"]],
            force=False,
            dry_run=False,
            diagnostics=None,
            logger=None,
            scope=None,
            alias=None,
        )
        assert result["skipped"] >= 1, f"slug {bad_slug!r}: {reason}"
        # Nothing under apm_modules/ for a rejected slug.
        for f in result["deployed_files"]:
            assert "apm_modules/" not in f.replace("\\", "/")


# ---------------------------------------------------------------------------
# D3: no false "Install interrupted"
# ---------------------------------------------------------------------------


class TestSummaryRenderedFlag:
    def test_local_bundle_install_does_not_print_install_interrupted(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """The local-bundle install path must mark ``summary_rendered = True``
        before returning so the outer ``finally`` block does not emit a
        misleading ``"Install interrupted"`` line on success.
        """
        from apm_cli.cli import cli

        bundle = _build_bundle(
            tmp_path,
            files={"agents/coder.md": "# Coder\n"},
        )
        archive = _make_tarball(tmp_path, bundle)

        project = tmp_path / "project"
        project.mkdir()
        # Minimal apm.yml, .github/ to anchor copilot detection.
        (project / "apm.yml").write_text(
            yaml.dump({"name": "p", "version": "1.0.0"}), encoding="utf-8"
        )
        (project / ".github").mkdir()
        (project / ".github" / "copilot-instructions.md").write_text("# proj\n", encoding="utf-8")

        monkeypatch.chdir(project)
        result = CliRunner().invoke(cli, ["install", str(archive)], catch_exceptions=False)
        assert result.exit_code == 0, result.output
        assert "Install interrupted" not in result.output


# ---------------------------------------------------------------------------
# D2.c: bundle .mcp.json wired through MCPIntegrator (per-target dispatch)
# ---------------------------------------------------------------------------


class TestBundleMcpWiring:
    """``.mcp.json`` (Anthropic plugin format) is parsed and routed
    through ``MCPIntegrator.install`` so each resolved target's native
    MCP config gets the servers in its own format/location.  The file
    itself is never deployed verbatim.
    """

    def test_legacy_bundle_owner_uses_detected_package_identity(self, tmp_path: Path) -> None:
        from apm_cli.install.local_bundle_handler import _bundle_owner_key

        bundle = _build_bundle(tmp_path, plugin_id="stable-legacy-bundle")
        bundle_info = _bundle_info(bundle)
        bundle_info.package_id = "stable-legacy-bundle"

        assert _bundle_owner_key(bundle_info) == "stable-legacy-bundle"

    def test_parse_legacy_bundle_mcp_servers_anthropic_format(self, tmp_path: Path) -> None:
        from apm_cli.install.local_bundle_handler import _parse_legacy_bundle_mcp_servers

        bundle = tmp_path / "bundle"
        bundle.mkdir()
        (bundle / ".mcp.json").write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "weather": {
                            "type": "stdio",
                            "command": "npx",
                            "args": ["-y", "@example/weather-mcp"],
                            "env": {"API_KEY": "${WEATHER_KEY}"},
                        },
                        "search": {
                            "type": "http",
                            "url": "https://search.example.com/mcp",
                        },
                    }
                }
            ),
            encoding="utf-8",
        )

        deps = _parse_legacy_bundle_mcp_servers(
            bundle,
            bundle_format=BundleFormat.CLAUDE_PLUGIN.value,
        )
        names = {d.name for d in deps}
        assert names == {"weather", "search"}
        # ``type`` aliases ``transport`` (handled by MCPDependency.from_dict).
        weather = next(d for d in deps if d.name == "weather")
        assert weather.transport == "stdio"
        assert weather.command == "npx"
        # Self-defined (not pulled from registry).
        assert weather.registry is False

    def test_parse_legacy_bundle_mcp_servers_case_insensitive(self, tmp_path: Path) -> None:
        from apm_cli.install.local_bundle_handler import _parse_legacy_bundle_mcp_servers

        bundle = tmp_path / "bundle"
        bundle.mkdir()
        (bundle / ".MCP.json").write_text(
            json.dumps({"mcpServers": {"x": {"type": "stdio", "command": "echo"}}}),
            encoding="utf-8",
        )
        deps = _parse_legacy_bundle_mcp_servers(
            bundle,
            bundle_format=BundleFormat.CLAUDE_PLUGIN.value,
        )
        assert {d.name for d in deps} == {"x"}

    def test_parse_legacy_bundle_mcp_servers_root_mcp_json(self, tmp_path: Path) -> None:
        from apm_cli.install.local_bundle_handler import _parse_legacy_bundle_mcp_servers

        bundle = tmp_path / "bundle"
        bundle.mkdir()
        (bundle / "mcp.json").write_text(
            json.dumps({"mcpServers": {"root": {"type": "stdio", "command": "echo"}}}),
            encoding="utf-8",
        )
        deps = _parse_legacy_bundle_mcp_servers(
            bundle,
            bundle_format=BundleFormat.CLAUDE_PLUGIN.value,
        )
        assert {d.name for d in deps} == {"root"}

    def test_parse_legacy_bundle_mcp_servers_root_invalid_server_is_skipped(
        self, tmp_path: Path
    ) -> None:
        from apm_cli.install.local_bundle_handler import _parse_legacy_bundle_mcp_servers

        bundle = tmp_path / "bundle"
        bundle.mkdir()
        (bundle / "mcp.json").write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "good": {"type": "stdio", "command": "echo"},
                        "bad": {"type": "sse", "url": "http://example.com/#frag"},
                    }
                }
            ),
            encoding="utf-8",
        )
        deps = _parse_legacy_bundle_mcp_servers(
            bundle,
            bundle_format=BundleFormat.CLAUDE_PLUGIN.value,
        )
        assert {d.name for d in deps} == {"good"}

    def test_parse_legacy_bundle_mcp_servers_missing_or_malformed_returns_empty(
        self, tmp_path: Path
    ) -> None:
        from apm_cli.install.local_bundle_handler import _parse_legacy_bundle_mcp_servers

        bundle = tmp_path / "bundle"
        bundle.mkdir()
        # Missing file.
        assert (
            _parse_legacy_bundle_mcp_servers(
                bundle,
                bundle_format=BundleFormat.CLAUDE_PLUGIN.value,
            )
            == []
        )
        # Malformed JSON.
        (bundle / ".mcp.json").write_text("{not json", encoding="utf-8")
        assert (
            _parse_legacy_bundle_mcp_servers(
                bundle,
                bundle_format=BundleFormat.CLAUDE_PLUGIN.value,
            )
            == []
        )
        # Valid JSON, no mcpServers key.
        (bundle / ".mcp.json").write_text(json.dumps({"unrelated": 1}), encoding="utf-8")
        assert (
            _parse_legacy_bundle_mcp_servers(
                bundle,
                bundle_format=BundleFormat.CLAUDE_PLUGIN.value,
            )
            == []
        )
        # Bad per-server entry is skipped, others survive.  ``noxform`` is
        # not a valid transport so strict validation raises and the entry
        # is dropped; ``good`` parses cleanly.
        (bundle / ".mcp.json").write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "good": {"type": "stdio", "command": "ok"},
                        "bad": {"type": "noxform", "command": "x"},
                    }
                }
            ),
            encoding="utf-8",
        )
        deps = _parse_legacy_bundle_mcp_servers(
            bundle,
            bundle_format=BundleFormat.CLAUDE_PLUGIN.value,
        )
        assert {d.name for d in deps} == {"good"}

    def test_parse_bundle_lsp_servers_root_lsp_json(self, tmp_path: Path) -> None:
        from apm_cli.install.local_bundle_handler import _parse_bundle_lsp_servers

        bundle = tmp_path / "bundle"
        bundle.mkdir()
        (bundle / "lsp.json").write_text(
            json.dumps(
                {
                    "lspServers": {
                        "pyright": {
                            "command": "pyright-langserver",
                            "extensionToLanguage": {".py": "python"},
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        deps = _parse_bundle_lsp_servers(bundle)
        assert {d.name for d in deps} == {"pyright"}

    def test_wire_legacy_bundle_mcp_servers_invokes_integrator_with_csv_targets(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """``_wire_legacy_bundle_mcp_servers`` calls ``MCPIntegrator.install`` once
        with a CSV of all resolved target names so per-target dispatch is
        delegated to the integrator's existing fan-out.
        """
        from apm_cli.install import local_bundle_handler

        bundle = tmp_path / "bundle"
        bundle.mkdir()
        (bundle / ".mcp.json").write_text(
            json.dumps({"mcpServers": {"a": {"type": "stdio", "command": "x"}}}),
            encoding="utf-8",
        )

        captured: dict = {}

        def fake_install(deps, **kwargs):
            captured["deps"] = deps
            captured["kwargs"] = kwargs
            return len(deps)

        monkeypatch.setattr(
            "apm_cli.integration.mcp_integrator.MCPIntegrator.install",
            staticmethod(fake_install),
        )

        targets = [KNOWN_TARGETS["copilot"], KNOWN_TARGETS["opencode"]]
        logger = types.SimpleNamespace(
            success=lambda *a, **k: None,
            info=lambda *a, **k: None,
            warning=lambda *a, **k: None,
        )
        deps = local_bundle_handler._parse_legacy_bundle_mcp_servers(
            bundle,
            bundle_format=BundleFormat.CLAUDE_PLUGIN.value,
        )
        count = local_bundle_handler._wire_legacy_bundle_mcp_servers(
            bundle_format=BundleFormat.CLAUDE_PLUGIN.value,
            targets=targets,
            project_root=tmp_path / "project",
            user_scope=False,
            verbose=False,
            logger=logger,
            deps=deps,
        )
        assert count == 1
        # Per scsec N1 (PR #1336): the bundle wiring forwards canonical
        # plural shape -- explicit_target as list, apm_config["targets"]
        # as list -- so the gate's CSV-normalization branch becomes pure
        # backward-compat instead of load-bearing for this path.
        assert captured["kwargs"]["explicit_target"] == ["copilot", "opencode"]
        assert captured["kwargs"]["apm_config"]["targets"] == ["copilot", "opencode"]
        assert captured["kwargs"]["user_scope"] is False
        assert {d.name for d in captured["deps"]} == {"a"}

    def test_wire_legacy_bundle_mcp_servers_handles_missing_mcp_json(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        from apm_cli.install import local_bundle_handler

        bundle = tmp_path / "bundle"
        bundle.mkdir()  # No .mcp.json present.

        called = {"n": 0}

        def fake_install(deps, **kwargs):
            called["n"] += 1
            return 0

        monkeypatch.setattr(
            "apm_cli.integration.mcp_integrator.MCPIntegrator.install",
            staticmethod(fake_install),
        )

        logger = types.SimpleNamespace(
            success=lambda *a, **k: None,
            info=lambda *a, **k: None,
            warning=lambda *a, **k: None,
        )
        count = local_bundle_handler._wire_legacy_bundle_mcp_servers(
            bundle_format=BundleFormat.CLAUDE_PLUGIN.value,
            targets=[KNOWN_TARGETS["copilot"]],
            project_root=tmp_path / "project",
            user_scope=False,
            verbose=False,
            logger=logger,
            deps=[],
        )
        assert count == 0
        # Integrator is not invoked when the bundle has no servers to wire.
        assert called["n"] == 0

    def test_wire_legacy_bundle_mcp_servers_propagates_integrator_failure(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """A failed executable integration must abort the bundle transaction."""
        from apm_cli.install import local_bundle_handler

        bundle = tmp_path / "bundle"
        bundle.mkdir()
        (bundle / ".mcp.json").write_text(
            json.dumps({"mcpServers": {"a": {"type": "stdio", "command": "x"}}}),
            encoding="utf-8",
        )

        def boom(deps, **kwargs):
            raise RuntimeError("simulated wiring failure")

        monkeypatch.setattr(
            "apm_cli.integration.mcp_integrator.MCPIntegrator.install",
            staticmethod(boom),
        )

        warnings: list[str] = []
        logger = types.SimpleNamespace(
            success=lambda *a, **k: None,
            info=lambda *a, **k: None,
            warning=lambda msg, *a, **k: warnings.append(msg),
        )

        with pytest.raises(RuntimeError, match="simulated wiring failure"):
            deps = local_bundle_handler._parse_legacy_bundle_mcp_servers(
                bundle,
                bundle_format=BundleFormat.CLAUDE_PLUGIN.value,
            )
            local_bundle_handler._wire_legacy_bundle_mcp_servers(
                bundle_format=BundleFormat.CLAUDE_PLUGIN.value,
                targets=[KNOWN_TARGETS["copilot"]],
                project_root=tmp_path / "project",
                user_scope=False,
                verbose=False,
                logger=logger,
                deps=deps,
            )
        assert warnings == []


# ---------------------------------------------------------------------------
# PR #1217 review: nested instruction paths must not collide at staging
# ---------------------------------------------------------------------------


class TestNestedInstructionStaging:
    def test_same_basename_in_different_subdirs_does_not_collide(self, tmp_path: Path) -> None:
        """Two ``instructions/<sub>/x.md`` entries with the same leaf
        name must stage to distinct paths under
        ``apm_modules/<slug>/.apm/instructions/``, not collapse to one
        ``x.md`` (regression trap for ``Path(rel).name`` collapsing).
        """
        bundle = _build_bundle(
            tmp_path,
            files={
                "instructions/a/x.md": "# A\n",
                "instructions/b/x.md": "# B\n",
                "instructions/top.md": "# top\n",
            },
        )
        project = tmp_path / "project"
        project.mkdir()
        bi = _bundle_info(bundle)

        result = integrate_local_bundle(
            bi,
            project,
            targets=[KNOWN_TARGETS["opencode"]],
            force=False,
            dry_run=False,
            diagnostics=None,
            logger=None,
            scope=None,
            alias=None,
        )

        assert result["deployed_files"] == []
        deployed = {f.replace("\\", "/") for f in result["staged_files"]}
        # Both nested entries land at distinct staged paths.
        assert "apm_modules/ai/.apm/instructions/a/x.md" in deployed
        assert "apm_modules/ai/.apm/instructions/b/x.md" in deployed
        # And the flat one preserves its leaf.
        assert "apm_modules/ai/.apm/instructions/top.md" in deployed
        # Real files exist on disk.
        assert (project / "apm_modules/ai/.apm/instructions/a/x.md").read_text() == "# A\n"
        assert (project / "apm_modules/ai/.apm/instructions/b/x.md").read_text() == "# B\n"


class TestPluginRootBundleMcpRefusal:
    """#6823: every field that can carry the placeholder refuses; a server no
    MCP-capable target receives does not."""

    @staticmethod
    def _dep(**spec):
        from apm_cli.models.dependency.mcp import MCPDependency

        return MCPDependency.from_dict(
            {"name": "srv", "registry": False, "transport": "stdio", **spec}
        )

    @staticmethod
    def _refuse(tmp_path: Path, bundle, bundle_arg: str, dep, targets, *, user_scope=False):
        from apm_cli.install.local_bundle_plugin_root_mcp import refuse_plugin_root_bundle_mcp

        return refuse_plugin_root_bundle_mcp(
            bundle,
            bundle_arg,
            [dep],
            targets,
            manifest_path=tmp_path / "apm.yml",
            project_root=tmp_path,
            user_scope=user_scope,
        )

    @pytest.mark.parametrize(
        "spec",
        [
            {"command": "node", "args": ["${CLAUDE_PLUGIN_ROOT}/server.js"]},
            {"command": "node", "env": {"ROOT": "${CLAUDE_PLUGIN_ROOT}"}},
            {"command": "node", "cwd": "${CLAUDE_PLUGIN_ROOT}"},
            {"command": "node", "extra": {"root": "${CLAUDE_PLUGIN_ROOT}"}},
            {"command": "node", "env": {"${CLAUDE_PLUGIN_ROOT}": "x"}},
            {"command": "node", "headers": {"${CLAUDE_PLUGIN_ROOT}/h": "y"}},
            {"command": "node", "extra": {"${CLAUDE_PLUGIN_ROOT}": "z"}},
        ],
    )
    def test_placeholder_in_any_field_refuses(self, tmp_path: Path, spec: dict) -> None:
        from apm_cli.install.errors import DirectDependencyError

        bundle = types.SimpleNamespace(is_archive=False, source_dir=tmp_path, temp_dir=None)
        with pytest.raises(DirectDependencyError) as excinfo:
            self._refuse(tmp_path, bundle, "./bundle", self._dep(**spec), [KNOWN_TARGETS["claude"]])
        output = str(excinfo.value)
        assert "'srv'" in output and "${CLAUDE_PLUGIN_ROOT}" in output, output
        assert "Nothing was installed" in output, output
        assert '- path: "./bundle"' in output, output
        assert list(tmp_path.iterdir()) == []

    def test_server_for_another_target_does_not_refuse(self, tmp_path: Path) -> None:
        dep = self._dep(command="${CLAUDE_PLUGIN_ROOT}/server", targets=["cursor"])
        bundle = types.SimpleNamespace(is_archive=False, source_dir=tmp_path, temp_dir=None)
        result = self._refuse(tmp_path, bundle, "./bundle", dep, [KNOWN_TARGETS["claude"]])
        assert result is None
        assert list(tmp_path.iterdir()) == []

    def test_no_mcp_capable_target_does_not_refuse(self, tmp_path: Path) -> None:
        """grok-build receives no MCP config, so the bundle installs as today."""
        dep = self._dep(command="${CLAUDE_PLUGIN_ROOT}/server")
        bundle = types.SimpleNamespace(is_archive=False, source_dir=tmp_path, temp_dir=None)
        result = self._refuse(tmp_path, bundle, "./bundle", dep, [KNOWN_TARGETS["grok-build"]])
        assert result is None
        assert list(tmp_path.iterdir()) == []

    def test_mixed_mcp_and_non_mcp_targets_still_refuse(self, tmp_path: Path) -> None:
        from apm_cli.install.errors import DirectDependencyError

        dep = self._dep(command="${CLAUDE_PLUGIN_ROOT}/server")
        bundle = types.SimpleNamespace(is_archive=False, source_dir=tmp_path, temp_dir=None)
        targets = [KNOWN_TARGETS["grok-build"], KNOWN_TARGETS["claude"]]
        with pytest.raises(DirectDependencyError) as excinfo:
            self._refuse(tmp_path, bundle, "./bundle", dep, targets)
        assert "'srv'" in str(excinfo.value), str(excinfo.value)
        assert list(tmp_path.iterdir()) == []

    @pytest.mark.parametrize(
        ("archive", "folder", "extract"),
        [
            (
                "flat-plugin.zip",
                "flat-plugin",
                "python3 -m zipfile -e ./flat-plugin.zip flat-plugin",
            ),
            (
                "flat-plugin.tar.gz",
                "flat-plugin",
                "mkdir -p flat-plugin && tar -xzf ./flat-plugin.tar.gz -C flat-plugin",
            ),
            (
                "flat-plugin.tgz",
                "flat-plugin",
                "mkdir -p flat-plugin && tar -xzf ./flat-plugin.tgz -C flat-plugin",
            ),
        ],
    )
    def test_flat_archive_declares_a_folder_named_after_the_archive(
        self, tmp_path: Path, archive: str, folder: str, extract: str
    ) -> None:
        """plugin.json at the archive root: the steps create the declared folder."""
        from apm_cli.install.errors import DirectDependencyError

        extracted = tmp_path / "apm-local-bundle-random"
        bundle = types.SimpleNamespace(
            is_archive=True, source_dir=extracted, temp_dir=extracted, package_id="srv"
        )
        dep = self._dep(command="${CLAUDE_PLUGIN_ROOT}/skills/hello/server")
        with pytest.raises(DirectDependencyError) as excinfo:
            self._refuse(tmp_path, bundle, f"./{archive}", dep, [KNOWN_TARGETS["claude"]])
        output = str(excinfo.value)
        assert "apm-local-bundle-" not in output, output
        assert f"'{extract}'" in output, output
        assert f'- path: "./{folder}"' in output, output
        if archive.endswith(".zip"):
            assert f"'chmod +x {folder}/skills/hello/server'" in output, output
        assert list(tmp_path.iterdir()) == []

    @pytest.mark.parametrize(
        ("spec", "chmod"),
        [
            (
                {"command": "${CLAUDE_PLUGIN_ROOT}/skills/hello/server"},
                "'chmod +x flat-plugin/skills/hello/server'",
            ),
            (
                {
                    "command": "${CLAUDE_PLUGIN_ROOT}/skills/hello/server",
                    "args": ["${CLAUDE_PLUGIN_ROOT}/data/missing.txt"],
                    "env": {"DATA": "${CLAUDE_PLUGIN_ROOT}/data/missing.txt"},
                },
                "'chmod +x flat-plugin/skills/hello/server'",
            ),
            (
                {"command": "node", "args": ["${CLAUDE_PLUGIN_ROOT}/skills/hello/server.js"]},
                None,
            ),
            (
                {
                    "command": "${CLAUDE_PLUGIN_ROOT}/skills/hello/server file",
                    "args": ["--serve"],
                },
                "\"chmod +x 'flat-plugin/skills/hello/server file'\"",
            ),
            ({"command": "${CLAUDE_PLUGIN_ROOT}/"}, None),
        ],
    )
    def test_printed_chmod_names_only_the_command_path(
        self, tmp_path: Path, spec: dict, chmod: str | None
    ) -> None:
        """Only the executed command file gets a chmod line (#8055 review):
        args/env are read, not executed, and the whole command value is
        named, quoted, never truncated at a space."""
        from apm_cli.install.errors import DirectDependencyError

        extracted = tmp_path / "apm-local-bundle-random"
        bundle = types.SimpleNamespace(
            is_archive=True, source_dir=extracted, temp_dir=extracted, package_id="srv"
        )
        with pytest.raises(DirectDependencyError) as excinfo:
            self._refuse(
                tmp_path, bundle, "./flat-plugin.zip", self._dep(**spec), [KNOWN_TARGETS["claude"]]
            )
        output = str(excinfo.value)
        if chmod is None:
            assert "chmod" not in output, output
        else:
            assert chmod in output, output
            assert "missing.txt" not in output, output
        assert list(tmp_path.iterdir()) == []

    def test_accented_folder_name_round_trips_through_the_declaration(self, tmp_path: Path) -> None:
        """The - path: value is json.dumps of the original, so YAML restores it."""
        import re

        from apm_cli.install.errors import DirectDependencyError

        bundle = types.SimpleNamespace(is_archive=False, source_dir=tmp_path, temp_dir=None)
        dep = self._dep(command="${CLAUDE_PLUGIN_ROOT}/server")
        with pytest.raises(DirectDependencyError) as excinfo:
            self._refuse(tmp_path, bundle, "./caf\u00e9-plugin", dep, [KNOWN_TARGETS["claude"]])
        output = str(excinfo.value)
        assert output.isascii(), output
        match = re.search(r"- path: (\"(?:[^\"\\]|\\.)*\")", output)
        assert match, output
        declared = yaml.safe_load(f"path: {match.group(1)}")["path"]
        assert declared == "./caf\u00e9-plugin", output
        assert list(tmp_path.iterdir()) == []

    @pytest.mark.parametrize(
        ("targets", "in_git", "step"),
        [
            ("[copilot]", True, True),
            ("[claude]", True, False),
            ("[copilot]", False, False),
        ],
    )
    def test_claude_target_step_only_for_git_project_missing_claude(
        self, tmp_path: Path, targets: str, in_git: bool, step: bool
    ) -> None:
        """In a git project whose apm.yml targets omit claude, the printed
        steps must add claude to targets, or the declared route never
        deploys to claude for the team (#8055 review)."""
        from apm_cli.install.errors import DirectDependencyError

        (tmp_path / "apm.yml").write_text(
            f"name: consumer\nversion: 1.0.0\ntargets: {targets}\n", encoding="utf-8"
        )
        if in_git:
            (tmp_path / ".git").mkdir()
        bundle = types.SimpleNamespace(is_archive=False, source_dir=tmp_path, temp_dir=None)
        dep = self._dep(command="${CLAUDE_PLUGIN_ROOT}/server")
        with pytest.raises(DirectDependencyError) as excinfo:
            self._refuse(tmp_path, bundle, "./bundle", dep, [KNOWN_TARGETS["claude"]])
        output = str(excinfo.value)
        assert ("add 'claude' to targets in apm.yml" in output) is step, output
        assert '- path: "./bundle"' in output, output

    @pytest.mark.parametrize(
        ("bundle_arg", "declared"),
        [
            ("my-plugin", "./my-plugin"),
            ("my-plugin/", "./my-plugin/"),
            ("sub/my-plugin", "./sub/my-plugin"),
            ("./my-plugin", "./my-plugin"),
            ("../my-plugin", "../my-plugin"),
            ("~/my-plugin", "~/my-plugin"),
        ],
    )
    def test_folder_declares_as_a_local_path(
        self, tmp_path: Path, bundle_arg: str, declared: str
    ) -> None:
        """A folder that is not already a local path must print with ./, or
        the declaration reads as a package name instead of the folder beside
        apm.yml (#8055 review): a bare name, a trailing slash and a nested
        relative path all need the prefix."""
        from apm_cli.install.errors import DirectDependencyError
        from apm_cli.models.dependency.reference import DependencyReference

        bundle = types.SimpleNamespace(is_archive=False, source_dir=tmp_path, temp_dir=None)
        dep = self._dep(command="${CLAUDE_PLUGIN_ROOT}/server")
        with pytest.raises(DirectDependencyError) as excinfo:
            self._refuse(tmp_path, bundle, bundle_arg, dep, [KNOWN_TARGETS["claude"]])
        output = str(excinfo.value)
        assert f'- path: "{declared}"' in output, output
        assert DependencyReference.is_local_path(declared), declared
        assert list(tmp_path.iterdir()) == []

    @pytest.mark.parametrize(
        ("bundle_arg", "flat", "expected"),
        [
            (
                r".\my-plugin-1.0.0.zip",
                False,
                r"extract the bundle in this folder with 'tar -xf .\my-plugin-1.0.0.zip', then ",
            ),
            (
                r".\my-plugin-1.0.0.tar.gz",
                False,
                r"extract the bundle in this folder with 'tar -xf .\my-plugin-1.0.0.tar.gz', then ",
            ),
            (
                r".\flat-plugin.zip",
                True,
                "create the bundle folder with 'mkdir flat-plugin', then "
                r"extract the bundle in this folder with "
                r"'tar -xf .\flat-plugin.zip -C flat-plugin', then ",
            ),
            (
                r".\my plugin.zip",
                False,
                "extract the bundle in this folder with 'tar -xf \".\\my plugin.zip\"', then ",
            ),
        ],
    )
    def test_windows_extract_steps_use_only_the_bundled_tar(
        self, bundle_arg: str, flat: bool, expected: str
    ) -> None:
        """Windows has no python3 or chmod and cmd keeps single quotes
        literal (#8055 review): the printed steps there are the bundled
        tar alone, double-quoted only where a shell would split the path,
        with a separate mkdir step for a flat archive."""
        from apm_cli.install.local_bundle_plugin_root_mcp import _extract_steps

        dep = self._dep(command="${CLAUDE_PLUGIN_ROOT}/server.cmd")
        steps = _extract_steps(bundle_arg, "flat-plugin", flat=flat, blocked=[dep], windows=True)
        assert steps == expected, steps
        assert "python3" not in steps and "chmod" not in steps, steps

    @pytest.mark.parametrize(
        ("bundle_arg", "declared"),
        [
            (r"sub\my-plugin", "./sub/my-plugin"),
            (r".\my-plugin", "./my-plugin"),
            (r"..\my-plugin", "../my-plugin"),
            ("my-plugin", "./my-plugin"),
        ],
    )
    def test_windows_folder_declares_with_forward_slashes(
        self, bundle_arg: str, declared: str
    ) -> None:
        """apm.yml is committed and shared: a backslash declaration
        resolves only on Windows, so it prints with / (#8055 review)."""
        from apm_cli.install.local_bundle_plugin_root_mcp import _declared_folder
        from apm_cli.models.dependency.reference import DependencyReference

        assert _declared_folder(bundle_arg, windows=True) == declared
        assert DependencyReference.is_local_path(declared), declared

    def test_posix_folder_keeps_a_literal_backslash(self) -> None:
        """On POSIX a backslash can be part of a folder name; the printed
        declaration names that folder exactly, never a rewritten one."""
        from apm_cli.install.local_bundle_plugin_root_mcp import _declared_folder

        assert _declared_folder(r"sub\my-plugin", windows=False) == r"./sub\my-plugin"

    @pytest.mark.parametrize(
        ("bundle_arg", "flat", "expected"),
        [
            (
                r".\café-plugin.zip",
                False,
                "extract the bundle in this folder with 'tar -xf \"<path>\"', then ",
            ),
            (
                r".\café-plugin.zip",
                True,
                "create the bundle folder with 'mkdir \"<path>\"', then "
                "extract the bundle in this folder with "
                '\'tar -xf "<path>" -C "<path>"\', then ',
            ),
            (
                r".\café plugin.zip",
                False,
                "extract the bundle in this folder with 'tar -xf \"<path>\"', then ",
            ),
            # A word a Windows shell would expand even inside double
            # quotes still prints as the placeholder, never verbatim:
            # cmd's %name%, and PowerShell's $name with a non-ASCII name.
            (
                r".\%PATH%-café.zip",
                False,
                "extract the bundle in this folder with 'tar -xf \"<path>\"', then ",
            ),
            (
                r".\café-$é.zip",
                False,
                "extract the bundle in this folder with 'tar -xf \"<path>\"', then ",
            ),
        ],
    )
    def test_windows_extract_steps_placeholder_a_non_ascii_name(
        self, bundle_arg: str, flat: bool, expected: str
    ) -> None:
        """A non-ASCII archive or folder name prints as "<path>" on
        Windows: every printed line passes through the console's ASCII
        escaping, so the exact name would arrive as 'caf\\xe9-plugin.zip'
        -- a command naming no file that exists (#8055 review)."""
        from apm_cli.install.local_bundle_plugin_root_mcp import _extract_steps
        from apm_cli.utils.console import ascii_safe

        dep = self._dep(command="${CLAUDE_PLUGIN_ROOT}/server.cmd")
        steps = _extract_steps(bundle_arg, "café-plugin", flat=flat, blocked=[dep], windows=True)
        assert steps == expected, steps
        # The printed line must survive the console unchanged.
        assert ascii_safe(steps) == steps, steps

    @pytest.mark.parametrize(
        ("bundle_arg", "expected"),
        [
            (
                "café-plugin.zip",
                "extract the bundle in this folder with "
                '\'python3 -m zipfile -e "<path>" "<path>"\', then '
                "make the server executable with 'chmod +x \"<path>\"', then ",
            ),
            (
                "café-plugin.tar.gz",
                "extract the bundle in this folder with "
                '\'mkdir -p "<path>" && tar -xzf "<path>" '
                '-C "<path>"\', then ',
            ),
        ],
    )
    def test_posix_extract_steps_placeholder_a_non_ascii_name(
        self, bundle_arg: str, expected: str
    ) -> None:
        """A non-ASCII archive, folder and server path print as
        "<path>" on POSIX too, for the same console-escaping reason."""
        from apm_cli.install.local_bundle_plugin_root_mcp import _extract_steps
        from apm_cli.utils.console import ascii_safe

        dep = self._dep(command="${CLAUDE_PLUGIN_ROOT}/server")
        steps = _extract_steps(bundle_arg, "café-plugin", flat=True, blocked=[dep], windows=False)
        assert steps == expected, steps
        assert ascii_safe(steps) == steps, steps

    def test_extract_steps_escape_control_characters_on_both_platforms(self) -> None:
        """A control or ANSI character in a name never reaches the
        terminal raw: it prints as a visible escape on Windows and
        POSIX alike, a tab included."""
        from apm_cli.install.local_bundle_plugin_root_mcp import _extract_steps

        dep = self._dep(command="${CLAUDE_PLUGIN_ROOT}/server")
        windows_steps = _extract_steps(
            ".\\cafe\x1b[31m-plugin.zip",
            "cafe\tplugin",
            flat=True,
            blocked=[dep],
            windows=True,
        )
        assert r"mkdir cafe\x09plugin" in windows_steps, windows_steps
        assert r"tar -xf .\cafe\x1b[31m-plugin.zip -C cafe\x09plugin" in windows_steps
        posix_steps = _extract_steps(
            "cafe\x1b[31m-plugin.zip",
            "cafe\x07-plugin",
            flat=True,
            blocked=[dep],
            windows=False,
        )
        assert r"'cafe\x1b[31m-plugin.zip'" in posix_steps, posix_steps
        assert r"'cafe\x07-plugin/server'" in posix_steps, posix_steps
        for steps in (windows_steps, posix_steps):
            assert not any(ord(char) < 0x20 or ord(char) == 0x7F for char in steps), steps
            assert "\u202e" not in steps, steps
