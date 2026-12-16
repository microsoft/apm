"""#5955 corpus as the per-developer harness axis (record 7778116911), at the engine.

Each live class with ``team`` and ``personal`` expectations is one developer's
clone: the class's project tree is committed (tracked folders are the team's
signal), its HOME and environment are that developer's. The detection owner
(``install.harness_overlay``) must give the developer exactly the record's
personal harnesses, minus the team set. CI classes detect nothing personal.
The installed-CLI runs of the same classes are the step-2 TeamWorld cells.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.core.scope import InstallScope
from apm_cli.core.target_detection import TargetSplit
from apm_cli.install import harness_overlay as overlay
from tests.lifecycle.scenarios._autodetect_corpus import load_corpus, materialize, release

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-LAW-team.detect_personal_source_order"),
    pytest.mark.promise("P-LAW-team.detect_tracked_folder_is_team"),
]

_AXIS = [c for c in load_corpus() if c.expected.personal is not None and not c.retired]


def _clone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entry) -> tuple[Path, Path]:
    project, home = tmp_path / "project", tmp_path / "home"
    materialize(entry, project, home)
    for name in [n for n in os.environ if n.startswith("GIT_")]:
        monkeypatch.delenv(name, raising=False)
    for name in ("CLAUDECODE", "CURSOR_TRACE_ID", "CI", "CODEX_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("APM_HOME", str(tmp_path / "apm-home"))
    for name, value in entry.env.items():
        monkeypatch.setenv(name, value)
    subprocess.run(["git", "init", "--quiet", str(project)], check=True)
    subprocess.run(["git", "-C", str(project), "add", "-A"], check=True)
    return project, home


def test_the_axis_covers_every_class_the_record_recast() -> None:
    import yaml

    from tests.lifecycle.scenarios._autodetect_corpus import CORPUS

    rows = yaml.safe_load(CORPUS.read_text(encoding="utf-8"))["classes"]
    recast = [r["id"] for r in rows if "personal" in r["expected"] and not r.get("retired")]
    assert (
        recast
        == [c.id for c in _AXIS]
        == [
            "C01",
            "C04",
            "C05",
            "C11",
            "C13",
            "C14",
            "C15",
            "C18",
            "C20",
        ]
    )


@pytest.mark.parametrize("entry", _AXIS, ids=[c.id for c in _AXIS])
def test_each_developer_clone_gets_exactly_the_records_personal_harnesses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entry
) -> None:
    project, home = _clone(tmp_path, monkeypatch, entry)
    team = entry.expected.team
    split = TargetSplit(team, team, (), "apm.yml", "declared")
    try:
        found = overlay.personal_targets(split, overlay.personal_choice(project))
        if entry.env.get("CI"):
            from apm_cli.lens.ci_scope import is_ci

            # The overlay's CI gate detects nothing, whatever this machine holds.
            assert is_ci()
            from apm_cli.models.apm_package import APMPackage

            manifest = tmp_path / "team" / "apm.yml"
            manifest.parent.mkdir()
            manifest.write_text("name: t\nversion: 1.0.0\ntargets: [windsurf]\n", encoding="utf-8")
            ctx = SimpleNamespace(
                apm_package=APMPackage.from_apm_yml(manifest),
                target_override=None,
                scope=InstallScope.PROJECT,
                project_root=project,
                logger=None,
            )
            # Without the gate this machine's ~/.copilot/ (C15) would be found.
            assert entry.id != "C15" or found.harnesses == ("copilot",)
            assert overlay.select_personal_targets(ctx, user_scope=False) == ()
            assert tuple(entry.expected.personal) == ()
        else:
            assert sorted(found.harnesses) == sorted(entry.expected.personal), found
        assert not set(found.harnesses) & set(team)
        # Detection is read-only: no per-clone record is written for this developer.
        state = overlay.state_path(project)
        assert state is not None and not state.exists()
    finally:
        release(entry, home)
