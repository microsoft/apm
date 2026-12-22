"""A no-op install loads no owner its checks do not use (#7130, owner: cli-startup-import-budget).

An unchanged ``apm install`` that is not a replay (the first one, which records the
verified state) runs the attested fast apply. Every check on that path stays; a module
it pulls in only to answer a question it can answer without it does not load.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = [pytest.mark.component, pytest.mark.promise("P-OWN-cli-startup-import-budget")]

_PERSONAL_PROBE = """
import json, sys
from pathlib import Path
from apm_cli.install.overlay_withhold import personal_replay_refusal
why = personal_replay_refusal(Path(sys.argv[1]), None, policy_constrains=False)
prefixes = (
    "apm_cli.install.harness_overlay", "apm_cli.install.overlay_pull_risk",
    "apm_cli.install.overlay_policy", "apm_cli.install.overlay_services",
    "apm_cli.install.overlay_retire", "apm_cli.install.overlay_notes",
    "apm_cli.policy.schema",
)
print(json.dumps([why, sorted(m for m in sys.modules if m.startswith(prefixes))]))
"""

_RENDER_PROBE = """
import json, sys
from pathlib import Path
import apm_cli.install.phases.cleanup
from apm_cli.install.diff_apply_personal import _selected_personal
from apm_cli.install.fast_output import _selection
from apm_cli.models.apm_package import APMPackage
root, outside = Path(sys.argv[1]), Path(sys.argv[2])
names = _selected_personal(root)
line = _selection(outside, APMPackage.from_apm_yml(outside / "apm.yml"), None)
prefixes = ("apm_cli.install.harness_overlay", "apm_cli.install.overlay_pull_risk")
print(json.dumps([list(names), line, sorted(m for m in sys.modules if m.startswith(prefixes))]))
"""

_CAPTURE_PROBE = """
import json, sys
from apm_cli.deps.previous_user_state import capture
snapshot = capture()
print(json.dumps([snapshot is None, sorted(m for m in sys.modules if m.startswith("apm_cli.marketplace"))]))
"""


def _isolated_env(home: Path) -> dict[str, str]:
    """A child with *home* as its only home: HOME on POSIX, USERPROFILE on Windows."""
    env = {"PATH": os.environ["PATH"], "HOME": str(home), "USERPROFILE": str(home)}
    if "SYSTEMROOT" in os.environ:  # a Windows interpreter cannot start without it
        env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
    return env


def _probe(source: str, *args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", source, *args],
        capture_output=True,
        text=True,
        cwd=cwd,
        env=dict(os.environ),
        timeout=120,
        check=False,
    )


def test_the_user_state_capture_outside_a_user_scope_command_loads_no_marketplace(
    tmp_path: Path,
) -> None:
    """``-g`` is read from the invocation, never through the marketplace owner."""
    result = _probe(_CAPTURE_PROBE, cwd=tmp_path)

    assert result.returncode == 0, result.stderr[-2000:]
    assert json.loads(result.stdout.splitlines()[-1]) == [True, []]


def _project(tmp_path: Path, state: str = "absent") -> Path:
    """A clone that declares its team, with this developer's overlay state in *state*."""
    project = tmp_path / "project"
    project.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    (project / "apm.yml").write_text(
        "name: p\nversion: 1.0.0\ntargets: [claude]\n", encoding="utf-8"
    )
    record = project / ".git" / "apm" / "harness-overlay.json"
    record.parent.mkdir(parents=True)
    if state == "symlink":
        (tmp_path / "real.json").write_text("{}", encoding="utf-8")
        record.symlink_to(tmp_path / "real.json")
    elif state == "empty":
        record.write_text("", encoding="utf-8")
    elif state == "dangling":
        record.symlink_to(tmp_path / "missing.json")
    elif state == "directory":
        record.mkdir()
    return project


def _personal(tmp_path: Path, project: Path) -> subprocess.CompletedProcess[str]:
    """The no-op path's personal check, run as a developer with no harness at home."""
    home = tmp_path / "home"
    home.mkdir()
    return subprocess.run(
        [sys.executable, "-c", _PERSONAL_PROBE, str(project)],
        capture_output=True,
        text=True,
        cwd=project,
        env=_isolated_env(home),
        timeout=120,
        check=False,
    )


def test_the_personal_check_with_nothing_personal_loads_no_overlay_decision_stack(
    tmp_path: Path,
) -> None:
    """The harness probe (saved choice, config, home, untracked folders) runs without
    loading the overlay's decision, transcript or policy modules (#7130)."""
    result = _personal(tmp_path, _project(tmp_path))

    assert result.returncode == 0, result.stderr[-2000:]
    assert json.loads(result.stdout.splitlines()[-1]) == [None, []]


@pytest.mark.parametrize("state", ["symlink", "empty", "dangling", "directory"])
def test_an_unusual_overlay_record_still_refuses_the_replay(tmp_path: Path, state: str) -> None:
    """A link, an empty file, a dangling link or a folder at the record's path reaches the
    same refusal as before the import diet (QL red-team, #7130)."""
    result = _personal(tmp_path, _project(tmp_path, state))

    assert result.returncode == 0, result.stderr[-2000:]
    assert json.loads(result.stdout.splitlines()[-1])[0] == "personal harness record unreadable"


def test_the_no_op_render_with_nothing_personal_loads_no_harness_overlay(tmp_path: Path) -> None:
    """The personal names of a clone with nothing personal, the replay's target line
    outside git and the cleanup phase answer without the overlay's decision module (#7130)."""
    project = _project(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "apm.yml").write_text("name: p\nversion: 1.0.0\n", encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir()

    result = subprocess.run(
        [sys.executable, "-c", _RENDER_PROBE, str(project), str(outside)],
        capture_output=True,
        text=True,
        cwd=project,
        env=_isolated_env(home),
        timeout=120,
        check=False,
    )

    assert result.returncode == 0, result.stderr[-2000:]
    assert json.loads(result.stdout.splitlines()[-1]) == [[], None, []]
