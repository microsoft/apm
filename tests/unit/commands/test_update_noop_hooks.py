"""Unit tests for balanced pre/post lifecycle hooks on ``apm update`` (#7043)."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import yaml
from click.testing import CliRunner

from apm_cli.cli import cli
from apm_cli.core.lifecycle_scripts import deferred_pre_install
from apm_cli.install.plan import PlanEntry, UpdatePlan
from apm_cli.models.results import InstallResult

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-OWN-lifecycle-script-firing-gate"),
]


def _write_project(project_dir: Path) -> None:
    manifest = {
        "name": "test-project",
        "version": "1.0.0",
        "dependencies": {"apm": ["org/pkg"]},
        "lifecycle": {
            event: [{"type": "command", "run": f"echo {event}"}]
            for event in ("pre-update", "pre-install", "post-install", "post-update")
        },
    }
    (project_dir / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    (project_dir / "apm.lock.yaml").write_text(
        yaml.safe_dump(
            {
                "lockfile_version": "1",
                "dependencies": [
                    {
                        "repo_url": "org/pkg",
                        "resolved_commit": "a" * 40,
                        "resolved_ref": "main",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )


def _run_update(
    tmp_path: Path,
    monkeypatch,
    *,
    args: list[str],
    plan: UpdatePlan | None,
    proceeded_result: bool = False,
) -> tuple[object, list[str]]:
    monkeypatch.chdir(tmp_path)
    _write_project(tmp_path)
    fired: list[str] = []

    def fake_fire(event_name: str, **_kwargs):
        if _kwargs.get("enabled", True):
            fired.append(event_name)

    def fake_install(*_args, **kwargs):
        gate = deferred_pre_install()
        if gate is not None and not kwargs.get("preview_plan", False):
            gate.arm(lambda: fired.append("pre-install"))
        plan_cb = kwargs.get("plan_callback")
        proceed = plan_cb(plan) if (plan is not None and plan_cb is not None) else False
        res = InstallResult(installed_count=1 if proceed else 0)
        if proceed and proceeded_result:
            res.post_install = lambda: fired.append("post-install")
        return res

    with (
        patch("apm_cli.commands.update._fire_update_scripts", side_effect=fake_fire),
        patch("apm_cli.commands.install._install_apm_dependencies", side_effect=fake_install),
        patch("apm_cli.commands.install.APM_DEPS_AVAILABLE", True),
        patch("apm_cli.commands.update._cache_module_rehydration_noop", create=True),
        patch("apm_cli.commands.update._module_cache_needs_rehydration", return_value=False),
        patch("apm_cli.commands.update._locked_copy_contradicts_lock", return_value=frozenset()),
        patch("apm_cli.commands.update._executables_need_reconcile", return_value=False),
        patch("apm_cli.commands.update._gate_retirements_pending", return_value=False),
        patch("apm_cli.commands.update._enforce_policy_without_changes"),
        patch("apm_cli.commands.update._run_mcp_lsp_integration"),
    ):
        result = CliRunner().invoke(cli, ["update", *args])

    return result, fired


def test_update_noop_runs_post_install_and_post_update(tmp_path: Path, monkeypatch) -> None:
    """An approved no-op ``apm update`` runs all four hooks in order."""
    plan = UpdatePlan(entries=(PlanEntry(dep_key="org/pkg", action="unchanged"),))
    result, fired = _run_update(tmp_path, monkeypatch, args=["--yes"], plan=plan)

    assert result.exit_code == 0, result.output
    assert fired == ["pre-update", "pre-install", "post-install", "post-update"]


def test_update_unplanned_noop_runs_post_install_and_post_update(
    tmp_path: Path, monkeypatch
) -> None:
    """When ``plan_callback`` is never called, post hooks still pair with pre hooks."""
    result, fired = _run_update(tmp_path, monkeypatch, args=["--yes"], plan=None)

    assert result.exit_code == 0, result.output
    assert fired == ["pre-update", "pre-install", "post-install", "post-update"]


def test_update_with_changes_keeps_hook_order_without_double_post_install(
    tmp_path: Path, monkeypatch
) -> None:
    """A normal update with changes runs each hook once via ``result.post_install``."""
    entry = PlanEntry(
        dep_key="org/pkg",
        display_name="org/pkg",
        action="update",
        old_resolved_ref="main",
        old_resolved_commit="a" * 40,
        new_resolved_ref="main",
        new_resolved_commit="b" * 40,
    )
    plan = UpdatePlan(entries=(entry,))
    result, fired = _run_update(
        tmp_path,
        monkeypatch,
        args=["--yes"],
        plan=plan,
        proceeded_result=True,
    )

    assert result.exit_code == 0, result.output
    assert fired == ["pre-update", "pre-install", "post-install", "post-update"]


def test_update_dry_run_and_declined_run_no_hooks(tmp_path: Path, monkeypatch) -> None:
    """``--dry-run`` and declined updates run neither pre nor post hooks."""
    plan_noop = UpdatePlan(entries=(PlanEntry(dep_key="org/pkg", action="unchanged"),))
    dry_res, dry_fired = _run_update(tmp_path, monkeypatch, args=["--dry-run"], plan=plan_noop)
    assert dry_res.exit_code == 0, dry_res.output
    assert dry_fired == []

    entry = PlanEntry(
        dep_key="org/pkg",
        display_name="org/pkg",
        action="update",
        old_resolved_ref="main",
        old_resolved_commit="a" * 40,
        new_resolved_ref="main",
        new_resolved_commit="b" * 40,
    )
    plan_changed = UpdatePlan(entries=(entry,))
    declined_res, declined_fired = _run_update(tmp_path, monkeypatch, args=[], plan=plan_changed)
    assert declined_res.exit_code == 1, declined_res.output
    assert declined_fired == []


def test_update_removal_only_runs_post_install_callback_without_hooks(
    tmp_path: Path, monkeypatch
) -> None:
    """On a removal-only update (``enabled=False``), ``result.post_install`` still
    runs (it carries the withheld lockfile verdict), while lifecycle hooks do not."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "apm.yml").write_text(
        yaml.safe_dump(
            {
                "name": "test-project",
                "version": "1.0.0",
                "lifecycle": {
                    "post-install": [{"type": "command", "run": "echo post-install"}],
                    "post-update": [{"type": "command", "run": "echo post-update"}],
                },
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "apm.lock.yaml").write_text(
        yaml.safe_dump(
            {
                "lockfile_version": "1",
                "dependencies": [
                    {
                        "repo_url": "org/pkg",
                        "resolved_commit": "a" * 40,
                        "resolved_ref": "main",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    callback_called: list[str] = []
    hooks_fired: list[str] = []
    entry = PlanEntry(dep_key="org/pkg", display_name="org/pkg", action="remove")
    plan = UpdatePlan(entries=(entry,))

    def fake_install(*_args, **kwargs):
        plan_cb = kwargs.get("plan_callback")
        if plan_cb is not None:
            plan_cb(plan)
        res = InstallResult(installed_count=0)
        res.post_install = lambda: callback_called.append("post_install_callback")
        return res

    with (
        patch(
            "apm_cli.commands.update._fire_update_scripts",
            side_effect=lambda ev, **kw: (
                hooks_fired.append(ev) if kw.get("enabled", True) else None
            ),
        ),
        patch("apm_cli.commands.install._install_apm_dependencies", side_effect=fake_install),
        patch("apm_cli.commands.install.APM_DEPS_AVAILABLE", True),
        patch("apm_cli.commands.update._module_cache_needs_rehydration", return_value=False),
        patch("apm_cli.commands.update._locked_copy_contradicts_lock", return_value=frozenset()),
        patch("apm_cli.commands.update._executables_need_reconcile", return_value=False),
        patch("apm_cli.commands.update._gate_retirements_pending", return_value=False),
        patch("apm_cli.commands.update._enforce_policy_without_changes"),
        patch("apm_cli.commands.update._run_mcp_lsp_integration"),
    ):
        result = CliRunner().invoke(cli, ["update", "--yes"])

    assert result.exit_code == 0, result.output
    assert callback_called == ["post_install_callback"]
    assert hooks_fired == []


def test_update_with_changes_runs_post_install_before_summary(tmp_path: Path, monkeypatch) -> None:
    """On changed updates, ``post-install`` runs before the summary and ``post-update`` after."""
    monkeypatch.chdir(tmp_path)
    _write_project(tmp_path)
    events: list[str] = []
    entry = PlanEntry(
        dep_key="org/pkg",
        display_name="org/pkg",
        action="update",
        old_resolved_ref="main",
        old_resolved_commit="a" * 40,
        new_resolved_ref="main",
        new_resolved_commit="b" * 40,
    )
    plan = UpdatePlan(entries=(entry,))

    def fake_fire(event_name: str, **_kwargs):
        if _kwargs.get("enabled", True):
            events.append(event_name)

    def fake_install(*_args, **kwargs):
        gate = deferred_pre_install()
        if gate is not None and not kwargs.get("preview_plan", False):
            gate.arm(lambda: events.append("pre-install"))
        plan_cb = kwargs.get("plan_callback")
        proceed = plan_cb(plan) if plan_cb is not None else False
        res = InstallResult(installed_count=1 if proceed else 0)
        if proceed:
            res.post_install = lambda: events.append("post-install")
        return res

    with (
        patch("apm_cli.commands.update._fire_update_scripts", side_effect=fake_fire),
        patch("apm_cli.commands.install._install_apm_dependencies", side_effect=fake_install),
        patch("apm_cli.commands.install.APM_DEPS_AVAILABLE", True),
        patch(
            "apm_cli.commands.update._render_update_completion_summary",
            side_effect=lambda **_kw: events.append("summary"),
        ),
        patch("apm_cli.commands.update._module_cache_needs_rehydration", return_value=False),
        patch("apm_cli.commands.update._locked_copy_contradicts_lock", return_value=frozenset()),
        patch("apm_cli.commands.update._executables_need_reconcile", return_value=False),
        patch("apm_cli.commands.update._gate_retirements_pending", return_value=False),
        patch("apm_cli.commands.update._enforce_policy_without_changes"),
        patch("apm_cli.commands.update._run_mcp_lsp_integration"),
    ):
        result = CliRunner().invoke(cli, ["update", "--yes"])

    assert result.exit_code == 0, result.output
    assert events == ["pre-update", "pre-install", "post-install", "summary", "post-update"]


def _run_update_with_real_hooks(
    tmp_path: Path,
    monkeypatch,
    *,
    trusted: bool,
    policy_result: object,
) -> tuple[object, list[str]]:
    from apm_cli.core.lifecycle_scripts import build_runner_from_context, event_for_dependencies
    from apm_cli.core.script_trust import trust_project_scripts

    for name in ("APM_NO_SCRIPTS", "CI", "GITHUB_ACTIONS", "APM_E2E_TESTS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("APM_HOME", str(tmp_path / "home" / ".apm"))

    project = tmp_path / "project"
    project.mkdir(parents=True, exist_ok=True)
    marker = tmp_path / "fired.log"
    manifest = project / "apm.yml"
    manifest.write_text(
        yaml.safe_dump(
            {
                "name": "test-project",
                "version": "1.0.0",
                "dependencies": {"apm": ["org/pkg"]},
                "lifecycle": {
                    event: [{"type": "command", "bash": f'echo {event} >> "{marker}"'}]
                    for event in ("pre-update", "pre-install", "post-install", "post-update")
                },
            }
        ),
        encoding="utf-8",
    )
    (project / "apm.lock.yaml").write_text(
        yaml.safe_dump(
            {
                "lockfile_version": "1",
                "dependencies": [
                    {
                        "repo_url": "org/pkg",
                        "resolved_commit": "a" * 40,
                        "resolved_ref": "main",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    if trusted:
        trust_project_scripts(manifest)

    monkeypatch.chdir(project)
    plan = UpdatePlan(entries=(PlanEntry(dep_key="org/pkg", action="unchanged"),))

    def fake_install(*_args, **kwargs):
        gate = deferred_pre_install()
        if gate is not None and not kwargs.get("preview_plan", False):
            runner = build_runner_from_context(project_root=str(project))
            runner.fire_pre_install(
                event_for_dependencies(
                    "pre-install", [], scope="project", working_directory=str(project)
                ),
                deferrable=True,
            )
        plan_cb = kwargs.get("plan_callback")
        if plan_cb is not None:
            plan_cb(plan)
        return InstallResult(installed_count=0)

    with (
        patch(
            "apm_cli.policy.discovery.discover_policy_with_chain",
            return_value=policy_result,
        ),
        patch("apm_cli.commands.install._install_apm_dependencies", side_effect=fake_install),
        patch("apm_cli.commands.install.APM_DEPS_AVAILABLE", True),
        patch("apm_cli.commands.update._module_cache_needs_rehydration", return_value=False),
        patch("apm_cli.commands.update._locked_copy_contradicts_lock", return_value=frozenset()),
        patch("apm_cli.commands.update._executables_need_reconcile", return_value=False),
        patch("apm_cli.commands.update._gate_retirements_pending", return_value=False),
        patch("apm_cli.commands.update._enforce_policy_without_changes"),
        patch("apm_cli.commands.update._run_mcp_lsp_integration"),
    ):
        result = CliRunner().invoke(cli, ["update", "--yes"])

    fired = marker.read_text(encoding="utf-8").split() if marker.exists() else []
    return result, fired


def test_update_noop_runs_real_hooks_in_order(tmp_path: Path, monkeypatch) -> None:
    """Real trusted recording hooks fire once each in order on an approved no-op update."""
    result, fired = _run_update_with_real_hooks(
        tmp_path, monkeypatch, trusted=True, policy_result=None
    )

    assert result.exit_code == 0, result.output
    assert fired == ["pre-update", "pre-install", "post-install", "post-update"]


@pytest.mark.parametrize(
    ("trusted", "policy_result"),
    [
        pytest.param(False, None, id="untrusted"),
        pytest.param(
            True,
            SimpleNamespace(policy=SimpleNamespace(executables=SimpleNamespace(deny_all=True))),
            id="policy-denied",
        ),
    ],
)
def test_update_noop_post_hooks_respect_approval_and_policy(
    tmp_path: Path,
    monkeypatch,
    trusted: bool,
    policy_result: object,
) -> None:
    """Untrusted and org-policy-denied scripts fire neither pre nor post hooks on no-op."""
    result, fired = _run_update_with_real_hooks(
        tmp_path, monkeypatch, trusted=trusted, policy_result=policy_result
    )

    assert result.exit_code == 0, result.output
    assert fired == []
