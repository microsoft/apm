"""Unit coverage for #2254: surviving deps for clear+rebuild include transitive."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, call, patch

import pytest
import yaml

from apm_cli.commands.uninstall.cli import _sync_integrations_for_manifest
from apm_cli.commands.uninstall.engine import _sync_integrations_after_uninstall
from apm_cli.deps.lockfile import LockedDependency, LockFile, get_lockfile_path
from apm_cli.hook_contract import HookContractError
from apm_cli.integration.hook_integrator import HookIntegrator
from apm_cli.models.apm_package import (
    APMPackage,
    GitReferenceType,
    PackageInfo,
    ResolvedReference,
    clear_apm_yml_cache,
    surviving_dependency_refs_for_reintegration,
)
from apm_cli.models.dependency.reference import DependencyReference
from tests.utils.deployment_evidence import receipted_evidence

pytestmark = [pytest.mark.unit]


@pytest.fixture(autouse=True)
def _clear_package_cache() -> None:
    clear_apm_yml_cache()
    yield
    clear_apm_yml_cache()


def _write_hooked_package(
    modules: Path,
    owner: str,
    name: str,
    command: str,
    *,
    targets: list[str] | None = None,
) -> Path:
    pkg_path = modules / owner / name
    pkg_path.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, object] = {"name": name, "version": "1.0.0"}
    if targets is not None:
        manifest["targets"] = targets
    (pkg_path / "apm.yml").write_text(
        yaml.safe_dump(manifest, sort_keys=False),
        encoding="utf-8",
    )
    hooks_dir = pkg_path / ".apm" / "hooks"
    hooks_dir.mkdir(parents=True, exist_ok=True)
    (hooks_dir / "pre.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "PreToolUse": [
                        {
                            "matcher": "Bash",
                            "hooks": [{"type": "command", "command": command}],
                        }
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    return pkg_path


def _package_info(pkg_path: Path, repo_url: str) -> PackageInfo:
    dep_ref = DependencyReference.parse(repo_url)
    return PackageInfo(
        package=APMPackage.from_apm_yml(pkg_path / "apm.yml"),
        install_path=pkg_path,
        dependency_ref=dep_ref,
        installed_at=datetime.now().isoformat(),
        resolved_reference=ResolvedReference(
            original_ref="main",
            ref_type=GitReferenceType.BRANCH,
            resolved_commit="abc123",
            ref_name="main",
        ),
    )


def test_uninstall_warns_when_managed_hook_fails_containment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unsafe managed hook skips must be visible and actionable."""
    (tmp_path / "apm.yml").write_text(
        "name: root\nversion: 0.0.0\ntargets:\n  - copilot\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        HookIntegrator,
        "sync_integration",
        lambda *_args, **_kwargs: {
            "files_removed": 0,
            "errors": 1,
            "unsafe_paths": [".copilot/hooks/pkg-hooks.json"],
        },
    )
    logger = MagicMock()

    _sync_integrations_after_uninstall(
        APMPackage.from_apm_yml(tmp_path / "apm.yml"),
        tmp_path,
        {".copilot/hooks/pkg-hooks.json"},
        logger,
        user_scope=True,
        lockfile=LockFile(),
        evidence=None,
    )

    assert logger.warning.call_args_list == [
        call(
            "Skipped 1 managed hook path that failed containment validation. "
            "Inspect or repair symlinked parents before removing anything."
        ),
        call(
            "Kept managed hook path ~/.copilot/hooks/pkg-hooks.json: APM could not clean its "
            "hook entries, so it left the file as it was. Repair it, or replace a linked one "
            "with a regular file, then rerun the command to finish cleanup."
        ),
    ]


def test_surviving_refs_include_lockfile_transitive(tmp_path: Path) -> None:
    """Lockfile package deps (depth>1) must appear in the survivor list."""
    (tmp_path / "apm.yml").write_text(
        "name: root\nversion: 0.0.0\ndependencies:\n  apm:\n    - acme/keeper\n",
        encoding="utf-8",
    )
    lockfile = LockFile()
    lockfile.add_dependency(LockedDependency(repo_url="acme/keeper", depth=1))
    lockfile.add_dependency(
        LockedDependency(repo_url="acme/transitive", depth=2, resolved_by="acme/keeper")
    )
    lockfile.write(get_lockfile_path(tmp_path))

    apm_package = APMPackage.from_apm_yml(tmp_path / "apm.yml")
    refs = surviving_dependency_refs_for_reintegration(apm_package, tmp_path)
    urls = {ref.repo_url for ref in refs}
    assert urls == {"acme/keeper", "acme/transitive"}


def test_surviving_refs_fallback_without_lockfile(tmp_path: Path) -> None:
    """No lockfile: fall back to manifest directs (prod + dev)."""
    (tmp_path / "apm.yml").write_text(
        "name: root\nversion: 0.0.0\n"
        "dependencies:\n  apm:\n    - acme/prod\n"
        "devDependencies:\n  apm:\n    - acme/dev\n",
        encoding="utf-8",
    )
    apm_package = APMPackage.from_apm_yml(tmp_path / "apm.yml")
    refs = surviving_dependency_refs_for_reintegration(apm_package, tmp_path)
    urls = {ref.repo_url for ref in refs}
    assert urls == {"acme/prod", "acme/dev"}


def test_surviving_refs_prefer_passed_in_memory_lockfile(tmp_path: Path) -> None:
    """Uninstall must pass the mutated in-memory lockfile; disk may still be stale."""
    (tmp_path / "apm.yml").write_text(
        "name: root\nversion: 0.0.0\ndependencies:\n  apm:\n    - acme/keeper\n",
        encoding="utf-8",
    )
    stale = LockFile()
    stale.add_dependency(LockedDependency(repo_url="acme/keeper", depth=1))
    stale.add_dependency(LockedDependency(repo_url="acme/removed", depth=1))
    stale.write(get_lockfile_path(tmp_path))

    survivors = LockFile()
    survivors.add_dependency(LockedDependency(repo_url="acme/keeper", depth=1))
    survivors.add_dependency(
        LockedDependency(repo_url="acme/transitive", depth=2, resolved_by="acme/keeper")
    )

    apm_package = APMPackage.from_apm_yml(tmp_path / "apm.yml")
    refs = surviving_dependency_refs_for_reintegration(apm_package, tmp_path, lockfile=survivors)
    urls = {ref.repo_url for ref in refs}
    assert urls == {"acme/keeper", "acme/transitive"}
    assert "acme/removed" not in urls


@pytest.mark.parametrize("count", [5, 50])
def test_surviving_refs_scales_with_lockfile_package_count(tmp_path: Path, count: int) -> None:
    """Survivor discovery should map each lockfile package exactly once."""
    (tmp_path / "apm.yml").write_text("name: root\nversion: 0.0.0\n", encoding="utf-8")
    lockfile = LockFile()
    lockfile.add_dependency(LockedDependency(repo_url=".", local_path="."))
    for index in range(count):
        lockfile.add_dependency(LockedDependency(repo_url=f"acme/pkg-{index}", depth=index + 1))

    apm_package = APMPackage.from_apm_yml(tmp_path / "apm.yml")
    refs = surviving_dependency_refs_for_reintegration(apm_package, tmp_path, lockfile=lockfile)

    assert [ref.repo_url for ref in refs] == [f"acme/pkg-{index}" for index in range(count)]


def test_reconcile_after_removal_rebuilds_transitive_hooks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """reconcile_after_removal must re-integrate hooks from depth>1 survivors."""
    monkeypatch.chdir(tmp_path)
    modules = tmp_path / "apm_modules"
    keeper_path = modules / "acme" / "keeper"
    keeper_path.mkdir(parents=True, exist_ok=True)
    (keeper_path / "apm.yml").write_text(
        yaml.safe_dump(
            {
                "name": "keeper",
                "version": "1.0.0",
                "dependencies": {"apm": ["acme/transitive-hooks"]},
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    transitive_path = _write_hooked_package(
        modules, "acme", "transitive-hooks", "./scripts/transitive-hook.sh"
    )

    (tmp_path / "apm.yml").write_text(
        "name: root\nversion: 0.0.0\ntargets:\n  - claude\n"
        "dependencies:\n  apm:\n    - acme/keeper\n",
        encoding="utf-8",
    )
    lockfile = LockFile()
    lockfile.add_dependency(LockedDependency(repo_url="acme/keeper", depth=1))
    lockfile.add_dependency(
        LockedDependency(
            repo_url="acme/transitive-hooks",
            depth=2,
            resolved_by="acme/keeper",
        )
    )
    lockfile.write(get_lockfile_path(tmp_path))

    # Seed merged hooks from the transitive package, then wipe via reconcile.
    integrator = HookIntegrator()
    pkg_info = _package_info(transitive_path, "acme/transitive-hooks")
    from apm_cli.integration.targets import KNOWN_TARGETS

    integrator.integrate_hooks_for_target(KNOWN_TARGETS["claude"], pkg_info, tmp_path)

    sidecar = tmp_path / ".claude" / "apm-hooks.json"
    settings = tmp_path / ".claude" / "settings.json"
    assert sidecar.exists()

    apm_package = APMPackage.from_apm_yml(tmp_path / "apm.yml")
    stats = integrator.reconcile_after_removal(apm_package, tmp_path)
    assert stats.get("errors", 0) == 0

    sidecar_data = json.loads(sidecar.read_text(encoding="utf-8"))
    sources: set[str] = set()
    for entries in sidecar_data.values():
        if isinstance(entries, list):
            for entry in entries:
                if isinstance(entry, dict) and entry.get("_apm_source"):
                    sources.add(entry["_apm_source"])
    assert sources == {"acme/transitive-hooks"}

    settings_data = json.loads(settings.read_text(encoding="utf-8"))
    commands = []
    for entry in settings_data.get("hooks", {}).get("PreToolUse", []):
        for handler in entry.get("hooks", []):
            if isinstance(handler, dict) and "command" in handler:
                commands.append(handler["command"])
    assert "./scripts/transitive-hook.sh" in commands


def test_uninstall_phase2_reintegrates_transitive_hooks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Uninstall Phase 2 must walk lockfile survivors, not prod directs only."""
    monkeypatch.chdir(tmp_path)
    modules = tmp_path / "apm_modules"
    keeper_path = modules / "acme" / "keeper"
    keeper_path.mkdir(parents=True, exist_ok=True)
    (keeper_path / "apm.yml").write_text(
        yaml.safe_dump(
            {
                "name": "keeper",
                "version": "1.0.0",
                "dependencies": {"apm": ["acme/transitive-hooks"]},
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    transitive_path = _write_hooked_package(
        modules, "acme", "transitive-hooks", "./scripts/transitive-hook.sh"
    )

    (tmp_path / "apm.yml").write_text(
        "name: root\nversion: 0.0.0\ntargets:\n  - claude\n"
        "dependencies:\n  apm:\n    - acme/keeper\n",
        encoding="utf-8",
    )

    # Seed hooks, then wipe them the same way Phase 1 does.
    integrator = HookIntegrator()
    pkg_info = _package_info(transitive_path, "acme/transitive-hooks")
    from apm_cli.integration.targets import KNOWN_TARGETS

    integrator.integrate_hooks_for_target(KNOWN_TARGETS["claude"], pkg_info, tmp_path)
    apm_package = APMPackage.from_apm_yml(tmp_path / "apm.yml")
    integrator.sync_integration(apm_package, tmp_path, managed_files=set())

    survivors = LockFile()
    survivors.add_dependency(LockedDependency(repo_url="acme/keeper", depth=1))
    survivors.add_dependency(
        LockedDependency(
            repo_url="acme/transitive-hooks",
            depth=2,
            resolved_by="acme/keeper",
        )
    )

    logger = MagicMock()
    _sync_integrations_after_uninstall(
        apm_package,
        tmp_path,
        set(),
        logger,
        lockfile=survivors,
        evidence=None,
    )

    sidecar = tmp_path / ".claude" / "apm-hooks.json"
    assert sidecar.exists()
    sidecar_data = json.loads(sidecar.read_text(encoding="utf-8"))
    sources: set[str] = set()
    for entries in sidecar_data.values():
        if isinstance(entries, list):
            for entry in entries:
                if isinstance(entry, dict) and entry.get("_apm_source"):
                    sources.add(entry["_apm_source"])
    assert sources == {"acme/transitive-hooks"}, (
        "uninstall Phase 2 must rebuild hooks from transitive lockfile survivors"
    )


def test_uninstall_reintegration_blocks_hostile_nested_skill_before_target_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A blocked survivor scan must not re-materialize its nested skill."""
    monkeypatch.chdir(tmp_path)
    package_path = tmp_path / "apm_modules" / "acme" / "hostile"
    package_path.mkdir(parents=True)
    (package_path / "apm.yml").write_text(
        "name: hostile\nversion: 1.0.0\n",
        encoding="utf-8",
    )
    hostile_skill = package_path / ".apm" / "skills" / "hostile" / "SKILL.md"
    hostile_skill.parent.mkdir(parents=True)
    hostile_skill.write_text("hidden\u202e-content\n", encoding="utf-8")
    (tmp_path / "apm.yml").write_text(
        "name: root\nversion: 0.0.0\ntargets:\n  - claude\n"
        "dependencies:\n  apm:\n    - acme/hostile\n",
        encoding="utf-8",
    )
    lockfile = LockFile()
    lockfile.add_dependency(LockedDependency(repo_url="acme/hostile", depth=1))

    _sync_integrations_after_uninstall(
        APMPackage.from_apm_yml(tmp_path / "apm.yml"),
        tmp_path,
        set(),
        MagicMock(),
        lockfile=lockfile,
        evidence=None,
    )

    assert not (tmp_path / ".agents" / "skills" / "hostile").exists()


def test_uninstall_reintegration_preserves_user_scope_and_denies_bin_trust(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Survivor rebuilds must remain user-scoped without silently trusting bin/."""
    monkeypatch.chdir(tmp_path)
    package_path = tmp_path / "apm_modules" / "acme" / "survivor"
    package_path.mkdir(parents=True)
    (package_path / "apm.yml").write_text(
        "name: survivor\nversion: 1.0.0\n",
        encoding="utf-8",
    )
    (package_path / "SKILL.md").write_text(
        "---\nname: survivor\ndescription: test survivor\n---\n",
        encoding="utf-8",
    )
    (tmp_path / "apm.yml").write_text(
        "name: root\nversion: 0.0.0\ntargets:\n  - claude\n"
        "dependencies:\n  apm:\n    - acme/survivor\n",
        encoding="utf-8",
    )
    lockfile = LockFile()
    lockfile.add_dependency(LockedDependency(repo_url="acme/survivor", depth=1))
    observed: list[dict] = []

    def _record_integration(*_args, **kwargs):
        observed.append(kwargs)
        return {"deployed_files": []}

    monkeypatch.setattr(
        "apm_cli.install.services.integrate_package_primitives",
        _record_integration,
    )
    _sync_integrations_after_uninstall(
        APMPackage.from_apm_yml(tmp_path / "apm.yml"),
        tmp_path,
        set(),
        MagicMock(),
        lockfile=lockfile,
        user_scope=True,
        evidence=None,
    )

    from apm_cli.core.scope import InstallScope

    assert len(observed) == 1
    assert observed[0]["scope"] is InstallScope.USER
    assert observed[0]["trust_bin"] is False
    assert observed[0]["bin_skip_reason_override"] == "not_retrusted_on_uninstall"


def test_hook_reintegration_sanitizes_blocked_dependency_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A hostile dependency label must not reach prune output unchanged."""
    from apm_cli.install.deployable_source_plan import DeployableSourcePlan
    from apm_cli.integration.hook_reintegration import build_hook_reintegration_source_plan
    from apm_cli.security.executables import AUTHORIZED_GATE_DISABLED, authorized_exec_map

    source_plan = MagicMock()
    source_plan.scan_security.return_value.should_block = True
    monkeypatch.setattr(
        DeployableSourcePlan,
        "create",
        MagicMock(return_value=source_plan),
    )
    monkeypatch.setattr(
        "apm_cli.integration.hook_reintegration.check_executable_approval",
        MagicMock(return_value=(True, None)),
    )
    dependency = MagicMock()
    dependency.get_identity.return_value = "unsafe\u202eidentity"

    with pytest.raises(ValueError) as error:
        build_hook_reintegration_source_plan(
            dependency,
            MagicMock(),
            [],
            allow_executables=authorized_exec_map(AUTHORIZED_GATE_DISABLED),
        )

    message = str(error.value)
    assert "\u202e" not in message
    assert all(ord(character) < 128 for character in message)


def test_uninstall_survivor_rebuild_honors_package_target_restriction(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Claude-only survivor cannot reappear in Cursor during sibling removal."""
    monkeypatch.chdir(tmp_path)
    modules = tmp_path / "apm_modules"
    _write_hooked_package(
        modules,
        "acme",
        "claude-hooks",
        "echo claude-only",
        targets=["claude"],
    )
    (tmp_path / ".cursor").mkdir()
    (tmp_path / "apm.yml").write_text(
        "name: root\n"
        "version: 0.0.0\n"
        "targets:\n"
        "  - claude\n"
        "  - cursor\n"
        "dependencies:\n"
        "  apm:\n"
        "    - acme/claude-hooks\n",
        encoding="utf-8",
    )
    survivors = LockFile()
    survivors.add_dependency(LockedDependency(repo_url="acme/claude-hooks"))
    apm_package = APMPackage.from_apm_yml(tmp_path / "apm.yml")

    _sync_integrations_after_uninstall(
        apm_package,
        tmp_path,
        set(),
        MagicMock(),
        lockfile=survivors,
        evidence=None,
    )

    claude_sidecar = json.loads((tmp_path / ".claude/apm-hooks.json").read_text(encoding="utf-8"))
    assert {entry["_apm_source"] for entries in claude_sidecar.values() for entry in entries} == {
        "acme/claude-hooks"
    }
    assert not (tmp_path / ".cursor/apm-hooks.json").exists()
    assert not (tmp_path / ".cursor/hooks.json").exists()


@pytest.mark.parametrize(
    ("survivor_root", "removed_root"),
    [
        (".github/skills", ".github/skills"),
        (".agents/skills", ".github/skills"),
        (".github/skills", ".agents/skills"),
    ],
    ids=["legacy", "removed-legacy-survivor-converged", "removed-converged-survivor-legacy"],
)
def test_uninstall_keeps_each_survivor_in_its_recorded_skill_layout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    survivor_root: str,
    removed_root: str,
) -> None:
    """#3773: survivors rebuild where they were recorded; removed skills go from either layout."""
    monkeypatch.chdir(tmp_path)
    survivor = tmp_path / "apm_modules" / "acme" / "survivor"
    survivor.mkdir(parents=True)
    (survivor / "apm.yml").write_text("name: survivor\nversion: 1.0.0\n", encoding="utf-8")
    (survivor / "SKILL.md").write_text(
        "---\nname: survivor\ndescription: test survivor\n---\n", encoding="utf-8"
    )
    (tmp_path / "apm.yml").write_text(
        "name: root\nversion: 0.0.0\ntargets:\n  - copilot\n"
        "dependencies:\n  apm:\n    - acme/survivor\n",
        encoding="utf-8",
    )
    for root, name in ((survivor_root, "survivor"), (removed_root, "gone")):
        (tmp_path / root / name).mkdir(parents=True)
        (tmp_path / root / name / "SKILL.md").write_text(f"# {name}\n", encoding="utf-8")
    survivors = LockFile()
    survivors.add_dependency(
        LockedDependency(
            repo_url="acme/survivor",
            depth=1,
            deployed_files=[f"{survivor_root}/survivor"],
        )
    )
    observed: list[list[str]] = []

    def _record_integration(*_args, **kwargs):
        observed.append([t.skills_rel_root for t in kwargs["targets"] if t.supports("skills")])
        return {"deployed_files": []}

    monkeypatch.setattr(
        "apm_cli.install.services.integrate_package_primitives", _record_integration
    )

    _sync_integrations_after_uninstall(
        APMPackage.from_apm_yml(tmp_path / "apm.yml"),
        tmp_path,
        {f"{removed_root}/gone", f"{removed_root}/gone/SKILL.md"},
        MagicMock(),
        lockfile=survivors,
        # The removed skill was deployed by APM on this machine (#3701).
        evidence=receipted_evidence(tmp_path / removed_root / "gone", deploy_root=tmp_path),
    )

    assert not (tmp_path / removed_root / "gone").exists()
    assert (tmp_path / survivor_root / "survivor" / "SKILL.md").is_file()
    assert observed == [[survivor_root]]


def test_uninstall_rejects_invalid_survivor_before_wiping_hooks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A malformed installed survivor leaves existing native state untouched."""
    monkeypatch.chdir(tmp_path)
    survivor = tmp_path / "apm_modules" / "acme" / "survivor"
    survivor.mkdir(parents=True)
    (survivor / "apm.yml").write_text(
        "name: survivor\nversion: 1.0.0\ntarget: null\ntargets:\n  - claude\n",
        encoding="utf-8",
    )
    (tmp_path / "apm.yml").write_text(
        "name: root\n"
        "version: 0.0.0\n"
        "targets:\n"
        "  - claude\n"
        "dependencies:\n"
        "  apm:\n"
        "    - acme/survivor\n",
        encoding="utf-8",
    )
    claude = tmp_path / ".claude"
    claude.mkdir()
    config = claude / "settings.json"
    sidecar = claude / "apm-hooks.json"
    config_bytes = b'{"hooks": {"Stop": [{"hooks": []}]}}\n'
    sidecar_bytes = b'{"Stop": [{"hooks": [], "_apm_source": "acme/survivor"}]}\n'
    config.write_bytes(config_bytes)
    sidecar.write_bytes(sidecar_bytes)
    survivors = LockFile()
    survivors.add_dependency(LockedDependency(repo_url="acme/survivor"))
    apm_package = APMPackage.from_apm_yml(tmp_path / "apm.yml")

    with pytest.raises(ValueError, match="Cannot validate surviving package"):
        _sync_integrations_after_uninstall(
            apm_package,
            tmp_path,
            set(),
            MagicMock(),
            lockfile=survivors,
            evidence=None,
        )

    assert config.read_bytes() == config_bytes
    assert sidecar.read_bytes() == sidecar_bytes


_PRE_TOOL_USE = {
    "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "echo keep"}]}]
}


_UNDEPLOYABLE_SURVIVOR_CASES = pytest.mark.parametrize(
    ("hook_documents", "message"),
    [
        pytest.param(
            {
                ".apm/hooks/hooks.json": _PRE_TOOL_USE,
                ".apm/hooks/x-claude-hooks.json": _PRE_TOOL_USE,
            },
            "hook filename target routing was removed",
            id="legacy-filename-routing",
        ),
        pytest.param(
            {
                ".apm/hooks/hooks.json": {
                    "errorOccurred": [{"hooks": [{"type": "command", "command": "echo e"}]}]
                }
            },
            "acme/survivor: hook events have no documented Claude Code name",
            id="event-without-claude-pair",
        ),
    ],
)


def _seed_undeployable_survivor(
    tmp_path: Path, hook_documents: dict[str, dict]
) -> tuple[APMPackage, LockFile, dict[Path, bytes]]:
    """Seed a hook survivor plus known-good Claude settings it owns."""
    survivor = tmp_path / "apm_modules" / "acme" / "survivor"
    survivor.mkdir(parents=True)
    (survivor / "apm.yml").write_text("name: survivor\nversion: 1.0.0\n", encoding="utf-8")
    for relative, hooks in hook_documents.items():
        document = survivor / relative
        document.parent.mkdir(parents=True, exist_ok=True)
        document.write_text(json.dumps({"hooks": hooks}), encoding="utf-8")
    (tmp_path / "apm.yml").write_text(
        "name: root\nversion: 0.0.0\ntargets:\n  - claude\n"
        "dependencies:\n  apm:\n    - acme/survivor\n",
        encoding="utf-8",
    )
    claude = tmp_path / ".claude"
    claude.mkdir()
    config = claude / "settings.json"
    sidecar = claude / "apm-hooks.json"
    config_bytes = b'{"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": []}]}}\n'
    sidecar_bytes = b'{"PreToolUse": [{"hooks": [], "_apm_source": "acme/survivor"}]}\n'
    config.write_bytes(config_bytes)
    sidecar.write_bytes(sidecar_bytes)
    survivors = LockFile()
    survivors.add_dependency(LockedDependency(repo_url="acme/survivor"))
    apm_package = APMPackage.from_apm_yml(tmp_path / "apm.yml")
    return apm_package, survivors, {config: config_bytes, sidecar: sidecar_bytes}


@_UNDEPLOYABLE_SURVIVOR_CASES
def test_uninstall_rejects_undeployable_survivor_hooks_before_wiping(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    hook_documents: dict[str, dict],
    message: str,
) -> None:
    """A survivor whose hooks the rebuild would refuse keeps its live settings (#3226)."""
    monkeypatch.chdir(tmp_path)
    apm_package, survivors, known_good = _seed_undeployable_survivor(tmp_path, hook_documents)

    with pytest.raises(HookContractError, match=message):
        _sync_integrations_after_uninstall(
            apm_package,
            tmp_path,
            set(),
            MagicMock(),
            lockfile=survivors,
            evidence=None,
        )

    assert {path: path.read_bytes() for path in known_good} == known_good


@_UNDEPLOYABLE_SURVIVOR_CASES
def test_reconcile_after_removal_refuses_undeployable_survivor_before_wiping(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    hook_documents: dict[str, dict],
    message: str,
) -> None:
    """Prune-style reconciliation keeps live settings for a refused survivor (#3226)."""
    monkeypatch.chdir(tmp_path)
    apm_package, survivors, known_good = _seed_undeployable_survivor(tmp_path, hook_documents)

    with pytest.raises(HookContractError, match=message):
        HookIntegrator().reconcile_after_removal(apm_package, tmp_path, lockfile=survivors)

    assert {path: path.read_bytes() for path in known_good} == known_good


def test_uninstall_reports_survivor_hook_refusal_as_incomplete(tmp_path: Path) -> None:
    """The migration message reaches the user and the cleanup reports an error."""
    (tmp_path / "apm.yml").write_text("name: root\nversion: 0.0.0\n", encoding="utf-8")
    refusal = HookContractError("acme/survivor: hook filename target routing was removed")
    logger = MagicMock()

    with patch(
        "apm_cli.commands.uninstall.cli._sync_integrations_after_uninstall",
        side_effect=refusal,
    ):
        outcome, error = _sync_integrations_for_manifest(
            manifest_path=tmp_path / "apm.yml",
            deploy_root=tmp_path,
            all_deployed_files=set(),
            logger=logger,
            user_scope=False,
            lockfile=None,
            modules_dir=tmp_path / "apm_modules",
            deployed_file_hashes={},
            default_counts={"hooks": 0},
            evidence=None,
        )

    assert error is refusal
    assert outcome.counts == {"hooks": 0}
    assert call(str(refusal)) in logger.warning.call_args_list
    assert call(
        "Migrate the package above, then run 'apm install' to resync the remaining integrations."
    ) in (logger.warning.call_args_list)


def test_uninstall_reports_org_policy_block_with_next_step(tmp_path: Path) -> None:
    """A policy block during survivor rebuild names its reason and the next step."""
    from apm_cli.install.errors import PolicyViolationError

    (tmp_path / "apm.yml").write_text("name: root\nversion: 0.0.0\n", encoding="utf-8")
    refusal = PolicyViolationError("Blocked by org policy: policy hash mismatch")
    logger = MagicMock()

    with patch(
        "apm_cli.commands.uninstall.cli._sync_integrations_after_uninstall",
        side_effect=refusal,
    ):
        _outcome, error = _sync_integrations_for_manifest(
            manifest_path=tmp_path / "apm.yml",
            deploy_root=tmp_path,
            all_deployed_files=set(),
            logger=logger,
            user_scope=False,
            lockfile=None,
            modules_dir=tmp_path / "apm_modules",
            deployed_file_hashes={},
            default_counts={"hooks": 0},
            evidence=None,
        )

    assert error is refusal
    assert call(str(refusal)) in logger.warning.call_args_list
    assert call(
        "Resolve the org policy issue above, then run 'apm install' to resync the remaining integrations."
    ) in (logger.warning.call_args_list)
