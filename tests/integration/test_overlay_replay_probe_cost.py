"""The replay's untracked-folder probe costs nothing on a team-only clone (#6608 C3d :425).

``detected_choice`` decides whether a harness folder in the project is the
developer's own. A folder the team lock records is APM's: the probe must then
neither hash this installation's receipted files nor spawn git. Counted at the
I/O boundary (hashlib, subprocess), so the count cannot drift between CI
measurements of the budget rows. The control, an untracked ``.cursor/``, is a
folder the lock does not record: it does consult.
"""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

import pytest

from tests.lifecycle.team_world import TeamWorld

pytestmark = [pytest.mark.component, pytest.mark.promise("P-INV-I5")]

_SKILL = "---\nname: review\ndescription: Review\n---\nReview the change.\n"


def _team_clone(tmp_path: Path):
    world = TeamWorld(tmp_path)
    ana = world.dev("ana")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [claude]\n"
        "dependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    result = ana.apm("install")
    assert result.returncode == 0, result.stdout + result.stderr
    assert (ana.project / ".claude" / "skills" / "review" / "SKILL.md").is_file()
    ana.commit_push("team on claude")
    return ana


def _probe_cost(ana, monkeypatch: pytest.MonkeyPatch) -> tuple[int, list[str]]:
    """``detected_choice`` on *ana*'s clone: (hash objects made, git verbs spawned)."""
    from apm_cli.install.harness_overlay import detected_choice

    for name in ("HOME", "APM_HOME"):
        if name in ana.env:
            monkeypatch.setenv(name, ana.env[name])
    hashes = [0]
    spawned: list[str] = []
    real_sha256, real_run = hashlib.sha256, subprocess.run

    def sha256(*args, **kwargs):  # the I/O boundary: every content hash
        hashes[0] += 1
        return real_sha256(*args, **kwargs)

    def run(argv, *args, **kwargs):  # the I/O boundary: every child process
        spawned.append(" ".join(str(part) for part in argv[-4:]))
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(hashlib, "sha256", sha256)
    monkeypatch.setattr(subprocess, "run", run)
    try:
        detected_choice(ana.project, env={}, home=ana.home)
    finally:
        monkeypatch.setattr(hashlib, "sha256", real_sha256)
        monkeypatch.setattr(subprocess, "run", real_run)
    return hashes[0], spawned


def test_a_team_only_replay_probe_hashes_nothing_and_spawns_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every harness folder present is one the team lock records: zero receipt
    hashing, zero git spawns (old: the receipted skill files were hashed)."""
    ana = _team_clone(tmp_path)
    before = ana.snapshot()

    hashes, spawned = _probe_cost(ana, monkeypatch)

    assert (hashes, spawned) == (0, []), (hashes, spawned)
    assert ana.snapshot() == before  # a probe writes nothing
    assert (ana.project / ".claude" / "skills" / "review" / "SKILL.md").is_file()


def test_an_untracked_harness_folder_is_still_probed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control: a folder the lock does not record (an untracked .cursor/) is asked about."""
    ana = _team_clone(tmp_path)
    (ana.project / ".cursor").mkdir()
    before = ana.snapshot()

    _hashes, spawned = _probe_cost(ana, monkeypatch)

    assert any("ls-files" in call for call in spawned), spawned
    assert ana.snapshot() == before and (ana.project / ".cursor").is_dir()


def test_outside_git_an_unrecorded_harness_folder_spawns_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Outside a git working copy nothing is untracked, so there are no personal
    targets (0.1.94): a harness folder the lock does not record (a loose plugin's
    .opencode/) is never asked about (old: one git ls-files per replay)."""
    from apm_cli.install.harness_overlay import detected_choice

    project = tmp_path / "project"
    (project / ".opencode").mkdir(parents=True)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("APM_HOME", str(home / ".apm"))
    spawned: list[str] = []
    real_run = subprocess.run

    def run(argv, *args, **kwargs):  # the I/O boundary: every child process
        spawned.append(" ".join(str(part) for part in argv[-4:]))
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    try:
        choice = detected_choice(project, env={}, home=home)
    finally:
        monkeypatch.setattr(subprocess, "run", real_run)

    assert (spawned, choice.harnesses) == ([], ()), (spawned, choice)
    assert (project / ".opencode").is_dir()
