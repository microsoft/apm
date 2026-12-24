"""Audit replay applies the install gate only to gated lock entries (#3924)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.install.exec_gate import ReplayExecAllowMap
from apm_cli.policy.discovery import PolicyFetchResult
from apm_cli.security.executables import AUTHORIZED_REPLAY


def _replay_authorized(allow) -> bool:
    """Already-authorized replay is an explicit authorization, never None."""
    return allow is not None and allow.authorized_by == AUTHORIZED_REPLAY


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(
        "apm_cli.security.executables._user_config_file", lambda: tmp_path / "config.json"
    )
    (tmp_path / "apm.yml").write_text(
        "name: p\nversion: 1.0.0\nexecutables:\n  deny:\n    ../hooky:\n      hooks: true\n",
        encoding="utf-8",
    )
    return tmp_path


@pytest.fixture
def discovered(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    calls: list[Path] = []

    def _discover(project_root, **_kwargs):
        calls.append(project_root)
        return PolicyFetchResult(outcome="absent")

    monkeypatch.setattr("apm_cli.policy.discovery.discover_policy_with_chain", _discover)
    return calls


@pytest.mark.parametrize("status", [None, "absent", "deployed"])
def test_deployed_entries_replay_ungated(
    project: Path, discovered: list[Path], status: str | None
) -> None:
    provider_calls: list[int] = []
    gate = ReplayExecAllowMap(project, lambda: provider_calls.append(1))
    assert _replay_authorized(gate.for_dependency(SimpleNamespace(exec_status=status)))
    assert provider_calls == []
    assert discovered == []


def test_gated_entries_use_the_callers_policy_once(project: Path, discovered: list[Path]) -> None:
    provider_calls: list[int] = []

    def provider():
        provider_calls.append(1)

    gate = ReplayExecAllowMap(project, provider)
    allow = gate.for_dependency(SimpleNamespace(exec_status="denied"))
    gate.for_dependency(SimpleNamespace(exec_status="gated_pending_approval"))
    assert allow is not None
    assert "hooks" not in allow.get("../hooky", {})
    assert provider_calls == [1]
    assert discovered == []


def test_without_a_provider_replay_discovers_policy(project: Path, discovered: list[Path]) -> None:
    ReplayExecAllowMap(project).for_dependency(SimpleNamespace(exec_status="denied"))
    assert discovered == [project]


def test_global_replay_reads_the_user_manifest(
    project: Path, tmp_path: Path, discovered: list[Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """#3954, #4087: audit -g reads grants and the policy root from APM_HOME, not the deploy root."""
    apm_home = tmp_path / "apm-home"
    apm_home.mkdir()
    (apm_home / "apm.yml").write_text(
        "name: u\nversion: 1.0.0\nexecutables:\n  allow:\n    ../userhooky:\n      hooks: true\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("APM_HOME", str(apm_home))

    allow = ReplayExecAllowMap(project, user_scope=True).for_dependency(
        SimpleNamespace(exec_status="denied")
    )

    assert allow is not None
    assert allow.get("../userhooky", {}).get("hooks") is True
    assert "../hooky" not in allow.trust_context.project_deny
    assert discovered == [apm_home]


def _hook_package(root: Path) -> SimpleNamespace:
    from apm_cli.deps.lockfile import LockedDependency

    (root / ".apm" / "hooks").mkdir(parents=True)
    (root / ".apm" / "hooks" / "guard.json").write_text('{"hooks": {}}', encoding="utf-8")
    lock_dep = LockedDependency(
        repo_url="_local/hooky", source="local", local_path="../hooky", exec_status="deployed"
    )
    return SimpleNamespace(
        lock_dep=lock_dep,
        package_info=SimpleNamespace(
            dependency_ref=lock_dep.to_dependency_ref(), install_path=root
        ),
    )


@pytest.mark.parametrize("status", [None, "deployed"])
def test_entry_denied_since_install_replays_gated(
    project: Path, discovered: list[Path], tmp_path: Path, status: str | None
) -> None:
    """A deny no install has reconciled withholds the hooks, so leftovers drift (#3958)."""
    package = _hook_package(tmp_path / "hooky")
    package.lock_dep.exec_status = status
    allow = ReplayExecAllowMap(project, lambda: None).for_dependency(
        package.lock_dep, package.package_info
    )
    assert allow is not None
    assert "hooks" not in allow.get("../hooky", {})


def _evidence_map(project: Path, recorded: bool):
    from apm_cli.install.drift import ReplayConfig
    from apm_cli.install.drift_replay_support import replay_exec_allow_map_type

    config = ReplayConfig(
        project_root=project,
        lockfile_path=project / "apm.lock.yaml",
        recorded_exec_authority=recorded,
    )
    return replay_exec_allow_map_type(config)(project, lambda: None)


@pytest.mark.parametrize("status", [None, "deployed"])
def test_cleanup_evidence_renders_what_the_lock_recorded_after_a_deny(
    project: Path, discovered: list[Path], tmp_path: Path, status: str | None
) -> None:
    """Cleanup proves hooks a deny retires; the audit map still withholds them (#3958)."""
    package = _hook_package(tmp_path / "hooky")
    package.lock_dep.exec_status = status
    evidence = _evidence_map(project, recorded=True)
    audit = _evidence_map(project, recorded=False)
    assert _replay_authorized(evidence.for_dependency(package.lock_dep, package.package_info))
    assert "hooks" not in audit.for_dependency(package.lock_dep, package.package_info).get(
        "../hooky", {}
    )


@pytest.mark.parametrize("status", ["denied", "gated_pending_approval"])
def test_cleanup_evidence_keeps_the_gate_for_rows_recorded_withheld(
    project: Path, discovered: list[Path], tmp_path: Path, status: str
) -> None:
    package = _hook_package(tmp_path / "hooky")
    package.lock_dep.exec_status = status
    allow = _evidence_map(project, recorded=True).for_dependency(
        package.lock_dep, package.package_info
    )
    assert not _replay_authorized(allow)
    assert "hooks" not in allow.get("../hooky", {})


def test_only_cleanup_evidence_renders_recorded_authority() -> None:
    import inspect

    from apm_cli.commands import export_patch
    from apm_cli.install import audit_replay
    from apm_cli.integration import cleanup
    from apm_cli.policy import ci_checks

    assert "recorded_exec_authority=True" in inspect.getsource(cleanup._render_locked)
    for module in (audit_replay, ci_checks, export_patch):
        assert "recorded_exec_authority" not in inspect.getsource(module)


def test_deployed_entry_still_allowed_replays_ungated(
    project: Path, discovered: list[Path], tmp_path: Path
) -> None:
    (project / "apm.yml").write_text(
        "name: p\nversion: 1.0.0\nexecutables:\n  allow:\n    ../hooky:\n      hooks: true\n",
        encoding="utf-8",
    )
    package = _hook_package(tmp_path / "hooky")
    gate = ReplayExecAllowMap(project, lambda: None)
    assert _replay_authorized(gate.for_dependency(package.lock_dep, package.package_info))
    package.lock_dep.exec_status = None
    assert _replay_authorized(gate.for_dependency(package.lock_dep, package.package_info))


def test_project_self_entry_replays_ungated_under_deny(
    project: Path, discovered: list[Path], tmp_path: Path
) -> None:
    package = _hook_package(tmp_path / "hooky")
    package.lock_dep.local_path = "."
    gate = ReplayExecAllowMap(project, lambda: None)
    assert _replay_authorized(gate.for_dependency(package.lock_dep, package.package_info))


_HOOKS = ("hooks",)


@pytest.mark.parametrize(
    ("recorded", "current", "recorded_allowed", "current_allowed", "stale"),
    [
        (None, None, (), (), False),
        (None, "deployed", (), (), False),
        ("deployed", None, (), (), False),
        (None, "gated_pending_approval", (), (), True),
        ("deployed", "denied", (), (), True),
        ("gated_pending_approval", "deployed", (), (), True),
        ("denied", "denied", (), (), False),
        # The worst case hides which types a partial package deployed (#3991).
        ("denied", "denied", (), _HOOKS, True),
        ("gated_pending_approval", "gated_pending_approval", _HOOKS, (), True),
        ("gated_pending_approval", "gated_pending_approval", _HOOKS, _HOOKS, False),
        ("deployed", "deployed", (), _HOOKS, False),
    ],
)
def test_recorded_exec_status_staleness(
    recorded: str | None,
    current: str | None,
    recorded_allowed: tuple[str, ...],
    current_allowed: tuple[str, ...],
    stale: bool,
) -> None:
    from apm_cli.install.exec_gate import recorded_exec_status_is_stale

    assert (
        recorded_exec_status_is_stale(
            recorded,
            current,
            recorded_allowed=recorded_allowed,
            current_allowed=current_allowed,
        )
        is stale
    )


def _locked_hook_package(
    modules: Path,
    *,
    codex_native: bool = False,
    status: str | None = "deployed",
    bin_dir: bool = False,
    allowed: tuple[str, ...] = (),
) -> SimpleNamespace:
    from apm_cli.deps.lockfile import LockedDependency

    lock_dep = LockedDependency(
        repo_url="_local/hooky",
        source="local",
        local_path="../hooky",
        exec_status=status,
        exec_allowed_types=allowed,
    )
    root = lock_dep.to_dependency_ref().get_install_path(modules)
    if bin_dir:
        (root / "bin").mkdir(parents=True)
        (root / "bin" / "hooky").write_text("#!/bin/sh\n", encoding="utf-8")
    if codex_native:
        (root / ".codex-plugin").mkdir(parents=True)
        (root / ".codex-plugin" / "plugin.json").write_text(
            '{"name": "hooky", "version": "1.0.0"}', encoding="utf-8"
        )
        (root / "hooks").mkdir()
        (root / "hooks" / "hooks.json").write_text('{"hooks": {}}', encoding="utf-8")
    else:
        _hook_package(root)
    return SimpleNamespace(dependencies={lock_dep.get_unique_key(): lock_dep})


@pytest.mark.parametrize("codex_native", [False, True], ids=["split", "codex-native"])
def test_update_probe_flags_a_deny_no_install_reconciled(
    project: Path, tmp_path: Path, codex_native: bool
) -> None:
    from apm_cli.install.exec_gate import lock_exec_decisions_stale

    modules = tmp_path / "apm_modules"
    lock = _locked_hook_package(modules, codex_native=codex_native)
    assert lock_exec_decisions_stale(
        lock, modules, project / "apm.yml", policy_provider=lambda: None
    )


def test_update_probe_short_circuits_when_the_decision_holds(project: Path, tmp_path: Path) -> None:
    from apm_cli.install.exec_gate import lock_exec_decisions_stale

    (project / "apm.yml").write_text(
        "name: p\nversion: 1.0.0\nexecutables:\n  allow:\n    ../hooky:\n      hooks: true\n",
        encoding="utf-8",
    )
    modules = tmp_path / "apm_modules"
    lock = _locked_hook_package(modules)
    assert not lock_exec_decisions_stale(
        lock, modules, project / "apm.yml", policy_provider=lambda: None
    )


def test_update_probe_runs_the_gate_when_policy_is_unavailable(
    project: Path, tmp_path: Path
) -> None:
    from apm_cli.install.exec_gate import ExecPolicyUnavailable, lock_exec_decisions_stale

    (project / "apm.yml").write_text(
        "name: p\nversion: 1.0.0\nexecutables:\n  allow:\n    ../hooky:\n      hooks: true\n",
        encoding="utf-8",
    )
    modules = tmp_path / "apm_modules"
    lock = _locked_hook_package(modules)

    def unavailable():
        raise ExecPolicyUnavailable("cache_miss_fetch_fail")

    assert lock_exec_decisions_stale(
        lock, modules, project / "apm.yml", policy_provider=unavailable
    )


def _write_trust(project: Path, block: str) -> None:
    (project / "apm.yml").write_text(
        f"name: p\nversion: 1.0.0\nexecutables:\n{block}", encoding="utf-8"
    )


@pytest.mark.parametrize(
    ("status", "trust", "fetched"),
    [
        # Org policy may have turned the gate on since (#3990).
        (None, None, True),
        (None, "  allow:\n    ../hooky:\n      hooks: true\n", True),
        ("deployed", None, True),
    ],
    ids=["never-gated", "local-gate-on", "recorded"],
)
def test_update_probe_fetches_policy_for_packages_with_executables(
    project: Path, tmp_path: Path, status: str | None, trust: str | None, fetched: bool
) -> None:
    from apm_cli.install.exec_gate import lock_exec_decisions_stale

    if trust is None:
        (project / "apm.yml").write_text("name: p\nversion: 1.0.0\n", encoding="utf-8")
    else:
        _write_trust(project, trust)
    modules = tmp_path / "apm_modules"
    lock = _locked_hook_package(modules, status=status)
    calls: list[int] = []
    lock_exec_decisions_stale(
        lock, modules, project / "apm.yml", policy_provider=lambda: calls.append(1)
    )
    assert bool(calls) is fetched


def test_update_probe_reconciles_a_denied_row_whose_types_are_mixed(
    project: Path, tmp_path: Path
) -> None:
    from apm_cli.install.exec_gate import current_exec_decision, lock_exec_decisions_stale

    _write_trust(
        project,
        "  allow:\n    ../hooky:\n      hooks: true\n  deny:\n    ../hooky:\n      bin: true\n",
    )
    modules = tmp_path / "apm_modules"
    lock = _locked_hook_package(modules, status="denied", bin_dir=True)
    (dep,) = lock.dependencies.values()
    from apm_cli.security.executables import exec_trust_context_for_project

    ctx = exec_trust_context_for_project(
        project / "apm.yml", policy=None, migrate_user_legacy=False
    )
    package_info = SimpleNamespace(
        dependency_ref=dep.to_dependency_ref(),
        install_path=dep.to_dependency_ref().get_install_path(modules),
        package=None,
    )
    assert current_exec_decision(lambda: ctx, package_info, dep.get_unique_key()) == (
        "denied",
        ("hooks",),
    )
    assert lock_exec_decisions_stale(
        lock, modules, project / "apm.yml", policy_provider=lambda: None
    )

    _write_trust(project, "  deny:\n    ../hooky:\n      hooks: true\n      bin: true\n")
    assert not lock_exec_decisions_stale(
        lock, modules, project / "apm.yml", policy_provider=lambda: None
    )


@pytest.mark.parametrize(
    ("outcome", "stale"),
    [
        ("cache_miss_fetch_fail", True),
        ("garbage_response", True),
        ("malformed", True),
        ("hash_mismatch", True),
        ("incomplete_chain", True),
        ("raise", True),
        ("found", False),
    ],
)
def test_update_probe_fails_toward_the_gate_on_unavailable_policy(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcome: str, stale: bool
) -> None:
    from apm_cli.commands.update import _executables_need_reconcile
    from apm_cli.core.scope import InstallScope
    from apm_cli.deps.lockfile import LockFile

    _write_trust(project, "  allow:\n    ../hooky:\n      hooks: true\n")
    modules = tmp_path / "apm_modules"
    lock = LockFile()
    lock.dependencies.update(_locked_hook_package(modules).dependencies)

    def _discover(_root, **_kwargs):
        if outcome == "raise":
            raise RuntimeError("network down")
        return SimpleNamespace(outcome=outcome, policy=None)

    monkeypatch.setattr("apm_cli.policy.discovery.discover_policy_with_chain", _discover)
    monkeypatch.chdir(project)
    assert (
        _executables_need_reconcile(lock, modules, InstallScope.PROJECT, SimpleNamespace()) is stale
    )


def test_update_probe_skips_the_policy_fetch_without_executables(tmp_path: Path) -> None:
    """A lock whose packages declare no executables never fetches org policy."""
    from apm_cli.deps.lockfile import LockedDependency
    from apm_cli.install.exec_gate import lock_exec_decisions_stale

    (tmp_path / "apm.yml").write_text("name: p\nversion: 1.0.0\n", encoding="utf-8")
    modules = tmp_path / "apm_modules"
    dep = LockedDependency(repo_url="_local/plain", source="local", local_path="../plain")
    root = dep.to_dependency_ref().get_install_path(modules)
    (root / ".apm" / "instructions").mkdir(parents=True)
    calls: list[int] = []
    lock = SimpleNamespace(dependencies={dep.get_unique_key(): dep})
    assert not lock_exec_decisions_stale(
        lock, modules, tmp_path / "apm.yml", policy_provider=lambda: calls.append(1)
    )
    assert calls == []


def test_update_regates_rows_recorded_before_org_policy_enabled_the_gate(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A row recorded gate-off is stale once org policy gates executables (#3990)."""
    from apm_cli.commands.update import _executables_need_reconcile
    from apm_cli.core.scope import InstallScope
    from apm_cli.deps.lockfile import LockFile

    (project / "apm.yml").write_text("name: p\nversion: 1.0.0\n", encoding="utf-8")
    modules = tmp_path / "apm_modules"
    lock = LockFile()
    lock.dependencies.update(_locked_hook_package(modules, status=None).dependencies)
    executables = SimpleNamespace(
        deny_all=False, deny=(), require=(), recommend=("other/pkg",), enforce=()
    )
    org = SimpleNamespace(executables=executables, bin_deploy=None)
    monkeypatch.setattr(
        "apm_cli.policy.discovery.discover_policy_with_chain",
        lambda _root, **_kwargs: SimpleNamespace(outcome="found", policy=org),
    )
    monkeypatch.chdir(project)
    assert _executables_need_reconcile(lock, modules, InstallScope.PROJECT, SimpleNamespace())

    monkeypatch.setattr(
        "apm_cli.policy.discovery.discover_policy_with_chain",
        lambda _root, **_kwargs: SimpleNamespace(outcome="found", policy=None),
    )
    assert not _executables_need_reconcile(lock, modules, InstallScope.PROJECT, SimpleNamespace())


def test_update_retires_a_type_whose_approval_was_removed(project: Path, tmp_path: Path) -> None:
    """A partial package whose one approval is removed is stale (#3991)."""
    from apm_cli.install.exec_gate import lock_exec_decisions_stale

    modules = tmp_path / "apm_modules"
    lock = _locked_hook_package(
        modules, status="gated_pending_approval", bin_dir=True, allowed=("hooks",)
    )
    _write_trust(project, "  allow:\n    ../hooky:\n      hooks: true\n")
    assert not lock_exec_decisions_stale(
        lock, modules, project / "apm.yml", policy_provider=lambda: None
    )

    _write_trust(project, "  allow: {}\n")
    assert lock_exec_decisions_stale(
        lock, modules, project / "apm.yml", policy_provider=lambda: None
    )


def test_lock_round_trips_the_types_a_partial_package_deployed() -> None:
    from apm_cli.deps.lockfile import LockedDependency

    dep = LockedDependency(
        repo_url="o/r", exec_status="gated_pending_approval", exec_allowed_types=("hooks",)
    )
    data = dep.to_dict()
    assert data["exec_allowed_types"] == ["hooks"]
    assert LockedDependency.from_dict(data).exec_allowed_types == ("hooks",)
    assert "exec_allowed_types" not in LockedDependency(repo_url="o/r").to_dict()
    with pytest.raises(ValueError, match="exec_allowed_types"):
        LockedDependency.from_dict({**data, "exec_allowed_types": ["root"]})


def test_install_records_the_types_a_partial_package_deployed() -> None:
    """The lock keeps a partial approval so update can see one type change (#3991)."""
    from apm_cli.deps.lockfile import LockedDependency, LockFile
    from apm_cli.install.phases.lockfile import LockfileBuilder

    lock = LockFile()
    for key in ("o/partial", "o/whole"):
        lock.add_dependency(LockedDependency(repo_url=key))
    ctx = SimpleNamespace(
        package_exec_status={"o/partial": "gated_pending_approval", "o/whole": "denied"},
        package_exec_allowed_types={"o/partial": ("hooks",)},
    )
    builder = LockfileBuilder.__new__(LockfileBuilder)
    builder.ctx = ctx
    builder._attach_exec_status(lock)
    assert lock.dependencies["o/partial"].exec_allowed_types == ("hooks",)
    assert lock.dependencies["o/whole"].exec_allowed_types == ()
