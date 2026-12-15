"""A verified unchanged local plugin replays through the in-process CLI (#5838 8b).

Component companion of ``test_local_plugin_replay.py``: the same two-install
journey through ``CliRunner`` (one invocation scope per command), so the replay
owner runs in the test process.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

pytestmark = [pytest.mark.component, pytest.mark.promise("P-PERF-count-budgets")]


def _plugin(root: Path, name: str) -> None:
    (root / ".claude-plugin").mkdir(parents=True)
    (root / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": name, "version": "1.0.0"}), encoding="utf-8"
    )
    skill = root / "skills" / f"{name}-s0"
    (skill / "references").mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        f"---\nname: {name}-s0\ndescription: d\n---\n# {name}\r\nBody.\r\n", encoding="utf-8"
    )
    (skill / "references" / "r.md").write_text(f"# {name} reference\n", encoding="ascii")


def _state(consumer: Path) -> dict[str, bytes]:
    return {
        p.relative_to(consumer).as_posix(): p.read_bytes()
        for p in sorted(consumer.rglob("*"))
        if p.is_file() and "apm_modules" not in p.parts
    }


def test_an_in_process_repass_replays_and_changes_no_byte(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from click.testing import CliRunner

    from apm_cli.cli import cli

    _plugin(tmp_path / "plugins" / "alpha", "alpha")
    consumer = tmp_path / "consumer"
    consumer.mkdir()
    (consumer / "apm.yml").write_text(
        "name: consumer\nversion: 1.0.0\ntargets: [opencode]\n"
        "dependencies:\n  apm:\n    - path: ../plugins/alpha\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(consumer)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("APM_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr("apm_cli.cli._check_and_notify_updates", lambda: None)
    first = CliRunner().invoke(cli, ["install"])
    assert first.exit_code == 0, first.output
    before = _state(consumer)
    deployed = consumer / ".agents" / "skills" / "alpha-s0" / "SKILL.md"
    assert b"\r\n" in deployed.read_bytes()

    again = CliRunner().invoke(cli, ["install"])

    assert again.exit_code == 0, again.output
    assert "(files unchanged)" in again.output
    assert _state(consumer) == before


def test_the_manifest_readers_import_cold() -> None:
    """A fresh interpreter imports the lockfile phase and the seal readers on their own."""
    import subprocess
    import sys

    for module in (
        "apm_cli.install.phases.lockfile",
        "apm_cli.utils.yaml_io",
        "apm_cli.utils.sealed_files",
        "apm_cli.install.local_plugin_replay",
    ):
        cold = subprocess.run(
            [sys.executable, "-c", f"import {module}"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert cold.returncode == 0, (module, cold.stderr[-2000:])
