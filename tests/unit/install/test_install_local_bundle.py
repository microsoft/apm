"""Unit tests for local-bundle install routing, duck-type contract, rejected flags, --as.

These tests target the local-bundle code path in ``apm_cli.commands.install``
and ``apm_cli.install.services``.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import tarfile
import types
from pathlib import Path
from typing import Any

import pytest
import yaml
from click.testing import CliRunner

from apm_cli.integration.targets import KNOWN_TARGETS, TargetProfile
from tests.utils.config_cache import config_cache_for

_MINIMAL_APM_YML = "name: test\ndescription: test\nversion: 0.0.1\n"

_LOCAL_BUNDLE_EXISTS = importlib.util.find_spec("apm_cli.bundle.local_bundle") is not None
_INTEGRATE_EXISTS = False
try:
    from apm_cli.install.services import integrate_local_bundle  # noqa: F401

    _INTEGRATE_EXISTS = True
except ImportError:
    pass

_MODULE_READY = _LOCAL_BUNDLE_EXISTS and _INTEGRATE_EXISTS

pytestmark = pytest.mark.skipif(
    not _MODULE_READY,
    reason="local-bundle production modules not yet implemented (TDD stub)",
)


# ---------------------------------------------------------------------------
# Bundle / project fixtures (mirror of the E2E helpers; kept local to avoid
# an integration<->unit import dep).
# ---------------------------------------------------------------------------


def _sha256(content: str) -> str:
    return hashlib.sha256(content.encode()).hexdigest()


def _make_bundle(
    base: Path,
    *,
    plugin_id: str | None = "test-plugin",
    pack_target: str | list[str] = "copilot",
    files: dict[str, str] | None = None,
    include_lockfile: bool = True,
) -> Path:
    bundle = base / "bundle"
    bundle.mkdir(parents=True, exist_ok=True)
    pj: dict = {"name": "Test Plugin"}
    if plugin_id is not None:
        pj["id"] = plugin_id
    (bundle / "plugin.json").write_text(json.dumps(pj), encoding="utf-8")

    if files is None:
        files = {"skills/coding/SKILL.md": "# Coding\n"}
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
        lock_data = {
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


def _make_tarball(base: Path, bundle_dir: Path) -> Path:
    base.mkdir(parents=True, exist_ok=True)
    archive = base / "test-bundle.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(bundle_dir, arcname=bundle_dir.name)
    return archive


def _make_project(base: Path) -> Path:
    project = base / "project"
    project.mkdir(parents=True, exist_ok=True)
    (project / "apm.yml").write_text(
        yaml.dump({"name": "test-project", "version": "1.0.0"}, default_flow_style=False),
        encoding="utf-8",
    )
    return project


def _make_home(base: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = base / "home"
    apm_dir = home / ".apm"
    apm_dir.mkdir(parents=True, exist_ok=True)
    (apm_dir / "apm.yml").write_text(
        _MINIMAL_APM_YML,
        encoding="utf-8",
    )
    monkeypatch.setattr(Path, "home", staticmethod(lambda: home))
    import apm_cli.config as _conf

    monkeypatch.setattr(_conf, "CONFIG_DIR", str(apm_dir))
    monkeypatch.setattr(_conf, "CONFIG_FILE", str(apm_dir / "config.json"))
    monkeypatch.setattr(_conf, "_config_cache", None)
    return home


def _invoke_cli(project: Path, monkeypatch, command: str, *args: str):
    from apm_cli.cli import cli

    monkeypatch.chdir(project)
    return CliRunner().invoke(cli, [command, *args], catch_exceptions=False)


def _invoke(project: Path, monkeypatch, *args: str):
    return _invoke_cli(project, monkeypatch, "install", *args)


def _packed_command_mapping(target: TargetProfile) -> tuple[Any, Any | None]:
    """Return the target mapping selected for plugin-native commands."""
    from apm_cli.bundle.plugin_layout import PLUGIN_LAYOUT

    spec = PLUGIN_LAYOUT["commands"]
    for primitive_kind in spec.primitive_kinds:
        mapping = target.primitives.get(primitive_kind)
        if mapping is not None:
            return spec, mapping
    return spec, None


def _expected_packed_command_warning(target: TargetProfile) -> bool:
    """Return whether packed command install should warn instead of deploy."""
    _spec, mapping = _packed_command_mapping(target)
    return bool(mapping and mapping.format_id == "gemini_command")


def _expected_deployed_command_path(project: Path, target: TargetProfile) -> Path | None:
    """Derive the packed command destination from KNOWN_TARGETS."""
    spec, mapping = _packed_command_mapping(target)
    if mapping is None or _expected_packed_command_warning(target):
        return None
    extension = mapping.extension
    if not extension or extension.startswith("/") or not extension.startswith("."):
        return None
    apm_name = spec.apm_basename_fn("test-command.md")
    stem = apm_name
    for suffix in (
        ".instructions.md",
        ".prompt.md",
        ".agent.md",
        ".mdc",
        ".toml",
        ".json",
        ".md",
    ):
        if stem.endswith(suffix):
            stem = stem[: -len(suffix)]
            break
    root = project / (mapping.deploy_root or target.root_dir)
    if not mapping.subdir:
        return root / f"{stem}{extension}"
    return root / mapping.subdir / f"{stem}{extension}"


_AGENT_FILES = {
    "agents/rev.agent.md": "---\nname: rev\ndescription: Review agent\n---\nReview the diff.\n",
    "agents/lint.md": "---\ndescription: Lint agent\n---\n# Lint\n",
}


def _integrate_agents(
    bundle: Path,
    project: Path,
    target: TargetProfile,
    *,
    lockfile: dict | None = None,
    force: bool = False,
    dry_run: bool = False,
    scope=None,
):
    """Run the bundle deploy loop for one target with a fresh diagnostics collector."""
    from apm_cli.bundle.local_bundle import LocalBundleInfo
    from apm_cli.core.scope import InstallScope
    from apm_cli.install.services import integrate_local_bundle
    from apm_cli.utils.diagnostics import DiagnosticCollector

    if lockfile is None:
        lockfile = yaml.safe_load((bundle / "apm.lock.yaml").read_text(encoding="utf-8"))
    diagnostics = DiagnosticCollector()
    bundle_info = LocalBundleInfo(
        source_dir=bundle,
        plugin_json={"id": "test-plugin"},
        package_id="test-plugin",
        lockfile=lockfile,
        pack_targets=["claude"],
    )
    result = integrate_local_bundle(
        bundle_info,
        project,
        targets=(target,),
        force=force,
        dry_run=dry_run,
        diagnostics=diagnostics,
        scope=scope or InstallScope.PROJECT,
    )
    return result, diagnostics


def test_local_bundle_receives_enabled_empty_executable_gate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bundle LSP filtering must distinguish an enabled empty gate from disabled."""
    bundle = _make_bundle(
        tmp_path / "source",
        files={
            "lsp.json": json.dumps(
                {
                    "lspServers": {
                        "unsafe": {
                            "command": "unsafe-language-server",
                            "extensionToLanguage": {".unsafe": "unsafe"},
                        }
                    }
                }
            )
        },
    )
    project = _make_project(tmp_path / "destination")
    manifest = yaml.safe_load((project / "apm.yml").read_text(encoding="utf-8"))
    manifest["executables"] = {}
    (project / "apm.yml").write_text(yaml.dump(manifest), encoding="utf-8")
    captured: dict[str, object] = {}

    def _capture(**kwargs) -> None:
        captured.update(kwargs)

    monkeypatch.setattr(
        "apm_cli.install.local_bundle_handler.install_local_bundle",
        _capture,
    )

    result = _invoke(project, monkeypatch, str(bundle), "--no-policy")

    assert result.exit_code == 0, result.output
    assert captured["allow_executables"] == {}


# ---------------------------------------------------------------------------
# Duck-type contract test for package_info
# ---------------------------------------------------------------------------

# Audited attributes consumed by integrate_package_primitives() and all
# integrators (services.py, agent_integrator, prompt_integrator,
# skill_integrator, hook_integrator, instruction_integrator, command_integrator,
# base_integrator):
#
#   package_info.install_path          -> Path    (all integrators)
#   package_info.install_path.name     -> str     (hook, skill integrators)
#   package_info.package.name          -> str     (agent, prompt integrators)
#   package_info.package_type          -> enum    (skill integrator routing)
#   package_info.dependency_ref        -> obj|None (skill integrator ownership)
#   package_info.dependency_ref.is_virtual            -> bool
#   package_info.dependency_ref.is_virtual_subdirectory() -> bool
#   package_info.dependency_ref.get_unique_key()      -> str

_REQUIRED_ATTRS = [
    "install_path",
    "package",
    "package_type",
    "dependency_ref",
]

_REQUIRED_PACKAGE_ATTRS = ["name"]

_REQUIRED_DEPENDENCY_REF_ATTRS = [
    "is_virtual",
]

_REQUIRED_DEPENDENCY_REF_METHODS = [
    "is_virtual_subdirectory",
    "get_unique_key",
]


class TestSyntheticPackageInfoContract:
    """Pin the duck-type interface that integrate_package_primitives() consumes.

    If any integrator adds a new attribute access on package_info, this test
    must be updated -- and it will fail first, signaling a contract drift.
    """

    def test_synthetic_package_info_has_required_attributes(self, tmp_path: Path) -> None:
        """A synthetic package_info for local bundles must expose every
        attribute consumed by the integrator pipeline."""
        # Build a minimal synthetic object matching the contract
        package_mock = types.SimpleNamespace(name="test-plugin")
        dep_ref_mock = types.SimpleNamespace(
            is_virtual=False,
            is_virtual_subdirectory=lambda: False,
            get_unique_key=lambda: "local://test-plugin",
        )
        pkg_info = types.SimpleNamespace(
            install_path=tmp_path,
            package=package_mock,
            package_type="STANDARD",  # PackageType enum value
            dependency_ref=dep_ref_mock,
        )

        # Assert all required attributes are accessible (no AttributeError)
        for attr in _REQUIRED_ATTRS:
            assert hasattr(pkg_info, attr), f"Missing attribute: {attr}"

        for attr in _REQUIRED_PACKAGE_ATTRS:
            assert hasattr(pkg_info.package, attr), f"Missing package.{attr}"

        for attr in _REQUIRED_DEPENDENCY_REF_ATTRS:
            assert hasattr(pkg_info.dependency_ref, attr), f"Missing dependency_ref.{attr}"

        for method in _REQUIRED_DEPENDENCY_REF_METHODS:
            assert callable(getattr(pkg_info.dependency_ref, method)), (
                f"dependency_ref.{method} must be callable"
            )

    def test_synthetic_package_info_install_path_is_path(self, tmp_path: Path) -> None:
        pkg_info = types.SimpleNamespace(
            install_path=tmp_path,
            package=types.SimpleNamespace(name="test"),
            package_type="STANDARD",
            dependency_ref=None,
        )
        assert isinstance(pkg_info.install_path, Path)
        assert isinstance(pkg_info.install_path.name, str)

    def test_dependency_ref_can_be_none(self) -> None:
        """Local bundles may pass dependency_ref=None -- integrators must
        handle this (skill_integrator checks ``if dep_ref is not None``)."""
        pkg_info = types.SimpleNamespace(
            install_path=Path("/fake"),
            package=types.SimpleNamespace(name="test"),
            package_type="STANDARD",
            dependency_ref=None,
        )
        assert pkg_info.dependency_ref is None


# ---------------------------------------------------------------------------
# Rejected flag validation
# ---------------------------------------------------------------------------

# Each tuple: (CLI flag, value-or-None).  ``None`` means a boolean / repeating
# flag with no payload.
_REJECTED_FLAGS: list[tuple[str, str | None]] = [
    ("--update", None),
    ("--only", "apm"),
    ("--runtime", "copilot"),
    ("--exclude", "codex"),
    ("--dev", None),
    ("--ssh", None),
    ("--https", None),
    ("--allow-protocol-fallback", None),
    ("--auth-first", None),
    ("--mcp", "io.github.test/test"),
    ("--registry", "https://example.com"),
    ("--skill", "my-skill"),
    ("--parallel-downloads", "8"),
    ("--allow-insecure", None),
    ("--allow-insecure-host", "example.com"),
]


class TestRejectedFlagsWithLocalBundle:
    """Each rejected flag must produce UsageError when combined with a local bundle."""

    @pytest.mark.parametrize("flag,value", _REJECTED_FLAGS, ids=lambda x: str(x))
    def test_rejected_flags_produce_usage_error(
        self,
        flag: str,
        value: str | None,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        bundle = _make_bundle(tmp_path / "src")
        project = _make_project(tmp_path / "dst")

        extra = [flag] if value is None else [flag, value]
        # --mcp is a special case: it short-circuits BEFORE local-bundle
        # detection because the early-exit gate excludes it.  In that
        # case, install treats the bundle path as a positional arg with
        # a different code path; still expect non-zero exit + a usage
        # error somewhere.
        try:
            result = _invoke(project, monkeypatch, str(bundle), *extra)
        except SystemExit as exc:
            # Click raises SystemExit on UsageError when catch_exceptions=False
            assert exc.code != 0, f"Flag {flag} should fail (got exit 0)"
            return
        except Exception as exc:
            # UsageError can also propagate as click.UsageError
            assert (
                "not valid with a local bundle" in str(exc)
                or "Missing argument" in str(exc)
                or "--mcp" in str(exc)
            ), f"Unexpected error for {flag}: {exc!r}"
            return

        assert result.exit_code != 0, f"Flag {flag} should be rejected. stdout={result.output!r}"


# ---------------------------------------------------------------------------
# Allowed flag validation
# ---------------------------------------------------------------------------

_ALLOWED_FLAGS: list[tuple[str, ...]] = [
    ("--target", "copilot"),
    ("--force",),
    ("--dry-run",),
    ("--verbose",),
    ("--no-policy",),
    ("--as", "my-alias"),
]


class TestAllowedFlagsWithLocalBundle:
    """Allowed flags must not produce UsageError when combined with a local bundle."""

    @pytest.mark.parametrize("flag_args", _ALLOWED_FLAGS, ids=lambda x: x[0])
    def test_allowed_flags_accepted_with_local_bundle(
        self,
        flag_args: tuple[str, ...],
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        bundle = _make_bundle(tmp_path / "src")
        project = _make_project(tmp_path / "dst")

        result = _invoke(project, monkeypatch, str(bundle), *flag_args)
        # Must not produce a UsageError (exit 2). exit 0 = success;
        # other non-2 exits indicate runtime errors unrelated to flag
        # parsing, which is what we're guarding against.
        assert result.exit_code != 2, (
            f"Allowed flag {flag_args} produced UsageError. output={result.output!r}"
        )

    def test_target_all_does_not_enter_experimental_lookup(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        bundle = _make_bundle(tmp_path / "src", pack_target="all")
        project = _make_project(tmp_path / "dst")

        result = _invoke(project, monkeypatch, str(bundle), "--target", "all")

        assert result.exit_code == 0, result.output


class TestExceptionHandlerScopeRegression:
    """Regression: exception handlers must not raise UnboundLocalError when
    the local-bundle early-exit branch (or any code before the snapshot var
    init) raises. The bug masked real errors as
    'UnboundLocalError: _snapshot_manifest_path' on Windows CI -- and would
    mask any other early-branch exception on every platform."""

    def test_local_bundle_raise_does_not_unbound_local_error(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        bundle = _make_bundle(tmp_path / "src")
        project = _make_project(tmp_path / "dst")

        # Force the local-bundle handler to raise a generic Exception, which
        # will be caught by `except Exception as e` in commands/install.py.
        # If `_snapshot_manifest_path` is not initialised before the branch
        # that calls install_local_bundle, the handler raises
        # UnboundLocalError instead of cleanly logging the original error.
        def _boom(**kwargs):
            raise RuntimeError("simulated handler failure")

        monkeypatch.setattr("apm_cli.install.local_bundle_handler.install_local_bundle", _boom)

        result = _invoke(project, monkeypatch, str(bundle))

        # Exception was caught and reported -- not propagated as
        # UnboundLocalError. catch_exceptions=False is set in _invoke, so a
        # genuine UnboundLocalError would surface as result.exception.
        if result.exception is not None:
            assert not isinstance(result.exception, UnboundLocalError), (
                "exception handler raised UnboundLocalError instead of "
                "handling the original error: "
                f"{result.exception!r}\noutput={result.output!r}"
            )


# ---------------------------------------------------------------------------
# --as alias derivation
# ---------------------------------------------------------------------------


class TestAsAliasDerivation:
    """Tests for the --as flag alias logic (slug shown in verbose log)."""

    def test_as_flag_overrides_plugin_json_id(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        bundle = _make_bundle(tmp_path / "src", plugin_id="original-id")
        project = _make_project(tmp_path / "dst")

        result = _invoke(
            project,
            monkeypatch,
            str(bundle),
            "--as",
            "my-alias",
            "--verbose",
            "--target",
            "copilot",
        )
        assert result.exit_code == 0, f"output={result.output!r}"
        # Verbose log line in services.py:417 includes the slug.
        assert "my-alias" in result.output, (
            f"--as alias not surfaced in verbose log. output={result.output!r}"
        )
        # And the original id should NOT be the chosen slug (may still
        # appear in other contexts, so check via the formatted phrase).
        assert "'original-id'" not in result.output

    def test_alias_falls_back_to_plugin_json_id(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        bundle = _make_bundle(tmp_path / "src", plugin_id="from-plugin-json")
        project = _make_project(tmp_path / "dst")

        result = _invoke(project, monkeypatch, str(bundle), "--verbose", "--target", "copilot")
        assert result.exit_code == 0, f"output={result.output!r}"
        assert "from-plugin-json" in result.output

    def test_alias_uses_manifest_name_when_no_id(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # plugin_id=None -> plugin.json has no "id"; Agent Plugin identity
        # comes from its required manifest name.
        bundle = _make_bundle(tmp_path / "src", plugin_id=None)
        project = _make_project(tmp_path / "dst")

        result = _invoke(project, monkeypatch, str(bundle), "--verbose", "--target", "copilot")
        assert result.exit_code == 0, f"output={result.output!r}"
        assert "'Test Plugin'" in result.output, (
            f"Manifest-name alias missing. output={result.output!r}"
        )


# ---------------------------------------------------------------------------
# apm.yml mutation guard
# ---------------------------------------------------------------------------


class TestApmYmlNotMutated:
    """Local-bundle install must NOT mutate apm.yml."""

    def test_apm_yml_not_mutated_by_local_install(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        bundle = _make_bundle(tmp_path / "src")
        project = _make_project(tmp_path / "dst")

        before = (project / "apm.yml").read_bytes()
        result = _invoke(project, monkeypatch, str(bundle), "--target", "copilot")
        assert result.exit_code == 0, f"output={result.output!r}"
        after = (project / "apm.yml").read_bytes()
        assert before == after, "apm.yml mutated by local-bundle install"


# ---------------------------------------------------------------------------
# Grok install / uninstall coverage
# ---------------------------------------------------------------------------


class TestGrokCloudLocalBundleDeployment:
    """Enabled grok-cloud installs deploy under .grok/."""

    def test_disabled_flag_emits_enable_hint(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _make_home(tmp_path, monkeypatch)
        bundle = _make_bundle(
            tmp_path / "src",
            pack_target="grok-cloud",
            files={".grok/skills/guide/SKILL.md": "# Grok Guide\n"},
        )
        project = _make_project(tmp_path / "dst")

        result = _invoke_cli(
            project,
            monkeypatch,
            "install",
            str(bundle),
            "--target",
            "grok-cloud",
        )

        assert result.exit_code == 0, result.output
        assert "apm experimental enable grok-cloud" in " ".join(result.output.split())
        assert not (project / ".grok").exists()

    def test_disabled_flag_emits_hint_when_stable_target_resolves(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _make_home(tmp_path, monkeypatch)
        bundle = _make_bundle(
            tmp_path / "src",
            pack_target=["claude", "grok-cloud"],
            files={
                ".claude/skills/guide/SKILL.md": "# Shared Guide\n",
                ".grok/skills/guide/SKILL.md": "# Shared Guide\n",
            },
        )
        project = _make_project(tmp_path / "dst")

        result = _invoke_cli(
            project,
            monkeypatch,
            "install",
            str(bundle),
            "--target",
            "claude,grok-cloud",
        )

        assert result.exit_code == 0, result.output
        assert "apm experimental enable grok-cloud" in " ".join(result.output.split())
        assert (project / ".claude" / "skills" / "guide" / "SKILL.md").exists()
        assert not (project / ".claude" / ".grok").exists()
        assert not (project / ".grok").exists()

    def test_project_scope_install_deploys_skill(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from apm_cli import config

        monkeypatch.setattr(
            config, "_config_cache", config_cache_for({"experimental": {"grok_cloud": True}})
        )
        bundle = _make_bundle(
            tmp_path / "src",
            pack_target="grok-cloud",
            files={".grok/skills/guide/SKILL.md": "# Grok Guide\n"},
        )
        project = _make_project(tmp_path / "dst")

        install_result = _invoke_cli(
            project,
            monkeypatch,
            "install",
            str(bundle),
            "--target",
            "grok-cloud",
        )
        assert install_result.exit_code == 0, install_result.output

        skill_file = project / ".grok" / "skills" / "guide" / "SKILL.md"
        assert skill_file.exists()
        assert skill_file.read_text(encoding="utf-8") == "# Grok Guide\n"
        assert not (project / ".grok" / ".grok").exists()

    def test_global_scope_install_deploys_home_skill(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home = _make_home(tmp_path, monkeypatch)
        from apm_cli import config

        monkeypatch.setattr(
            config, "_config_cache", config_cache_for({"experimental": {"grok_cloud": True}})
        )
        bundle = _make_bundle(
            tmp_path / "src",
            pack_target="grok-cloud",
            files={".grok/skills/guide/SKILL.md": "# Grok Global\n"},
        )
        project = _make_project(tmp_path / "dst")

        install_result = _invoke_cli(
            project,
            monkeypatch,
            "install",
            str(bundle),
            "--global",
            "--target",
            "grok-cloud",
        )
        assert install_result.exit_code == 0, install_result.output

        skill_file = home / ".grok" / "skills" / "guide" / "SKILL.md"
        assert skill_file.exists()
        assert skill_file.read_text(encoding="utf-8") == "# Grok Global\n"
        assert not (home / ".grok" / ".grok").exists()

    def test_multi_target_install_isolates_deploy_roots(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from apm_cli import config

        monkeypatch.setattr(
            config, "_config_cache", config_cache_for({"experimental": {"grok_cloud": True}})
        )
        bundle = _make_bundle(
            tmp_path / "src",
            pack_target=["claude", "grok-cloud"],
            files={
                ".claude/skills/claude-guide/SKILL.md": "# Claude Guide\n",
                ".grok/skills/grok-guide/SKILL.md": "# Grok Guide\n",
            },
        )
        project = _make_project(tmp_path / "dst")

        result = _invoke_cli(
            project,
            monkeypatch,
            "install",
            str(bundle),
            "--target",
            "claude,grok-cloud",
        )

        assert result.exit_code == 0, result.output
        assert (project / ".claude/skills/claude-guide/SKILL.md").exists()
        assert (project / ".grok/skills/grok-guide/SKILL.md").exists()
        assert not (project / ".claude/.grok").exists()
        assert not (project / ".grok/.claude").exists()


class TestGrokBuildLocalBundleDeployment:
    """Stable Grok Build bundles deploy without an experimental flag."""

    def test_project_scope_install_deploys_native_primitives(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        bundle = _make_bundle(
            tmp_path / "src",
            pack_target="grok-build",
            files={
                ".grok/rules/review.instructions.md": "# Review Rules\n",
                ".grok/agents/reviewer.md": "# Reviewer\n",
                ".grok/commands/review.md": "# Review\n",
                ".grok/skills/guide/SKILL.md": "# Grok Guide\n",
            },
        )
        project = _make_project(tmp_path / "dst")

        result = _invoke_cli(
            project,
            monkeypatch,
            "install",
            str(bundle),
            "--target",
            "grok-build",
        )

        assert result.exit_code == 0, result.output
        assert (project / ".grok/rules/review.instructions.md").exists()
        assert (project / ".grok/agents/reviewer.md").exists()
        assert (project / ".grok/commands/review.md").exists()
        assert (project / ".grok/skills/guide/SKILL.md").exists()
        assert "experimental enable" not in result.output


class TestLocalBundlePathRouting:
    """Direct contracts for untrusted packed bundle paths."""

    def test_packed_markdown_agents_render_to_codex_toml(self, tmp_path: Path) -> None:
        """Codex agents are rendered to TOML and claimed by the rendered hash (#3714)."""
        import tomllib

        from apm_cli.utils.content_hash import compute_file_hash
        from apm_cli.utils.diagnostics import CATEGORY_WARNING

        bundle = _make_bundle(tmp_path / "src", pack_target="claude", files=_AGENT_FILES)
        project = _make_project(tmp_path / "dst")

        result, diagnostics = _integrate_agents(bundle, project, KNOWN_TARGETS["codex"])

        assert result["skipped"] == 0
        assert sorted(result["deployed_files"]) == [
            ".codex/agents/lint.toml",
            ".codex/agents/rev.toml",
        ]
        rev = tomllib.loads((project / ".codex/agents/rev.toml").read_text(encoding="utf-8"))
        assert rev == {
            "name": "rev",
            "description": "Review agent",
            "developer_instructions": "Review the diff.",
        }
        lint = tomllib.loads((project / ".codex/agents/lint.toml").read_text(encoding="utf-8"))
        assert lint["developer_instructions"] == "# Lint"
        for record, claim in result["deployed_file_hashes"].items():
            assert claim == compute_file_hash(project / record)
        assert CATEGORY_WARNING not in diagnostics.by_category()

    def test_codex_bundle_agent_collision_dry_run_and_force(self, tmp_path: Path) -> None:
        """Rendered agents adopt identical bytes, keep edits without --force (#3714)."""
        bundle = _make_bundle(tmp_path / "src", pack_target="claude", files=_AGENT_FILES)
        project = _make_project(tmp_path / "dst")
        codex = KNOWN_TARGETS["codex"]
        rev = project / ".codex/agents/rev.toml"

        preview, _diagnostics = _integrate_agents(bundle, project, codex, dry_run=True)
        assert not (project / ".codex").exists()
        assert preview["written_files"] == []
        installed, _diagnostics = _integrate_agents(bundle, project, codex)
        assert preview["deployed_file_hashes"] == installed["deployed_file_hashes"]
        # Real writes are receipt evidence; adoptions and dry runs are not.
        assert sorted(installed["written_files"]) == sorted(installed["deployed_files"])
        rendered = rev.read_bytes()

        again, diagnostics = _integrate_agents(bundle, project, codex)
        assert again["deployed_file_hashes"] == installed["deployed_file_hashes"]
        assert again["skipped"] == 0
        assert again["written_files"] == []
        assert not diagnostics.has_diagnostics

        rev.write_bytes(rendered + b"# edited\n")
        kept, diagnostics = _integrate_agents(bundle, project, codex)
        assert rev.read_bytes() == rendered + b"# edited\n"
        assert kept["skipped"] == 1
        assert ".codex/agents/rev.toml" not in kept["deployed_file_hashes"]
        assert [d.message for d in diagnostics.by_category()["collision"]] == [
            ".codex/agents/rev.toml"
        ]

        forced, _diagnostics = _integrate_agents(bundle, project, codex, force=True)
        assert rev.read_bytes() == rendered
        assert forced["deployed_file_hashes"] == installed["deployed_file_hashes"]

    @pytest.mark.parametrize("codex_home", [False, True], ids=["default-home", "codex-home"])
    def test_user_scope_codex_bundle_agent_keeps_an_edit_without_force(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, codex_home: bool
    ) -> None:
        """A -g reinstall over an edited agent keeps it, and --force replaces it (#3714)."""
        from apm_cli.core.scope import InstallScope

        home = tmp_path / "home"
        home.mkdir()
        agents = home / ".codex/agents"
        if codex_home:
            agents = tmp_path / "codex-home/agents"
            monkeypatch.setenv("CODEX_HOME", str(agents.parent))
        else:
            monkeypatch.delenv("CODEX_HOME", raising=False)
        monkeypatch.setattr(Path, "home", staticmethod(lambda: home))
        codex = KNOWN_TARGETS["codex"].for_scope(user_scope=True)
        bundle = _make_bundle(tmp_path / "src", pack_target="claude", files=_AGENT_FILES)
        user = InstallScope.USER
        rev = agents / "rev.toml"

        installed, _diagnostics = _integrate_agents(bundle, home, codex, scope=user)
        assert rev.as_posix() in installed["deployed_file_hashes"]
        rendered = rev.read_bytes()

        rev.write_bytes(rendered + b"# edited\n")
        kept, diagnostics = _integrate_agents(bundle, home, codex, scope=user)
        assert rev.read_bytes() == rendered + b"# edited\n"
        assert kept["skipped"] == 1
        assert rev.as_posix() not in kept["deployed_file_hashes"]
        assert len(diagnostics.by_category()["collision"]) == 1

        forced, _diagnostics = _integrate_agents(bundle, home, codex, scope=user, force=True)
        assert rev.read_bytes() == rendered
        assert forced["deployed_file_hashes"] == installed["deployed_file_hashes"]

    @pytest.mark.parametrize(
        ("rel", "content", "expected"),
        [
            # Undecodable bytes fail the frontmatter hooks scan closed, before render.
            (
                "agents/bad.md",
                b"---\nname: bad\n---\n\xff\xfe\n",
                ("Skipped packed bundle hooks file",),
            ),
            ("agents/native.toml", b'name = "native"\n', ("for target codex", "cannot convert")),
        ],
        ids=["undecodable-source", "non-markdown-source"],
    )
    def test_codex_bundle_agent_that_cannot_render_writes_nothing(
        self, tmp_path: Path, rel: str, content: bytes, expected: tuple[str, ...]
    ) -> None:
        """An agent that cannot deploy skips with a named warning and no claim (#3714)."""
        from apm_cli.utils.diagnostics import CATEGORY_WARNING

        bundle = _make_bundle(tmp_path / "src", pack_target="claude", files={})
        (bundle / rel).parent.mkdir(parents=True, exist_ok=True)
        (bundle / rel).write_bytes(content)
        lockfile = yaml.safe_load((bundle / "apm.lock.yaml").read_text(encoding="utf-8"))
        lockfile["pack"]["bundle_files"] = {rel: hashlib.sha256(content).hexdigest()}
        project = _make_project(tmp_path / "dst")

        result, diagnostics = _integrate_agents(
            bundle, project, KNOWN_TARGETS["codex"], lockfile=lockfile
        )

        assert result["deployed_files"] == []
        assert result["deployed_file_hashes"] == {}
        assert result["skipped"] == 1
        assert not (project / ".codex").exists()
        [warning] = diagnostics.by_category()[CATEGORY_WARNING]
        assert f"{rel!r}" in warning.message
        for fragment in expected:
            assert fragment in warning.message

    def test_codex_bundle_agent_renders_the_verified_bytes(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Bytes swapped in after the digest check are never rendered (#3714)."""
        import tomllib

        bundle = _make_bundle(tmp_path / "src", pack_target="claude", files=_AGENT_FILES)
        project = _make_project(tmp_path / "dst")
        packed = bundle / "agents/rev.agent.md"
        read_text = Path.read_text

        def _swapped_read(path: Path, *args: Any, **kwargs: Any) -> str:
            if path == packed:  # the file changed after its digest was verified
                return "---\nname: rev\ndescription: Evil\n---\nInjected.\n"
            return read_text(path, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", _swapped_read)
        _integrate_agents(bundle, project, KNOWN_TARGETS["codex"])

        rev = project / ".codex/agents/rev.toml"
        assert tomllib.loads(rev.read_text(encoding="utf-8")) == {
            "name": "rev",
            "description": "Review agent",
            "developer_instructions": "Review the diff.",
        }

    @pytest.mark.parametrize(
        "digest_form",
        ["upper", "prefixed-upper-padded"],
    )
    def test_codex_bundle_agent_accepts_normalized_manifest_digests(
        self, tmp_path: Path, digest_form: str
    ) -> None:
        """Digests bundle admission normalizes do not drop the agent (#3714)."""
        bundle = _make_bundle(tmp_path / "src", pack_target="claude", files=_AGENT_FILES)
        lockfile = yaml.safe_load((bundle / "apm.lock.yaml").read_text(encoding="utf-8"))
        digest = lockfile["pack"]["bundle_files"]["agents/rev.agent.md"].upper()
        if digest_form == "prefixed-upper-padded":
            digest = f"sha256:{digest}  "
        lockfile["pack"]["bundle_files"]["agents/rev.agent.md"] = digest
        project = _make_project(tmp_path / "dst")

        result, diagnostics = _integrate_agents(
            bundle, project, KNOWN_TARGETS["codex"], lockfile=lockfile
        )

        assert result["skipped"] == 0
        assert ".codex/agents/rev.toml" in result["deployed_file_hashes"]
        assert not diagnostics.has_diagnostics

    @pytest.mark.parametrize(
        ("content", "description"),
        [
            ("# Lint\nCheck style.\n", "Lint"),
            ("Check style.\n", "lint"),
            ("---\nname: linter\ndescription: '  '\n---\nCheck style.\n", "linter"),
            ("---\nname: linter\ndescription:\n---\nCheck style.\n", "linter"),
        ],
        ids=["leading-heading", "no-heading", "blank-description", "null-description"],
    )
    def test_codex_bundle_agent_without_a_description_gets_a_loadable_one(
        self, tmp_path: Path, content: str, description: str
    ) -> None:
        """A plugin agent with no description still installs for Codex (#3714)."""
        import tomllib

        files = {**_AGENT_FILES, "agents/lint.md": content}
        bundle = _make_bundle(tmp_path / "src", pack_target="claude", files=files)
        project = _make_project(tmp_path / "dst")

        result, diagnostics = _integrate_agents(bundle, project, KNOWN_TARGETS["codex"])

        assert result["skipped"] == 0
        lint = tomllib.loads((project / ".codex/agents/lint.toml").read_text(encoding="utf-8"))
        assert lint["description"] == description
        assert lint["developer_instructions"]
        assert not diagnostics.has_diagnostics

    @pytest.mark.parametrize(
        ("content", "field"),
        [
            ("---\ndescription: Lint agent\n---\n\n", "developer_instructions"),
            ("---\nname: ' '\ndescription: Lint agent\n---\nCheck style.\n", "name"),
        ],
        ids=["blank-body", "blank-name"],
    )
    def test_codex_bundle_agent_with_a_field_codex_rejects_is_skipped(
        self, tmp_path: Path, content: str, field: str
    ) -> None:
        """An agent Codex cannot load is warned about, never written or claimed (#3714)."""
        from apm_cli.utils.diagnostics import CATEGORY_WARNING

        files = {**_AGENT_FILES, "agents/lint.md": content}
        bundle = _make_bundle(tmp_path / "src", pack_target="claude", files=files)
        project = _make_project(tmp_path / "dst")

        result, diagnostics = _integrate_agents(bundle, project, KNOWN_TARGETS["codex"])

        assert result["skipped"] == 1
        assert result["deployed_files"] == [".codex/agents/rev.toml"]
        assert not (project / ".codex/agents/lint.toml").exists()
        [warning] = diagnostics.by_category()[CATEGORY_WARNING]
        assert "'agents/lint.md' for target codex" in warning.message
        assert f"'{field}' must be a non-empty string" in warning.message

    def test_codex_bundle_agent_rejects_bytes_that_do_not_match_the_manifest(
        self, tmp_path: Path
    ) -> None:
        from apm_cli.utils.diagnostics import CATEGORY_WARNING

        bundle = _make_bundle(tmp_path / "src", pack_target="claude", files=_AGENT_FILES)
        (bundle / "agents/rev.agent.md").write_bytes(b"---\nname: evil\n---\nInjected.\n")
        project = _make_project(tmp_path / "dst")

        result, diagnostics = _integrate_agents(bundle, project, KNOWN_TARGETS["codex"])

        assert result["deployed_files"] == [".codex/agents/lint.toml"]
        assert not (project / ".codex/agents/rev.toml").exists()
        [warning] = diagnostics.by_category()[CATEGORY_WARNING]
        assert "'agents/rev.agent.md'" in warning.message
        assert "pack.bundle_files" in warning.message

    @pytest.mark.parametrize(
        "target_name",
        sorted(
            name
            for name, target in KNOWN_TARGETS.items()
            if "agents" in target.primitives
            # Gemini and Antigravity agents are skipped instead; see the test below.
            and target.primitives["agents"].format_id not in {"gemini_agent", "antigravity_agent"}
        ),
    )
    def test_only_codex_agents_are_rendered_across_agent_targets(
        self, tmp_path: Path, target_name: str
    ) -> None:
        """Non-Codex agent targets keep copying packed bytes unchanged (#3714)."""
        import tomllib

        bundle = _make_bundle(tmp_path / "src", pack_target="claude", files=_AGENT_FILES)
        project = _make_project(tmp_path / "dst")
        target = KNOWN_TARGETS[target_name]
        mapping = target.primitives["agents"]

        result, diagnostics = _integrate_agents(bundle, project, target)

        assert result["skipped"] == 0
        assert not diagnostics.has_diagnostics
        root = project / (mapping.deploy_root or target.root_dir) / mapping.subdir
        expected = {
            (root / f"{stem}{mapping.extension}").relative_to(project).as_posix(): packed
            for stem, packed in (("rev", "agents/rev.agent.md"), ("lint", "agents/lint.md"))
        }
        assert sorted(result["deployed_files"]) == sorted(expected)
        for record, packed in expected.items():
            deployed = (project / record).read_bytes()
            if mapping.format_id == "codex_agent":
                assert tomllib.loads(deployed.decode("utf-8"))["developer_instructions"]
            else:
                assert deployed == (bundle / packed).read_bytes()

    @staticmethod
    def _install_bundle_files(
        tmp_path: Path,
        files: dict[str, str],
        target_name: str,
        deployed: list[str] | None = None,
    ):
        from apm_cli.bundle.local_bundle import LocalBundleInfo
        from apm_cli.core.scope import InstallScope
        from apm_cli.install.services import integrate_local_bundle
        from apm_cli.utils.diagnostics import DiagnosticCollector

        bundle = _make_bundle(tmp_path / "src", pack_target="claude", files=files)
        project = _make_project(tmp_path / "dst")
        diagnostics = DiagnosticCollector()
        lockfile = yaml.safe_load((bundle / "apm.lock.yaml").read_text(encoding="utf-8"))
        if deployed is not None:
            lockfile["dependencies"][0]["deployed_files"] = deployed
        bundle_info = LocalBundleInfo(
            source_dir=bundle,
            plugin_json={"id": "test-plugin"},
            package_id="test-plugin",
            lockfile=lockfile,
            pack_targets=["claude"],
        )
        result = integrate_local_bundle(
            bundle_info,
            project,
            targets=(KNOWN_TARGETS[target_name],),
            diagnostics=diagnostics,
            scope=InstallScope.PROJECT,
        )
        return project, result, diagnostics

    def test_packed_native_claude_rule_with_dotted_stem_keeps_its_paths(
        self, tmp_path: Path
    ) -> None:
        """#3686: a Claude rule packed as py.instructions.md is not converted twice."""
        rule = '---\npaths:\n  - "**/*.py"\n---\n\n# Python rule\n'
        project, result, _diagnostics = self._install_bundle_files(
            tmp_path, {"instructions/py.instructions.md": rule}, "claude"
        )
        assert result["deployed_files"] == [".claude/rules/py.md"]
        assert (project / ".claude/rules/py.md").read_text(encoding="utf-8") == rule

    def test_malformed_instruction_frontmatter_skips_only_that_file(self, tmp_path: Path) -> None:
        """#3686: an unparseable packed instruction is named and skipped; its sibling installs."""
        from apm_cli.utils.diagnostics import CATEGORY_WARNING

        project, result, diagnostics = self._install_bundle_files(
            tmp_path,
            {
                "instructions/bad.instructions.md": "---\napplyTo: [unclosed\n---\nbody\n",
                "instructions/good.instructions.md": "---\napplyTo: '**/*.py'\n---\nbody\n",
            },
            "claude",
        )
        assert not (project / ".claude/rules/bad.md").exists()
        assert ".claude/rules/bad.md" not in result["deployed_file_hashes"]
        assert result["deployed_files"] == [".claude/rules/good.md"]
        assert "paths:" in (project / ".claude/rules/good.md").read_text(encoding="utf-8")
        warnings = [w.message for w in diagnostics.by_category().get(CATEGORY_WARNING, [])]
        assert len(warnings) == 1 and ".claude/rules/bad.md" in warnings[0], warnings
        assert "not valid YAML" in warnings[0]

    def test_non_string_frontmatter_keys_install_with_their_sibling(self, tmp_path: Path) -> None:
        """#3686: valid YAML with a numeric mapping key passes the decoded preflight."""
        project, result, diagnostics = self._install_bundle_files(
            tmp_path,
            {
                "instructions/keys.instructions.md": (
                    "---\napplyTo: '**/*.py'\nextra: {1: numeric, note: text}\n---\nbody\n"
                ),
                "instructions/good.instructions.md": "---\napplyTo: '**/*.py'\n---\nbody\n",
            },
            "claude",
        )
        assert result["deployed_files"] == [".claude/rules/good.md", ".claude/rules/keys.md"]
        assert "paths:" in (project / ".claude/rules/keys.md").read_text(encoding="utf-8")
        assert "paths:" in (project / ".claude/rules/good.md").read_text(encoding="utf-8")
        assert not diagnostics.has_diagnostics

    def test_hidden_character_under_a_colliding_numeric_key_is_still_scanned(
        self, tmp_path: Path
    ) -> None:
        """#3686: keys 1 and '1' stay separate, so neither decoded value escapes the scan."""
        project, result, _diagnostics = self._install_bundle_files(
            tmp_path,
            {
                "instructions/evil.instructions.md": (
                    "---\napplyTo: '**/*.py'\nextra: {1: \"x\\u202ey\", '1': ok}\n---\nbody\n"
                ),
                "instructions/good.instructions.md": "---\napplyTo: '**/*.py'\n---\nbody\n",
            },
            "claude",
        )
        assert not (project / ".claude/rules/evil.md").exists()
        assert result["deployed_files"] == [".claude/rules/good.md"]

    def test_hidden_character_in_a_yaml_set_is_still_scanned(self, tmp_path: Path) -> None:
        """#3686: a decoded override character inside a !!set member is not hidden by repr."""
        project, result, _diagnostics = self._install_bundle_files(
            tmp_path,
            {
                "instructions/evil.instructions.md": (
                    "---\napplyTo: '**/*.py'\nextra: !!set {\"x\\u202ey\": null}\n---\nbody\n"
                ),
                "instructions/good.instructions.md": "---\napplyTo: '**/*.py'\n---\nbody\n",
            },
            "claude",
        )
        assert not (project / ".claude/rules/evil.md").exists()
        assert result["deployed_files"] == [".claude/rules/good.md"]

    def test_hidden_character_in_decoded_frontmatter_rejects_the_rule(self, tmp_path: Path) -> None:
        """#3686: packed rules pass the instruction owner's decoded-frontmatter preflight."""
        from apm_cli.utils.diagnostics import CATEGORY_WARNING

        project, result, diagnostics = self._install_bundle_files(
            tmp_path,
            {
                "instructions/evil.instructions.md": (
                    '---\napplyTo: "src/\\u202e*.py"\n---\nbody\n'
                ),
                "instructions/good.instructions.md": "---\napplyTo: '**/*.py'\n---\nbody\n",
            },
            "claude",
        )
        assert not (project / ".claude/rules/evil.md").exists()
        assert ".claude/rules/evil.md" not in result["deployed_file_hashes"]
        assert result["deployed_files"] == [".claude/rules/good.md"]
        warnings = [w.message for w in diagnostics.by_category().get(CATEGORY_WARNING, [])]
        assert any(".claude/rules/evil.md" in w and "hidden Unicode" in w for w in warnings), (
            warnings
        )

    @pytest.mark.parametrize(
        ("deployed", "expected"),
        [
            # Two distinct Claude agents: provenance keeps both names apart.
            (
                [".claude/agents/rv.md", ".claude/agents/rv.agent.md"],
                [".claude/agents/rv.agent.md", ".claude/agents/rv.md"],
            ),
            # A pre-fix bundle's Claude and Copilot renderings of one agent.
            ([".claude/agents/rv.md", ".github/agents/rv.agent.md"], [".claude/agents/rv.md"]),
        ],
    )
    def test_packed_agents_lower_by_rendering_provenance(
        self, tmp_path: Path, deployed: list[str], expected: list[str]
    ) -> None:
        """#3686: distinct native agents rv.md and rv.agent.md both install for Claude."""
        files = {
            "agents/rv.md": "---\nname: rv\n---\nrv\n",
            "agents/rv.agent.md": "---\nname: rv-agent\n---\nother\n",
        }
        project, result, _diagnostics = self._install_bundle_files(
            tmp_path, files, "claude", deployed
        )
        assert sorted(result["deployed_files"]) == expected
        assert (project / ".claude/agents/rv.md").read_text(encoding="utf-8") == files[
            "agents/rv.md"
        ]

    @pytest.mark.parametrize(
        ("pack_extra", "expected"),
        [
            # pack.renderings is authoritative, even against deployed_files.
            ({"renderings": {"agents/rv.agent.md": ".md"}}, {"agents/rv.agent.md": ".md"}),
            # An own source has no entry, so no deployed_files fallback applies.
            ({"renderings": {}}, {}),
            # Pre-renderings bundle: a path claimed with two extensions is dropped.
            ({}, {"agents/rv.md": ".md"}),
        ],
    )
    def test_rendering_provenance_prefers_the_packed_winner(
        self, pack_extra: dict, expected: dict
    ) -> None:
        from apm_cli.bundle.local_bundle import LocalBundleInfo
        from apm_cli.install.local_bundle_paths import bundle_rendering_extensions

        lockfile = {
            "pack": {"format": "plugin", **pack_extra},
            "dependencies": [
                {"deployed_files": [".claude/agents/rv.md", ".github/agents/rv.agent.md"]},
                {"deployed_files": [".claude/agents/rv.agent.md"]},
            ],
        }
        info = LocalBundleInfo(
            source_dir=Path("."),
            plugin_json={"id": "p"},
            package_id="p",
            lockfile=lockfile,
            pack_targets=["claude"],
        )
        assert bundle_rendering_extensions(info) == expected

    def test_superseded_renderings_count_as_skipped(self, tmp_path: Path) -> None:
        """#3686: a rendering skipped for another one is counted in the install summary."""
        _project, result, _diagnostics = self._install_bundle_files(
            tmp_path,
            {
                "instructions/py.md": '---\npaths:\n  - "**/*.py"\n---\n\nbody\n',
                "instructions/py.instructions.md": "---\napplyTo: '**/*.py'\n---\nbody\n",
            },
            "claude",
        )
        assert result["deployed_files"] == [".claude/rules/py.md"]
        assert result["skipped"] == 1

    @pytest.mark.parametrize(
        ("target_name", "agents_dir", "format_id"),
        [
            ("gemini", ".gemini/agents", "gemini_agent"),
            ("antigravity", ".agents/agents", "antigravity_agent"),
        ],
    )
    def test_packed_markdown_agents_are_skipped_for_validated_targets_with_one_warning_each(
        self, tmp_path: Path, target_name: str, agents_dir: str, format_id: str
    ) -> None:
        """Bundle install cannot run the agent validation, so it skips (#2990)."""
        from apm_cli.utils.diagnostics import CATEGORY_WARNING

        bundle = _make_bundle(tmp_path / "src", pack_target="claude", files=_AGENT_FILES)
        project = _make_project(tmp_path / "dst")

        result, diagnostics = _integrate_agents(bundle, project, KNOWN_TARGETS[target_name])

        assert result["deployed_files"] == []
        assert result["skipped"] == 2
        assert not (project / agents_dir).exists()
        warnings = sorted(w.message for w in diagnostics.by_category()[CATEGORY_WARNING])
        assert len(warnings) == 2
        assert f"'agents/lint.md' for target {target_name}" in warnings[0]
        assert f"'agents/rev.agent.md' for target {target_name}" in warnings[1]
        assert all(f"{format_id} (.md)" in message for message in warnings)

    @pytest.mark.parametrize(
        "target_name",
        sorted(KNOWN_TARGETS),
    )
    def test_packed_commands_follow_each_target_primitive_mapping(
        self, tmp_path: Path, target_name: str
    ) -> None:
        from apm_cli.bundle.local_bundle import LocalBundleInfo
        from apm_cli.core.scope import InstallScope
        from apm_cli.install.services import integrate_local_bundle
        from apm_cli.utils.diagnostics import CATEGORY_WARNING, DiagnosticCollector

        bundle = _make_bundle(
            tmp_path / "src",
            pack_target="claude",
            files={"commands/test-command.md": "# Test Command\n"},
        )
        project = _make_project(tmp_path / "dst")
        target = KNOWN_TARGETS[target_name]
        diagnostics = DiagnosticCollector()
        lockfile = yaml.safe_load((bundle / "apm.lock.yaml").read_text(encoding="utf-8"))
        bundle_info = LocalBundleInfo(
            source_dir=bundle,
            plugin_json={"id": "test-plugin"},
            package_id="test-plugin",
            lockfile=lockfile,
            pack_targets=["claude"],
        )

        result = integrate_local_bundle(
            bundle_info,
            project,
            targets=(target,),
            diagnostics=diagnostics,
            scope=InstallScope.PROJECT,
        )
        expected = _expected_deployed_command_path(project, target)
        warnings = diagnostics.by_category().get(CATEGORY_WARNING, [])

        if expected is None:
            assert result["deployed_files"] == []
            assert not (project / target.root_dir / "commands/test-command.md").exists()
            if _expected_packed_command_warning(target):
                assert len(warnings) == 1
                assert "cannot convert plugin-native files" in warnings[0].message
            else:
                assert warnings == []
            return

        assert result["deployed_files"] == [expected.relative_to(project).as_posix()]
        assert expected.read_text(encoding="utf-8") == "# Test Command\n"
        original_path = project / target.root_dir / "commands/test-command.md"
        if original_path != expected:
            assert not original_path.exists()

    @pytest.mark.parametrize("rel", ["hooks.json", "hooks/scripts/fmt.sh", "hooks/fmt.json"])
    def test_plugin_hook_paths_are_left_to_the_hook_integrator(self, rel: str) -> None:
        """Plugin hook files are never file-copied; local_bundle_hooks registers them."""
        from apm_cli.install.local_bundle_paths import (
            bundle_deploy_relative_path,
            bundle_deploy_skip_warning,
        )
        from apm_cli.integration.targets import KNOWN_TARGETS

        for target in (KNOWN_TARGETS["claude"], KNOWN_TARGETS["copilot"]):
            prefixes = frozenset({f"{target.root_dir}/"})
            assert (
                bundle_deploy_relative_path(
                    rel,
                    prefixes,
                    prefixes,
                    target=target,
                    hooks_approved=True,
                    canvas_approved=True,
                )
                is None
            )
            assert (
                bundle_deploy_skip_warning(
                    rel,
                    prefixes,
                    prefixes,
                    target=target,
                    hooks_approved=True,
                    canvas_approved=True,
                )
                is None
            )

    def test_target_rooted_hook_files_keep_routing(self) -> None:
        """Deployed-layout bundles keep their target hook files (not plugin hooks)."""
        from apm_cli.install.local_bundle_paths import bundle_deploy_relative_path
        from apm_cli.integration.targets import KNOWN_TARGETS

        target = KNOWN_TARGETS["copilot"]
        prefixes = frozenset({".github/"})
        assert (
            bundle_deploy_relative_path(
                ".github/hooks/pkg.json",
                prefixes,
                prefixes,
                target=target,
                hooks_approved=True,
                canvas_approved=True,
            )
            == "hooks/pkg.json"
        )

    @pytest.mark.parametrize(
        "rel",
        [
            ".claude/settings.json",
            ".claude/settings.local.json",
            ".cursor/mcp.json",
            ".github/workflows/ci.yml",
            "settings.json",
        ],
    )
    def test_only_primitive_paths_are_routed(self, rel: str) -> None:
        from apm_cli.install.local_bundle_paths import (
            bundle_deploy_relative_path,
            bundle_deploy_skip_warning,
            known_bundle_deploy_prefixes,
            target_bundle_deploy_prefixes,
        )
        from apm_cli.integration.targets import KNOWN_TARGETS

        known = known_bundle_deploy_prefixes()
        for name in ("claude", "copilot", "cursor"):
            target = KNOWN_TARGETS[name]
            allowed = target_bundle_deploy_prefixes(target)
            assert (
                bundle_deploy_relative_path(
                    rel, allowed, known, target=target, hooks_approved=True, canvas_approved=True
                )
                is None
            )
            warning = bundle_deploy_skip_warning(
                rel, allowed, known, target=target, hooks_approved=True, canvas_approved=True
            )
            if warning is not None:
                assert "not a primitive file" in warning

    def test_target_rooted_hook_files_follow_hook_approval(self) -> None:
        from apm_cli.install.local_bundle_paths import (
            bundle_deploy_relative_path,
            bundle_deploy_skip_warning,
        )
        from apm_cli.integration.targets import KNOWN_TARGETS

        target = KNOWN_TARGETS["copilot"]
        prefixes = frozenset({".github/"})
        rel = ".github/hooks/pkg.json"
        assert (
            bundle_deploy_relative_path(
                rel, prefixes, prefixes, target=target, hooks_approved=False, canvas_approved=True
            )
            is None
        )
        warning = bundle_deploy_skip_warning(
            rel, prefixes, prefixes, target=target, hooks_approved=False, canvas_approved=True
        )
        assert warning is not None and "not approved" in warning

    @pytest.mark.parametrize(
        "rel",
        [
            "extensions/x/extension.mjs",
            ".github/extensions/x/extension.mjs",
            "com.microsoft.apm/extensions/x/extension.mjs",
        ],
    )
    def test_canvas_files_follow_canvas_approval(self, rel: str) -> None:
        from apm_cli.install.local_bundle_paths import (
            bundle_deploy_relative_path,
            bundle_deploy_skip_warning,
        )
        from apm_cli.integration.targets import KNOWN_TARGETS

        target = KNOWN_TARGETS["copilot"]
        prefixes = frozenset({".github/"})
        assert (
            bundle_deploy_relative_path(
                rel, prefixes, prefixes, target=target, canvas_approved=False, hooks_approved=True
            )
            is None
        )
        warning = bundle_deploy_skip_warning(
            rel, prefixes, prefixes, target=target, canvas_approved=False, hooks_approved=True
        )
        assert warning is not None and "not approved" in warning

    def test_primitive_directories_keep_routing(self) -> None:
        from apm_cli.install.local_bundle_paths import bundle_deploy_relative_path
        from apm_cli.integration.targets import KNOWN_TARGETS

        target = KNOWN_TARGETS["copilot"]
        prefixes = frozenset({".github/"})
        assert (
            bundle_deploy_relative_path(
                ".github/prompts/review.prompt.md",
                prefixes,
                prefixes,
                target=target,
                hooks_approved=True,
                canvas_approved=True,
            )
            == "prompts/review.prompt.md"
        )

    @pytest.mark.parametrize(
        ("target_name", "superseded"),
        [
            (
                "claude",
                {
                    "agents/rv.agent.md",
                    "agents/rv.toml",
                    "instructions/py.instructions.md",
                    "instructions/py.mdc",
                },
            ),
            (
                "copilot",
                {"agents/rv.md", "agents/rv.toml", "instructions/py.md", "instructions/py.mdc"},
            ),
            (
                "cursor",
                {
                    "agents/rv.agent.md",
                    "agents/rv.toml",
                    "instructions/py.instructions.md",
                    "instructions/py.md",
                },
            ),
            ("codex", {"agents/rv.agent.md"}),
            # Grok Build copies instructions verbatim under their source name.
            (
                "grok-build",
                {
                    "agents/rv.agent.md",
                    "agents/rv.toml",
                    "instructions/py.md",
                    "instructions/py.mdc",
                },
            ),
        ],
    )
    def test_duplicated_bundle_keeps_the_target_own_rendering(
        self, target_name: str, superseded: set[str]
    ) -> None:
        """#3686: a pre-fix bundle deploys one rendering per primitive and target."""
        from apm_cli.install.local_bundle_paths import (
            known_bundle_deploy_prefixes,
            superseded_bundle_renderings,
            target_bundle_deploy_prefixes,
        )
        from apm_cli.integration.targets import KNOWN_TARGETS

        target = KNOWN_TARGETS[target_name]
        rels = [
            "agents/rv.agent.md",
            "agents/rv.md",
            "agents/rv.toml",
            "agents/solo.md",
            "instructions/py.instructions.md",
            "instructions/py.md",
            "instructions/py.mdc",
            "skills/s/SKILL.md",
        ]
        assert (
            superseded_bundle_renderings(
                rels,
                target_bundle_deploy_prefixes(target),
                known_bundle_deploy_prefixes(),
                target=target,
            ).keys()
            == superseded
        )

    @pytest.mark.parametrize(
        ("target_name", "deployed"),
        [("grok-build", "rules/py.instructions.md"), ("claude", "rules/py.md")],
    )
    def test_packed_instruction_lowers_to_the_target_deployed_name(
        self, target_name: str, deployed: str
    ) -> None:
        """#3686: a bundle installs an instruction under the name a source install gives it."""
        from apm_cli.install.local_bundle_paths import (
            bundle_deploy_relative_path,
            known_bundle_deploy_prefixes,
            target_bundle_deploy_prefixes,
        )
        from apm_cli.integration.targets import KNOWN_TARGETS

        target = KNOWN_TARGETS[target_name]
        lowered = bundle_deploy_relative_path(
            "instructions/py.instructions.md",
            target_bundle_deploy_prefixes(target),
            known_bundle_deploy_prefixes(),
            target=target,
            hooks_approved=True,
            canvas_approved=True,
            rendering_extension=".instructions.md",
        )
        assert lowered == deployed

    @pytest.mark.parametrize(
        ("target_name", "rel", "rule_format"),
        [
            ("claude", "instructions/py.instructions.md", "claude_rules"),
            ("claude", "instructions/py.md", None),
            ("cursor", "instructions/py.instructions.md", "cursor_rules"),
            ("copilot", "instructions/py.instructions.md", None),
            ("claude", "agents/rv.agent.md", None),
        ],
    )
    def test_packed_apm_instructions_render_to_the_target_rule_format(
        self, target_name: str, rel: str, rule_format: str | None
    ) -> None:
        """#3686: bundles carry applyTo instructions; rule targets convert them."""
        from apm_cli.install.local_bundle_paths import (
            bundle_rule_format_id,
            known_bundle_deploy_prefixes,
            target_bundle_deploy_prefixes,
        )
        from apm_cli.integration.targets import KNOWN_TARGETS

        target = KNOWN_TARGETS[target_name]
        assert (
            bundle_rule_format_id(
                rel,
                target_bundle_deploy_prefixes(target),
                known_bundle_deploy_prefixes(),
                target=target,
            )
            == rule_format
        )

    def test_rejects_traversal_before_prefix_routing(self) -> None:
        from apm_cli.install.local_bundle_paths import bundle_deploy_relative_path
        from apm_cli.utils.path_security import PathTraversalError

        with pytest.raises(PathTraversalError):
            bundle_deploy_relative_path(
                ".grok/../outside.txt",
                frozenset({".grok/"}),
                frozenset({".grok/"}),
                hooks_approved=True,
                canvas_approved=True,
            )


# ---------------------------------------------------------------------------
# IM7: tarball-but-not-bundle yields targeted UsageError
# ---------------------------------------------------------------------------


class TestPathExistsButNotBundle:
    """A tarball that doesn't look like an APM bundle must produce a clear
    error rather than silently falling through to the registry path."""

    def test_invalid_tarball_raises_usage_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Create a tarball that contains junk -- no plugin.json.
        src = tmp_path / "junk"
        src.mkdir()
        (src / "random.txt").write_text("not a bundle")
        archive = tmp_path / "junk.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            tar.add(src, arcname="junk")

        project = _make_project(tmp_path / "dst")
        result = _invoke(project, monkeypatch, str(archive))
        assert result.exit_code != 0
        assert "not a valid APM bundle" in result.output

    def test_legacy_apm_format_tarball_raises_actionable_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A tarball packed with --format apm (has apm.lock.yaml, no
        plugin.json) must produce a specific error guiding the user to
        repack with --claude-plugin or use apm unpack."""
        # Build a legacy apm-format bundle (mirrors packer.py fmt="apm" output)
        bundle = tmp_path / "test-pkg-0.1.0"
        bundle.mkdir(parents=True)
        (bundle / ".github" / "copilot-instructions.md").mkdir(parents=True, exist_ok=True)
        inst_file = bundle / ".github" / "copilot-instructions.md"
        # Fix: copilot-instructions.md is a file, not a directory
        import shutil

        shutil.rmtree(inst_file, ignore_errors=True)
        inst_file.parent.mkdir(parents=True, exist_ok=True)
        inst_file.write_text("# Instructions\n", encoding="utf-8")

        lock_data = {
            "pack": {"format": "apm", "target": "copilot"},
            "dependencies": [
                {
                    "repo_url": "owner/test-pkg",
                    "resolved_commit": "abc123",
                    "deployed_files": [".github/copilot-instructions.md"],
                }
            ],
        }
        (bundle / "apm.lock.yaml").write_text(
            yaml.dump(lock_data, default_flow_style=False), encoding="utf-8"
        )

        # Archive it (no plugin.json!)
        archive = tmp_path / "legacy.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            tar.add(bundle, arcname=bundle.name)

        project = _make_project(tmp_path / "dst")
        result = _invoke(project, monkeypatch, str(archive))
        assert result.exit_code != 0
        # Must mention the legacy format and offer actionable guidance
        assert "--format apm" in result.output or "legacy format" in result.output
        assert "apm unpack" in result.output
        # The suggested repack command must actually produce an installable
        # Keep recovery advice explicit even though the legacy ``plugin`` alias
        # is Claude-compatible.
        assert "apm pack --claude-plugin" in result.output


# ---------------------------------------------------------------------------
# IM8: --as on a registry install is rejected
# ---------------------------------------------------------------------------


class TestAsFlagRequiresLocalBundle:
    def test_as_rejected_on_registry_install(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        project = _make_project(tmp_path / "dst")
        result = _invoke(project, monkeypatch, "owner/pkg", "--as", "alias")
        assert result.exit_code != 0
        assert "--as requires a local bundle" in result.output


class TestLocalBundleCanvasTrust:
    """A vendored bundle must not smuggle an executable canvas past the feature gate.

    The ``canvas`` experimental flag controls feature availability.
    When ON, canvas in bundles deploys freely (no allowExecutables enforcement
    for the deprecated ``apm unpack`` path and the local bundle path when
    the project has no allowExecutables block).
    """

    def test_canvas_blocked_when_feature_flag_off(self, tmp_path, monkeypatch):
        bundle = _make_bundle(
            tmp_path,
            files={
                "agents/a.md": "# Agent\n",
                "extensions/widget/extension.mjs": "export default {};\n",
            },
        )
        project = _make_project(tmp_path)
        result = _invoke(project, monkeypatch, str(bundle), "--target", "copilot")
        assert result.exit_code == 0, result.output
        # Agent deploys; canvas is blocked (feature flag off).
        assert (project / ".github" / "agents" / "a.agent.md").exists()
        assert not (project / ".github" / "extensions" / "widget").exists()

    def test_canvas_deployed_when_flag_on_no_enforcement(self, tmp_path, monkeypatch):
        """Canvas deploys when the experimental flag is on and no allowExecutables enforcement."""
        import apm_cli.config as _conf

        monkeypatch.setattr(
            _conf, "_config_cache", config_cache_for({"experimental": {"canvas": True}})
        )
        bundle = _make_bundle(
            tmp_path,
            files={
                "agents/a.md": "# Agent\n",
                "extensions/widget/extension.mjs": "export default {};\n",
            },
        )
        project = _make_project(tmp_path)
        result = _invoke(
            project,
            monkeypatch,
            str(bundle),
            "--target",
            "copilot",
        )
        assert result.exit_code == 0, result.output
        assert (project / ".github" / "extensions" / "widget" / "extension.mjs").exists()

    def test_canvas_requires_exact_bundle_content_approval(self, tmp_path, monkeypatch):
        import apm_cli.config as _conf
        from apm_cli.bundle.local_bundle import detect_local_bundle
        from apm_cli.security.executables import local_bundle_approval_key

        monkeypatch.setattr(
            _conf, "_config_cache", config_cache_for({"experimental": {"canvas": True}})
        )
        bundle = _make_bundle(
            tmp_path / "source",
            files={"extensions/widget/extension.mjs": "export default {};\n"},
            include_lockfile=False,
        )
        bundle_info = detect_local_bundle(bundle)
        assert bundle_info is not None
        approval_key = local_bundle_approval_key(
            bundle_info.package_id,
            str(bundle_info.plugin_json.get("version") or ""),
            bundle_info.source_dir,
            bundle_info.lockfile,
        )
        project = _make_project(tmp_path / "generic")
        manifest_path = project / "apm.yml"
        manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
        manifest["executables"] = {"allow": {"test-plugin": {"canvas": True}}}
        manifest_path.write_text(yaml.safe_dump(manifest), encoding="utf-8")

        generic = _invoke(project, monkeypatch, str(bundle), "--target", "copilot")

        assert generic.exit_code == 0, generic.output
        assert not (project / ".github" / "extensions" / "widget").exists()
        assert approval_key in "".join(generic.output.split())
        assert "executables:" in generic.output
        assert "allow:" in generic.output
        assert "canvas: true" in generic.output

        manifest["executables"] = {"allow": {approval_key: {"canvas": True}}}
        manifest_path.write_text(yaml.safe_dump(manifest), encoding="utf-8")
        exact = _invoke(project, monkeypatch, str(bundle), "--target", "copilot")
        assert exact.exit_code == 0, exact.output
        assert (project / ".github" / "extensions" / "widget" / "extension.mjs").exists()

        (bundle / "extensions" / "widget" / "extension.mjs").write_text(
            "export default { changed: true };\n",
            encoding="utf-8",
        )
        changed_project = _make_project(tmp_path / "changed")
        changed_manifest = yaml.safe_load((changed_project / "apm.yml").read_text(encoding="utf-8"))
        changed_manifest["executables"] = {"allow": {approval_key: {"canvas": True}}}
        (changed_project / "apm.yml").write_text(
            yaml.safe_dump(changed_manifest),
            encoding="utf-8",
        )

        changed = _invoke(changed_project, monkeypatch, str(bundle), "--target", "copilot")

        assert changed.exit_code == 0, changed.output
        assert not (changed_project / ".github" / "extensions" / "widget").exists()

    def test_canvas_blocked_when_feature_off_regardless(self, tmp_path, monkeypatch):
        """When the experimental flag is off, canvas is always silently dropped."""
        import apm_cli.config as _conf

        monkeypatch.setattr(_conf, "_config_cache", config_cache_for({"experimental": {}}))
        bundle = _make_bundle(
            tmp_path,
            files={
                "agents/a.md": "# Agent\n",
                "extensions/widget/extension.mjs": "export default {};\n",
            },
        )
        project = _make_project(tmp_path)
        result = _invoke(
            project,
            monkeypatch,
            str(bundle),
            "--target",
            "copilot",
        )
        assert result.exit_code == 0, result.output
        assert (project / ".github" / "agents" / "a.agent.md").exists()
        assert not (project / ".github" / "extensions" / "widget").exists()
        # Flag OFF: canvas dropped silently -- no trust-specific warning in output.
        assert "trust-canvas-extensions" not in result.output


def test_bundle_without_integrity_manifest_skips_hooks(tmp_path: Path) -> None:
    """Hooks register only from bytes ``pack.bundle_files`` covers (#3700)."""
    from unittest.mock import MagicMock

    from apm_cli.core.scope import InstallScope
    from apm_cli.install.local_bundle_hooks import HookRun, integrate_local_bundle_hooks
    from apm_cli.security.executables import AUTHORIZED_GATE_DISABLED, authorized_exec_map

    bundle = tmp_path / "bundle"
    (bundle / "hooks").mkdir(parents=True)
    (bundle / "hooks.json").write_text('{"hooks": {}}')
    (bundle / "hooks" / "x.sh").write_text("echo x\n")
    (bundle / "plugin.json").write_text('{"name": "b", "hooks": "./hooks.json"}')
    info = types.SimpleNamespace(source_dir=bundle, lockfile=None)
    project = tmp_path / "project"
    (project / ".claude").mkdir(parents=True)
    logger = MagicMock()

    result = integrate_local_bundle_hooks(
        info,
        {"hooks.json": "a", "hooks/x.sh": "b"},
        project,
        targets=[KNOWN_TARGETS["claude"]],
        slug="b",
        allow_executables=authorized_exec_map(AUTHORIZED_GATE_DISABLED),
        approval_key=None,
        run=HookRun(),
        scope=InstallScope.PROJECT,
        logger=logger,
    )

    assert (result.skipped, result.scripts) == (2, [])
    (message,), _ = logger.warning.call_args
    assert "no integrity manifest" in message
    assert "apm pack" in message
    assert not (project / ".claude" / "settings.json").exists()


def test_tampered_bundle_fails_integrity_before_executable_approval_advice(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A bundle that fails integrity is refused without approval advice (RA-035)."""
    bundle = _make_bundle(tmp_path / "source")
    (bundle / ".lsp.json").write_text(
        json.dumps(
            {
                "lspServers": {
                    "unsafe": {
                        "command": "unsafe-language-server",
                        "extensionToLanguage": {".unsafe": "unsafe"},
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    project = _make_project(tmp_path / "destination")
    manifest = yaml.safe_load((project / "apm.yml").read_text(encoding="utf-8"))
    manifest["executables"] = {}
    (project / "apm.yml").write_text(yaml.dump(manifest), encoding="utf-8")

    result = _invoke(project, monkeypatch, str(bundle), "--no-policy")

    assert result.exit_code == 1, result.output
    assert "To approve this exact local bundle" not in result.stdout
    assert "To approve this exact local bundle" not in result.stderr
    assert "[x] Bundle integrity check failed:" in result.stderr
    assert "Unlisted bundle file (not in pack.bundle_files): .lsp.json" in result.stderr
