"""apm targets shows where a native-storage target writes, never its placeholder root (#5819).

Drives the installed CLI (``apm_binary_path``) with HOME, XDG_CONFIG_HOME
and APM_HOME isolated in the test directory, in the table and --json views.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-LAW-list.target_is_filter"),
]


def _apm(binary: Path, cwd: Path, env: dict, *args: str):
    import subprocess

    return subprocess.run(
        [str(binary), *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


class TestTargetsNativeStorageDestination:
    """A native-storage target shows where APM writes, never its placeholder root (#5819)."""

    @pytest.mark.parametrize(
        ("target", "flag"),
        [("copilot-app", "copilot_app"), ("copilot-cowork", "copilot_cowork")],
    )
    @pytest.mark.parametrize("view", ["table", "json"])
    def test_the_row_names_the_real_destination(
        self, tmp_path: Path, apm_binary_path: Path, target: str, flag: str, view: str
    ) -> None:
        import os

        home = tmp_path / "home"
        (home / ".copilot").mkdir(parents=True)
        (home / ".copilot" / "data.db").write_bytes(b"")
        cowork = tmp_path / "OneDrive" / "Documents" / "Cowork" / "skills"
        cowork.mkdir(parents=True)
        env = {
            **os.environ,
            "HOME": str(home),
            "USERPROFILE": str(home),
            "XDG_CONFIG_HOME": str(home / ".config"),
            "APM_HOME": str(home / ".apm"),
            "APM_COPILOT_COWORK_SKILLS_DIR": str(cowork),
        }
        env.pop("APM_COPILOT_APP_DB", None)
        project = tmp_path / "proj"
        project.mkdir()
        (project / "apm.yml").write_text(
            f"name: demo\nversion: 1.0.0\ntargets: [{target}]\n", encoding="utf-8"
        )
        enabled = _apm(apm_binary_path, project, env, "experimental", "enable", flag)
        before = sorted(path.as_posix() for path in tmp_path.rglob("*"))

        result = _apm(
            apm_binary_path, project, env, "targets", *(["--json"] if view == "json" else [])
        )

        assert enabled.returncode == 0, enabled.stdout + enabled.stderr
        assert result.returncode == 0, result.stdout + result.stderr
        # A read-only listing: resolving the destination writes nothing.
        assert sorted(path.as_posix() for path in tmp_path.rglob("*")) == before
        expected = "~/.copilot/" if target == "copilot-app" else f"{cowork.as_posix()}/"
        if view == "json":
            row = {r["target"]: r for r in json.loads(result.stdout)}[target]
            assert (row["status"], row["deploy_dir"]) == ("active", expected), row
        else:
            (line,) = [ln for ln in result.stdout.splitlines() if ln.strip().startswith(target)]
            assert line.rstrip().endswith(expected), line
            assert f"{target}/" not in line, line
