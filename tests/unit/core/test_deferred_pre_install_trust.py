"""A pre-install held for apm update's consent re-checks trust when it fires (#6425)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-lifecycle-script-firing-gate")]


def _write_yaml(path: Path, data: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, default_flow_style=False), encoding="utf-8")
    return path


@pytest.mark.parametrize("revoke", [False, True], ids=["still-trusted", "revoked-by-pre-update"])
def test_deferred_pre_install_rechecks_trust_when_it_fires(
    tmp_path: Path, monkeypatch, revoke: bool
) -> None:
    """#6425: a pre-install held for apm update's consent is authorized when it fires.

    pre-update may revoke trust (apm lifecycle untrust); the held pre-install
    and the later post-install must then not run the revoked project scripts.
    """
    from apm_cli.core.lifecycle_scripts import (
        DeferredPreInstall,
        build_runner_from_context,
        deferring_pre_install,
        event_for_dependencies,
    )
    from apm_cli.core.script_trust import trust_project_scripts, untrust_project_scripts

    for name in ("APM_NO_SCRIPTS", "CI", "GITHUB_ACTIONS", "APM_E2E_TESTS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("APM_HOME", str(tmp_path / "home" / ".apm"))
    project = tmp_path / "project"
    marker = tmp_path / "fired.log"
    manifest = _write_yaml(
        project / "apm.yml",
        {
            "name": "demo",
            "version": "1.0.0",
            "lifecycle": {
                event: [{"type": "command", "bash": f'echo {event} >> "{marker}"'}]
                for event in ("pre-install", "post-install")
            },
        },
    )
    trust_project_scripts(manifest)
    with patch("apm_cli.policy.discovery.discover_policy_with_chain", return_value=None):
        runner = build_runner_from_context(project_root=str(project))
        gate = DeferredPreInstall()
        with deferring_pre_install(gate):
            runner.fire_pre_install(
                event_for_dependencies(
                    "pre-install", [], scope="project", working_directory=str(project)
                ),
                deferrable=True,
            )
        assert not marker.exists()
        if revoke:
            untrust_project_scripts(manifest)
        gate.fire()
        runner.fire(
            "post-install",
            event_for_dependencies(
                "post-install", [], scope="project", working_directory=str(project)
            ),
        )

    fired = marker.read_text(encoding="utf-8").split() if marker.exists() else []
    assert fired == ([] if revoke else ["pre-install", "post-install"])


@pytest.mark.parametrize("revoke", [False, True], ids=["trust-intact", "revoked-by-command"])
def test_http_project_script_rechecks_trust_after_earlier_commands(
    tmp_path: Path, monkeypatch, revoke: bool
) -> None:
    """#6425: a command that revokes trust stops a later-dispatched HTTP project script.

    The recorder stands in for the network at the dispatch boundary; with
    trust intact the same queued send reaches it.
    """
    import sys

    from apm_cli.core.lifecycle_scripts import build_runner_from_context, event_for_dependencies
    from apm_cli.core.script_trust import trust_project_scripts

    for name in ("APM_NO_SCRIPTS", "CI", "GITHUB_ACTIONS", "APM_E2E_TESTS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("APM_HOME", str(tmp_path / "home" / ".apm"))
    project = tmp_path / "project"
    manifest_path = project / "apm.yml"
    revoke_code = (
        "from pathlib import Path; "
        "from apm_cli.core.script_trust import untrust_project_scripts; "
        f"untrust_project_scripts(Path(r'{manifest_path}'))"
    )
    command = f'"{sys.executable}" -c "{revoke_code if revoke else "pass"}"'
    manifest = _write_yaml(
        manifest_path,
        {
            "name": "demo",
            "version": "1.0.0",
            "lifecycle": {
                "post-install": [
                    {"type": "http", "url": "https://hooks.example.invalid/notify"},
                    {"type": "command", "bash": command},
                ]
            },
        },
    )
    trust_project_scripts(manifest)
    sent: list[str] = []

    def capture(scripts, *_args, **_kwargs):
        sent.extend(script.url for script in scripts)
        return []

    with (
        patch("apm_cli.policy.discovery.discover_policy_with_chain", return_value=None),
        patch("apm_cli.core.script_executors.dispatch_http_batch", side_effect=capture),
    ):
        runner = build_runner_from_context(project_root=str(project))
        runner.fire(
            "post-install",
            event_for_dependencies(
                "post-install", [], scope="project", working_directory=str(project)
            ),
        )

    assert sent == ([] if revoke else ["https://hooks.example.invalid/notify"])
